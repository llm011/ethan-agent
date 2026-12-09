# 执行控制与证据回执（第一阶段）

设计来源是 Parallel 视频创作文章的工程分工：模型负责语境判断；输入校验、版本检测和回读等明确标准由代码完成。并非照搬视频角色或另建三个 Agent。

## 实现接线与审计边界

共享执行函数是 `ethan/tools/file_execution.py::execute_file_change()`；`ethan/tools/builtin/file.py` 的 FileWriteTool/FileEditTool 负责参数、编辑与取消包装，`tools/registry.py` 负责执行和 no_compress，`core/run_checkpoint.py` 保存 receipt。本文「本轮」指原实现阶段，不表示本次审计新增代码或已部署。隔离验证入口为 `tests/test_file_execution_harness.py`、`tests/test_file_receipt_checkpoint.py`。

## 本轮范围

`file_write` 与 `file_edit` 共用确定性 Harness，Web/Desktop、流式与非流式均使用同一后端工具。原有目录级授权、信任目录和渠道策略不变，没有新增前端开关。

- `preview=true`：计算计划与前后 SHA256，不创建目录、不写文件。
- 执行时可传预览中的 `expected_sha256`（不存在文件用 `missing`），版本不一致拒绝。
- 编辑工具额外校验其读取版本，防止旧正文覆盖新的工具写入。
- 写工具不缓存，I/O 在后台线程运行；关闭文件后立即回读，按精确字节验证。
- 追加采用真实追加模式，写入失败不会先截断原文件。覆盖写仍可能部分失败，回执不得声称已经回滚。
- 取消等待锁的操作会在写入前拒绝；如果已经进入写入阶段，不承诺撤销。取消返回前等待后台线程退出，因此可能延迟取消，但不会在已返回取消后隐蔽写入。
- JSON 回执与 `ToolResult.receipt` 保留原始哈希，不经过摘要压缩；检查点记录该回执，预览不会登记为已交付文件。

## 状态与证据边界

| status | 可声称的事实 |
| --- | --- |
| preview | 计划已生成，未执行，未交付 |
| rejected | 前置检查未通过，无此次写入 |
| failed | 操作失败，可能已经发生部分写入，不得自动重试 |
| unverified | 已执行，但回读失败或不一致，不能声称完成 |
| verified | 在回读时观察到精确预期字节 |
| no_op | 未改变文件，不等于新产物交付 |

`verified` 不证明业务正确、文件语法正确、fsync 持久性或之后不会被外部程序修改。进程内锁不隔离外部编辑器/其他进程。没有自动回滚或副作用重放。

## 使用

先调用 `file_write(path=..., content=..., preview=true)`，再以返回的 `expected_sha256` 调用实际写入。审批仍由已有 consent 完成；预览版本参数是可选的兼容接口，不是强制的预览审批状态机，也没有绑定审批后的内容哈希。

未覆盖 shell、知识库、外部业务执行器和任意 skill 的写入；这些工具成功返回仍不能解释为写后核验通过。后续应按工具接入可验证契约，而非让模型自报 `verified`。
