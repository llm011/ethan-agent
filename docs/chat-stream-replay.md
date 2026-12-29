# 回复流恢复与消息身份

## 流式正文保真

`StreamCollector.feed()` 收到的是增量片段，不是重放消息。相同的 `**`、反引号、标点、词语或整句均可能是合法重复，必须逐片原样拼接；不得用最近文本窗口去重。原来的短片段去重会损坏加粗、行内代码和普通词语，导致实时正文与落库正文不一致。本修复移除该内容去重，保留工具事件、卡片处理及 reasoning 分流。Web/Desktop 及所有复用收集器的渠道共享修复；无需变更 Markdown 组件。

回放重复仍按下述事件 ID / run ID 处理，不能用文字是否相同代替身份。`tests/test_stream_text_integrity.py` 覆盖 1/2/7/17/200 字符切片、Markdown、代码、表格、重复词语和 reasoning。

## 事件回放

后端入口为 `ethan/interface/routers/chat.py` 的 `GET /api/chat/{session_id}/stream`、`sse.py::_sse_from_run()` 与 `ethan/core/run_manager.py::ChatRun.subscribe()`。事件缓冲和游标只存在于当前进程的 run；服务重启后不能回放旧 SSE，需读取落库结果/检查点另行继续，不能把 SSE 重连解释成跨进程执行恢复。

每条 SSE 事件带独立 `id:`（JSON 字段 `event_id`，工具事件的 `id` 仍是 tool_call_id）
和 `run_id`。Web / Desktop 记录最后收到的事件游标，断线重连带 `Last-Event-ID` 与
`run_id`：只补收之后的事件，不把完整缓冲再次追加到正文。服务端误回放旧事件时
前端也按 `event_id` 去重；旧 run 的游标遇到同会话新 run 返回 409，客户端拉取落库
结果定稿，不把新任务当成旧流续接。204 表示当前用户看不到可续接的 run（包括不存在或不归属该用户），不证明全局没有运行；网络与非 2xx 错误显式失败。非零 Last-Event-ID 未带 run_id 时服务端返回400。

Web / Desktop 共用 `packages/shared/src/chat/stream-message.ts` 的纯身份更新规则。
恢复回放时，历史可能已经含主回复的服务器数字 ID，而流仍创建临时占位；
定稿只归并本流占位 ID 与 done 明确给出的 message_id（不依赖 usage，内部续接同样读取），
保留服务器行的位置、时间与未回放的正文/过程记录/卡片元数据；流实际生成的新字段优先。
排队的增量 updater 使用事件时正文和卡片数组快照，不受后续数组追加影响。
合法旁路 assistant、不同轮正文相同但 ID 不同的消息均保留，不按正文全局去重。

原生公开进展另有服务端在工具执行批次里签发的单次 `progress_call_id`；同批共享模型调用 ID 的调用没有该身份。仅实际执行内置 `progress_note` 成功且有文本时产生公开预览；开始与终态须匹配服务端身份和模型调用 ID，在客户端还须属于同一 run。已完成、迟到、歧义、缺标记的记录不按工具名回退；渲染保留开始顺序，不把旧 `result_preview` 当公开汇报。同文但不同调用的报告各自保留。

正文分段与公开资格独立：本次流中首次收到的 `progress_note` 开始事件会结束工具前的正文段，缺少公开标记或终态时也一样。工具前的正文不写成此进展的 `thought`，终态不会清掉开始后收到的正文。初次订阅和断线续接均先跳过异轮和已消费的 SSE 帧，再更新游标或正文。

开启 [对话内查找](conversation-find.md) 后加载的完整历史前缀，在续接流初始化和末页刷新时继续保留；查找结果随实时正文更新，不用旧全量快照覆盖实时尾部。

无活跃 run 的断线恢复会拉最近一页。写入 fresh page 前终结刷新调度并取消 rAF/定时器；
已交付的迟到回调也不能重新插入占位或覆盖定稿。正常结束及 AbortError 收尾同样关闭调度。
React 延迟执行的合法增量 updater 使用事件时快照，之后定稿纯 updater 统一归并身份。

回归测试：`desktop/tests/stream-replay-identity.spec.ts` 与 `stream-resume.spec.ts` 静态导入
双端实际 consumeStream/API，覆盖 SSE id 解析、Last-Event-ID/run_id 传递、断线重连不重复
正文、409 不续接新 run、非 2xx 不当作 204、延迟 updater、合法旁路、不同轮相同正文，
以及 fresh-page 返回后的迟到 rAF/定时器。测试无模型调用、生产数据库访问或真实浏览器凭据。

## 运行中工具的实时输出

`shell` 等长命令在执行期间会把已写出的 stdout/stderr 按批推给正在观看的客户端，界面上的工具卡片默认紧凑显示最近几行，可展开。实现见 `ethan/core/live_output.py` 与 `ChatRun.emit_transient()`。

实时输出与可回放事件是两条不同的通道：

- **只发给在线订阅者**。`emit_transient` 不写入 `run.events`，不占用 `event_id`，SSE 事件不带 `id:` 行，因此不会被 `Last-Event-ID` 回放，也不会让回放缓冲随输出量膨胀。
- **不落库**。实时输出不进入 `tool_steps`、检查点或会话导出；工具结束后界面改用落库的 `result_detail`。给模型的工具结果不受影响，仍是未经清洗的完整输出。
- **重连拿快照**。新订阅者（刷新页面、切回会话）在 `subscribe()` 时收到一份 `tool_output_snapshot`，内容是该调用**当前已清洗输出**的环形缓冲，而不是逐字重放。
- **按调用隔离**。输出归属 `(ChatRun, tool_call_id)`，由 `ToolExecutor` 通过 `CURRENT_TOOL_CALL` 在每个工具 task 的 context 里设置。同一会话的先后两个 run、同一 run 里并发的两个工具调用互不可见；重连仍受会话归属校验约束（非所有者得到 204）。

推送给客户端之前会做清洗与限流：剥离 ANSI/终端控制序列（含 OSC 超链接与剪贴板序列）和双向控制字符，把已知密钥真值与常见凭据形态替换为占位符；单批不超过 2000 字符、每 0.35 秒最多一批，每个调用在内存中只保留最近 64K 字符。超出保留上限时事件带 `dropped_chars`，界面如实标注「已省略」，不假装输出完整。订阅者队列积压时只丢弃实时输出，不丢正文与终态事件。

这些措施降低误泄面，但不等于「输出里绝不含敏感信息」：命令能否执行仍由 shell 的授权流程决定（见 [tools](tools.md)）。没有输出时界面显示「等待输出」，不显示虚构的进度。

回归测试：`tests/test_live_output.py`（清洗、上限、隔离、并发、超时/取消、退出前可见）与 `tests/test_live_output_reconnect.py`（重连快照与归属校验），前端为 `desktop/tests/live-shell-output.spec.ts`（同时覆盖 Web 与桌面的 `consumeStream`）。

## 切换会话时的流归属

首发、自动续接和手动续跑各自以自己的 `AbortController` 标识当前流。切回相同会话不等于旧流重新获得写权限。前端在消费事件、异步重连以及执行已入队的消息更新时检查归属；失效的流只能取消自己的渲染调度，不能插入占位、清空交互提示或结束新流的生成状态。归属检查不依赖底层连接及时响应取消，也不会取消服务端的运行。

首屏历史请求也记录发起时的流归属。如果缓存已显示且用户先开始发送或手动续跑，迟到的历史不能覆盖当前回复或替换当前流。

`stream-replay-identity.spec.ts` 在双端实际消费者中构造 A → B → A，覆盖已取消和仍在传输的旧流、迟到渲染回调及旧终态，并验证新流仍能把唯一的气泡归并到服务器消息 ID。
