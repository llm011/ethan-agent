# 浏览器控制 · 会话、并发与安全

当前实现偏向单用户本机便利操作。浏览器 token 鉴权、对话授权和 SessionMap 绑定是不同机制，**不能组合推导出严格跨用户/跨对话隔离**。

## 绑定与恢复

`ethan/browser/session_map.py` 保存 `browser_session_id → ethan_session_id/client_name/last_active/keep_alive/step_count`。当前对话 id 由 `core/context.py` ContextVar 注入。create/attach 后 bind，成功操作 touch，release/close 后 unbind。

`tools/builtin/browser_runtime.py::_require_owned_or_recover()`：

- 缺 session 报 `invalid_params`，提示先 list，不当成归属错误。
- 已绑定当前对话且有 client_name 时使用该客户端。
- 否则探测在线扩展的 `sessions.list`；找到真实 session 就**重新 bind 给当前对话**，沿用 keep_alive。
- 当前探针没有拒绝“已属于另一个对话”的 session；不能声称 B 无法操作 A 的 session。

`sessions.list` 合并全部在线客户端，标注 `client` 及 `status=owned/available`，并非仅返回当前对话。`browser_session(attach)` 可复用已有 session，但其显式 attach 分支会拒绝已绑定其他对话的 session；这道检查没有覆盖上述直接 page/tab 调用的探针恢复路径。`tabs.userList`、搜索和无 session 的 `tabs.organize` 也是全局能力；整理操作可能关闭/分组其他对话使用的 tab。

绑定只在进程内，服务重启后会丢失；探针恢复不是持久授权校验。多客户端按名称路由，但同名 session id 的合并和锁仍按 session id，不可当成跨浏览器独立命名空间保证。

## 并发

Hub 对带 browser_session_id 的 `pages.*` 使用 `asyncio.Lock`，同 session 页面操作串行，不同 session 并行。`sessions.*`、`tabs.*`、`network.*` 不使用此锁，不能保证关闭/切换标签与页面操作互斥。默认 RPC timeout 为 30 秒，页面锁等待不在这段响应等待 timeout 内。

Hub、授权 Future、调度与渠道状态依赖单进程。多 worker 会使扩展只连到其中一个进程，其余请求找不到对应运行态，不应直接改成多 worker。

## 授权与用户边界

1. **连接鉴权**：`ws_route.py` 首帧解析有效 Web token，失败 close 4001。当前校验得到的 user_id 未写入连接或 ContextVar，Hub 客户端列表不按 user_id 隔离；有效 token 持有者不要被视为天然只能看到自己的浏览器。
2. **工具授权**：`browser_runtime.py` 基类在当前对话首次调用时请求 consent，获准执行后标记 `auth.py` 的进程内授权状态；后续包含 eval 的调用不再单独询问。没有 session id 的本地调用不施加此会话门禁。直接调用 run 不等于已经过 Agent 授权网关。
3. **渠道硬策略**：browser 基类声明 `side_effect=True`，飞书认主人后的非主人限制仍叠加；未认主人时的 permissive 行为不能算硬隔离。
4. **输出保护**：工具链的已知 secret 掩码、密码字段隐藏是减小泄露的措施，不保证未知敏感信息、截图或落盘完整 JSON 全部脱敏。

工具均设 `no_compress=True`：结构化 ID/ref 要逐字回传给工具。这个开关不是隐私过滤。

## 生命周期

### idle sweep

`api.py` lifespan 启动 `start_idle_sweep()`，每 5 分钟扫描。超过 30 分钟空闲则调用绑定客户端的 `sessions.release`，保留 tab 而非关闭页面。截图清理无论是否连接均执行；没有任何扩展在线时跳过 session 回收。

只要存在在线扩展，空闲项即使对应客户端掉线或 release 失败，finally 仍 unbind；缺 client_name 的条目也会解绑。不能承诺服务端与扩展始终一致或失败自动重试。keep_alive 不豁免 idle TTL。

### HTTP 生成收尾

实现为 `interface/routers/producer_browser.py::_close_browser_sessions`：

| 状态 | 行为 |
|---|---|
| keep_alive 已标记 | 直接 release，随后 unbind（失败也解绑） |
| 未标记 | 发 `confirm_browser_cleanup`，等待 close / keep，120 秒默认 keep |
| 用户 close | 真正 close，然后 unbind（失败也解绑） |
| 用户 keep / 超时 | 保留绑定，重新 bind 并置 keep_alive=True |

keep 分支不解绑，因为扩展仍追踪 session；但下一轮收尾看见 keep_alive 时会 release，所以“保留”不是永久持有控制权。确认由 `/api/browser/cleanup/{request_id}` 接收，要求 Bearer；当前仅解析 request id/action，未做 request 所属用户匹配，不能称为完整用户授权边界。

以上是 HTTP producer/非流式 chat 的路径，不代表 REPL、飞书或 ACP 都安装同样的收尾机制。

## 截图

`save_screenshot()` 解码 CDP base64，支持嵌套 screenshot 和 data URL，落临时目录 `/tmp/ethan-browser-shots/<user>/shot-<毫秒时间戳>.<format>`（按用户分目录隔离）；默认 webp，不固定 `.png`。`save_pdf` 的默认目录为 `/tmp/ethan-browser-pdfs`。

- `/api/browser/shot/{name}` 校验 `shot-` 前缀与路径分隔符，并只读取当前鉴权用户自己的目录，支持 Bearer / `ethan_token` Cookie / `?token=` 三通道（`<img src>` 无法带 header）。
- `cleanup_shots()` 删除超过 30 分钟的截图，再按 200 文件上限删最旧；按用户目录分别清理，扫描间隔 5 分钟，不是精确到期删除。截图在 `/tmp` 下，不占用 profile 数据目录。
- `file_read` 读 `shot-*` 时卡片只存 `browser/shot/<name>`，不复制进长期资产 `assets/images`；临时文件过期后前端 `<img onError>` 显示失效占位。
- 飞书本地图片发送可复用 `send_lark_image`，但文件落盘不等于所有渠道自动上传/渲染成功。
- 普通 screenshot 返回路径，不内联图像到模型；VLM 点击等视觉能力会将截图交给模型，不能概括为“所有截图永不进模型上下文”。

## 长结果与本机隐私

- snapshot 完整内容落 `/tmp/ethan-snapshots`，每段目标 10,000 字符，`snapshot_read` 用字符 offset 续读；eval 大结果也有落盘续读路径。
- user_list 预览最终 JSON 上限 18,000 字符；超限完整清单落 `/tmp/ethan-tablist`，返回 total/returned/truncated/path/has_more。清单合法 JSON、每 tab 一行，可用 file_read 行分页。
- 清单落盘失败只返回有界预览与失败提示，不提供不存在的路径。
- 临时 snapshot/tablist 可能含敏感 URL、标题、页面内容，不承诺自动清理；任务结束按需删除。截图的清理策略不覆盖这些目录。

## AX 与 eval

AX 名称上限 100 字符，隐藏不可见节点、压缩导航容器、补充 bbox 并优先浮层。`password-detect.ts` 当前按输入 type 判定，**`autocomplete=off` 的普通文本框不遮蔽**，不能当成广义敏感字段识别。

默认截图格式在 `page-controller/constants.ts` 为 webp。ref 仅适用于最近一次同 tab 的 snapshot；导航/刷新后应重新读取。

`pages.eval` 执行任意页面 JavaScript，覆盖在会话级 consent 内；高权限任务才使用，不对不可信页面执行无关脚本。没有额外每次 eval 的授权，不应把 session 绑定当成沙箱。

参见 [传输协议](transport-protocol.md)、[扩展内核](extension-internals.md)。
