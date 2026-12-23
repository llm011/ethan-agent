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

开启 [对话内查找](conversation-find.md) 后加载的完整历史前缀，在续接流初始化和末页刷新时继续保留；查找结果随实时正文更新，不用旧全量快照覆盖实时尾部。

无活跃 run 的断线恢复会拉最近一页。写入 fresh page 前终结刷新调度并取消 rAF/定时器；
已交付的迟到回调也不能重新插入占位或覆盖定稿。正常结束及 AbortError 收尾同样关闭调度。
React 延迟执行的合法增量 updater 使用事件时快照，之后定稿纯 updater 统一归并身份。

回归测试：`desktop/tests/stream-replay-identity.spec.ts` 与 `stream-resume.spec.ts` 静态导入
双端实际 consumeStream/API，覆盖 SSE id 解析、Last-Event-ID/run_id 传递、断线重连不重复
正文、409 不续接新 run、非 2xx 不当作 204、延迟 updater、合法旁路、不同轮相同正文，
以及 fresh-page 返回后的迟到 rAF/定时器。测试无模型调用、生产数据库访问或真实浏览器凭据。

## 切换会话时的流归属

首发、自动续接和手动续跑各自以自己的 `AbortController` 标识当前流。切回相同会话不等于旧流重新获得写权限。前端在消费事件、异步重连以及执行已入队的消息更新时检查归属；失效的流只能取消自己的渲染调度，不能插入占位、清空交互提示或结束新流的生成状态。归属检查不依赖底层连接及时响应取消，也不会取消服务端的运行。

首屏历史请求也记录发起时的流归属。如果缓存已显示且用户先开始发送或手动续跑，迟到的历史不能覆盖当前回复或替换当前流。

`stream-replay-identity.spec.ts` 在双端实际消费者中构造 A → B → A，覆盖已取消和仍在传输的旧流、迟到渲染回调及旧终态，并验证新流仍能把唯一的气泡归并到服务器消息 ID。
