# 原生 reasoning 与真实 wire 历史

UI 的一条 assistant 消息可以包含多轮工具和多段正文，不能直接当作模型协议中的一个
assistant/tool 对。原生循环将每次实际生成的 assistant、对应 tool_call_id 和工具结果，
分别保存为 `_wire_transcript`。reasoning 属于那一次生成，不跨轮拼给另一组工具调用。
内部虚拟 `decide` 不作为已派发的真实工具保存。

`message_wire_transcripts(message_id, session_id, state)`（state JSON 内保存 transcript） 与最终 UI Message 在同一
独立连接事务中写入，BEGIN IMMEDIATE 后完整 commit/rollback；其他共享连接 touch/commit
不能提交半成品消息。SessionStore.load 按消息 ID 附回私有 wire，下一请求入口展开完整
配对轮次；不完整的工具轮次不伪造结果。无 wire 的旧消息仍保留旧行为。

StreamCollector 的末轮 reasoning 供 UI Message 显示，完整逐轮 reasoning 另由 transcript
保存。wire 序列化/存储模块本身不创建运行占位；当前原生每 iteration 检查点已由
`core/checkpoint_lifecycle.py` / `run_checkpoint.py` 实现，见 [run-checkpoints.md](run-checkpoints.md)，不是尚待实施的计划。
检查点中的 wire 只保留图片引用（`omitted`，不含 base64 载荷），终态
`message_wire_transcripts` 保存时仍写入完整载荷（只写一次）；随后心跳
`_cleanup_session_runs()` 周期把其中 base64 图片换成 `omitted` 引用并回收空间，
path 格式图片（`_persist_images_to_disk` 产出）保留，恢复时只跳过 `omitted` 引用。

职责拆分同时将超长 SessionStore 和 producer 按 schema/messages/assets/metadata/query/
maintenance、native/delegate/browser/helpers 拆分；旧导入与 monkeypatch 门面保持兼容。

验证：`tests/test_wire_persistence.py` 执行真实 Agent→producer→SQLite→新请求，严格检查
每轮 reasoning/tool-call-id 配对；相关独立套件82项通过。旧过时源码路径契约测试应跟随
职责模块，不能为通过测试在门面添加假的迁移或 done 字符串。

历史首组 deepseek-v4.1-flash 网关两步探针无400且 reasoning 为空，仅证明该组两步可用。优化计划后续记录首轮236字符、后两轮为空的另一组网关入口探针，仍不证明上游原文透传或 DeepSeek 官方线上验收；不把早期全空样本泛化为所有后续探针。当前精确官方 host/型号带 tools 的历史回传规则与离线 HTTP 契约见 [agent-loop.md](agent-loop.md)。
