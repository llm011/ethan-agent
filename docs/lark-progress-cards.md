# 飞书执行进度与流式答案

飞书入口仍使用 `lark-cli event consume` 接收事件；回复发送使用现有 `lark_oapi` SDK，不启动额外 CLI 发送进程。

## 执行卡片

每轮生成开始发送 JSON 2.0 执行卡片，工具执行区与答案分开：

- 卡片顶部是状态行（执行中 / 已完成 / 已取消等）与耗时，下方是默认展开的「执行步骤」面板：每个工具调用一行，图标 + 工具名 + 意图，进行中为蓝色旋转帧、完成为绿色 ✓、失败为红色 ✗、取消为灰色 ■。步骤随执行逐条出现，最多展示 80 行，超出部分在步骤列表末尾标明数量（局部更新模式下同样有这行提示）。
- 「执行步骤」折叠条带右侧箭头（`right_outlined`，展开旋转 90°），明确可点可折叠。底部状态行带 `element_id=footer` 并随工具事件局部刷新，不会停在初始的「执行中 · 0s」；终态等增量写完后再做一次 CardKit 整卡定稿，把卡片标题栏颜色同步成终态色（局部元素更新改不了 header）。
- 步骤通过 CardKit 局部更新上屏：新调用追加一行，调用结束时只改写那一行，不重绘整张卡片。CardKit 不可用（未开通权限等）时回退为普通卡片 + 整卡 patch，布局不变。实体消息发送结果未知（超时、响应丢失）时不补发，避免用户看到两张执行卡片；这一轮没有进度卡片，但最终消息不受影响。
- 进度更新不阻塞模型执行：工具事件只更新内存状态并标记待刷新，网络请求在后台合并发送。慢网络下步骤显示会滞后，但不会拖慢 Agent 主循环。
- 运行中的调用由步骤列表里的蓝色状态标出；多个调用并行时，并行数量并入状态行。总调用数只在底部「执行过程 · 共 N 项操作」折叠面板标题出现，避免头部和面板重复计数。
- 展开明细直接复用旧 `_build_tool_elements` 解析器，再将其 post 行元素适配为 Card 2.0 组件，不再独立实现一套明细样式。旧工具文本格式化迁为共享函数：图标/加粗工具名、斜体意图、参数摘要；成功结果斜体，失败结果保留多行代码块，兼容 thinking 占位与 hr 分隔。脱敏、缩略和耗时规则沿用旧逻辑，运行/取消/中断保持明确状态。卡片适配层只负责组件格式与转义，不重新判断工具行语义。
- 已完成操作集中折叠；显式配置蓝色展开箭头与旋转角度，无输入框式描边；失败操作单独展示，不被成功明细淹没。折叠区提供参数与结果摘要等细节，与步骤列表的「一行一意图」互补。
- 计划步骤放在浅灰背景区并保持展开，逐行用勾选图标与状态颜色区分；只有所有步骤真正 done 才显示“全部完成”。执行明细入口为无描边浅灰折叠条，与正文、底部终态区分。
- 底部以分割线及独立状态色收尾，正常绿色、存在失败或未完成计划橙色、异常红色、取消灰色；不把本轮停止执行当成全部计划成功。耗时显示秒/分秒/时分。
- 最终 Markdown 消息发送成功之后才显示“详见回复消息”，没有有效答案则明确说明；避免提示用户查看不存在的回复。
- CardKit 在线时头部运行状态每 0.5 秒刷新四帧字符，模拟 loading 旋转；飞书 Markdown 本身没有 CSS 动画。回退整卡 patch 时保持 10 秒低频心跳，避免大卡片高频重绘。
- 正常完成、取消、异常均结束计时并清理后台刷新任务。运行中明细不会留作永久 running。
- 命令、意图、结果、计划描述脱敏并限制长度；数量超过展示上限时标明省略数，不生成超大卡片。完整过程继续存入 `tool_steps`，不写入答案正文。
- `progress_note`（中途进展汇报）只在 done 时上屏一次，行内容就是那句话本身（`📣 进展`），不发 start 行，也不显示工具名和参数。
- 卡片传输失败不终止模型执行或持久化流程。

计划面板只在本轮成功执行 `plan_write` / `plan_read` / `plan_update` 后读取当前会话计划。没有计划则隐藏，不展示其他会话的 default 计划。计划工具省略 session_id 时优先沿用请求上下文；无请求上下文的 CLI 调用保留 default 兼容。当前计划只有 pending/done/skipped/failed，面板如实展示状态，不把第一个 pending 冒充已开始。

## 最终 Markdown 消息

过程只使用执行卡片；最终正文不再创建流式答案卡片。Agent 仍在内存中累积正文，流结束后通过 `lark-cli im +messages-send --markdown` 发送普通 Markdown 消息；超长正文按既有阈值拆分多条，CLI 发送失败时用 `lark_oapi` 普通 post 消息兜底。

工具之后的正文仍会累积；后续新工具出现时清掉上一阶段 narration，避免把过渡旁白当成最终答案。最终消息沿用富文本/表格可渲染的 Markdown 子集与长答案分段，不渲染重新生成及复制原文入口；旧卡片的对应回调仍保留兼容。

取消或异常时，若已有部分正文且尚未发送最终消息，也会把部分结果作为普通 Markdown 消息发出，避免用户只看到执行卡片却拿不到中断内容。

`cardkit.StreamingCard` 仍保留为通用组件和测试覆盖，但飞书 Agent 主链路不再用它承载最终答案。

## 并行事件

底层流式工具执行按实际完成顺序发出终态事件，不再等最慢操作完成后整批刷新。非流式结果顺序、工具消息协议及 checkpoint 仍兼容；取消会回收执行任务并恢复 hook。此后端事件修正同时供 Web/Desktop 等消费端使用，无需两端独立新增 UI。

## 源码与双端边界

当前发送/消费在 `ethan/interface/channels/lark/{agent,progress,cardkit,card_entity,tool_trace,render,event_handlers}.py`；事件消费者与总线分别在 `client.py` / `bus_lifecycle.py`，`events.py` 为兼容入口。取消/异常由 handler 调用 finish 收尾，卡片失败不应被当成模型任务失败。

`card_entity.CardEntity` 是执行卡片的 CardKit 传输层（建实体、发送、局部增删改组件）；通用 `cardkit.StreamingCard` 仍保留给其它流式卡片场景。同一卡片实体的操作串行化并使用严格递增的 sequence；`patch` 会主动剥掉 `tag` / `element_id`（CardKit 的 partial_element 不允许带 tag）。

Web/Desktop 继续消费共用后端 ToolEvent，时间轴在 `packages/shared/src/components/tool-timeline.tsx`；飞书原生卡片与 CardKit 专属于飞书，不宣称双端使用飞书卡片 UI。浏览器清理确认等 HTTP 生命周期也不是这条消息渠道的隐含功能。

## 验证与限制

离线测试通过 mock SDK 和真实 handler 事件消费验证配对、脱敏、计划隔离、刷新任务清理、CardKit sequence/降级、并行完成顺序及取消；步骤逐条追加、后台刷新不阻塞调用方、局部更新失败回退整卡也有覆盖。真实飞书客户端的交互、平台权限和动画效果仍需线上消息验证，不能把 mock 测试当客户端实测。

CardKit 局部更新需要应用开通 `cardkit:card:write` 权限；未开通时自动回退普通卡片，功能不受影响，只是每次刷新会重绘整张卡片。

官方契约：[流式卡片流程](https://open.feishu.cn/document/uAjLw4CM/ukzMukzMukzM/feishu-cards/streaming-updates-openapi-overview)、[文本更新](https://open.feishu.cn/document/cardkit-v1/card-element/content.md)、[卡片 JSON 2.0](https://open.feishu.cn/document/uAjLw4CM/ukzMukzMukzM/feishu-cards/card-json-v2-structure)。
