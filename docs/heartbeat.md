# 心跳系统设计文档

系统内部定期执行的维护任务：画像分区压缩、heartbeat.md 指令、技能纠正更新、记忆库清理、会话库轮转、终态运行清理和夜间记忆整理补跑；另有午夜沉淀循环。watchdog 健康检查先串行，其他 tick 任务并行。

---

## 与 Scheduler 的区别

| 维度 | Scheduler (APScheduler) | Heartbeat |
|------|------------------------|-----------|
| 创建方式 | 用户通过对话工具/API 创建，CLI 管理 | 系统自动运行；指令可经 heartbeat_add/list/remove 管理 |
| 任务内容 | 任意用户业务任务（提醒、报告等） | 系统维护：画像压缩 + heartbeat.md |
| 配置项 | job_id / cron / interval_minutes | config.defaults.heartbeat |
| 持久化 | `~/.ethan/db/scheduler.db` | 不持久化，每次随服务启动 |
| 可见性 | Web UI `/schedule` 页面可见 | 不在调度器页面显示 |

简单说：Scheduler 是给用户用的，Heartbeat 是系统自己的看门狗。

---

## 架构

文件：`ethan/core/services/heartbeat.py`

会话库轮转检查 `_rotate_session_dbs()` 先按用户 stat `sessions.db`，未达 `SESSION_DB_SIZE_THRESHOLD`（默认 500 MB）直接跳过，不为检查而 `init()` 写库；达到阈值才打开独立 `SessionStore`，只把 7 天前（`ROTATE_KEEP_DAYS`）未更新且未置顶的会话快照进 `archive/sessions.{start}~{end}.db` 并从主库移除，最近 7 天活跃会话与置顶会话保留在主库。`init()` 仅初始化连接/schema，不能把正在运行的消息或后台任务标为中断。崩溃恢复在 API lifespan 启动心跳前显式执行，见 [启动恢复](session-startup-recovery.md)。

![心跳机制架构](./images/heartbeat-arch.jpg)
<!-- diagram-source
```
start_heartbeat()
   │ (asyncio background task)
   ▼
_loop():
   ├── 延迟 60 秒（避免服务刚启动时立即触发）
   └── while True:
       ├── watchdog 健康检查（禁用时跳过）
       ├── 并行：画像压缩 / heartbeat.md / 技能更新 / DB 清理与轮转 / 终态运行清理
       └── sleep(interval_minutes * 60)
```
-->

---

## 主要维护动作

实际 tick 还并行调用技能纠正更新、memory.db 清理、sessions.db 轮转与 `_cleanup_session_runs()` 终态运行清理（把终态 `message_wire_transcripts` 与 `run_checkpoints` 中的 base64 图片替换为引用、终态检查点只留 `open_questions`，未定稿运行只剥图片不改结构）。`ETHAN_NO_WATCHDOG=1` 仅跳过 watchdog，不停止这些维护任务。

> 注：原「Facts 去重（`_consolidate_facts`）」已随 flat-facts 系统退役删除——
> 长期事实由结构化记忆管道的准入 merge + 夜间复评负责（见 memory.md）。
> 注：原「FDE 需求挖掘（`_mine_recurring_needs`）」已随 Episode 链路退役删除——
> 重复模式挖掘由结构化记忆管道的跨 session 复评负责。
> 注：原「决策模式抽取（`_extract_decision_patterns`）」已于 2026-07 退役——
> 从 tool_steps 共现统计抽取的 success_patterns 99.4% 是噪声，
> 注入 system prompt 信息增益为 0。`playbook.json` 只保留 `procedures` 字段。

### 1. 画像分区压缩（`_consolidate_profiles`）

每日一次（`profile_consolidate_hour` 后），按 identity / emotion / agreement 三组分别压缩 `user_profile.md`。跳过条件：未到钟点 / 今天已压 / 无改动 / bullet < 4。
→ 详见 [memory.md · Profile](./memory.md#第三层用户画像user-profile)

### 2. heartbeat.md 任务（`_run_heartbeat_md`）

触发条件：`defaults.workspace/system/heartbeat.md`（默认 `~/.ethan/system/heartbeat.md`）存在，并至少含一行非空且不以 `#` 开头的实质任务。可选 `heartbeat-checks.json` 本地变化 gate 无变化时跳过，检查失败回退周期执行，见 [事件触发](event-triggers.md)。

流程：
1. 读取 heartbeat.md 作为 prompt（前缀 `[Heartbeat] 正在执行系统心跳任务：heartbeat.md`）；超 20K 字符时仅保留 `[agent:xxx]` 任务定义和缩进行并提示清理，不保证完整发送膨胀的日志。
2. 在 admin profile 创建原生 Agent，使用 `toolset="heartbeat"` 子集与该 profile 的 Skills，而非全量工具；含基础文件/shell、调度、知识库与 plan 等，不注册记忆/skill/profile 写入工具。工具子集不是 shell 的沙箱，仍需遵循授权策略。
3. 用 `stream_chat()` 执行，完整记录工具步骤 / 思考过程 / token usage
4. **按天聚合到一个 `[心跳] <日期> · 系统维护` Session**（如 `[心跳] 2026-09-23 · 系统维护`）：当天第一次心跳创建它，之后每次心跳都往同一条里追加，便于在 Web 侧栏的「心跳」分组里集中查看。
   - 该标题**随创建一起落库**（`create(..., title=...)`），不要写成 create 后再 update_title。`[心跳]` 前缀是侧栏「心跳」分组唯一的识别依据（`/api/sessions?title_prefixes=[心跳]`）：两次写之间进程若被打断，会留下有 `source=heartbeat` 却没有前缀的孤儿会话——它永远落不进心跳 Tab，只能掉进「最新对话」。当天已有会话若因故丢了前缀，再次心跳会自动补回。
5. 仅当 heartbeat.md 有实质内容时才执行（空文件不产生无意义 Session）

heartbeat.md 是一个普通 Markdown 文件，所有内容都作为 prompt 发给 Agent，包括标题行。示例：

```markdown
## 每次心跳任务

检查今天的待办事项是否有到期的，如果有，向知识库添加一条提醒记录。
```

---

## 配置

在 `~/.ethan/config.yaml` 中：

```yaml
defaults:
  heartbeat:
    enabled: true
    interval_minutes: 10   # 每 10 分钟执行一次
    profile_consolidate_hour: 2  # 默认 2；按配置的本地时区，在该点后触发
    model: ""              # 心跳任务模型；留空则跟随 defaults.model
```

也可在 Web UI 的「设置」页面修改。

**心跳任务模型**：默认跟随 `defaults.model`（`heartbeat.model` 留空即跟随）。设置页的「定时/心跳任务跟随默认模型」开关打开时（默认），心跳任务模型与定时任务模型都直接使用默认模型，切换默认模型会一起生效；关闭该开关后二者可分别指定，留空仍等于跟随默认模型。

---

## 启动与停止

心跳在 `ethan serve`（FastAPI 服务）启动时通过 `start_heartbeat()` 创建后台 asyncio task。服务关闭时调用 `stop_heartbeat()` 取消 task。

CLI 模式下不启动心跳（心跳更适合长期运行的服务端场景）。

### 每日 0 点记忆沉淀（`_midnight_loop`）

`start_heartbeat()` 还会启动一条独立的 midnight loop；启动时 `enabled=false` 会同时跳过 tick 和午夜循环（不是仅停 heartbeat.md）。它先算出到下一个本地 0 点的等待时长，并在**这一刻固定目标日**（本地昨天），醒来后原样使用，不再按实际唤醒时刻现算。到达 0 点后，它遍历所有用户，并在对应 `ETHAN_USER_ID` 上下文中执行统一的夜间沉淀 `run_nightly_consolidation(target_date)`（做梦与结构化每日沉淀已合并为单一编排）：

1. **结构化每日沉淀**：按用户本地自然日补提短 session、重跑 pending 候选准入、标记过期记录、生成 general/companion 分域 DailySummary；
2. **重建 memory 向量索引**（准入语义配对与混合召回的底层，自愈漂移）；
3. **做梦（insight 挖掘）**：先把最新 memories 同步为向量去重底库，再精炼信号，embedding 去重后写 `vec_items`。insight 仅作为向量条目入库，不反写 memories 表或 playbook。
4. **存量对账预览（只读）**：扫描已生效的 active 记忆，报告疑似重复、有纠正证据支持的更新和冲突。只出报告，不合并、不删除、不改状态，也不按年龄判断某条是否过时。

顺序有意为之：结构化先跑，当日新准入的记忆进入做梦的去重底库，insight 不会与刚提取的记忆重复反写。结构化步骤保留 `consolidation_jobs` 记录（`user_id + local_date + pipeline_version` 为 job_key）：已完成时跳过；失败状态可重试；正在运行的记录只有超过 2 小时仍未结束才会被回收。单用户上下文用 `ContextVar.set/reset` 包裹，确保不同 profile 的 `memory.db` 物理隔离。

**分阶段幂等**：结构化步骤里的兜底扫描和日摘要绑定目标日，完成后才打标记，重试时跳过已完成的阶段。全量维护（pending 复评、TTL、衰减）与目标日无关，按运行时的本地日期计幂等键；当天任务没抢到（已完成或别的进程正在跑）时，维护照常执行。向量重建与对账预览同样每个运行日最多一次，所以补跑多个缺失日不会重复全量重建索引。维护、向量重建和对账预览都是先认领再执行：认领后进程若在执行途中被终止，这一轮要到下一个运行日才会再做，详见 [记忆系统](memory.md#夜间编排与存储)。

### 漏跑补跑（`_catchup_nightly_consolidation`）

午夜循环靠进程内 `asyncio.sleep` 触发，没有持久化调度：机器睡眠、进程重启或唤醒时刻漂移都会漏掉目标日。常规 tick 会对照 `consolidation_jobs` 里已完成的日期，把窗口内缺失的目标日逐日交给同一个 `run_nightly_consolidation(date)`。补跑有界：回看最近 7 天、不含今天、单次 tick 最多 3 天、按时间正序先补最旧的；同一日期累计尝试 3 次仍失败就不再重试。补跑与午夜循环可能同时处理同一天，靠 job claim 保证只做一次。固定目标日本身不负责补回已漏掉的日子，那由这一步完成。

---

## 数据流

![心跳数据流](./images/heartbeat-dataflow.jpg)
<!-- diagram-source
```
[Heartbeat tick]
   │
   ├─ 到达 profile_consolidate_hour 且画像有改动？
   │   └─ 是 → 分区压缩（identity/emotion/agreement）→ user_profile.md
   │
   ├─ heartbeat.md 有实质内容？
   │   └─ 是 → Agent.stream_chat(heartbeat.md)
   │          → 收集 tool_steps / thought / usage
   │          → 追加当天 Session：[心跳] <日期> · 系统维护
   │
   ├─ 夜间记忆整理补跑（对照已完成日期，有界）
   │
   └─ sleep(interval_minutes * 60)

[每日 0 点 midnight_loop]
   │
   └─ run_nightly_consolidation(arm 时固定的目标日)
       ① 结构化每日沉淀（重提取 / 准入 / 复评 / TTL / 日摘要）
       ② 重建 memory 向量索引
       ③ 做梦（信号精炼 → embedding 去重 → insight 入向量库）
       ④ 存量对账预览（只读：疑似重复 / 有纠正证据的更新 / 冲突）
```
-->
