# 后台任务设计文档

即时长任务异步执行系统：用户发起一个会跑很久的任务（深度调研、批量处理、长网页自动化等），任务在后台独立会话里跑，**不阻塞当前对话**，完成后结果回灌。

> 与 [Scheduler](./scheduler.md)（定时任务，未来某时刻触发）的区别：后台任务是「现在就发起、立刻后台跑」。两者复用同一套「独立 session + 子线程跑 /chat + 按渠道回灌」的模式，但触发时机不同。

---

## 为什么需要它

主对话的一次生成是同步的：长任务会占住整条会话，用户只能干等。后台任务把这类活儿剥离出去——主对话立即返回「已在后台开始」，用户可继续聊别的；任务在独立会话里异步推进，完成后通知。

---

## 架构

```
┌─────────────────────────────────────────────┐
│ background_task / _list / _stop  Tools       │  LLM 判断「这活儿很久」时主动调
├─────────────────────────────────────────────┤
│ _REGISTRY: dict[session_id → _BgTask]        │  实时任务表，另持久化状态
├─────────────────────────────────────────────┤
│ daemon 线程：对独立 session 跑 streaming /chat │
│   ├── 普通 consent 批准，always 高危拒绝       │
│   ├── 累计正文                                │
│   └── 结束按渠道回灌 + 更新 status            │
├─────────────────────────────────────────────┤
│ GET  /api/background-tasks       任务中心轮询  │
│ POST /api/background-tasks/{id}/stop  终止     │
└─────────────────────────────────────────────┘
```

实现见 `ethan/tools/builtin/background_task.py` 与 `ethan/interface/routers/background_tasks.py`。

---

## 执行流程

1. **发起**（`background_task` 工具）：建一个独立 session「[后台] {标题}」（**只建会话、不预存消息**，见下）；起一个 daemon 线程对它跑 **streaming** `/chat`。工具立即返回「已在后台开始：{标题}（任务 ID：{session_id}）」。
2. **后台跑**：线程 drain SSE——遇到 `consent_request` 时**分级处理**：低风险自动批准；高危调用（`always=True`，如 `rm -rf`）一律拒绝并记录，回灌时提示用户去前台确认。累计 `content`、记录 `stopped`/`error`/`done`。走流式管线是为了让 `RunManager` 持有一个可停止的 run（终止功能依赖它）。
   - **中途进展**：`progress_note` 的 done 事件（或每完成 5 步的自动小结）记为任务的 `last_note`，`GET /api/background-tasks` 随任务一起返回；lark 渠道再节流推一条「【后台任务】… · 进展」（最多 3 条、间隔 ≥60 秒）。`last_note` 只在进程内存里，重启后没有。
3. **回灌**：
   - **lark**：把最终结果经 `_send_lark_reply` 推回发起任务的 chat（前缀「【后台任务完成】」）。
   - **web**：结果落在后台 session；`/background-tasks` 页可点「查看对话」查看，主会话顶部任务条也可直达。

> **query 只落一次**：建会话阶段**不**预存 prompt。`_run_background` 会把同一个 prompt 经 `POST /api/chat` 发一次，而 `/api/chat` 自己会把 `req.messages` 里的 user 消息落库。早先版本在建会话时额外预存了一次，导致后台会话里同一条 query 出现两遍——已在 `background_task.py` 去掉预存，回归测试见 `tests/test_background_task_sessions.py`。

---

## 持久运行事实

进程内 `_REGISTRY` 仍不是持久任务队列，但状态记录保存到用户 `db/sessions.db`；有 session_id 的原生循环另保存每轮与逐工具完成
检查点，服务重启后可从会话显式续跑，不重连原进程或自动重放未知副作用。
见 [运行检查点](run-checkpoints.md)。

## 终止

`background_task_stop` 工具或 `POST /api/background-tasks/{id}/stop` 都走 `RunManager.instance().stop(session_id)`——标记 `stop_requested` 并取消 producer 任务，已生成的部分内容会被保存（复用 streaming 生成的停止语义，见 [agent-loop.md](./agent-loop.md) 的 RunManager 部分）。任务状态置为 `stopped`。

---

## Web 交互

**后台会话不进常规会话列表**：`[后台]` / `✅ [后台]` 前缀的 session 不在侧边栏和「全部会话」里展示——一次深度任务会扇出多条，全堆进去会把正常对话挤没。实现上由后端过滤（`GET /api/sessions?hide_background=true`，内部展开为 `exclude_title_prefixes`），而非前端过滤，这样分页 `total` 与搜索结果数也一致。前端 web / desktop 的侧边栏与「全部会话」均带上该参数。

入口收敛为两处：

1. **主会话顶部任务条**：`BackgroundTaskBar`（`packages/shared`，web/desktop 共用），展示合并持久化记录后的运行中/近期结束任务，点击直达对应会话，右侧「全部」进任务中心。运行中每 5 秒轮询，空闲降到 30 秒心跳（不能彻底停表——否则新发起的后台任务不会自动浮现）。有 `last_note` 时在标题后显示最近一条进展。
2. **`/background-tasks` 任务中心**（侧边栏「后台任务」入口，带运行中数量角标）：
   - **任务卡片**：标题、状态灯（运行中/已完成/失败/已停止；启动恢复的 interrupted 为中断历史）、已运行时长、最近一条进展（`last_note`，没有就不显示）、「查看对话」、运行中显示「终止」按钮。
   - **轮询刷新**：有运行中任务时每 5 秒刷新一次，全部结束停轮询。ethan 当前**无 WebSocket 任务推送**，故用轮询兜底——这也意味着 web 端是「被动浮现」（任务条/任务页更新），而非在当前对话里主动弹通知；lark 渠道才有真·主动推送。
   - **历史后台会话**：折叠区列出所有 `[后台]` 前缀的 session（含进程重启后状态已清、但 session 仍在的）。该处刻意**不**带 `hide_background`，因为这里正要看它们。

---

## 鉴权边界（当前限制）

列表/停止 API 要求 token；持久历史按当前 profile 读取，但 `list_tasks()` 合并进程全局 `_REGISTRY` 时未按 user_id 过滤，不能宣称实时列表已经严格多用户隔离。停止入口向 RunManager 传 user_id，但外层仍会改注册表状态，不能仅凭成功回执推断 producer 已停止。

## 设计取舍

**状态持久化，但不自动重放**：`_REGISTRY` 在 server 进程内存，重启即清空；任务记录另存于用户 `sessions.db` 的 `background_tasks` 表，列表合并持久化历史并优先采用内存状态。真实 API 启动先按用户把遗留 `running` 任务标为 `interrupted` 并填写 `ended_at`，保留部分结果；普通维护连接和单例重连不会执行恢复。daemon 线程不会复活，需用户从会话显式继续。见 [启动恢复](session-startup-recovery.md)。

**复用 /chat 而非另起执行器**：后台任务经本机 `/api/chat` 的 Web 流式入口执行，复用前台的内核选择与运行生命周期。选原生内核时才走 instant / fast / full 路由和 Ethan 工具循环；外部内核遵循各自能力与共享策略，不能称为固定“全量工具”的独立执行器。

**consent 分级**：后台无交互 UI，无法逐次弹 consent，故线程内**分级处理**：低风险操作自动批准（用户主动发起后台任务即视为授权这类操作）；高危调用（`consent_always=True`，如 `rm -rf`）一律拒绝、记录，回灌时提示用户去前台确认后手动执行。避免长任务里模型「自作主张」删文件/花钱。高危判定复用工具自身的 `consent_always`，与前台一致。

**端口不写死**：回调本机 server 的 base url 从 `ETHAN_SERVER_PORT` 环境变量读取（`run_server` 启动时设置），回退 8900，避免服务跑在非默认端口时后台任务连不上、静默失败。端口本身可由 `config.yaml` 的 `server.port` 配置，优先级为 **显式 `--port` > `config.yaml` > 默认 8900**（`ETHAN_SERVER_PORT` 环境变量再无条件覆盖前两者），链路详见 `docs/interface.md` 的「启动方式」。
