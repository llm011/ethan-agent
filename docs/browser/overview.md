# 浏览器控制 · 总览与架构

Ethan 的浏览器工具操作的是**已连接扩展所在的 Chrome**，不必与 server 同机。常规部署是本机/本机 Docker；多客户端可按名称选择，不提供连接池负载均衡或自动故障迁移。远程使用必须自行配置地址、网络与安全传输，不能将默认 localhost 示例理解为服务端强制限制。

早期方案保留在 [历史设计计划](../browser-control-plan.md)，当前实现以本组文档和源码为准。

## 调用链

```text
Agent browser 工具
  → BrowserHub (JSON-RPC request / Future)
  → /ws/browser
  → 扩展 offscreen document (持有 WebSocket)
  → runtime.sendMessage 转发到 MV3 Service Worker
  → RPC 校验与 dispatch
  → session-store / page-controller / network-monitor
  → chrome.tabs / tabGroups / debugger (CDP)
```

**当前不存在 `src/background/ws-client.ts`**。WS 客户端在 `src/offscreen/offscreen.ts`，SW 的 `index.ts` 创建 offscreen、转发 RPC、装配 Chrome 事件和 popup 消息；alarm 是确保 offscreen 存在的兜底，不是让 SW 永久持有 WS。

浏览器实际状态由扩展侧 Chrome API 与 session-store 管理。服务端保存连接、请求 Future、页面串行锁、对话选中客户端和 SessionMap 绑定；这些是进程内运行态，不是持久化的浏览器状态镜像。

## 工具与能力

| 工具 | 实现 | 用途 |
|---|---|---|
| `browser_session` / `browser_client` | `browser_sessions.py` | session 管理、查看/选择在线浏览器 |
| `browser_tab` | `browser_tabs.py` | 开关/附加/移动标签、全局搜索与整理 |
| `browser_page` | `browser_page.py` | AX snapshot、ref/selector/坐标交互、截图、eval、上传、PDF 等 |
| `browser_network` | `browser_network.py` | 网络捕获启动/停止/列表/详情 |

`ethan/tools/builtin/browser.py` 是兼容 re-export；公共调用和授权在 `browser_runtime.py`，输出分页/落盘在 `browser_output.py`。五个工具均继承 browser 基类的副作用与 `no_compress=True`，避免 ID/ref 被摘要破坏。工具能否被模型发现还取决于注册及当前工具清单，不能只看文件存在。

页面步骤 overlay、选中文本指令、阅读模式与 tab 搜索均有扩展侧实现；这不代表已具备完整 turn/lease runtime 或任意跨域 iframe 自动化。

## snapshot 端到端

1. 解析 browser session 及目标客户端，校验/尝试恢复内存绑定。
2. Hub 对带 session 的 `pages.*` 获取 per-session lock，分配递增 request id。
3. JSON-RPC 经 offscreen 转到 SW，page-controller 对 session active tab 执行 CDP。
4. AX 树生成 ref map；最近 snapshot 替换同 tab 的旧 ref 表。
5. 结果原路回到 Future，工具刷新活跃时间并打包结果。
6. 长 snapshot 完整落 `/tmp/ethan-snapshots`，首段约 10,000 字符，后续用 `browser_page(action="snapshot_read", path=..., offset=...)` 按字符偏移继续读。不是旧文档的 30k 硬截断丢弃。

导航、刷新或新的 snapshot 后旧 ref 不可靠，需重新 snapshot；不同 session 的页面操作可并行，`sessions.*` / `tabs.*` / `network.*` 不受这个页面锁覆盖。

## 代码地图

- `ethan/browser/{hub,ws_route,protocol}.py`：连接、握手、线上方法与错误码。
- `ethan/browser/{session_map,auth,cleanup_confirm}.py`：绑定、一次授权、收尾确认。
- `ethan/browser/{screenshot,http_route}.py`：截图落盘、清理和 HTTP 读取。
- `ethan/interface/routers/producer_browser.py`：HTTP 生成收尾的浏览器清理。
- `browser-extension/src/offscreen/offscreen.ts`：WS、ping/pong、退避、诊断。
- `browser-extension/src/background/index.ts`：SW 装配与 offscreen 生命周期。
- `browser-extension/src/background/{rpc,session-store,page-controller,ax-snapshot}.ts`：兼容入口，具体职责已拆到同名子目录。
- `browser-extension/src/background/{cdp-client,ref-store,page-runtime,network-monitor}.ts`：CDP、ref 和页面/网络运行态。
- `browser-extension/src/manifest.json`：debugger/tabs/tabGroups/offscreen/sessions 等权限与 host 范围。

## 权限与生命周期边界

WS 首帧验证 Web token，但当前 Hub 不保存该 token 的 user_id，也不按用户分桶客户端。SessionMap 是可恢复/重新绑定的单用户便利机制，**不是多用户安全隔离边界**。`sessions.list` 展示全部在线浏览器 session，并标记 owned/available；全局标签搜索/整理可看到和操作非当前对话标签。详见 [会话与安全](session-security.md)。

普通 HTTP 生成有收尾确认和 idle release；不能据此推断 REPL、ACP 或所有渠道都有相同自动清理。截图在 `/tmp/ethan-browser-shots/<user>/` 按用户隔离保留并定期清理（30min / 200 张），HTTP 截图端点按鉴权用户读取并支持 Bearer / Cookie / `?token=`。

## 专题

- [传输与协议](transport-protocol.md)：握手、超时、连接选择和实际线上方法。
- [扩展内核](extension-internals.md)：CDP、AX/ref、tab 搜索/休息及页面指令。
- [会话、并发与安全](session-security.md)：绑定恢复、权限、清理和隐私边界。
