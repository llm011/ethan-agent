# Interface 层：入口、生命周期与接口

本文以当前源码为准。HTTP 装配入口是 `ethan/interface/api.py`；业务接口在 `ethan/interface/routers/`，消息渠道在 `ethan/interface/channels/`，CLI 在 `ethan/interface/cli.py`。历史排障数字、远端仓库 ruleset 和工作流启停状态不属于本地源码可保证的接口契约。

## 交互入口

| 入口 | 实现与用途 |
|---|---|
| `ethan` | CLI 入口；REPL 实现在 `ethan/interface/repl/` |
| `ethan -p "..."` | 单轮对话，可用 `--yes` 自动授权；不是常驻服务 |
| `ethan serve` | FastAPI / uvicorn 前台服务 |
| Web | `web/`：Next.js 16 App Router + React 19；开发服务通常为 3000，生产静态产物由 Ethan 服务挂载 |
| Desktop | `desktop/`：Vite + React 19 + Tauri 2；通过 API 与 Ethan 后端通信，并非复用 Next.js 页面运行时 |
| 飞书 | `channels/lark/`：`lark-cli event consume` 收事件，SDK 发消息 |
| 微信 | `channels/wechat/`：独立消息消费者 |
| `ethan acp` | ACP v1 stdio server，见 [ACP Server](acp-server.md) |
| `ethan-pi` | Pi 协议兼容入口（`ethan/pi_bridge/`），支持 `--mode rpc`、`--session`、位置 prompt 与 Pi `.jsonl` 会话目录，见 [Pi 兼容层](pi-bridge.md) |

REPL 会话持久化到 SessionStore，恢复可用 `ethan -r last`。当前上下文重建使用 `WorkingMemory(hot_size=10)`，不是全历史原样注入；`/new`、`/resume`、`/model`、`/mode` 等由 REPL/共享命令路由处理。完整命令以 `ethan --help` 和各子命令帮助为准，当前没有 `--tui` 选项。

### CLI 服务管理

- `ethan serve` 启动服务，`ethan serve stop` 停止已有服务。
- 常驻服务安装、状态与重启走 `ethan server ...`（如 `ethan server restart`），不要写成 `ethan serve restart`。
- `ethan code` 是外部编码 CLI 委派入口，见 [编码委派](acp.md)；与 ACP stdio server 方向不同。
- `ethan session cleanup-assets` 扫描全部 profile 的主库/归档库/intermediate 过程记录，清理 `assets/images` 下未被引用的孤儿文件，并对同内容重复文件只保留一份、改写引用；默认 dry-run，加 `--apply` 才执行（检测到服务正写 `sessions.db` 时拒绝）。
- `ethan session cleanup-archives` 扫描全部 profile 的归档库，清理归档之间的重叠消息/重叠会话与孤儿行；优先级为「主库 > 较新归档 > 较旧归档」，同 id 消息忽略终态清理会重写的 `run_checkpoint`/`status`/`error` 后核心内容一致才去重，内容冲突或带独有消息的续写分段整段保留，元数据更新更晚的会话不删；**`--apply` 只修改归档库，不修改主库**（主库孤儿只报告）；默认 dry-run，检测到有进程正在写 `sessions.db` 时拒绝 `--apply`。

## 服务生命周期

`api.py::lifespan` 负责配置/数据初始化、渠道消费者、heartbeat、浏览器 idle sweep，以及挂载 MCP 子应用的 session manager。MCP 的挂载本身不会执行子应用 lifespan，顶层显式进入它们的 lifespan。

停止阶段关闭渠道消费者、heartbeat、事件任务和浏览器扫描任务；飞书消费者退出后才尝试清理闲置事件总线。正常运行依赖进程内 RunManager、consent Future、BrowserHub 和调度状态，**不应直接改成多个 uvicorn worker**。

### 飞书事件总线

启动各消费者前、停止自身消费者后，执行 `lark-cli event stop --app-id <当前应用> --json` 清理闲置总线。实现为 `channels/lark/bus_lifecycle.py`，不使用 `--force` 或 `--all`；其他消费者仍在使用总线时保留共享总线并记日志。它不能保证解决平台未投递、断网等问题，也不强杀外部消费者。`ETHAN_NO_WATCHDOG=1` 跳过此清理。

### 开发服务隔离

默认端口 8900 只能有一个实例。启动前的单实例 flock 与同 sessions.db 冲突检测分别见 `serve_lock.py`、`cli.py` / `api.py`。不同端口不等于数据库隔离。

开发验证必须设置 `ETHAN_NO_WATCHDOG=1`，避免写入 `/tmp/ethan/server.pid`、拉起 watchdog 或接管已有实例；此变量同时跳过重复实例检测，**不替你隔离数据库**。使用独立数据目录、随机 8901–8999 端口，不要 `pkill -f "ethan serve"`。

```bash
PORT=$((RANDOM % 99 + 8901))
ETHAN_NO_WATCHDOG=1 .venv/bin/ethan serve --host 127.0.0.1 --port "$PORT"
```

监听地址先按显式参数 > config 的 `server.host/port` > 默认 `0.0.0.0:8900` 解析；`ETHAN_SERVER_HOST/PORT` 会覆盖配置加载值。修改常驻服务端口后需重启。`--force` 绕过保护，不建议用于开发隔离。

## HTTP 路由与鉴权

以下表中的路径是**实际对外路径**（带 `/api`）。前端 API base 已含 `/api` 时只拼相对业务路径。

- 管理 API 通常用 `routers/deps.py::verify_token`：要求 `Authorization: Bearer <token>`，解析后将 user/profile 写入 ContextVar。
- `/api/auth` 用于验证登录，`/api/health` 为公开健康接口。
- `/api/files/*` 的可直链资源使用 Bearer / `ethan_token` Cookie / 短期签名 URL；`deck` 与 `sign` 仍要求 Bearer。
- `/api/assets/*` 另有 Bearer / Cookie / query token 兼容链路，不要与 files 签名链混为一谈。
- `/api/documents/*` 要求 Bearer。`/api/browser/shot/*` 是临时截图直链，支持 Bearer / `ethan_token` Cookie / `?token=` 三通道（与 assets 一致），因为 `<img src>` 无法带 Authorization。

| 方法 | 路径 | 契约 |
|---|---|---|
| GET | `/api/health` | 健康、版本信息（version 来自 `ethan.__version__`：源码树/editable 时读 `pyproject.toml`，wheel 安装读 dist-info 元数据） |
| POST | `/api/auth` | token 验证 |
| GET | `/api/models` | 已配置模型 |
| GET | `/api/modes` | 对话模式 |
| POST | `/api/chat` | 对话，`stream=true` 为 SSE |
| GET | `/api/chat/{session_id}/stream` | ChatRun 重连；支持 `Last-Event-ID` 与 `run_id` |
| POST | `/api/chat/{session_id}/stop` | 用户主动停止 |
| GET | `/api/poll` | 会话更新、活跃运行及未读水位 |
| GET / POST | `/api/sessions` | 会话列表 / 新建 |
| GET | `/api/sessions/{id}` | 全量或 `limit` / `before` 分页详情 |
| POST | `/api/sessions/{id}/read` | 已读水位 |
| GET / PATCH | `/api/channels` | 渠道配置；微信返回 `enabled` / `logged_in` / `bot_id`，PATCH `enabled` 后需重启服务生效 |
| GET | `/api/system-prompt-preview` | 实际 system prompt 预览 |
| GET | `/api/knowledge/search` | 知识检索 |
| POST | `/api/upload?session_id=...` | 聊天附件落盘 |
| GET | `/api/files/download?path=...&session_id=...` | 已交付文件下载 |
| GET | `/api/files/view?path=...&session_id=...` | 图片/视频内联读取，支持 Range |
| GET | `/api/files/deck?path=...&session_id=...` | PPT deck 数据，Bearer |
| POST | `/api/files/sign` | path 级短期签名（10 分钟） |
| GET | `/api/files/asset?path=...&session_id=...` | deck 的 assets 图片 |
| GET | `/api/documents/tree`、`/api/documents/recent` | 文档树 / 最近文件 |
| GET / PATCH / DELETE | `/api/documents?path=...` | 正文 / 元数据 / 删除 |
| GET | `/api/documents/download?path=...` | 文档下载 |
| POST | `/api/documents/move` | 移动/重命名，迁移元数据 |
| GET | `/api/documents/root` | 文档根目录信息 |
| GET | `/api/sessions/archive/preview?days=...` | 归档预览 |
| POST | `/api/sessions/archive/run` | 归档并从主库移除 |
| GET | `/api/sessions/archives` | 已有归档文件 |
| GET | `/api/sessions/archives/{file}/sessions` | 只读分页浏览归档库会话（支持 q / 筛选） |
| GET | `/api/sessions/archives/{file}/sessions/{id}` | 归档会话详情（只读，不恢复进主库） |
| GET | `/api/sessions/archives/{file}/sessions/{id}/messages/{mid}/intermediate` | 归档消息过程记录（只读） |
| GET | `/api/sessions/archives/{file}/sessions/{id}/messages/{mid}/tool-raw` | 归档消息工具原始参数/结果（只读） |
| GET | `/api/sessions/search` | 跨库搜索：主库 + 全部归档库合并（主库优先去重、`updated_at` 降序） |
| GET | `/api/releases/android/{tag}/app-release.apk` | 公开 APK 下载；可返回 CDN 重定向 |

独立入口：`/ws/browser`、`/ws/desktop` 为 WebSocket，无 `/api` 前缀；`/mcp` 和可用时的 `/kernel-tools` 为挂载的 MCP 应用；OpenAI 兼容接口为 `POST /v1/chat/completions` 和 `GET /v1/models`，两者共用 completions 的 Bearer API Key。`GET /v1/models` 按配置顺序返回 `{"object":"list","data":[...]}`。响应中的 `data[].id` 可直接作为 completions 的 `model`：裸 ID 无法解析回该配置项时尝试现有的 `provider/id`，两者都无法命中或 provider 未配置则略过，不额外列出别名。接口不查询上游；列表不是完整调用白名单，也不保证上游可达。

文件下载除了 home / tmp jail 与扩展名限制，还要求传入 `session_id`，且该会话消息里的 file 卡片已交付此路径；跨会话凭路径读取会被拒绝。文档库属于 profile，走独立根目录 jail，不依赖某条会话的 deliver_file grant。详见 [文档库](documents.md)。

## 聊天生成与 SSE

示例（合法 JSON）：

```json
{
  "messages": [{"role": "user", "content": "你好"}],
  "stream": true,
  "session_id": "s_xxx",
  "channel": "web",
  "mode": ""
}
```

`ChatRequest` 的其他字段见 `routers/schemas.py`：`model`、`quote`、`btw`、`direct`、`auto_consent`、`runtime_context`、`resume_summary`。非流式响应含 `content`、`model`、`usage`、`session_id`。

**普通流式生成**是后台 ChatRun，SSE 只是订阅者；刷新/断开订阅不会取消 producer。完成后结果落库。`direct=true` 分支直调 provider（不经普通 ChatRun），不能套用同样的断线恢复保证。镜像会话续接走外部 CLI producer；普通生成可由 `kernel/dispatch.py` 选择原生或外部内核，不是每轮都固定调用原生 Agent。

正数 `Last-Event-ID` 必须同时带 `run_id`（否则 400）；旧 run 游标遇到替换后的新 run 返回 409，无可续接运行返回 204。活跃 run 按用户校验归属。

普通 ChatRun 每 15 秒在空闲 SSE 连接上发送保活注释。Web 和桌面端等待数据超过 45 秒会走断线恢复；恢复订阅不等于重发消息，也不会停止服务端任务。`/api/poll` 的 `active_sessions` 保留会话列表过滤口径，`active_sessions_all` 返回当前用户完整的活跃运行集合。服务内 Agent 的 shell 会拦截常见的当前会话自停命令，用户在界面点击停止不受影响。

| SSE 字段 | 含义 |
|---|---|
| `content`、`thought` | 正文 / 思考增量（是否展示由渠道决定） |
| `done`、`model`、`usage` | 正常收尾 |
| `error`、`interrupted` | 错误 / 系统中断，不冒充用户停止 |
| `stopped` | 用户主动停止 |
| `event_id`、`run_id` | 事件游标与轮次身份；工具 `id` 仍是 tool_call_id |
| `tool_*` | 工具开始、完成、失败等过程 |
| `heartbeat` | 静默诊断与保活，不取消仍在执行的 producer |
| `confirm_browser_cleanup` | 本轮浏览器清理确认，见 [会话生命周期](browser/session-security.md) |

工具事件按 tool_call_id 配对。`gen_ms` 是模型产出该批工具调用的耗时；`duration_ms` 是工具执行耗时，不含授权等待。各工具/传输/内核承担自己的 timeout；运行看门狗不因长时间无新 SSE 而自动取消正在执行的任务。

流式助手气泡的加载指示统一为共享 `ThinkingIndicator` 三点动画（Web/Desktop 同步）：还没有可见正文时在气泡正文起始处显示三点 +「思考中…」；已有正文仍在生成时显示纯三点，放在底部时间/元信息行上方，不再在文末显示单根脉冲竖光标。

工具时间轴（`packages/shared/src/components/tool-timeline.tsx`）运行中标题显示「Running · 3/7 done」；running 的步骤按 start 事件到达的本地时刻显示已用时（刷新后拿不到起点就只显示转圈，done 后由 `duration_ms` 接手）。原生运行成功发出的公开 `progress_note` 汇报保序显示在回复底部，不计入动作步数，也不出现在调用图里。`thinking` 只有标志没有增量，正文还空时显示「思考中…」；`bg_polling`（模型重试状态）与 `background_polling` 一样显示为横幅；重试倒计时横幅在文案匹配「第 x/y 次重试」时额外显示「立即重试」按钮（Web/Desktop 双端），点击调 `POST /chat/{id}/retry-now` 跳过当前退避。心跳文案带上当前步骤的意图。后台任务条与任务中心显示 `last_note`（最近一条中途进展）。

非流式没有 SSE 授权弹窗消费端，普通 WebConsentProvider 下需授权操作会快速拒绝。`auto_consent` 仅本地/私有网段来源可生效，公网来源降级；破坏性操作仍需确认，不能把超级权限当成无条件全放行。

原生 Web/Desktop 的未配置代理、明确声明视觉的 HTTPS OpenAI 兼容模型收到真实 choice 结束原因（`stop` 或 `tool_calls`）及完整 SSE `[DONE]` 后，SSE `supplement_images` 会携带确认该具体接收方的轮次能力（字符串）；`null` 表示撤销。客户端固定初始服务、认证与会话，使用当前 `run_id` 请求 `POST /api/chat/{session_id}/runs/{run_id}/inject-images`，携带 `X-Supplement-Capability`、稳定的 `X-Supplement-Submission` 标识及 `images: [{data, media_type}]`、可选 `content`。旧纯文本端点不变。GET / DELETE 预览或移除需要同一用户、会话与活跃轮次；预览禁缓存。图片校验真实格式、静态帧、每轮 4 张/10 MiB、每次 1600 万像素及单边 8000 像素。

待处理 SSE 仅带 ID、轮次和图片数量，不含说明；待处理和消费事件只发实时流、不回放；断线重连不恢复先前的图片预览。图片和说明仅进入一次模型请求的临时参数，不写入会话输入历史、checkpoint、重放或失败草稿持久缓存，不传给辅助召回模型。模型接收方变化、无法确定、失败、空响应、只有 usage 就断流或重定向时不自动重发，不切换到备用服务商。已受理的提交标识在轮次内留下内存去重回执，消费或移除后也不会用同一标识再入队；确认未知不代表未送达。Ethan 不验证 HTTPS 服务商内部转发策略。服务端不在通用日志里写原始请求体或上游错误文本。正常可见的模型回复和工具输出依旧按原规则显示和保存，不提供内容级 DLP；已在浏览器加载的预览随轮次、连接失效通知或组件卸载清理。

## Web / Desktop 同步与缓存

两端使用对应页面、hook 和 API 模块，共享 `packages/shared/` 的聊天历史、卡片、时间轴等业务组件。Web 文件需要 `"use client"`、`API_URL` 和 Next router；Desktop 用 `getApiUrl()` 与 React Router。**不是全部页面直接来自同一个源码文件**。

共享 UI 原语通过 `@ethan/shared/ui/*` 保持原有调用签名；Button、Dialog、Input、Textarea、Avatar、Checkbox、Switch、Select、Badge、Card、Separator、Alert、RadioGroup 与 ConfirmDialog 已分批接入 `@llm011/prism-ui`（当前版本 0.3.1；Select 兼容层早期基于 0.0.1，0.2.0 为历史批次版本），主题 token 由 `packages/shared/src/ui/prism-theme.css` 桥接到 Ethan 的多主题变量。Checkbox/Switch 保留原生表单/reset 契约（`Checkbox` 另补了 `indeterminate` 半选 prop），Select 的 Group/Label/Separator 用原生 ARIA 实现、Content 保留 className 但部分定位参数与滚动箭头仍受 Prism API 限制。Tooltip 已接入 Prism 0.3.1（保留定位、Arrow、长文本与键盘契约）；DropdownMenu 已接入 Prism 0.3.1（保留定位、子菜单、复选/单选、事件与 Ethan 视觉契约）；Tabs 在 Ethan 中为设置页自研组件、无共享原语消费点；ConfirmDialog 已接入 Prism AlertDialog 并保留 Esc、遮罩取消与焦点语义，Progress 已接入历史导入与桌面更新下载，Spinner 已接入按钮内加载态，剩余可见文本 input/textarea 已统一到共享原语，文档 Markdown 表格外壳与滚动容器已接入 Prism Table（th/td 仍保留 Ethan 原生渲染）；Sheet、Command、ScrollArea、Toast 等仍保留 Ethan 实现，不能按“全量组件已替换”描述。

Desktop 用 `HashRouter`（`desktop/src/App.tsx`），包括 `/chat`、`/chat/new`、`/chat/:sessionId`、`/documents`、`/memory`、`/knowledge`、`/schedule`、`/agenda`、`/background-tasks`、`/skills`、`/sessions`、`/settings/:tab`、`/channels`、`/logs`、`/docs/:slug`、`/ppt-preview` 等。Web 聊天使用可选 catch-all 路由。

Desktop 替换地址用 `navigate(path, { replace: true })`，不要直接 `window.history.replaceState` 破坏 HashRouter 状态；显式新建走 `/chat/new`。

### 历史与资源体积

- 首屏使用 `fetchSessionPage(limit=30)`；后端按时间正序返回，`before` 是更早消息游标，返回 `has_more` / `oldest_id`。不传 limit 时仍支持全量查询。
- 流式收尾、静默刷新和续接应保留已翻出的更早前缀；临时消息用 `tmp:` id，不可把它发给只接受落库 id 的接口。共享规则在 `packages/shared/src/chat/history.ts`。
- Web IndexedDB / Desktop localStorage 的缓存是体验补偿；分页结果合并进已有完整缓存，不能把完整缓存覆盖成最近 30 条。
- idle 刷新由两端 `use-live-sessions.ts` 轮询 `/api/poll` 的 `updated_at`；不能只依赖瞬时 `active_sessions`。
- 图片尽量落 `assets/images/<session_id>/`，卡片存相对路径，不重复内联 base64 到消息及 tool_steps。**浏览器截图例外**：`/tmp/ethan-browser-shots/<user>/shot-*` 是按用户隔离、30min/200 张自动清理的临时文件，`file_read` 读它时卡片只用 `browser/shot/<name>` 引用，不再复制进 `assets/images`；过期后前端显示失效占位。存量孤儿/重复图片资产可用 `ethan session cleanup-assets`（默认 dry-run，`--apply` 需先停服务）清理。图片认证恢复见 [图片认证](image-auth-recovery.md)。

### 聊天附件

上传文件在当前 profile 的 `uploads/<session_id>/`；未建会话时在 `_pending/`，落库前由 `adopt_uploads()` 认领。消息 `files` 只存 `name/path/rel_path/size/media_type` 元数据，不存全文。附件读取走 `/api/assets/uploads/...`；删除会话清理其上传目录，启动清理 7 天前未认领文件。旧正文上传前缀只在前端回填不可点击的展示信息，不改库。

### Agenda 日程

Web/Desktop 的 `/agenda` 同步提供多标签筛选、按首标签区分背景、通知渠道选择和可预览修改的批量添加；「未分类」仅是无标签筛选。桌面通知通过 Desktop WebSocket 派发，Web 页面本身不是系统通知接收端。详见 [日程管理](agenda.md)。

### 特定 UI 契约

- [当前对话内查找](conversation-find.md)：开启后补全历史并扩大 DOM 搜索范围，不新增后端搜索接口。
- [表格横滑](table-overscroll.md)：双端实际 CSS 一致；普通 Chromium 测试不等于 WKWebView 原生触控板验收。
- 分享编辑只改分享副本，不写回聊天。Web 下载位置由浏览器决定；Desktop 的图片复制/保存等依赖 Tauri 原生命令，需要对应安装包。
- Web / Desktop 共用工具时间线（`packages/shared/src/components/tool-timeline.tsx`）。动作的公开 `intent` 显示在工具名称旁，过长时截断，不另起说明块。时间线收起时，调用图用 `intent` 区分同名工具；时间线展开时，调用图不再重复显示。时间线底部的收起按钮只影响显示，不取消工具。
- 回复底部的「进展」区（`packages/shared/src/components/tool-progress-note.tsx`）只按步骤原顺序渲染成功、调用身份明确且带非空 `public_progress` 的 `progress_note`，不依赖操作列表的展开状态或最终回答是否已生成。只接受内置汇报工具实际返回且配对通过的公开预览；缺少标记的历史记录不提升、不回填。同一条汇报不重复出现在操作列表或调用图。不会读取助手正文、参数、旧「思考」、内部推理或普通工具结果作为进展，已有工具详情、输出和复制入口不变。
- 长进展默认两行，省略号旁的按钮支持鼠标、键盘展开和文本选择。原生结果预览超过 200 个字符会截断；展开只显示已收到的预览，不补取正文。旧事件没有截断标记，界面只在符合预览截断形态时提示后续内容可能被省略。只有阅读位置本来贴底时，才随新进展滚动。

## 飞书渠道

设置页「插件管理 → 飞书渠道依赖」的启用/停用只控制渠道开关 `lark.enabled`：
停用会断开当前长连接并落盘 `enabled: false`（下次启动也不连接），但保留本机
`lark-oapi` / `lark-cli` 依赖与 `app_id` / `app_secret` 等凭证；`enabled` 未写
的旧配置按启用处理以保持兼容。重新填写飞书凭证或在渠道页保存会重新启用。

当前职责比旧 `events → stream → send → render` 四模块图更细：

| 模块 | 职责 |
|---|---|
| `events.py` | 兼容 re-export 入口 |
| `client.py` | event consume 子进程、重连、消费者启停 |
| `bus_lifecycle.py` | 当前 app 闲置总线清理 |
| `stream.py` | 去重、消息类型、命令、合并队列、分发 |
| `agent.py` | 会话/Agent、授权、流式消费、落库与收尾 |
| `state.py` | 运行任务、答案登记、会话映射及上下文缓存 |
| `progress.py`、`tool_trace.py` | 原生执行卡片（步骤逐条追加、后台刷新）与共享工具明细格式 |
| `card_entity.py` | 执行卡片的 CardKit 传输层：建实体、发送、局部增删改组件 |
| `cardkit.py` | 答案流实体、sequence、串行更新与降级 |
| `event_handlers.py` | 已读、reaction、答案按钮回调 |
| `send.py`、`client.py`、`fetch.py`、`render.py`、`auth.py` | 消息 IO、客户端/拉取、渲染与授权引导 |

`webhook.py` 是遗留路径，当前未 include_router；不要为了接入飞书再挂它。当前处理 `text/post/image/file/audio/video` 的 lark-cli 预渲染内容，资源 key 注入下载提示；**不等于所有附件都自动下载并做 OCR**。不支持的类型或空内容会忽略。

每个 EventKey 一个 consumer；message_id 内存去重。命令和精确自然语言停止有快速路径；普通消息通过 THINKING_FACE 给收件反馈。回复为独立执行卡片 + CardKit 答案卡片，失败回退普通卡片，详见 [飞书进度卡片](lark-progress-cards.md)。不要继续称当前工具进度为 post 气泡。

`lark-cli event consume` 的订阅/校验错误打在 **stderr** 的 JSON envelope 里（stdout 只输出事件）。`failed_precondition` 同时用于「未在飞书后台订阅」（message 含 `not subscribed in console`）和 `another consumer (pid N) is already running`（single_consumer 的 EventKey 被别的进程占用）：前者永久停止监听并给出后台订阅指引，后者只按 5s→60s 指数退避重试；未知的 `failed_precondition` 也按暂时错误退避，`invalid_argument` 等参数错误停止监听并记录原始错误。退避只在消费进程稳定运行 ≥30s 后重置，避免冲突时每 5s 刷日志。不要用 `event stop --force` / `--all` 清理，那会连共享 bus 一起杀掉。

新答案卡片不再渲染重新生成、复制原文按钮；`card.action.trigger` 仍保留这两个回调以兼容历史卡片，并处理测试按钮。reaction handler 会把答案上的有效反馈写入会话，不是仅日志 stub。答案登记表是内存态，重启后旧卡片可能找不到上下文。群聊背景与用户身份 API 取决于平台权限和 lark-cli 授权；缺失/过期 user token 可触发节流的授权引导，不保证解决网络/参数错误。

飞书会话以 `source="lark"` 入库，可从 Web/Desktop 查看；外部编码镜像使用真实 `codex/claude/opencode` source，而非统一 `delegate`。消息渠道非主人副作用限制与工具授权叠加，不能把“能发消息”当成“拥有本机操作权限”。

## 归档与部署

会话归档仅支持 30/90/180 天档位，置顶不归档；快照和主库删除按同一谓词分别求值，避免快照后活跃会话被误删。文件在 profile 的 archive 目录，日期跨度体现在文件名。心跳触发 500MB 整库轮转时保留最近 7 天与置顶会话。

归档库只读浏览（`/api/sessions/archives/{file}/sessions`、详情与消息取数）和跨库搜索（`/api/sessions/search`，主库 + 全部归档合并、主库优先去重、`updated_at` 降序）已实现；「全部对话」底栏根据分页（上一页/页码/下一页）与「加载已归档会话」的实际宽度调整布局：能同时保持分页居中和归档按钮靠右时同行对齐，否则改为可换行的居中布局（包括放大字号时）。底栏独立于会话列表滚动，状态区预留固定高度；归档提示出现或更新时，操作行不移动，长提示仍可滚动阅读。窗口高度不足时，页头可随列表滚动，底栏过高时可单独滚动。无主库会话（无分页）时按钮仍居中可用。按钮从最新备份开始流式分页，当前备份读完再点击加载下一个备份，归档卡片带「已归档」徽标并隐藏主库操作。不做显式恢复 UI：归档会话预览为只读，底部不提供「进入对话」。

归档与轮转在删除会话/消息时会显式清理无外键的 `inline_image_migration_skipped`（有 `message_id` 但无 FK），归档副本连接也会开启外键级联，避免子表残留孤儿。历史遗留的重叠归档可用 `ethan session cleanup-archives` 离线清理（默认 dry-run、`--apply` 需无服务写主库；只清归档，不动主库当前历史）。

`ethan serve` 挂载的是 `ethan/web_dist/`，不是 Web 开发源码。修改 Web 后需重建并同步产物，再重启目标实例；`web_dist_check.py` 只按 mtime 警告陈旧产物，不自动构建。

```bash
pnpm build:web
# 将 web/out 同步到 ethan/web_dist，再重启自己管理的实例
```

Desktop 构建与更新配置见 `desktop/src-tauri/` 和 `.github/workflows/publish-desktop.yml`。本地源码不能证明远端自动合并 workflow 当前被启用/停用、required checks 或实时 Release 可用性；此前排障记录不应作为启动或接口前提。

## History：保留的历史资料

以下原记录保留当时数字、日期与结论，**所有“当前/已关闭/实测”等措辞均指记录当时**，不据此保证 HEAD 或远端运行状态。现行 HTTP/双端/生命周期契约见本文上半部；历史源码路径可能已迁移。移动端记录未在本次审计逐项运行或编译，不能替代现状验收。

<details>
<summary>发布流程排障（历史远端状态，不是当前配置证明）</summary>

### PR 自动合并（auto-merge）

> **当前状态：已关闭**（`auto-merge.yml` 为 `disabled_manually`）。
> required check `pytest` **保留**——它保证「CI 不绿就不能合并」，零成本且有用。
> 关掉的是自动合并本身：实测它有净负收益（见下「副作用」）。
> 下面保留完整排查过程——这些坑都不直观，重装/迁移仓库时会再遇到。

**曾经的机制**：`auto-merge.yml` 给非 draft 的 PR 开启 squash auto-merge，检查通过后由
GitHub 自动合并，无需手点。**2026-10-01 实测发现它会让发版链失效，故关闭。**

**前提：`main` 必须有 required status check。** 这是整件事的关键，缺了它 auto-merge
**结构上开不起来**，而且报错信息具有误导性。PR 的合并态有三种：

| mergeStateStatus | 含义 | `enablePullRequestAutoMerge` |
|---|---|---|
| `BLOCKED` | 有 **required** check 未通过 | ✅ 可开启（等它变绿） |
| `UNSTABLE` | 有 check 未通过，但**都不是 required** | ❌ 拒绝（无 required 可等） |
| `CLEAN` | 全绿 | ❌ 拒绝（已满足，无需等） |

该 mutation 只在 `BLOCKED` 下有意义。没有 required check 时，PR 永远到不了 `BLOCKED`，
只会在 `UNSTABLE ↔ CLEAN` 之间摆动 —— **两条路都被拒**。同一 PR #386 上的实测日志：

```
PR 刚 opened、pytest 还在跑 → "Pull request Pull request is in unstable status"
pytest 跑完、mergeState=CLEAN → "Pull request Pull request is in clean status"
```

**当前配置**（ruleset id `17945811`，`enforcement: active`）：

```json
{"type": "required_status_checks",
 "parameters": {"required_status_checks": [
   {"context": "pytest", "integration_id": 15368}],      // 15368 = github-actions app
   "strict_required_status_checks_policy": false}}
```

- **`context` 必须与 job 名逐字一致**（`test.yml` 的 `pytest`）。写错不会报错，
  只是永远等不到该检查、PR 卡在 `BLOCKED` —— 静默失效。当前全仓库只有这一个 `pytest` job，无重名歧义。
- **`strict_required_status_checks_policy: false`**（非 strict 模式）：只要求检查在
  PR 的最新 commit 上通过，不要求分支已 rebase 到最新 main。保持 false，避免「必须先更新分支」
  把合并流程卡住。
- `integration_id` 指向 `github-actions` app，避免同名检查被冒充。

**bypass：`auto-bump-version.yml` 必须能绕过。** 它在每次合并后**直接 `git push origin main`**
（推 bump commit + tag），是仓库里唯一这样做的工作流。加 required check 会挡住它，所以
ruleset 配了：

```json
"bypass_actors": [{"actor_id": null, "actor_type": "OrganizationAdmin", "bypass_mode": "always"}]
```

`actor_id: null` 是刻意的 —— 表示「所有组织管理员」而非某个固定用户，不会因为成员变动而失效。
实测 `current_user_can_bypass: always`。**若日后 bump 工作流报 push 被拒，先查这条 bypass。**

**三个已排除的误判**（都试过、都不行，别重走）：

1. **`check_suite` 触发在本仓库是死代码。** 曾以为「刚 opened 时检查还在跑，等跑完再开即可」，
   给 workflow 加了 `check_suite: completed`。实测：该 commit 上**确实存在** 2 个
   github-actions app 创建、`completed/success` 的 check suite，但全仓库 `event=check_suite`
   的 workflow run 数**至今为 0**（事件分布只有 push / pull_request / workflow_dispatch /
   pull_request_target）。check suite 完成了、事件没派发 —— GitHub 防递归的既定行为
   （`GITHUB_TOKEN` 触发的运行不再触发新 workflow run），与本仓库配置无关。**加触发事件解决不了。**
2. **`unstable status` 曾被误读为根因**，以为「等检查跑完就好」—— 跑完只会换成
   `clean status`，同样被拒。真正的变量是「有没有 required check」，不是「检查跑没跑完」。
3. **auto-merge 只有 GraphQL 有**（`enablePullRequestAutoMerge` mutation）。REST 的
   `github.rest.pulls` 下**没有** `enableAutomerge`。早先误用该方法，异常被 catch 吞掉后
   伪装成「跳过」，而 check 仍显示 pass。**这个坑是真的**，也是「失败必须区分打印」的由来。

失败信息必须区分打印（`✅` 开启 / `⏭️` clean 或 unstable / `❌` 真失败）：把异常一律吞成
「跳过」正是上面第 3 条藏了很久的原因。

> **成本提示**：本仓库是 public，Actions 对公开仓库的 standard runner 免费、不计额度，
> 加 required check 不产生额外费用。它改变的是流程 —— **以后所有 PR 都必须等 `pytest` 绿了
> 才能合并**（已配 bypass，不会卡住版本 bump）。

#### ⚠️ 副作用：auto-merge 合并后不触发任何工作流

启用 auto-merge 后发现一个**必须知道的代价**：**自动合并产生的 commit 不派发任何事件**，
`push` 与 `pull_request: closed` 都不派发，于是依赖它们的 `auto-bump-version`、
`test`、`publish-*` 全部不跑 —— 版本号不 bump、不发版。

**受控实验证据**（同仓库内对照，排除了偶发）：

| PR | 合并方式 | `merged_by` | 合并后触发的 run |
|---|---|---|---|
| #386 | 手动 `gh pr merge` | `jsongo` | ✅ 正常（3 个 check suite） |
| #388 | auto-merge（workflow 的 `GITHUB_TOKEN` 开启） | `github-actions[bot]` | ❌ 0 |
| #390 | auto-merge（同上） | `github-actions[bot]` | ❌ 0 |
| #391 | 手动合并（对照组） | `jsongo` | ✅ 探针正常触发 |
| #392 | auto-merge（**用户 token** 开启，`enabled_by=jsongo`） | 未合并 | — |

用临时探针 workflow 挂 `pull_request: [closed]` 验证：#391（手动）触发、#390（自动）不触发 ——
**探针本身有效**，差异确实来自合并方式。原因与 `auto-bump-version.yml` 顶部 PAT 那条限制同源：
bot 身份（`GITHUB_TOKEN` / `github-actions[bot]`）造成的合并事件不再派发新 workflow run（防递归）。

**影响与应对**：代码**本身已正确合入 main**，只是版本号与发版链要手动补。两种补法：

- 推一个**真实文件改动**（空提交无效 —— `auto-bump-version` 有 `paths-ignore`，无文件变更故不匹配）
- 或 `workflow_dispatch` 手动重跑 `auto-bump-version.yml`

**结论：净收益为负，已关闭。** auto-merge 省的是「等 CI 绿了再点合并」这一次点击，
代价是每次合并都要手动补触发发版链。**除非 GitHub 侧解除该派发限制，否则不要再打开它。**

关闭方式（随时可逆）：

```bash
gh workflow disable auto-merge.yml      # 关闭；enable 可恢复
```

**关掉 auto-merge ≠ 回退全部改动**，两件事要分开看：

| 配置 | 状态 | 为什么 |
|---|---|---|
| ruleset required check `pytest` | ✅ **保留** | 保证「CI 不绿不能合并」，零成本、有实际价值 |
| ruleset bypass `OrganizationAdmin` | ✅ **保留** | 让 `auto-bump-version` 的直推不被挡（见上） |
| `auto-merge.yml` workflow | ❌ **已关闭** | 自动合并有上述副作用，得不偿失 |

手动合并（`gh pr merge` / 网页点按钮）产生的 commit 事件正常，发版链完整 —— 这是当前的正常流程。

</details>

<details>
<summary>会话性能与静态产物故障（历史样本，不是当前性能指标）</summary>

4. **消息按页加载，首屏只取最近一页**。前三条治的是「单条消息过大」，但长会话的
   **条数**本身也是瓶颈：最大会话 953 条、11MB，全量返回要 1.6s。`SessionStore.load()`
   支持 `limit` / `before` 分页，`GET /sessions/{id}` 透传这两个参数并额外返回
   `has_more` / `oldest_id`：

   - 不传参数 = 全量返回，`has_more` 恒为 `False`（兼容旧前端）
   - `limit`：取最近 N 条（**返回仍是时间正序**，前端不做反转）
   - `before`：只取 `id < before` 的消息；前端把上一页的 `oldest_id` 原样传回来。
     `limit` 与 `before` 各自独立可选，**只传 `before` 合法**（= 取全部更早消息，
     落库层用 SQLite 的 `LIMIT -1` 表示不限；不要对 `None` 直接 `int()`，会 500）
   - `has_more`：还有更早的消息可加载；`oldest_id` 取自**返回集**（只含 user/assistant），
     否则游标会指向一条前端看不见的 tool 消息

   前端每页 30 条（`MESSAGE_PAGE_SIZE`），实测最大会话首屏从 1602ms/9.06MB
   降到 10ms/304KB（162×）。**不要把这个 `limit` 拿掉**换回全量。

   ⚠️ **流式与分页的交互**（`use-chat-stream.ts`）：流式结束/断线重连后会拉一次最新状态，
   这里必须用 `replaceTailKeepOlder(prev, page)` 而不是 `setMessages(page)` —— 否则用户
   上滚翻出来的更早几页会被这一页冲掉，体感是「刚翻上去的历史突然没了」。
   同时占位 assistant 消息要用 `makeTempId()` 拿临时 id（`tmp:` 前缀），落库后再提升为
   真实数字 id；一切「发请求 / 以 id 为主键写状态」的地方（读过程记录、标注、删除、续跑、
   `ToolTimeline` 的原始参数/结果）都要先过 `isPersistedId()`，临时 id 发出去后端会当非法参数。
   这些规则收在 `packages/shared/src/chat/history.ts`，两端共用、有单测。

   ⚠️ **同一个消息列表只能有一个写入者**。流式收尾、重连、会话加载、3s 静默刷新
   （`handleRefreshSession`）都会替换同一个 `messages`，各自按内容对账时，占位气泡和
   后端那条**还没定稿的空进度行**是同一个 `assistant\u0000` key，会互相顶掉 —— 结果是
   同一条回复渲染成两个气泡（刷新即恢复）。所以：

   - `streamResume` 的**传输层错误要抛出**，不能吞成 `null`：`null` 的语义是「后端明确
     没有活跃 run」，吞掉网络错误会让调用方同时走收尾分支和继续等流，两条路径交错写。
   - 收尾用 `settleFromFreshPage(prev, page)`：先 `replaceTailKeepOlder`，再按 id 核对，
     `tmp:` 占位气泡**不参与内容对账**、无条件丢弃，page 里那条定稿行若被挤掉则补回来。
   - 会话加载/续接期间用 `sessionLoadRef` 标记独占：`handleRefreshSession` 见到这个标记
     直接跳过本次刷新（`streaming` 在加载前半程还是 false，挡不住）。

前端侧：Web 与桌面端都用 SWR 策略读会话——先渲染本地缓存（Web 走 IndexedDB
`web/lib/session-db.ts`，桌面端走 localStorage），再后台拉网络结果覆盖。缓存是**体验补偿**，
不能替代上面的体积治理；只写缓存不约束体积，等于把网络开销换成等量的本地 IO 开销。

⚠️ 分页结果**只合并进已有缓存，绝不覆盖**（`mergeSessionPageIntoCache` →
`mergeOlderMessagesIntoCache`）：缓存的是「整个会话」的语义，而分页只有最近 30 条——
直接 `writeSessionDetail` / `writeSessionCache` 会把全量缓存降级成残页，**离线打开长会话
就只剩 30 条，更早历史永久不可达**（上滚走网络请求，离线必然失败）。首屏与
`handleRefreshSession` 这两条走 `fetchSessionPage` 的路径都要遵守。规则：

- 没有全量缓存 → 什么都不写（宁可离线无缓存，也不要一份残缺缓存）
- 按 id 合并，新页优先（覆盖流式期间写入的中间态）
- 只保留 id ≥ 缓存原本最旧 id 的部分，不把覆盖范围向更早方向偷偷扩张（否则会造出
  「以为覆盖 1..N、中间却是空洞」的假完整缓存）

纯函数收在 `packages/shared/src/chat/history.ts`，两端共用、有单测（含变异测试）。
`fetchSession` 的全量路径照旧覆盖写——它是权威的全量数据。

另：侧边栏的取数 effect 以「所在区块」而不是完整 `pathname` 作依赖，避免 `/chat/[id]`
之间切换时把会话列表/定时任务重新拉一遍。

### 静态产物必须跟代码一起更新（踩过）

`ethan serve` 挂的是 `ethan/web_dist/` 这棵前端产物，而它在 `.gitignore` 里、**不随代码走**。
所以「代码已合并新前端，产物还是几周前的」是常态，而后果往往不是样式旧了，是功能性故障：

> 2026-11-16 真实故障：#448 把 `/chat/[id]` 与 `/chat` 合并成 `[[...id]]`，正是因为静态导出下
> `/chat/<真实id>` 没有预生成产物。服务挂的仍是合并前产物（只有 `chat/index.html`、
> `chat/new/index.html`、`chat/__placeholder__/index.html`），访问 `/chat/s_2026xxx`
> 落不到任何产物 → ChatView 拿不到 id → 消息区永远 "Start a conversation"。
> 所有会话都白屏，但后端 API 200、返回完整消息、前端不报任何异常。

**排查这类问题先看产物时间戳**：`stat -f "%Sm" ethan/web_dist/index.html` 对比
`git log -1 -- web/`。若产物更旧，先重建再谈其它。

重建与部署（`dev.sh` 里也是这三步）：

```bash
pnpm build:web
rm -rf ethan/web_dist && cp -r web/out ethan/web_dist
# 重启服务（静态目录在启动时 mount，热替换不会生效）
```

自 2026-11-16 起 `ethan/interface/api.py` 启动时会跑一次
`web_dist_check.warn_if_stale()`：产物比 `web/` 源码旧就打 WARNING 并给出修复命令
（只警告、不阻塞启动；`ETHAN_SKIP_WEB_DIST_CHECK=1` 可关）。注意它按 **mtime** 判断，
所以 `git pull` 后即使没改前端也会提示——那正是需要的语义（pull 后本来就该重建）。


</details>

<details>
<summary>移动端既往实现与故障记录（不是本次移动端验收）</summary>

## 移动端 App（`app/android`、`app/ios`）

### 断线恢复（不要往回退）

移动端与 Web/Desktop 的关键差异：**进程会被系统挂起**（息屏、切后台一段时间后被冻结、
socket 被回收），而且挂起/恢复都**收不到任何断线回调**。Web 端不存在这个问题——
它的标签页一直在跑事件循环，断了会立刻抛错。所以移动端不能只依赖「流抛异常了才处理」，
必须**主动探活**。

两条恢复路径（Android `ChatViewModel` / iOS `_ChatScreenState` 各实现一份，语义一致）：

1. **流断了但服务端活着**（生成进行中）：`GET /chat/{id}/stream` 是幂等的「从头回放」，
   所以在**同一条流内**按 1s/2s/4s… 封顶 30s 退避重连，最多 4 次；全失败才把错误交给
   上层，由上层再走它自己的退避。`POST /chat` **刻意不做自动重连**——它不幂等，
   响应丢失时重发会开出第二轮生成（重复回复 / 工具重复执行 / token 重复计费）。
2. **服务端不可达**：挂起期间流是「静默死掉」的，客户端手里那个 `isStreaming = true`
   是**陈旧状态**，没有任何回调会清它。判据是**进程级回到前台**（Android
   `ProcessLifecycleOwner` 的 `ON_START`，iOS `AppLifecycleState.resumed`）：
   先 `GET /health` 探活，通了才 `resumeStream` 接回那轮生成 —— 直接 resume 会在服务端
   不可达时反复失败且界面没有任何「离线」表达，表现就是「放一会儿自己变离线、且不会自己回来」。
   探活另有 5s 去抖（切前台是高频动作，真断线不会在 5s 内自愈）。
   探活失败则进入 `Offline` 态并起一个**后台探活循环**（同样退避封顶 30s，
   **不设最大次数**：等的是「用户走出地库」这类恢复时间不可知的外因，放弃重试等于
   逼用户手动操作一次），恢复后自动清掉离线态。

**界面契约**：`Offline`（服务端不可达）与 `Disconnected`（run 断了但服务端活着）是
**两个不同的状态**，给不同的文案和动作——前者不提供「重连」按钮（网络没通，点了没用，
自动循环在跑），后者提供（服务端那边 run 可能还在，接回去能继续看输出）。两者不可合并。

iOS 侧**没有 CI 覆盖**（`.github/workflows/test.yml` 不碰 `app/ios`，`android.yml` 只触发
`app/android/**`），android 侧由 `android.yml` 跑 lint/test/assemble。
因为这条盲区，`app/ios/lib/data/api_client.dart` 里曾同时存在两个同名 `health()`
（旧的无返回值版 + PR #381 新加的 `Future<bool>` 版）—— Dart 不允许同类重名，整个 iOS 端
**从那个 PR 起就编不过**，只是没人跑 `flutter analyze` 所以一直没暴露。改动 iOS 时至少跑一次
`flutter analyze`（error 级别必须为零），别只看 `flutter test`。

### 会话未读红点（不要往回退）

侧边栏 / 抽屉里的会话红点，三端共用**服务端水位**这一个判据：

```
未读 = updated_at > last_read_at
```

`last_read_at` 由 `sessions` 表维护（`SessionStore.mark_read()` 原子 UPDATE，幂等），
`GET /sessions`、`GET /sessions/pinned`、`GET /poll` 都会回；清除走
`POST /sessions/{id}/read`。前端判定分别落在 `packages/shared/src/lib/unread.ts`（Web/Desktop）
与 `SessionUnreadTracker`（Android，`app/android/shared/.../viewmodel/`）。

**别再退回「客户端比较两次轮询的 updatedAt」那种启发式**（Android 旧实现就是这样，
用户报的「点进会话红点不清除、要点好几次才消失」即源于此）：它只能看到客户端快照，
消息刚好在点击前到达时水位推不上去，下一次轮询红点就回弹；而且「抽屉吃未过滤全量列表、
主列表被 hide_* 过滤」时，抽屉独有的会话（定时/心跳/后台、掉出前 50 条）水位更是永远推不动。

三条约束：

1. **正在查看的会话永不亮红点**，且进入即已读——Android 由 `EthanApp` 监听导航栈调用
   `setActiveSession()` 统一挂钩（覆盖抽屉 / 全部对话页 / 定时 / 后台 / 深链；只认 Chat 目的地，
   PPT 预览与标注页虽带 `sessionId` 路径参数但不算在读对话）。别把钩子放进 Chat 页内部：
   Compose Navigation 要等转场动画结束才销毁上一页，上一页的 `onDispose` 会把刚设好的 active 清掉。
2. **本地乐观水位只增不减、不退休**：点开时先把水位推到已知的 `updated_at`（不等 `/read` 回执），
   之后不再删。`/poll` 的响应会乱序（一次在飞、一次刚发起），较新的先落地、较旧的后落地时
   带的是 `/read` 之前的水位——一旦提前删掉乐观水位，红点就会被重新点亮。代价只是「每个打开过的
   会话一个 Long」，跟 VM 生命周期（进程内）走。回执慢/丢包时红点也不会闪回来；同时轮询发现
   「正在查看但服务端仍标未读」会补一次 `/read` 上报（不让 Web/桌面端继续亮着）。
3. **旧后端兼容**：不返回 `last_read_at`（JSON 里缺字段 → `null`）时按「已读」兜底，
   不能默认成 0，否则升级后满屏假红点。注意区分「`null` = 后端不支持」与「`0` = 明确没读过」。

iOS（Flutter，`app/ios`）目前**没有**会话列表红点，只有聊天页内「新消息 N」气泡
（滚动位置相关，与未读水位无关），所以这条修复只影响 Android。

### 会话页：生成中反馈与右上角动作

**切入「正在生成中」的会话必须立即呈现进行中状态并接流**（Android `ChatViewModel.loadInitial`
的 `active_run` 分支）：

- 服务端 `GET /sessions/{id}` 回 `active_run`（producer 未结束），`GET /poll` 回
  `active_sessions`（活跃会话 id 列表）。Android 的 `SessionDetail.activeRun` /
  `PollData.activeSessions` / `Message.status` 三个字段解析缺一不可——旧实现根本没解析
  这些字段，切进生成中的会话时界面静得像什么都没发生（无 loading、无过程输出、
  看不出还在跑），这是「active_run 状态展示」任务里漏掉的最后一块。
- `loadInitial` 拿到**网络刷新**的详情后若 `active_run=true`，立即
  `resumeStreamIfNeeded(force = false)`：`resumeStream` 自带幂等闸门（isStreaming/isResuming），
  重复触发无害。**只在网络那份触发，缓存快照不触发**——缓存里的 active_run 是上次退出
  页面时的旧值，接上去多半接到一条 204 空流。旧后端缺字段 → false（按无活跃 run 兜底）。
- 接流走的是既有的 `GET /chat/{id}/stream`（**从头回放 + 实时推送**）：过程输出（工具步骤、
  正文增量）由 `collectSseStream` 的回放甄别（`appendContent` 取较长者）原样复用，
  不需要为「切进生成中的会话」另写一套解析。历史快照里 `status=running`（进度占位行）
  的半截 assistant 消息在 UI 上保留 `isStreaming`（打字点动画），流接上后由既有收敛逻辑
  覆写。状态词汇表与服务端一致：`running | completed | interrupted | stopped`。
- 会话列表的「生成中」指示器由 `/poll` 的 `active_sessions` 驱动（Android `SessionsViewModel`
  的 `activeSessionIds` + `SessionCard` 转圈，对齐桌面端 Sidebar 的做法），run 结束后
  下一轮轮询自动消失，不需要前端做额外的收敛。

三端（Web `message-bubble.tsx` / Android `TypingDots` / iOS `TypingDots`）用同一套语义：
**生成中用三个错峰呼吸的点**，而不是转圈。转圈读作「这个控件在忙 / 加载失败」，
三点才读作「对方正在打字」。Android 在气泡角色名行尾 + 「思考中…」前各放一处，
iOS 把它嵌进「生成中」状态胶囊里（工具步骤运行中同样带点），回复结束随 `isStreaming` 一起消失。

会话页右上角两个动作，与桌面端 `chat-header` 对齐：

| 动作 | 行为 | 为什么这么做 |
|------|------|--------------|
| 重新拉取会话最新内容 | 绕过 SWR 缓存重取 `GET /sessions/{id}`，就地替换消息列表；拉取中按钮转圈，失败弹 Snackbar | 不走进页面那条 `loadInitial`：那会重置草稿/模型/开屏 loading 并重新订阅 cached flow |
| 复制会话链接 | 把 `${origin}/chat/{id}/` 写入剪贴板并轻提示「已复制会话链接」 | 用 **origin** 而不是 apiBase —— `/api` 是给客户端调的，人打开只会拿到 JSON |

两条约束：

1. **链接为空就不显示复制入口**（新会话还没建出来）。Android/iOS 各自的纯函数
   （`ServerUrlUtils.toSessionWebUrl` / `ApiConfig.sessionWebUrl`）都返回可空值，
   并都有单测覆盖；两边算法必须保持一致。
2. **生成中禁用「重新拉取」**（置灰而不是隐藏，按钮留在原位）。本地气泡是**按索引**
   覆写消息列表的（`collectSseStream(assistantIndex)`），刷新会把列表换成服务端版本，
   索引一旦错位，正在生成的那条就被写到别的消息上。生成中想看最新内容，SSE 本身就在推。

右上角空间：Android 标题保持 `weight(1f, fill = false)` + 单行省略，两个图标按钮排在
连接状态徽章**之前**（徽章只在离线/重连中出现，不该把常驻按钮的位置推来推去）；
iOS 标题同样加了 `maxLines: 1 + ellipsis`，否则长标题会折行把三个动作挤出去。

### 气泡与头像

- **移动端隐藏头像**：头像在窄屏上吃掉 36dp（30dp 圆 + 6dp 间距）横向空间，正文被挤
  得只剩一半。去掉头像必须**同时去掉它占的宽度**（不留占位 `Spacer`），否则只是把头像
  变成一块空白。
- **识别职责转交颜色 + 角色名**：隐藏头像后不能只靠颜色区分（对色盲用户是净损失）。
  每种角色同时有：低透明度彩色底 + 左侧 3dp 实色色条 + 文字角色名。
  色值全部从设计系统的角色色派生，不写死十六进制 —— Android 走
  `MaterialTheme.colorScheme`（`app/android/app/src/main/kotlin/com/ethan/agent/ui/theme/BubblePalette.kt`），
  iOS 走 `ColorScheme`（`app/ios/lib/role_palette.dart`）；分类用两端同语义的
  `MessageRoleKind`（user / assistant / tool / system，未知 role 落到 assistant 以扛脏数据）。
- **桌面端不受影响**：桌面端仍走 Web 那套「头像 + 单色气泡」。
- 气泡折叠阈值（Android `messageCollapseState` 的 `contentWidthDp`）与气泡内可用宽度
  绑定，隐藏头像后**宽度变宽**，该常量需与布局同步调整，否则会系统性高估行数、把没超屏的
  消息也折起来。

### 会话列表分页与刷新反馈（iOS）

`GET /sessions` 自带 `limit` / `offset` / `total`，iOS 端（`app/ios/lib/screens/sessions_screen.dart`）
按它做「上滑加载更多」：

- **触底 buffer**：距列表底部不足 400px 才触发下一页（`_loadMoreBuffer`），滚动中途的
  轻微惯性滑动不会误触发。
- **footer 三态**：加载中 spinner（「加载中…」）→ 到底（「没有更多了」）→ 失败
  （「加载更多失败 + 重试」）。加载失败**绝不动已有列表**，重试入口在 footer 上。
- **hasMore 判定**：`total` 已知用「已取条数 < total」；`total` 缺失退回「本页取满
  即还有下一页」（`totalKnown` + `pageFilled`）。别用 `offset + 本页条数` 冒充 total——
  那会让 hasMore 恒真、一次接一次空转。
- **单飞与代币**：刷新（`_refreshing`）与加载更多（`_loadingMore`）互斥；显式动作
  （搜索提交 / 手动刷新 / 错误重试）走 `load(resetPage: true)`，会自增 `_loadMoreToken`
  作废在飞的追加，防止旧分页带着旧关键词覆盖新列表。追加前按 session id 去重。

**别往回退**：`RefreshIndicator.onRefresh` 必须返回真实等待的 future（返回立刻完成的
空 future，指示器会一闪而过，用户以为没触发）；空列表也要包一层可滚动的 ListView
（`AlwaysScrollableScrollPhysics`），否则内容不满一屏时物理上拉不动、下拉刷新失效。

`EthanRepository`（`app/ios/lib/data/ethan_repository.dart`）的缓存有 30s TTL
（`staleAfter`）：过期后的命中立即返回旧值并后台重校验，`refresh()` 落地后通过
`watch()`/`unwatch()` 通知订阅页面重读。**后台刷新的结果必须通知界面**——只写缓存不
通知，表现就是「请求早发了、界面过很久才突然变新」（本仓库修过的真实回归）。


</details>

<details>
<summary>冷启动优化（历史测量，不是当前速度承诺）</summary>

## 启动速度优化

延迟导入重量级模块（`anthropic`、`openai` 只在实际发起对话时加载），加上 `uv` 的依赖缓存，`ethan` 命令冷启动到第一次响应已降至约 0.16s（相比优化前的 7.6s）。

`ethan serve` 同样避免在模块加载阶段触发重型 import。飞书 SDK `lark_oapi` 因加载大量业务域 model 包（acs/corehr/hire/calendar/…）单次 import 约 40s，若在 `api.py` 模块级挂 `webhook.py` 的 webhook 路由会直接卡死冷启动。对策：

- `api.py` 不 `include_router` 任何 lark 路由；飞书接入走 `events.py` 的 WebSocket 子进程模式，在 lifespan 里启动。
- `send.py` / `stream.py` 里所有 `lark_oapi` 都是**函数内 lazy import**（首次用到才加载），模块级 import 不触发。
- `api.py` 用 `importlib.util.find_spec("lark_oapi")` 轻量探测是否安装，不触发完整 import。

这样 `from ethan.interface.api import app` 约 1.6s，`ethan serve restart` 端口探测在 15s 内通过，不再误报「端口未就绪」。

</details>
