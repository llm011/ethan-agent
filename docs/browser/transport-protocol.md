# 浏览器控制 · 传输层与协议

源码：`ethan/browser/{hub,ws_route,protocol}.py`、`browser-extension/src/offscreen/offscreen.ts`、`src/background/index.ts`。不存在旧文档中的 `background/ws-client.ts`。

## 连接方向与握手

扩展 offscreen document 为 WS client，Ethan 为 server：默认 `ws://localhost:<port>/ws/browser`，无 `/api` 前缀。地址来自扩展配置；不是仅允许 localhost 的服务端安全限制。Docker 场景需发布端口，系统代理可能拦截 WS，必要时配置 localhost/127.0.0.1 bypass。远程连接要自行配置可达地址与安全传输。

首帧：

```json
{"type":"auth","token":"<web token>","name":"work-browser","instanceId":"<persistent installation id>"}
```

- 服务端 accept 后读取首帧，验证 `type=auth` 与 Web token；无效 close 4001。
- `name` 去空白、截至 64 字符；缺省从 instanceId 的字母数字前 8 位派生 `browser-...`，无 instanceId 时用序号。
- 同名且双方 instanceId 非空、不同：拒绝新连接，发 `auth_error` 后 close 4001。
- 同名同 instanceId，或任一方缺省：last-wins，旧 pending fail，旧连接关闭。
- attach 成功后才发 `{"type":"auth_ok","version":1,"name":"..."}`。

当前 token 解析结果的 user_id 不保存到 Hub 连接，客户端集合也不按用户分桶；握手鉴权不是浏览器跨用户隔离保证，见 [安全边界](session-security.md)。

## 当前 MV3 传输生命周期

SW 创建 `offscreen.html`，配置由 SW 读 storage 后经 runtime 消息传入。offscreen 持有 WS，RPC 请求转到 SW 的 `dispatch`，响应再转回 WS；单向服务通知（如 `notify:consent_request`）也转给 SW。

| 常量/行为 | 当前值 |
|---|---|
| ping | 15 秒 |
| pong timeout | ping 后 10 秒未收到 pong，主动关闭重连 |
| 退避 | 1 秒基准，倍增至 30 秒 |
| 退避重置 | auth_ok 后稳定 5 秒才重置 |
| SW alarm | `periodInMinutes: 0.5`，确保 offscreen 存在 |

这些不是让 SW 永不回收的承诺。offscreen/浏览器关闭、网络变化仍会断线。popup `getStatus` / `reconnect` 由 SW 转为 offscreen `get_status` / `reconnect`；诊断状态含 no_config、connecting、connected、auth_failed、connection_failed。

storage 配置推送会比较 serverUrl/token，变化时 stop/start；clientName 单独变化不在该比较内，不能承诺仅改名立即自动重连。可使用手动 reconnect。

## JSON-RPC

请求与响应均为 JSON 文本帧：

```json
{"jsonrpc":"2.0","id":42,"method":"pages.snapshot","params":{"sessionId":"bs_xxx","interactive":true}}
```

```json
{"jsonrpc":"2.0","id":42,"result":{"snapshot":"...","refs":{}}}
```

```json
{"jsonrpc":"2.0","id":42,"error":{"code":4109,"message":"page ref not found"}}
```

Hub id 单调递增，仅用于 request/Future 配对。auth/ping/pong 无 id；单向 JSON-RPC 通知也无 id，不参与响应配对，不是 turn/lease id。

## 线上方法

完整映射见 `protocol.py::METHODS`，扩展 router/normalize 校验具体参数。模型 action 不一定一对一等于线上方法：selector/VLM 等可能由 Python 组合多次 RPC；snapshot_read 是本地文件读取。

| Python key | 线上 method |
|---|---|
| session_create / attach_current / list / rename / release / close / update | `sessions.create/attachCurrent/list/rename/release/close/update` |
| tab_open / list / user_list / search | `tabs.open/list/userList/search` |
| tab_attach / active / activate / close | `tabs.attach/active/activate/close` |
| tab_attach_batch / detach / move / organize | `tabs.attachBatch/detach/move/organize` |
| page_snapshot / click / fill / type / press / hover / select / scroll | `pages.snapshot/click/fill/type/press/hover/select/scroll` |
| page_scroll_into_view / screenshot / get / mouse / wait / eval | `pages.scrollIntoView/screenshot/get/mouse/wait/eval` |
| page_upload / save_pdf | `pages.upload/savePdf` |
| network_start / stop / list / detail | `network.start/stop/list/detail` |

`tabs.search` 还开着的 tab 是默认搜索源；扩展搜索面板可按需加入今天已关闭的 tab 与浏览历史（`chrome.history`，按 URL 去重），见 [扩展内核](extension-internals.md)。`tabs.open` 在同 session 内规范化 URL 去重复用，返回 reused 标识；不意味着所有变更请求幂等。

## 请求生命周期与 timeout

`BrowserHub.call()` 对带 browser_session_id 的 `pages.*` 先获取 session lock，再 `_call_unlocked()`：

1. 要求明确在线 client_name，缺少/离线报 4101，retryable=false。
2. 分配 id，建 Future，发送请求。
3. 等待响应默认 30 秒；响应按当前连接 pending id resolve。
4. 响应 timeout 移除 pending，报 4102，retryable=true；迟到响应忽略。
5. 发送失败、被顶替或断连会将 pending 报为可重试 4101。

30 秒是发送后的响应等待，不覆盖锁等待或 send_text 本身。普通扩展 error 包装为 BrowserError 时默认 retryable=false，不能说所有错误均可自动重试。变更请求断线/超时后可能已执行，重试前需重新观察页面/标签状态。

只有 pages.* 锁，session/tab/network 管理不加这把锁；同 session 的关闭/切换与页面操作仍可能交错。

## 错误码

| 名称 | 码 |
|---|---|
| invalid_request / method_not_found / invalid_params / internal_error | -32600 / -32601 / -32602 / -32603 |
| unauthorized | 4001（WS close 也用此码） |
| extension_not_connected / operation_failed | 4101 / 4102 |
| session_required / tab_not_found / session_not_found | 4103 / 4104 / 4107 |
| page_ref_not_found / page_operation_failed | 4109 / 4110 |

工具缺必填 session 提示补参数；ref 失效通常需新 snapshot，不应让模型反复 attach 或切客户端。

## 多客户端路由

- `browser_client(use)` 设置当前 Ethan 对话的 client 名称。
- 该选择在线则使用它；离线时保留绑定，但解析会继续查看其他在线客户端。
- 只有一个在线时临时使用它，不写永久 use 绑定；**已选客户端离线而另一台唯一在线，也可能临时改用另一台**，不能保证不漂移。
- 多台在线且没有可用选择时不猜，提示 list/use。
- 已有 browser session 优先按 SessionMap 客户端路由，绑定缺失则探测恢复。
- session list 查询所有在线浏览器并标注 client；列表合并按 sessionId 去重，标注 owned/available，不是严格按对话过滤。

detach 不清 use 绑定，原名重连可恢复；这些状态都在进程内。多 worker、跨用户连接隔离、持久租约与连接池故障迁移均不能从此推导为已实现。
