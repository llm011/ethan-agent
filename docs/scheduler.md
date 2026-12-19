# 调度器设计文档

用户管理的定时任务系统，让 Agent 能按计划执行周期性任务。基于 APScheduler 实现，Job 持久化到 SQLite，重启后自动恢复。

> 注意：与系统内部的心跳机制（`heartbeat.py`）不同，Scheduler 管理的是用户主动创建的业务任务（定时提醒、定期汇报等）。两者独立运行，互不干扰。→ 详见 [heartbeat.md](./heartbeat.md)

---

## 架构

![调度器架构](./images/scheduler-arch.jpg)
<!-- diagram-source
```
┌──────────────────────────────────────────┐
│ ethan schedule list/remove/pause/resume  │  CLI 命令
├──────────────────────────────────────────┤
│ schedule_create / list / remove Tools    │  LLM 可直接调用
├──────────────────────────────────────────┤
│ Scheduler                                │  ethan/scheduler/cron.py
│   ├── BackgroundScheduler (APScheduler)  │
│   ├── SQLAlchemyJobStore (SQLite 持久化) │
│   └── CronTrigger / IntervalTrigger      │
├──────────────────────────────────────────┤
│ ~/.ethan/db/scheduler.db                 │  持久化存储
└──────────────────────────────────────────┘
```
-->

---

## 休眠恢复与等待上限

`WakefulBackgroundScheduler` 保留 APScheduler 原有 Event 唤醒循环，将每轮计算出的等待时间限制为最多 30 秒（无任务或整体暂停时也适用）。创建、修改、恢复任务及关闭服务仍通过 Event 立即唤醒，不会额外等 30 秒。

这只是周期性检查墙钟与任务库，不调用模型、不执行空任务；避免夜间长时间等待因 macOS 休眠延后而迟迟不检查到期任务。电脑休眠期间无法保证运行；恢复后在线程获得运行机会的前提下，最多再等约 30 秒重新检查。不能修复线程阻塞或数据库锁。

保持原有 `coalesce=True`、任务默认 `misfire_grace_time=300` 和各任务自身的覆盖值：过期任务按既有策略跳过或合并，不强制补跑；暂停任务不会恢复。此后端修复同时适用于 Web/Desktop 以及其他渠道，无需前端改动。

## 任务标签与前端暂停筛选

`POST /api/schedule` 与 `schedule_create` 接受 `tags: string[]`，默认 `[]`。标签去首尾空白、去空值、大小写敏感去重，最多 10 个唯一标签，每个最多 32 字符，拒绝控制字符。API 无效输入返回 422，工具在创建执行会话前验证。`PATCH /api/schedule/{id}` 可用 `tags: []` 清空；省略保留原值（显式 null 视为空标签数组）。列表始终返回 tags 数组，旧 job 无此字段时返回 `[]`。

标签随 job kwargs 持久化到 SQLite，重启、暂停/恢复、标题修改和 session 轮转均保留；时间线消息更新触发同 ID job 重建时也保留用户编辑的标签。标签仅展示元数据，不改变调度回调或 scene 时间线隔离。Web/Desktop 创建与编辑标签、内置工作/生活标签 OR 筛选、淡色主题背景和默认隐藏已暂停任务的详细规则见 [schedule-filter.md](./schedule-filter.md)。

## Agenda 日程

Agenda 复用调度器，但到点只发送选定渠道的通知，不执行 Agent。它支持多标签、按首标签区分项目背景、标签筛选及批量添加；详情见 [日程管理](agenda.md)。日程的通知状态与事情完成状态独立，不能把「已提醒」等同于「已完成」。

## 调度模式

Cron/Interval 是 `schedule_create` 工具与 `POST /api/schedule` 的入口。底层 Scheduler 另有 `add_date(run_date)` 一次性触发，供日程/时间线等调用；工具 schema 未提供 `run_date`，不可把它当成 `schedule_create` 参数。时区使用 `defaults.timezone`，留空探测系统时区；旧 cron trigger 启动时按当前时区迁移。

### Cron（定时）

5 段 cron 表达式：`分 时 日 月 周`。当前直接调用 APScheduler `CronTrigger.from_crontab`：星期字段的数字遵循 APScheduler 约定 **0=周一 … 6=周日，7 不接受**，并非标准 crontab 的 0/7=周日；数字 `1-5` 实际表示周二~周六，因此星期建议使用 `mon-fri` / `sat` / `sun` 等名称。月字段支持 `jan`~`dec` 名称，日字段支持 `last`。

**多时间段**：同一个任务可配置多个 cron 表达式（并集触发），底层用 APScheduler `OrTrigger` 组合多个 `CronTrigger`——某一段到点就执行，适合「白天每 5 分钟、晚上每小时」这类分段规则。传入方式：

- `schedule_create` 工具：`crons=["*/5 9-18 * * *", "0 19-23 * * *"]`（也兼容 `cron` 字符串里用换行/分号分隔）
- `POST /api/schedule` / `PATCH /api/schedule/{id}`：`crons: string[]`（`cron` 仍兼容，单段旧任务不受影响）
- Web/Desktop 定时规则编辑框：每行一个 cron 表达式，点「添加时间段」新增一行，右侧删除；保存时同时写回 `cron`（换行拼接）与 `crons` 数组

列表接口对每个 cron 任务始终返回 `crons: string[]`（旧任务从 `cron` 兼容拆出）和 `cron`（多段为换行拼接）。任一段非法时整次创建/修改被拒绝且保留原调度；多段共用一个 `end_date`。**多个时间段之间不得重叠**：只要存在共同触发时刻（日期、小时、分钟均可能同时命中），`add_cron` / `modify_cron` 会抛 ValueError，API 返回 400（错误消息标明重叠的时间段编号与表达式），且不创建/不修改 job；判定与 APScheduler 语义一致（含 `last`、闰年 2/29、星期数字 0=周一）。Web/Desktop 编辑框与创建弹窗会即时校验并禁用保存/创建，提示重叠的两段。`trigger` 字段对多段任务为 `or[cron[...], cron[...]]`，Web/Desktop 会格式化为「… / …」。启动时的时区迁移（`ethan/scheduler/cron.py`）也支持递归处理 `OrTrigger` 子 trigger。

```
# 常用示例
0 9 * * *       每天 9:00
0 9 * * mon-fri 工作日 9:00
30 8,20 * * *   每天 8:30 和 20:30
0 */4 * * *     每 4 小时整点
0 10 * * mon    每周一 10:00
0 0 1 * *       每月 1 日 0:00
```

### Interval（间隔）

```
interval_minutes=30    每 30 分钟
interval_minutes=60    每小时
interval_minutes=1440  每天（24×60）
```

---

## Agent 自主创建任务

用户直接描述需求，LLM 通过 `schedule_create` 工具自动创建：

```
用户："每天早上 9 点提醒我查看今日任务"

LLM 调用：
schedule_create(
    job_id="morning-checklist",
    prompt="查看今日任务清单，列出优先级最高的 3 件事",
    cron="0 9 * * *"
)
```

```
用户："每 30 分钟提醒我喝水"

LLM 调用：
schedule_create(
    job_id="water-reminder",
    prompt="提醒用户喝水，发一条鼓励的话",
    interval_minutes=30
)
```

任务触发时，系统以 `prompt` 为输入创建一个独立 Agent 实例执行，结果保存在 `source=schedule` 的专属 Session 中，可在 Web/Desktop「定时任务」页查看历史执行记录。

会话分类以持久来源 `source=schedule` 为主，并兼容旧 `[定时]` 标题前缀；重命名或自动生成标题不影响归属。列表、分页总数、置顶列表和轮询统一输出 `is_scheduled`，`hide_scheduled=true` 不再仅按标题过滤；`category=scheduled` 专门查询定时执行会话。

创建/迁移任务的普通聊天仍属于普通对话，不因内容提到“定时”就分类。API 或历史任务绑定普通会话时，执行前建立专属会话并更新任务绑定，保留原聊天，不把后续自动执行写进普通会话。

内部工具即使使用默认账号 token，API 也按任务实际 `user_id` 创建执行会话，并在结束或异常时恢复鉴权上下文；工具展示 API 返回的实际 `session_id`。每次新注册/替换任务生成 `schedule_generation`，编辑参数和会话轮转保留它：排队中的旧执行不会跟随同 ID 的替换任务，也不会回写替换任务的绑定。旧持久化任务无 generation 时按 `user_id/prompt/channel/channel_context` 匹配（不比较可轮转的 session ID 和展示标题）；参数完全相同的旧任务替换无法仅凭指纹区分，重新注册后即有 generation。已移除的一次性任务继续使用本次触发携带的 session ID。

创建工具从当前飞书 chat / 微信用户上下文绑定来源；执行完成（含失败）后，回调自动向来源推送结果，无需 Agent 再用 shell 发一遍。Web/Desktop 结果留在执行会话。仅设置主 chat 并不等于每个 Web 任务自动推送到飞书。

回调创建原生 Agent（`channel="schedule"`），默认不走外部 coding kernel。无人值守使用 `AutoConsentProvider`：普通授权自动批准，`consent_always=True` 的高危调用拒绝；创建任务不等于获得高危执行许可。

**创建时先看邻居**：`schedule_create` 先查当前用户的已有任务（`ethan/scheduler/related.py`，纯启发式），同 scene 下标题或正文有实词重合、或有共同标签时，在工具返回值里附「相关任务 + 先后/合并建议」，不阻止创建；同 `job_id` 的覆盖更新不提示，查询失败不影响创建。先剔除「每天 / 提醒 / 任务」这类高频词再比对，避免跨词边界的假重合。可见的只有当前用户的任务，timeline 生成的 `user_id=""` 任务在具名用户下看不到。

**执行中的中途反馈**：`progress_note` 的 done 事件节流后推到来源渠道（最多 3 条、间隔 ≥60 秒）；模型没主动汇报时每完成 5 步自动推一条「已完成 N 步，最近：…」。最终结果仍只在结束时推一次。Web 渠道不推中途进展，只落在执行会话的 `tool_steps` 里。

**下一轮带着缺口跑**：上一轮检查点里未解决的 `open_questions`（`note_gap` 记下）会拼进本轮 runtime_context，要求优先尝试补齐；见 [运行检查点](run-checkpoints.md)。

**从代码直接推送飞书通知（适合定时任务回调）：**

```python
import asyncio
from ethan.interface.channels.lark.send import send_lark_notification
from ethan.core.config import get_config

chat_id = getattr(getattr(get_config(), "lark", None), "main_chat_id", "") or ""
if chat_id:
    asyncio.run(send_lark_notification(chat_id, result_text))
```

`send_lark_notification` 把 markdown 文本转为飞书 **post 气泡**（非卡片），支持加粗、斜体、行内代码、链接、无序列表、引用、分隔线。适合一次性发送完整结果，不需要流式编辑。

---

## 参数说明

`schedule_create` 工具参数：

| 参数 | 类型 | 必填 | 说明 |
|------|------|------|------|
| `job_id` | string | 是 | 唯一任务 ID，用于后续管理 |
| `prompt` | string | 是 | 任务触发时发给 Agent 的完整指令 |
| `cron` | string | 二选一 | 5 段 cron 表达式 |
| `crons` | string[] | 可选 | 多段 cron 表达式（并集触发）；与 `cron` 二选一，同时给时 `crons` 优先 |
| `interval_minutes` | int | 二选一 | 每 N 分钟执行一次 |

应选 `cron` / `crons` 或正数 `interval_minutes`；当前工具/API 只拒绝两者都缺失，同时提供时 `crons` 优先于 `cron`，cron 优先于 interval，并未严格校验“只能一个”。另支持可选 `title`、`end_date`（日期或日期时间）、`category`（one_off/recurring/timeline）、`scene`（默认 work）；API 还接收会话与渠道绑定字段。`category=one_off` 只是分类，不把 cron/interval 自动变成一次性触发。

---

## 任务使用的模型

定时任务默认使用主模型（`defaults.model`）：`defaults.schedule_model` 留空即跟随默认模型。设置页的「定时/心跳任务跟随默认模型」开关（`defaults.model_sync`，默认打开）控制这一行为——打开时定时任务与心跳任务都直接用默认模型，切换默认模型会一起生效；关闭后可分别指定 `schedule_model` / `heartbeat.model`，各自留空仍等于跟随默认模型。

---

## 网络故障延迟重跑

provider / agent 层的连接重试都在 ~25 秒内打完，挡不住分钟级的断网、VPN/代理切换。因此定时任务执行失败时，若同时满足：

- 错误属于网络/上游瞬态故障（判定复用 `FallbackProvider._is_retriable`：连接错误、超时、429/5xx、流中断重试耗尽等；另含流式 120s 无数据的 `TimeoutError`）；
- 本轮**未产出任何内容**（无正文、未执行过工具——避免重复执行带副作用的任务）；

- 等完这一档退避（另预留 2 分钟重跑耗时）不会撞上本 job 的下一次触发——高频任务（如每 15 分钟一次）直接交给下一次，避免同一 session 两轮并发、重复推送；

则按 `_NET_RETRY_DELAYS`（1 → 3 → 7 分钟，`ethan/tools/builtin/schedule.py`）退避后重建 agent 重跑，累计覆盖约 11 分钟。全部耗尽或不满足条件时，照旧把「定时任务后台执行失败」写入会话并通知来源渠道。

---

## 持久化

使用 SQLAlchemy + SQLite（`~/.ethan/db/scheduler.db`）。APScheduler 的 `SQLAlchemyJobStore` 序列化 Job 到数据库，`ethan serve` 启动时自动恢复所有 pending jobs，无需用户手动重建。

---

## CLI 命令

```bash
ethan schedule list              # 列出所有任务（含下次执行时间）
ethan schedule remove <id>       # 删除任务
ethan schedule pause <id>        # 暂停（保留记录，不执行）
ethan schedule resume <id>       # 恢复暂停的任务
```

Web UI 的 `/schedule` 页面提供相同操作，额外显示上次执行时间和执行结果摘要。定时会话顶部显示对应任务条（按 `session_id` 匹配，找不到时回退标题），点击打开共享详情弹窗查看全部字段并编辑名称/分类/标签/cron/任务内容、暂停/恢复/立即触发；弹窗和顶部条都可跳转到 `/schedule?job=<id>`，列表页会展开全部、高亮并滚动到该任务。

---

## 与 Scheduler 的关系

| 维度 | Scheduler（本文档） | Heartbeat（[heartbeat.md](./heartbeat.md)） |
|------|--------------------|--------------------------------------------|
| 创建方式 | 用户通过对话/API 创建，CLI 管理 | 系统自动运行；指令可经 heartbeat_* 工具管理 |
| 任务内容 | 任意用户业务任务（提醒、报告等） | 画像压缩、heartbeat.md、技能更新及 DB 维护 |
| 持久化 | `~/.ethan/db/scheduler.db` | 不持久化，随服务重启 |
| 可见性 | Web UI `/schedule` 页面可见 | 不在调度器页面显示 |
| 渠道记录 | 保存执行来源 `source="schedule"` | `source="heartbeat"`，按天聚合维护 Session |
