# 原生运行检查点与安全续跑

`core/checkpoint_lifecycle.py::begin_checkpoint()` 对当前 SessionStore 中确实存在的 session_id 自动建立 running 占位；空 id 或未入库的临时 id 不持久化，不是任意非空 id 都强制建会话。
API producer 已安装 Recorder 时复用它，不重复建立占位。每次 iteration、工具批次授权前
prepared、dispatch 与单个工具完成记录都通过独立短 SQLite 事务写入；每个完成结果在下一
工具或最终 UI 气泡之前可恢复。记录目标、轮次、todos、产物、已完成摘要、inflight 与逐轮 wire。

run_checkpoints 保存运行阶段与结构化事实；最终 Message 与独立 message_wire_transcripts
仍同事务提交。原生最终结果由进程内 pending claim 合回原占位，失败回滚保留 claim，成功
commit 后才消费。若进程恰在 checkpoint terminal 与渠道 final 保存之间被杀，仍可能留下
无成本归因的占位：不是跨进程 exactly-once 账单，不承诺该窗口已消除。

未完成工具一律 uncertain，取消不证明它没产生副作用；恢复上下文明确禁止自动重放。
只恢复完整 assistant/tool-call-id/result 配对，未知结果不能编造 tool message。
`plan_write`/`plan_update` 跟踪任务状态，成功文件产物留作只读复核线索。

`note_gap` 工具记下的信息缺口存在检查点 `open_questions`（最多 5 条，阻塞优先、同优先级留最新；`resolved` 消掉）。`resume_context` 带出未解决缺口，续跑先补齐；定时任务下一轮把它拼进 runtime_context。`ask_user` 超时也记一条阻塞缺口——没人回应不等于问题消失。缺口只描述「还缺什么」，不构成自动重放或自动授权。

Web `POST /api/chat/{session_id}/resume/{message_id}` 经认证、SessionStore 当前 profile 查找与 `interrupted/incomplete → completed` CAS 认领，准备失败/取消时回退 interrupted（`interface/routers/resume.py`），读取结构化
检查点后走常规 chat。完成部分可供下一请求参考，外部 CLI 内部工具和已有进程不会重连；
没有已知结果时先核验，无法核验应报告未知。进程内任务中心注册表不等于持久执行队列。

`incomplete` 是独立终态，不等于中断/停止/网络断流：模型正常返回 finish=stop 的纯文本，
却用「我这就读/查/更新」承诺了即时动作且未发出 tool_call。`core/premature_finish.py`
做保守识别（疑问/澄清/拒绝/建议/完成陈述不误伤），`agent_loop` 给整场 run **最多一次**
定向 nudge；补偿后仍只承诺不执行时 yield `IncompleteEvent`，producer 把消息落
`status="incomplete" + 中性 error`，done 事件带 `incomplete=true`。双端气泡经共享
`ChatStatusBanner` 显示「未完成 + 继续执行」；刷新/重连以 DB 状态为准。该状态不被启动
恢复扫描（只扫 running），不会被无人值守恢复器自动重放，手动续跑仍走正常 consent/预算。
续跑成功走 `incomplete/interrupted → completed` CAS；续跑中用户停止或在恢复面板取消，
`incomplete/interrupted → stopped` 同样按源状态 CAS 收口，不残留「可继续」旧语义。
非流式 `/chat` 与 LarkAgentX 桥接透传 `Message.status="incomplete"`，事件 webhook 旁路
（`event_producer`）也识别 `IncompleteEvent`，不会把未完成摘要谎报成 completed。
上游确实返回时记录去内容化 `finish_reason`（StreamChunk/IncompleteEvent），取不到为 None。

看门狗不因 SSE 静默取消运行中的 producer；工具、模型、外部内核和交互等待各自承担
timeout。用户主动停止写 `stopped`，系统取消写 `interrupted + error`，可显式续跑；
首个取消原因不会被随后的替换请求覆盖。最终回复保存成功后，标题/浏览器/后台轮询等
收尾失败只记录 warning，不把 `completed` 改回中断；尚未保存时发生异常则落
`interrupted + error` 并关闭流，不遗留 `running`。终态落库与最后的 interrupted 标记
都撞锁失败时，脱离 producer 起后台重试（2s→60s，约 4 分钟预算），锁释放后把行移出
`running`；CAS 只改仍为 running 的行，不会覆盖已定稿的 completed/stopped。
`checkpoint_lifecycle` 的 begin/end 同样处理（定时任务等非 producer 渠道没有看门狗）；
重试每次重新解析 store，坏掉的单例连接按 db_path 重建。

验证仅使用 owned child process 与临时数据库：真实 SIGKILL/os._exit、保存与取消回滚、
逐工具完成、真实 producer→SQLite→下一请求严格配对、错误/停止/兜底，以及原生渠道兼容。
不通过杀常驻服务制造测试，也不调用真实外部副作用工具。

源码入口：`core/agent_loop.py` 的 checkpoint/dispatch hook → `core/run_checkpoint.py::RunCheckpointRecorder` → `memory/session_checkpoints.py::persist_run_checkpoint()`。写入同时更新 `run_checkpoints.state` 与旧兼容 `messages.run_checkpoint`；锁冲突重试总预算15秒、单次5秒，不保证无锁等待。终态 wire 优先读取 `message_wire_transcripts`，没有该记录时才从 checkpoint 恢复完整配对。`stopped` 不满足上述 resume CAS，用户另发常规消息与专门中断续跑接口要区分。

检查点里的逐轮 wire 只保存图片引用（`omitted`/`media_type`/`base64_chars`），不保存 base64 载荷。检查点每个工具事件整份重写，带截图的一轮会把十几 MB 同时写进 `run_checkpoints.state` 与 `messages.run_checkpoint`；sessions.db 是 DELETE journal 模式，写锁全库排他，于是其他写入全部 `database is locked`，在途运行被打死、占位行停在 `running`（2026-12-10 线上事故）。终态 `message_wire_transcripts` 仍保存完整载荷（只写一次）；从检查点恢复出的 wire 不含图片。编码后超过 1MB 会记 warning。


## 终态清理（心跳周期任务）

终态（`completed` / `stopped`）保存路径不变，仍保留完整 wire 载荷；事后由心跳
`_cleanup_session_runs()` → `SessionStore.cleanup_terminal_runs()` 周期回收：

- `message_wire_transcripts`（所有状态，含 interrupted/running）：只把 transcript 中
  `images[].data` 的 base64 换成 `omitted` 引用，保留 `path` 图片与协议字段；续聊/恢复
  仍可配对。
- 终态检查点（`run_checkpoints.state` 与 `messages.run_checkpoint`）：已有 wire 回退时
  压成 `{version, phase, open_questions, compacted}`；没有未解决 `open_questions` 时
  删除 `run_checkpoints` 行并把 `messages.run_checkpoint` 清空。`schedule.py` 通过
  `load_run_checkpoint` 读未解决缺口，清理后仍可用。
- 未定稿检查点（interrupted/running 等）：完整保留结构化字段与 transcript，仅剥离
  图片 base64。没有 wire 回退行的旧数据保留 transcript 供回退，同样只剥离图片。
- 幂等；单次释放 ≥5MB 时 best-effort `VACUUM`，任何用户清理失败只记 warning，不阻塞
  其他心跳任务。清理不会把 `running` 标成终态，也不删除消息行。

共享单例连接写库失败的回滚契约（2026-12-17 锁事故）：`SessionSchemaMixin._write`/`_commit_write` 在 execute 或 commit 抛错（含 `database is locked`）时立即 rollback，绝不留下持 RESERVED 锁和 `-journal` 的未提交隐式事务。事故链：定时任务 `save_message` 的 `BEGIN IMMEDIATE` 写锁撞上残留 journal → `update_title` 共享连接 commit 失败未回滚 → 热 journal 使全库所有连接读写都 `database is locked` → 心跳 `_rotate_session_dbs` 每 tick `init()` 的 `PRAGMA journal_mode=DELETE` 再抢写锁、`restart_guard` 1s 只读 timeout 报「无法确认在途状态」。修复后 heartbeat 未达阈值不打开 store；restart_guard 只读 timeout 5s 并重试短暂锁，持续锁定仍 fail-closed。迁移 `_migrate_inline_image_cards` 的逐行 UPDATE 同样走 `_write`（单行撞锁即回滚、不残留隐式事务），`delete_message_by_id` 先删 blob 索引与删消息同处一个 try/rollback 内。回归见 `tests/test_session_db_lock_recovery.py`。
