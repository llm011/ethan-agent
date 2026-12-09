# Execution Harness 计划与进度

## 依据

Obsidian 文章《当你常聊的Bot变成演员——Parallel视频生成探索与落地实践》主张无状态专业角色、结构化产物、经验外置，以及确定性工程任务由代码完成。它不包含三执行路径或业务审批状态机；不把之前 Agent 自评当作文章事实。

## 当前状态（源码审计）

第一阶段的文件预览、可选版本检查、回读回执已在 `ethan/tools/file_execution.py` 与 `ethan/tools/builtin/file.py` 实现；`ethan/core/run_checkpoint.py` 接收工具 receipt，测试在 `tests/test_file_execution_harness.py`、`tests/test_file_receipt_checkpoint.py`。下面第一阶段列表保留原实施安排，不代表本次审计编码、提交或部署；后续阶段仍是计划，不把已有目录 consent 等同于对象/参数/版本绑定审批。具体实现限制见 [execution-harness.md](../execution-harness.md)。

## 第一阶段（历史实施安排）

1. 审计现有 consent、工具调度、模式与检查点，保留已有安全策略。
2. 文件写/编辑共享 Harness：非变更预览、可选文件版本检查、精确字节回读、错误与证据分离。
3. 结构化 `ToolResult.receipt` 与检查点衔接，不将 preview 登记成产物；副作用工具取消缓存。
4. 隔离临时文件测试，运行授权/恢复回归，更新双 README 与工具文档。

## 后续阶段（未实施）

- 设计绑定对象/参数/版本的预览审批契约，接入执行前重新校验，不更改既有目录授权含义而不告知用户。
- 为知识库、外部业务工具逐一提供明确 verifier，无法验证则 pending，不靠模型自报成功。
- 基于现有 modes 与 tool gate 设计真正的只读能力清单；shell 不当作安全只读工具。
- 将专业任务定义为无状态输入/结构化产物/校验器模块，按真实场景评估分角色收益，而非先大量增加 Agent。

## 验收边界

当前实现不是强制写操作审批状态机、全工具只读隔离或最终回答正确性保障。回读仅证明一个时刻字节一致；取消或崩溃后不自动重放副作用。
