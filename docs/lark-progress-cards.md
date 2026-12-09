# 飞书执行进度与流式答案

飞书入口仍使用 `lark-cli event consume` 接收事件；回复发送使用现有 `lark_oapi` SDK，不启动额外 CLI 发送进程。

## 执行卡片

每轮生成开始发送 JSON 2.0 执行卡片，工具执行区与答案分开：

- 运行操作使用原生 `collapsible_panel`，默认折叠，标题展示摘要、耗时及并行数量。
- 已完成操作集中折叠；显式配置蓝色展开箭头与旋转角度，无输入框式描边；失败操作单独展示，不被成功明细淹没。
- 底部显示执行中及总耗时。每 10 秒更新耗时，无模型调用；这不是承诺截图中旋转 loading 的原生动画。
- 正常完成、取消、异常均结束计时并清理后台刷新任务。运行中明细不会留作永久 running。
- 命令、意图、结果、计划描述脱敏并限制长度；数量超过展示上限时标明省略数，不生成超大卡片。完整过程继续存入 `tool_steps`，不写入答案正文。
- 卡片传输失败不终止模型执行或持久化流程。

计划面板只在本轮成功执行 `plan_write` / `plan_read` / `plan_update` 后读取当前会话计划。没有计划则隐藏，不展示其他会话的 default 计划。计划工具省略 session_id 时优先沿用请求上下文；无请求上下文的 CLI 调用保留 default 兼容。当前计划只有 pending/done/skipped/failed，面板如实展示状态，不把第一个 pending 冒充已开始。

## 原生答案流

使用 CardKit 创建卡片实体并发送引用，答案 markdown 元素通过流式文本接口更新，全量累计文本、严格递增 sequence，并串行操作同一卡片。使用 fast 策略及调整步长，避免客户端每次只慢慢打印少数字。

工具之后的答案也实时显示；后续新工具出现时清掉上一阶段 narration，复用消息而不是反复撤回。最终答案走原有富文本/表格渲染和长答案分段，保留重新生成及复制入口。

CardKit 接口不可用时降级现有普通卡片发送/编辑，日志记录失败，不要求用户临时开权限才能完成回复。流式模式约 10 分钟自动关闭，任务状态计时与流式开关独立；终稿主动关闭流式模式。

## 并行事件

底层流式工具执行按实际完成顺序发出终态事件，不再等最慢操作完成后整批刷新。非流式结果顺序、工具消息协议及 checkpoint 仍兼容；取消会回收执行任务并恢复 hook。此后端事件修正同时供 Web/Desktop 等消费端使用，无需两端独立新增 UI。

## 验证与限制

离线测试通过 mock SDK 和真实 handler 事件消费验证配对、脱敏、计划隔离、刷新任务清理、CardKit sequence/降级、并行完成顺序及取消。真实飞书客户端的交互、平台权限和动画效果仍需线上消息验证，不能把 mock 测试当客户端实测。

官方契约：[流式卡片流程](https://open.feishu.cn/document/uAjLw4CM/ukzMukzMukzM/feishu-cards/streaming-updates-openapi-overview)、[文本更新](https://open.feishu.cn/document/cardkit-v1/card-element/content.md)、[卡片 JSON 2.0](https://open.feishu.cn/document/uAjLw4CM/ukzMukzMukzM/feishu-cards/card-json-v2-structure)。
