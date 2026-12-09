# Interface 层设计文档

## 概述

Ethan 提供多种交互方式，适应不同场景：

| 模式 | 入口 | 适用场景 |
|------|------|---------|
| 桌面端 | `Ethan Agent.app` / `Ethan Agent.exe` | 原生桌面应用，独立窗口，内嵌 Web UI |
| CLI | `ethan` | 日常对话，快速启动 |
| 单轮 | `ethan -p "..."` | 脚本集成，一问一答 |
| HTTP API | `ethan serve` | Web UI 对接，远程调用 |
| Web UI | `http://localhost:3000` | 浏览器访问，多页面管理 |
| 飞书 Bot | `lark-cli event consume` | 手机/飞书消息接入，无需公网 IP |

---

## 飞书执行卡片

事件接收沿用 lark-cli，消息发送沿用 SDK。执行操作使用原生折叠卡片，计划按当前会话隔离，底部状态/耗时持续刷新；答案接入 CardKit 流式文本，失败回退普通卡片。取消/异常会结束刷新，完整过程只存 tool_steps。详见 [飞书执行进度与流式答案](lark-progress-cards.md)。

## 飞书事件总线生命周期

服务启动时，在启动各事件消费者之前执行 `lark-cli event stop --app-id <当前应用> --json`，清理遗留的闲置总线。服务停止时先等待自己的消费者退出，再清理该应用的闲置总线。因此 `ethan server restart` 与正常开机后服务启动都会经过这一流程。

不使用 `--force` 或 `--all`：其他程序正在消费时 CLI 会拒绝停止，保留共享总线并记录日志，不影响其他应用。开发测试 `ETHAN_NO_WATCHDOG=1` 跳过总线清理。电脑断网、平台未投递等问题不保证由此解决；异常退出遗留的外部消费者也不会被强杀。

## 桌面端（`desktop/`）

### 技术栈

- **Tauri 2** —— Rust + WebView 的轻量桌面框架，比 Electron 体积小一个数量级
- **React 19 + Vite**（与 Web UI 共享组件，但用 Vite 而非 Next.js，因为桌面端不需要 SSR）
- **Rust 后端**（`src-tauri/src/lib.rs`）：窗口管理、文件系统访问、shell 调用等原生能力

### 与 Web UI 的关系

桌面端**复用 Web UI 的全部页面和组件**（chat / memory / knowledge / schedule / skills / sessions / settings / channels），但通过 Tauri 的 WebView 加载而非浏览器。区别：

| 维度 | Web UI | 桌面端 |
|------|--------|--------|
| 容器 | 浏览器 | Tauri WebView（系统原生） |
| 构建 | Next.js 16 App Router | Vite + React 19 |
| 后端 | `ethan serve`（FastAPI） | 内嵌后端或外接 `ethan serve` |
| 窗口 | 浏览器标签 | 独立窗口，应用图标，标题栏 |
| 启动 | 浏览器输入 URL | 双击应用图标 |
| 自动启动 | 需配置 launchd | 系统登录项 |

### 路由

桌面端用 `react-router-dom` 的 `HashRouter`（Tauri WebView 里没有服务端路由），路由表在
`desktop/src/App.tsx`，与 Web 的路径一一对应（`/chat`、`/chat/:sessionId`、`/memory`、
`/knowledge`、`/documents`、`/schedule`、`/skills`、`/sessions`、`/settings`、`/channels`、`/logs`、`/docs`）。

| 路径 | 功能 |
|------|------|
| `/chat` | 新建对话（默认落地页） |
| `/chat/new` | 「开一个新会话」的虚拟路由，把字面量 `"new"` 映射成空会话（`initialSessionId=undefined`），对齐 Web 的 `chat/[id]` 里 `id !== "new"` 的写法 |
| `/chat/:sessionId` | 指定会话的对话界面 |

⚠️ **不要用 `window.history.replaceState` 改 URL**。`HashRouter` 的 history 是内部维护的，
`replaceState` 只改浏览器地址栏、不触发 router 更新，会让 router 内部 location 与真实 URL
失步。典型症状：在新会话首次发送时懒创建 session 后 `replaceState` 改 URL，之后点「+」执行
`navigate("/chat")`，router 认为自己已经在 `/chat` → 导航成为空操作，界面无响应。
需要「替换当前历史项」的语义时用 `navigate(path, { replace: true })`（等价于 replaceState，
但 router 状态同步）。同理，**开新会话必须导航到 `/chat/new` 而不是 `/chat`**——只有前者在
「已经在一个会话里」时仍是一次真实跳转。

### 构建产物

| 平台 | 文件 | 说明 |
|------|------|------|
| macOS Apple Silicon | `Ethan.Agent_<ver>_aarch64.dmg` | M1/M2/M3/M4 |
| macOS Intel | `Ethan.Agent_<ver>_x64.dmg` | Intel Mac |
| Windows | `Ethan.Agent_<ver>_x64-setup.exe` / `.msi` | Windows 10/11 x64 |

CI 通过 `publish-desktop.yml` 在打 `v*` tag 时自动构建并上传到 GitHub Release。

### 应用内自动更新

桌面端用 Tauri updater 插件做半静默更新：endpoint 是 GitHub Release 上的 `latest.json`（Pages 镜像 `llm011.github.io/ethan-agent/latest.json` 兜底），发现新版本后后台下载、提示重启安装。

**下载地址必须是 CDN 直链**（`github.com/.../releases/download/<tag>/<filename>`）。tauri-action 默认生成的 `latest.json` 里是 GitHub **API** 地址（`api.github.com/.../releases/assets/<id>`），未认证限流 60 次/小时/IP 且对网络环境敏感，updater 下载安装包时会拿到 `403 Forbidden`（现象：设置页「手动检查更新」报 Download request failed with status 403）。`publish-desktop.yml` 的 `fix-updater-json` job 会在每次发布后自动反查 asset id→文件名映射、改写为直链并回传 release；如发现历史版本仍有 403，可 `workflow_dispatch` 手动触发该 workflow 修复指定 tag。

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

### macOS 未签名提示

桌面端目前未做 Apple Developer 签名公证，首次打开会被 Gatekeeper 拦截提示"已损坏"。这是误导文案，需执行：

```bash
xattr -dr com.apple.quarantine "/Applications/Ethan Agent.app"
```

详见 [安装指南](./installation.md#macos-首次打开)。

### 配置目录

桌面端与 CLI / Docker 共用 `~/.ethan/` 目录，配置互通。首次启动自动初始化，进入 Onboarding 流程。

### 本地开发

```bash
cd desktop
pnpm install
pnpm tauri dev    # 开发模式（热重载）
pnpm tauri build  # 产出 dmg/exe
```

需要预装 Rust（stable）、Node.js 20+、pnpm。

---

## REPL 模式（`ethan/interface/repl/`）

### 设计思路

参考 Hermes Agent 和 Claude Code 的 CLI 体验：
- **prompt_toolkit** 处理输入（正确支持中文宽字符编辑）
- **Rich** 渲染输出（Markdown、表格、spinner）
- **bottom_toolbar** 固定在终端底部显示状态

### 界面结构

```
（界面结构示意，详见下图）
```

### 状态栏信息

| 字段 | 含义 |
|------|------|
| ⚡ model | 当前使用的模型 |
| ~/path | 工作目录（~ 替换 home，超长截断） |
| ↑N ↓M | 输入/输出 token 累计 |
| ⚡N | 缓存命中 token（如有） |

### 斜杠命令

在 CLI 内输入以 `/` 开头的命令：

| 命令 | 功能 |
|------|------|
| `/sessions` | 列出最近会话 |
| `/resume ID` | 恢复指定会话（支持短 ID 尾部匹配） |
| `/new` | 新建会话（沿用当前对话模式） |
| `/model [ID]` | 查看或切换模型 |
| `/mode [名称]` | 查看或切换对话模式（如 `/mode 法律`；不带参数或 `/mode default` 切回默认）。名称无法识别时保持当前模式不变 |
| `/help` | 显示帮助 |

> `/mode` 在 CLI（REPL）和消息渠道（飞书等）通用。模式持久化在 `sessions.mode`，`/resume` 恢复会话或切会话时自动同步到 `Agent._mode`，并经 `resolve_mode().key` 参与 Skill 的 `modes` 过滤。垂类技能（如「法律专家模式」的 `legal-assistant`）只在对应模式生效。模式注册表见 [modes.py](../ethan/core/modes.py)。

### Session 集成

每次 CLI 启动自动创建 Session，消息实时写入 SQLite。
退出后可用 `ethan -r last` 恢复。

### 记忆集成

CLI 内部维护 `WorkingMemory` 实例：
- 每轮对话后调用 `memory.add_turn()`
- 热区满后检查是否需要压缩
- 发送给 LLM 的 context 由 `memory.build_context()` 构建

---

## Web UI（`web/`）

### 技术栈

- **Next.js 16**，App Router，React 19
- 使用 `(protected)` 路由组做统一鉴权，所有页面共享同一 layout shell

### 路由结构

| 路径 | 功能 |
|------|------|
| `/chat` | 新建对话（默认落地页） |
| `/chat/[[...id]]` | 可选 catch-all：`/chat`、`/chat/new`、`/chat/<id>` 命中**同一个组件实例**，指定会话时加载其消息、支持流式输出和工具调用可视化，消息气泡显示 TTFT 耗时。不用 `[id]` 独立路由是因为两者属不同路由段，新建会话后 `replace` 会卸载重建整棵树（白屏闪一下），且静态导出下 `/chat/<真实id>` 没有预生成产物 |
| `/memory` | 结构化记忆，七个 Tab：个人信息 / 偏好 / 方法论 / 正在做的事 / 决定与约定 / 苏念记忆 / 每日摘要。每条记忆可编辑/遗忘，展示来源、状态、scope、更新时间；苏念记忆仅在显式选择该 Tab 时加载（独立 domain） |
| `/knowledge` | 知识库管理（查询、上传、删除文档） |
| `/documents` | 文档库：Agent 产出的文档（md/txt/html/csv 等）按主题目录成树展示，可搜索、收藏、删除；点击复用侧栏预览，可放大到整宽阅读；带来源对话的文档可一键跳回产生它的那条消息 |
| `/schedule` | 定时任务列表，支持暂停/恢复/删除/重命名 |
| `/skills` | Skill 列表及内容预览 |
| `/sessions` | 历史会话列表，支持按标题搜索 |
| `/settings` | 配置项：代理、max_tokens、max_tool_iterations、fast-path 关键词、心跳配置、System Prompt 预览；「数据管理」Tab 支持旧会话归档（备份 + 从主库移除） |
| `/channels` | 渠道管理：查看/编辑已配置的通知渠道 |

### 与后端通信

- 所有数据请求走 `ethan serve` 暴露的 FastAPI（默认 `http://localhost:8900`）
- 流式回复使用 SSE（`/chat` 端点 `stream: true`）
- 工具调用过程通过 SSE 事件分块推送，前端实时渲染调用详情
- 生成与连接解耦：一次生成是一个后台 `ChatRun`（`ethan/core/run_manager.py`），SSE 响应只是订阅者。刷新页面断开连接不会中断生成——producer 照常跑完并入库。前端加载会话时若 `active_run` 为真，调 `GET /chat/{id}/stream` 重连。每条事件带 `id:`（内部 `event_id`，不复用工具 `id`）；请求可带 `Last-Event-ID` 只回放之后的事件，并可带 `run_id` 绑定具体一轮。正数游标必须同时带 `run_id`（否则 400）；旧 run 的游标遇到同会话新 run 返回 409，前端据此拉取落库结果而不续接新任务。活跃 run 还按用户校验归属，另一个用户不能顶替或停止它。
- watchdog 只诊断静默与异常退出：运行中的 producer 即使长时间没有新 SSE 事件，也不会被看门狗自动取消。工具、模型传输、外部内核、交互等待各自承担 timeout；只有 task 已结束却没 `finish()` 才补错误并清理 `running`。用户停止写 `stopped`；系统取消写 `interrupted + error`，不伪装成用户停止。
- 空闲会话自动刷新：一条会话已跑完、但别处（定时任务 / 另一个窗口 / CLI / 渠道）又追加了一轮时，本窗口没有 SSE 流、也不会有人手动切会话，内容本会一直停在旧样子。为此前端 `useLiveSessions`（`{web,desktop}/…/chat/use-live-sessions.ts`，两端同源）每 3s 拉一次 `/poll`，比对 `sessions[].updated_at` 相对上一轮是否前进（`collectChangedSessions`），前进则广播 `idle-refresh`，`ChatView` 若当前会话在其中就拉一页尾部核对。判据只用 `updated_at`——`/poll` 的 `active_sessions` 在 producer 落库瞬间就翻掉，实测只有毫秒级窗口为真，3s 轮询抓不到。为此后端 `RunManager.create()` 在**每轮开始**也 `touch` 一次 `updated_at`（原先只有结束时推），否则「刚开始」与「已结束」对客户端是同一个观测，长的一轮跑完前界面不知道有事在发生

### 打开会话的性能（不要往回退）

点开会话卡顿的根因是**单条会话响应体过大**，不是前端渲染慢。三条约束必须保持：

1. **图片卡片只存路径，不存 base64**。`file_read` 读图后走 `ethan/core/assets.py` 的 `save_image()`
   落到 `~/.ethan/assets/images/<session_id>/`，卡片 `url` 写相对路径 `assets/images/...`，
   且 **`local_path` 必须留空**（`file_read` 与 `_migrate_inline_image_cards` 两条产出路径都要遵守）。
   仓库历史上曾把整张 base64 内联进卡片，单条消息可达数 MB，落库后每次打开会话都要
   全量传输 + `JSON.parse`。落盘失败时降级为内联 base64，保证不丢图。

   ⚠️ **消费端契约**：相对路径的卡片 `url` 必须经 `assetUrl()` 拼成 `/api/assets/images/...`
   才能访问——前端 `image-gallery.tsx` 的 `getImageSrc()` 负责这件事（Web + 桌面端两份都要同步）。
   若把本机绝对路径写进 `card.local_path`，`getImageSrc()` 会走 `/api/images/<basename>`
   分支（那是 `image_search` 下载图专用端点，强制 `img_` 前缀），结果 HTTP 400 破图。
2. **`tool_steps` 不重复挂重卡片**。同一张图片卡片曾被同时写进 `messages.cards` 和
   `tool_steps`（`ethan/core/stream_collector.py`），一份数据存两遍。现在带内联图片数据的
   卡片只进消息级 `cards`（前端从那里渲染），step 只保留轻量卡片。
   `_card_has_inline_image()` 是判据。
3. **存量数据靠启动迁移收敛**。`SessionStore._migrate_inline_image_cards()` 在 `init()`
   时把历史内联 base64 卡片落盘为资产路径，幂等（只扫 `LENGTH(cards) > 2048` 或
   `LENGTH(tool_steps) > 8192` 的行，转换后不再匹配，重启跳过）。解析/落盘失败一律保留原值。

### 对话分享

Web/Desktop 分享弹窗受窗口宽度约束并在两侧留白，默认「自适应」随预览区域换行。紧凑/标准/宽/超宽档位也不超过可用宽度；窄屏消息选择列表移到预览上方。

编辑采用共享的可视化 Markdown 编辑器，标题、粗体、列表、链接、代码和表格可直接编辑，并提供撤销。编辑仅修改本次分享副本，不写回原始聊天；完成编辑后才可生成图片。修改正文、选中消息、宽度或显示选项会使旧图片失效，需要重新生成。

取消「显示角色与时间」同时隐藏角色、时间和底部 Ethan 署名；「显示模型与耗时」独立控制统计。导出不包含编辑按钮。

「生成图片」只生成预览，不自动保存到磁盘。桌面点击「保存图片」成功后显示真实完整路径，并可点击「在文件夹中显示」直接定位，不要求用户猜测「图片/Ethan」目录；Web 下载位置由浏览器决定。

桌面端通过 `copy_share_image` 原生命令复制 PNG，不依赖 WebView 的图片剪贴板权限，需更新桌面安装包才生效。Web 端在点击时同步解码 PNG 并立即调用剪贴板，避免等待 fetch 丢失用户手势；浏览器仍要求 HTTPS/localhost、图片剪贴板支持与权限，失败时可下载图片。

**工具列表就地收起**：Web/Desktop 共用 `packages/shared/src/components/tool-timeline.tsx`，actions 列表与单条工具详情展开后都提供底部「收起 ↑」。Android 的操作列表和详情、iOS 的工具详情同样提供底部入口；各层只折叠自身，不取消工具，也不改变运行状态。iOS 聊天屏按职责拆分，公开 `ChatScreen` 接口保持不变。飞书、微信等无此展开列表的消息渠道不增加无意义的折叠按钮。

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


### 聊天附件的存储与访问契约

对话里上传的**非图片文件**（.md / .pdf / 代码等）和图片一样走「文件落盘、DB 只存元数据」：

| 环节 | 约定 |
|------|------|
| 落盘 | `POST /api/upload?session_id=`（前端 `uploadFile()`）→ `ethan/core/uploads.py::store_upload()`，写到 `~/.ethan/uploads/<session_id>/<uuid8>_<原文件名>`；上传时还没有会话 id（新会话第一句）则先落 `uploads/_pending/` |
| 归属 | `/api/chat` 用户消息落库前调 `adopt_uploads()`，把 `_pending/` 里的文件搬进 `uploads/<session_id>/`（搬不动就留在原地，不阻断落库；文件已不存在的条目直接丢弃） |
| 入库 | `messages.files`（TEXT JSON）：`[{name, path, rel_path, size, media_type}]`，**不含正文** |
| 回读 | `GET /api/sessions/{id}` 每条消息带 `files`；前端 `mapDetailMessages()` 映射进 `Message.files` |
| 访问 | `GET /api/assets/uploads/{session_id}/{filename}`（`ethan/interface/routers/assets.py`），鉴权同图片：Bearer / cookie / `?token=` 三通道；只读 `uploads/<session_id>/`，URL 里的 session 必须存在（否则 404），不做扩展名白名单，`Content-Disposition` 还原原始文件名 |
| 消费 | 前端共享组件 `packages/shared/src/chat/attachment-list.tsx`：md/html → 侧边预览面板（`preview.open({assetRelPath})`，走 `assets/uploads/...` 拉正文）；图片 → 全局 Lightbox；其他 → 下载 |
| 清理 | 删除会话时连带 `rmtree(uploads/<session_id>)`；启动时 `prune_pending()` 清掉 7 天前没人认领的 `_pending/` 孤儿 |

⚠️ 不要再用 `tempfile` 把上传落到 `/tmp` / `/var/folders`：不在清理策略里、也不在 `file_jail` 的
home//tmp 范围内，重启或系统清理后模型 `file_read` 和前端预览都会失效。

⚠️ 老会话没有 `files` 字段，正文里只留着 `[Uploaded file: <name> at <path>]` 前缀。前端
`legacyFilesFromContent()` 从这个前缀回填名字（没有 `rel_path` → 不可点，仅展示），不改库。

### 记忆列表的分页（不要往回退）

记忆页三端（Android / Web / Desktop）的列表都是**下滑加载更多**，接口统一
`limit` + `offset`，响应统一带 `total`（前端按 `offset + 本页条数 < total` 推
「还有没有下一页」）。`total` 比 `has_more` EXISTS 探测更适合这里——前端要显示
条数，且各接口都有便宜的计数路径（`MemoryStore.count_memories`）。

| 接口 | 分页 |
|------|------|
| `GET /memory/facts` | `limit` / `offset` / `total`，**status 过滤下推到 SQL** |
| `GET /memory/records` | `limit` / `offset` / `total`；`type` 支持逗号分隔多值 |
| `GET /memory/insights` | `limit` / `offset` / `total` |
| `GET /memory/insights/date/{d}` | 同上（两条分支前端共用一套判断） |
| `GET /memory/records/summaries` | `limit` / `offset` / `total`；按日期查的那条分支不分页，见下 |
| `GET /memory/procedures` | **刻意不分页**，只回 `total`，见下 |
| `GET /memory/records/search` | **刻意不分页**，只有 `limit` |

⚠️ **`/records/summaries` 也带 `total`**（`MemoryStore.count_daily_summaries`，过滤口径与
`list_daily_summaries` 一致）。缺了它前端只能退回「本页是否满」猜下一页，摘要条数恰好是页大小
整数倍时会多转一次圈、多发一个空请求。另外按日期查走的是 `/records/summaries/{date}`，那条
分支**忽略 `offset`**（一天 1-2 条），前端此时不承诺「还有更多」——否则滚到底会反复拉同一份。

⚠️ **`/facts` 的 status 过滤必须作用在分页之前**。旧实现是
`list_memories(limit=1000)` 拉回来再在 Python 里按
`status in ("active", "superseded")` 过滤——先取 1000 再过滤再切页，**一定会漏数据**，
且返回条数与 `limit` 无关。现在 `list_memories` / `count_memories` 的 `status` /
`memory_type` 都收多值（`IN (...)`），过滤和计数共用 `_list_filters()` 拼 WHERE，
`limit` / `offset` 作用在过滤后的集合上。回归测试锁在
`tests/test_api_memory_paging.py::test_facts_status_filter_applies_before_paging`。

⚠️ **`/procedures` 不做的理由**（别以后当成遗漏补上）：`Procedure` 没有 id 字段，
路由用 `enumerate(store._procedures)` 现造位置下标，删除走 `pop(idx)`——offset
分页在这种列表上翻页途中删一条就会漏读/重复，而 `rule` 也不能当 key（它正是要被改的
字段）。更根本的是这份列表**语义上就该短**：`build_context()` 把全部准则注入每一次
system prompt，它长到需要分页本身是另一个问题。要做的话前置工作是先给 `Procedure`
加稳定 `uuid` 并迁移存量 JSON。

**前端侧的 offset 不能用「本地列表长度」。** 三端各自都会在客户端做一层过滤/去重，
本地条数可能小于服务端已经翻过的条数，拿它当 offset 会原地打转并把后面的条目整段跳过：

- Android `toFactItems()` 会滤掉 superseded（而后端 `/facts` 的 status 过滤**包含**
  superseded）；
- Android insights 的 by-date 分支逐条解码 `JsonElement`，失败的会被丢掉；
- 三端的 `appendPage` 都按 id 去重，后端按 `updated_at DESC` 重排时下一遍可能又发来
  已加载的行。

所以 Android 侧单独记 `factsOffset` / `insightsOffset` / `recordsOffset`（服务端口径的
已消费条数），而不是用 `list.size`。

Web / Desktop 侧同理，只是换了个形状：列表和它已覆盖的偏移合成一个 `LoadedList`
（`items` + `offset`，见 `@ethan/shared/lib/memory-paging` 的 `mergePage`）——**两者必须
一起更新**，用组件里的 `memories.length` 现算就是上面那个坑。三种情况：

- **追加一页**：水位推进到 `offset + 本页条数`，不能拿去重后的列表长度（去重会让 list 长得比
  实际拉取的偏移慢，水位跟着卡住、把同一页反复拉）。
- **刷新第一页**（编辑 / 删除 / 唤醒 / 沉淀后）：只替换第一页覆盖的范围
  （`replaceHeadKeepLater`），用户已经翻出来的后续页原样留着，水位跟着保留后的列表走。
  直接 `setItems(firstPage)` 会让列表整个缩回第一页，再滚到底又把第二页重发一遍——
  体感是「越删越翻不到底」。
- **换查询**（切 tab / 改日期筛选 / 切归档视图）：新列表和旧的没有关系，整体重建，水位重算。
  判断依据是 `activeTab|dateFilter|showDormant` 组成的查询键，不是「是不是刷新」。

回归测试锁在 `desktop/src/__tests__/memory-paging.spec.ts` 的 `mergePage` 那组。

**双击 tab 回到顶部**：三端都有，且都保留单击切换。Android 走
`EthanScrollableTabBar(onTabDoubleTap=...)`（不传时仍是原来的 `clickable`，不吃那
~300ms 延迟），Web/Desktop 走 `useDoubleTapTab` 自己计时——原生 `onDoubleClick` 不够用：
dblclick 一定在 click 之后触发，而那时 tab 已经被切走了。注意这是**用户主动触发**的滚动——
不要顺手加任何隐式滚动（例如切 tab 时自动回顶），那正是 `FactsListContent` 上方那段
注释里被删掉的问题。

**流程 tab 也因此只有双击回顶、没有分页。**

---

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

---

## HTTP API（`ethan/interface/api.py`）

### 设计思路

- FastAPI + uvicorn，异步高性能
- 支持 SSE（Server-Sent Events）流式输出
- 无状态设计 — 每个请求独立创建 Agent（后续可加 session 支持）

### 端点

| 方法 | 路径 | 说明 |
|------|------|------|
| GET | `/health` | 健康检查，返回版本号 |
| GET | `/models` | 列出所有已配置模型 |
| POST | `/chat` | 对话（支持 stream），使用 HOT_SIZE=20 滑动窗口截断历史 |
| GET | `/chat/{session_id}/stream` | 重连仍在进行的生成：按 `Last-Event-ID` 增量回放 + 继续实时推送；可带 `run_id` 绑定具体一轮；无活跃生成返回 204，游标属于已替换的旧 run 返回 409 |
| POST | `/knowledge/search` | 语义检索知识库，返回最相关的条目 |
| GET | `/channels` | 列出所有已配置渠道 |
| PATCH | `/channels` | 更新渠道配置 |
| GET | `/system-prompt-preview` | 预览当前实际使用的完整 system prompt（含 skill 注入结果） |
| GET | `/files/download?path=...&session_id=...` | 下载 deliver_file 交付的本地文件（attachment；jail：home 或 /tmp，扩展名白名单；Bearer / cookie / 短期签名 URL 三通道鉴权） |
| GET | `/files/view?path=...&session_id=...` | 内联读取已交付的图片或 MP4；支持 HTTP Range，供 Lightbox 与 Web/Desktop 视频播放器使用（cookie / 短期签名 URL） |
| GET | `/files/deck?path=...&session_id=...` | pptx 项目目录的 deck.json + pages/*.json，`/ppt-preview` 预览页数据源（Bearer） |
| POST | `/files/sign` | 用 Bearer 把 path 批量换成短期签名（`{path: "exp.sig"}`，10 分钟有效），供 `<img>`/`<a>` 直链拼 `?user=&sig=` 免带 header |
| GET | `/files/asset?path=...&session_id=...` | deck 项目 assets/ 下的图片（Bearer / cookie / 短期签名 URL 三通道鉴权，供 `<img>` 直链） |
| GET | `/documents/tree` | 文档库文件树 + 文件总数（`~/.ethan/documents/`，供「文档」页） |
| GET | `/documents/recent?limit=N` | 最近修改的文档，平铺列表 |
| GET | `/documents?path=...` | 读取单个文档正文与元数据（收藏/置顶/来源对话）；非文本类型返回 415 |
| GET | `/documents/download?path=...` | 下载文档（pdf/docx 等二进制类型的出口） |
| PATCH | `/documents?path=...` | 更新元数据（`favorite` / `pinned` / `title` / `session_id` / `message_id`） |
| POST | `/documents/move` | 移动/重命名文档，元数据跟随迁移（收藏不丢） |
| DELETE | `/documents?path=...` | 删除文档（连同其元数据） |
| GET | `/documents/root` | 文档库根目录路径与是否存在（设置页展示用） |
| GET | `/releases/android/{tag}/app-release.apk` | Android 客户端 APK 下载（**公开、无鉴权**，见下） |
| GET | `/sessions/archive/preview?days=N` | 预览归档 N 天前的会话会命中多少（会话/消息数 + 时间范围），不执行 |
| POST | `/sessions/archive/run` | 归档 N 天前的未置顶会话：`VACUUM INTO` 快照 → 副本删掉保留集 → 主库按同一谓词删除，产出 `archive/sessions.{start}~{end}.db` |
| GET | `/sessions/archives` | 列出 archive/ 下已有归档库（文件名含日期跨度），设置页展示 + 后续恢复功能选文件 |

**会话归档**（设置 → 数据管理，`ethan/memory/session_archive.py`）：把「1 个月 /
3 个月 / 半年前」的旧会话备份成独立 SQLite 并从主库移除。要点：
`days` 只允许 `(30, 90, 180)` 三档（挡住 days=0 误删全库）；置顶会话
（`pinned_at > 0`）永不归档；快照与主库删除**各自**按同一谓词求值——快照后重新
活跃的会话留在主库，宁可归档里多一份副本（恢复时去重），不可丢数据；intermediate
blob 的落盘文件不移动，归档/恢复期间保持原位。GET 归档路由必须注册在
`/sessions/{session_id}` 之前，否则 `archive`/`archives` 会被当成 session id 吞掉
（FastAPI 按注册顺序匹配）。

`/api/releases/android/*` 是 Android 应用内自更新的下载源，**不带鉴权**：更新检查本身
就是匿名可用的，下载也不应该要求登录。`{tag}` 走白名单正则（`^v\d+\.\d+\.\d+...`），
只允许 `app-release.apk` 与 `app-release.apk.sha256` 两个文件名，防路径穿越。

优先从本地缓存目录（`ETHAN_APK_CACHE_DIR`）返回文件，没有则 **302 重定向到 CDN**
（`${CDN_PUBLIC_URL}/ethan/releases/android/{tag}/{filename}`）—— 服务端不自己扛带宽。
客户端拿到的是「CDN → 本服务端 → GitHub」三源列表，哪个通用哪个（见
`app/android/shared/.../update/DownloadPlan.kt` 的 `candidateSources`）。

`/api/files/*` 文件端点除了路径 jail，还有**会话级隔离**：必须带 `session_id`，且该 session
的消息里确实存在 deliver_file 写入的 file 卡片（授权派生自 messages 表的 cards 列）——
即每个对话框只能下载/预览本对话框交付过的文件，跨 session 拿路径直接请求返回 403。

### /chat 请求格式

```json
{
  "messages": [
    {"role": "user", "content": "你好"}
  ],
  "model": "claude-sonnet-4-6",  // 可选
  "stream": false,               // true 则 SSE
  "session_id": "s_xxx",        // 可选，关联已有会话
  "channel": "web"              // 可选，默认 "web"
}
```

### /chat 响应（非流式）

```json
{
  "content": "你好！有什么可以帮你？",
  "model": "claude-sonnet-4-6",
  "usage": {"input": 67, "output": 12, "cache": 0}
}
```

### /chat 响应（SSE 流式）

```
id: 1
data: {"content": "你"}

id: 2
data: {"content": "好"}

id: 3
data: {"content": "！"}

id: 4
data: {"done": true, "model": "...", "usage": {...}}
```

SSE chunk 类型汇总：

| 字段 | 说明 |
|------|------|
| `content` | 文本片段（流式输出） |
| `done` | 生成结束，附带 `model` / `usage` |
| `error` | 生成出错，附带错误描述字符串 |
| `heartbeat` | 超过 3 分钟无真实进展时由 watchdog 发出，附带 `elapsed`（已用秒数）；只用于保活与诊断，不会取消任务 |
| `event_id` / `run_id` | 每条事件的增量游标与运行身份；重连带 `Last-Event-ID` / `run_id`，工具事件的 `id` 仍是 tool_call_id |
| `stopped` | 仅用户主动停止时下发；系统取消使用 `interrupted + error`，可显式续跑 |
| `tool_*` | 工具调用进度（见下方工具调用事件），tool 事件额外带 `id`（tool_call_id）/ `gen_ms` / `duration_ms` |

### 工具事件计时字段

工具 start/done 事件携带两个独立的耗时指标，前端时间线并排展示两个徽标：

| 字段 | 语义 | 下发时机 |
|------|------|----------|
| `gen_ms` | **模型生成耗时**：本轮从调用 `provider.stream_chat` 到拿到 final_chunk（含异常重试与 nudge 重试）的毫秒数，即模型产出这批 tool_calls 花了多久 | start 事件即携带（工具还在执行时就能显示），done/error 原样透传 |
| `duration_ms` | **工具执行耗时**：ToolEvent start→done 的墙钟毫秒数（不含模型生成、不含 consent/ask_user 等待） | done/error 时才计算下发 |

按 `id`（tool_call_id）配对计时：同名工具并行时不串时长（空 id 的旧事件回退按 `tool_name` 匹配）。

### 启动方式

```bash
ethan serve                    # 监听地址取自 config.yaml 的 server 段，未配置则 0.0.0.0:8900
ethan serve --port 9000        # 显式参数优先于 config
ethan serve --host 127.0.0.1   # 只允许本机访问
```

监听地址的优先级是 **显式命令行参数 > `config.yaml` 的 `server` 段 > 内置默认**：

```yaml
# config.yaml
server:
  host: 127.0.0.1   # 只想本机访问就改这里
  port: 8900
```

`ETHAN_SERVER_HOST` / `ETHAN_SERVER_PORT` 环境变量会**无条件覆盖** config.yaml
（与 `ETHAN_PROXY` / `ETHAN_AUTH_TOKEN` 同语义），方便 docker/脚本临时指定。

> 注意 `save_config` 用 `exclude_defaults=True` 序列化，`server.host`/`server.port`
> 都等于默认值（`0.0.0.0` / `8900`）时不会写进 config.yaml——**改过端口才落盘**。
> launchd 的 plist 刻意不带 `--port`，`serve` 启动时自己读 config，所以改完端口
> 需要 `ethan server restart` 才生效。

---

## CLI 命令结构（`ethan/interface/cli.py`）

### 设计决策

- 用 **typer** 做命令路由，支持子命令 + 选项 + 自动帮助
- 重量级模块（anthropic、openai）**延迟导入**，只在对话时加载
- `bin/ethan` 脚本覆盖 `sys.argv[0]`，让 Usage 显示 `ethan` 而非 `python -m ...`
- 子命令无参数时自动输出帮助

### 命令树

```
ethan                           → CLI (REPL) 对话
ethan -p "..."                  → 单轮对话
ethan -m MODEL                  → 指定模型
ethan -r last                   → 恢复上次会话
ethan --tui                     → 全屏 TUI 模式
ethan serve                     → 启动 HTTP API（前台运行）
ethan serve stop                → 停止后台运行的 serve 进程
ethan serve restart             → 重启后台 serve 进程
ethan model list/add/remove/default
ethan provider list/set
ethan session list/show/delete
ethan skill list/show/add/create
ethan router pull/status        → 语义路由模型：下载 / 查看状态（需 [router] 可选依赖）
ethan schedule list/remove/pause/resume
ethan knowledge list/add/search/delete
ethan update [--channel dev] [--to v0.2.0] [--check] [--no-restart]
ethan code "query"              → ACP 委派 Coding Agent（详见 acp.md）
```

---

## 飞书 (Lark) 接入（`ethan/interface/channels/lark/events.py`）

### 概述

允许用户通过飞书机器人与 Ethan 对话。采用 **WebSocket 长连接**方式：`ethan serve` 启动时为每个 EventKey 各起一个 `lark-cli event consume <EventKey>` 子进程，无需公网 IP，无需配置 Webhook URL。

### 模块划分

飞书逻辑按职责拆分到 `ethan/interface/channels/lark/` 包下的几个模块：

| 模块 | 职责 |
|------|------|
| `render.py` | 纯渲染：把文本/markdown/工具进度转成 post 富文本或 interactive 卡片的 content JSON。无 IO。 |
| `send.py` | 收发 IO：client 构建、发送/编辑/删除/回复消息、通知/图片、消息详情拉取、引用解析。 |
| `stream.py` | 消息处理：会话状态（去重 / `chat_id`→`session_id` 映射 / 进行中任务登记）、`/命令` 路由、`_handle_message` 的 Agent 流式回复主循环。 |
| `events.py` | 入口：`lark-cli event consume` 事件循环 + `start/stop_lark_listener` 生命周期，并 re-export `send_lark_notification` / `send_lark_image` 等供外部（定时任务、browser 模块）使用。 |
| `webhook.py` | **遗留**：旧的 webhook 模式（`/lark/webhook` 端点），当前未挂载、未使用。保留是因为 `background_task` / `schedule` 仍 import 它的 `_get_lark_client` / `_send_lark_reply`（纯文本回复兜底）。注意：它在模块顶层 `import lark_oapi`，故 **不能** 被 `api.py` 在模块级 `include_router`——否则会触发 lark_oapi 的 ~40s 全量加载，拖垮 `ethan serve` 冷启动。 |

依赖方向单向无环：`events → stream → send → render`。`api.py` 仍从 `channels.lark.events` 导入 `start/stop_lark_listener`。

> **进程组清理（避免孤儿占订阅）**：`lark-cli event consume` 会再 fork 出 `event _bus` 孙子进程，真正握着飞书长连接。而飞书对**同一个 app 的同一个 event_key 只允许一个长连接订阅者**。因此 `events.py` spawn 子进程时带 `start_new_session=True`（自成进程组，与 ethan 主进程隔离），停止时用 `_terminate_proc_group()` 按组 `SIGTERM`→超时→`SIGKILL` 把 consume + `_bus` 一起带走。若只 `terminate()` 直接子进程，`_bus` 会被 init 收养成孤儿（PPID=1）继续占着订阅名额，导致重启后新实例「连上了却收不到任何事件」（日志全绿但 bot 不响应）。

### 配置方式

在 `~/.ethan/config.yaml` 中添加：

```yaml
lark:
  app_id: "cli_xxxxxxxxxxxxxxxx"
  app_secret: "xxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx"
```

`ethan serve` 启动时自动建立长连接，无需额外配置 Webhook URL。

### 事件处理流程

```
lark-cli event consume <EventKey>（每个 EventKey 一个子进程，WebSocket 长连接）
   │
   ├─ 按 message_id 幂等去重 → 命中重复事件直接丢弃
   │
   ├─ /命令 路由（/new /stop /help 等，免加 THINKING 表情，即时响应）
   │
   ├─ 自然语言中止快速路径：文本精确匹配「停 / 停下 / 不用了 / 取消 / stop / 中止 / 停止」
   │    且当前 chat 有进行中的 Agent 任务时，直接 cancel 并回复「🛑 已停止当前回复。」
   │    无进行中任务则不拦截，继续走 Agent 流程（避免误伤空 chat 的一句"停"）
   │
   ├─ 根据 chat_id 查找或创建 Session
   │
   ├─ 立即给原消息加 THINKING_FACE 表情 → 告知用户已收到
   │
   ├─ 调用 Agent.stream_chat() 流式处理消息
   │     · 思考阶段（ThinkingEvent）只显示「🤔 thinking...」占位，不打印思考原文
   │     · 工具调用过程实时更新进度卡片
   │     · ui_card 工具产出的自定义卡片（lark_card）作为增量额外补发一条 interactive 卡片
   │
   └─ 流式追加/编辑回复卡片，结束时附上 token 统计
```

收到消息后第一步加 `THINKING_FACE` 表情是关键的用户体验设计：飞书消息处理可能需要数秒，及时反馈避免用户以为机器人离线。

> 自然语言中止是 `/stop` 命令的"温柔入口"：用户不必记命令，发个"停"就能中止当前生成。关键词用精确匹配（非包含）防误伤——"停下来一下"或"取消我的会议"不会被拦截。

### 输出形态（两条消息 + 增量卡片）

- **工具进度**：post 富文本气泡，工具开始/结束时流式 `message.update`。
- **最终回答**：interactive 卡片，流式 `message.patch`；首段缓冲到阈值再发，避免孤立短卡片，出现新工具调用时撤回已发的 narration 卡片。
- **自定义卡片（增量）**：`ui_card` 工具（`channel="lark"`）走 `lark_card_templates` 生成飞书卡片 JSON，经 `ToolEvent.ui` 透传，工具完成时作为独立 interactive 卡片补发。这是「可有可无、有则更好看」的增量能力——基础的工具进度/答案输出不依赖它。Web 端同一套结构化 `card` 数据则渲染成 A2UI（见 [tools.md](./tools.md#ui_carda2ui-结构化卡片)）。

### 答案卡片交互（按钮 / 反馈 / 长文分段）

最终答案卡片定稿时附加交互能力（`agent.py` 定稿处 + `event_handlers.py` 回调）：

- **操作按钮**：卡片底部带「🔄 重新生成」「📋 复制原文」两个按钮（`card.action.trigger` 回调）。
  - 重新生成：从答案登记表（`state._lark_answer_map`，内存、24h TTL、上限 100 条）反查原问题 → 删上一轮 user/assistant 落库行（优先用落库时回写的 assistant 行 id 精确锚定；旧条目无 id 时按原问题内容从后往前锚定，绝不误删最新一轮）→ 复用 `_handle_agent_message(save_user_msg=False)` 重跑。task 登记 `_lark_running_tasks`，`/stop` 可取消；同 chat 有任务在跑会提示先 `/stop`。
  - 复制原文：把答案原始 markdown 用 post 气泡重发（post 文本可长按复制），超 4000 字符自动分段。
- **Reaction 反馈**：用户对答案卡片点 👍/👎 → 反馈写入会话历史（`[用户反馈] ...` user 消息），bot 加 ✅ reaction 确认。其它 emoji 及非答案卡片上的 reaction 忽略。反馈是孤立 user 行，配不进 user→assistant 上下文配对——下轮处理时由 `_collect_tail_feedback` 显式拼进 agent 上下文（本轮回答落库后自然去重）。
- **长答案分段**：定稿内容超 6000 字符时按段落边界拆分多张卡片（首段写回原卡片带按钮，其余追加新卡片并一并登记，reaction/复制原文在分段卡片上也可命中），切点避开未闭合的 ``` 代码围栏，避免 patch 超限静默失败丢内容。见 `render._split_long_text`。

> 登记表仅内存态：进程重启后旧卡片的按钮/反馈会回复「找不到上下文」，直接重发问题即可。

### /tasks 命令

消息渠道（飞书/微信）通用命令，列出同进程的后台任务（`background_task.list_tasks`）与定时任务（`scheduler.cron.get_scheduler().list_jobs`），各显示前 10 条。渠道通过 `CommandContext.list_bg_tasks` / `list_cron_jobs` 回调注入，未注入的渠道显示空态。

### 卡片 markdown 表格渲染

飞书卡片 markdown element 内嵌的 GFM pipe-table 触发上限：超过 3 张表格会报 `230099 / 11310`。`render._render_card_content` 按表格数量分两路：

- **≤3 张表格**：手拼 `{"tag":"markdown","content":...}` 单元素，前 3 张表格由飞书原生 markdown 解析渲染（样式与正文一致）。0 表格也走这条路——不付 `lark_oapi.channel.card` 的 lazy import 成本（~10s 首次）。
- **>3 张表格**：走 `_render_card_content_rich`，lazy import `lark_oapi.channel.card.new_card`（CardBuilder fluent API）。前 3 张表格仍留在 markdown 元素里，超出部分用 `c.table(headers, rows, page_size=10)` 原生 table 元素（`page_size` 被 CardBuilder clamp 到飞书 Card 2.0 允许的 1-10 范围）。表格之间的文本继续走 `c.markdown()`，正文样式优化（标题降级 / 硬换行）与手拼路径一致。
- **兜底**：CardBuilder import 失败或 build 异常时回退到手拼 markdown + `_sanitize_text_for_card`（超出表格降级成 ` ``` ` 代码块），保证渲染不崩。

> CardBuilder 路径首次调用要付 ~10s 的 `lark_oapi.channel.card` 子树加载（之后 Python 模块缓存命中，~0ms）。冷启动后第一条 >3 表格的消息会感受到这个延迟——目前没在 lifespan 里预热，因为 (a) `_lark_ready()` 探测刻意不触发 lark_oapi 完整加载以保 serve 启动快；(b) >3 张表格的回答不常见。

### 事件去重（幂等）

飞书事件投递是 **at-least-once**：当 bot 未在超时窗口内 ack（长任务耗时、断线重连重放积压事件）时，飞书会重投同一条事件。若不去重，同一条消息会被处理多次，表现为重复回复、以及两份互不相同的 token 统计（每次处理都是独立的 Agent 运行）。

入口处用 `message_id` 做幂等去重（内存 LRU，容量 2000）：命中已处理过的 `message_id` 直接丢弃并记日志。`message_id` 对每条用户消息唯一、重投时保持不变，正好充当幂等键。


### 飞书 Session 与普通 Session 的区别

| 维度 | 普通 Session | 飞书 Session |
|------|-------------|-------------|
| `source` 标记 | — | `"lark"` |
| Session 标识 | 启动时生成 UUID | 由 `chat_id` 映射 |
| 识别方式 | — | Session title 前缀 `lark:<chat_id>:` |
| 可在 Web UI 查看 | 是 | 是（同一 SQLite 数据库） |

> 此外还有**委派镜像会话**（`source="delegate"`）：每次 Ethan 委派给 Coding Agent（codex/claude/opencode）会落一条独立 session，记录下发的 query + Coding Agent 回复 + 工具步骤，并注册 RunManager run 支持实时 attach。详见 [acp.md](./acp.md)。

### 应用权限要求

在飞书开放平台 → 权限管理中开通：
- `im:message`（读取消息内容）
- `im:message:send_as_bot`（发送消息）
- `im:message.reaction:write`（添加表情反应）
- `im:message.group_msg:get_as_user`（读取群聊全部消息，用于背景上下文）

> **权限说明：** Bot 身份只能读取 @ 它的消息，无法看到群内其他消息。为了给 Agent 提供群聊背景上下文（让它在回答时知道群里刚才发生了什么），需要用户身份的 `im:message.group_msg:get_as_user` 权限。配置 lark-cli 时按引导授权即可。

### 鉴权失败自动引导

lark-cli 调用用户身份接口（如 `_fetch_recent_chat_messages` 走 `--as user`）时，若 user token 缺失或过期，会触发授权引导卡片，避免群里「静默无回复」的尴尬体验。

**触发条件**（`_is_auth_error` 判定，任一命中即触发）：
- stderr 含 `need_user_authorization` / `No user logged in`（用户未登录的常见 stderr）
- stdout JSON 的 `error.type == "auth_error"`
- stdout JSON 的 `error.code` 为 `99991663`（user auth missing）/ `99991661`（token invalid）
- stdout JSON 的 `error.message` 含 `User token has expired` / `Token does not exist`

**不触发场景**：网络错误、参数错误（`validation_error`）、`not found`、JSON parse 失败 —— 这些不是鉴权问题，发引导卡片反而误导。

**节流**：模块级 `_auth_card_sent` dict 按 `chat_id` 记录上次发送时间戳，同一 chat 5 分钟内只发一次。避免群里多条用户身份调用连环失败时刷屏。

**卡片内容**：红色 header「需要飞书用户授权」+ markdown body 指引用户在终端执行 `lark-cli auth login --domain im` 完成浏览器授权。复用现有 `_send_interactive_card` 通道发送，结构同 `lark_card_templates` 的 schema 2.0。

**覆盖调用点**（`send.py`）：
- `_fetch_recent_chat_messages`：用户身份调用，最易触发 → 发卡片
- `_send_reply`：bot 身份，理论上不会 user 鉴权失败，但保留检测 → 发卡片
- `_fetch_message_detail`：bot 身份 mget，保留检测 → 仅日志不 发卡片（避免 bot 鉴权失败时刷屏）

> 用户身份的鉴权失败是飞书渠道最常见的「群里突然不回我消息」原因——bot token 一般配在 `config.yaml` 里不会过期，user token 是 Device Flow 授权的，过期/重装机器都会丢。引导卡片把「为什么不回」可视化，用户照着跑一次 `lark-cli auth login` 即可恢复。

### 多事件订阅与卡片回调

`events._EVENT_KEYS` 列出要订阅的 EventKey，`start_lark_listener` 为每个 key 各起一个 `_event_loop` task（独立子进程、独立断线重连、互不影响）。每个子进程把 NDJSON 行解析成 event dict 后交给 `stream._dispatch` 路由：

| EventKey | handler | 用途 |
|----------|---------|------|
| `im.message.receive_v1` | `_handle_message` | 收消息 → 完整 Agent 流式回复（fire-and-forget） |
| `im.message.message_read_v1` | `_handle_message_read` | 用户已读 P2P 消息（仅日志，留「已读回执」扩展点） |
| `im.message.reaction.created_v1` | `_handle_reaction` | 消息被加 reaction（仅日志，留「点赞触发动作」扩展点） |
| `card.action.trigger` | `_handle_card_action` | 交互卡片按钮/表单回调（见下） |

新事件类型只需在 `_EVENT_KEYS` 加一行 + 在 `_dispatch` 加一个 elif 分支，handler 实现保持轻量（先记日志留扩展点），重逻辑仍走 `_handle_message` 那条线。

#### card.action.trigger（卡片按钮回调）

需 lark-cli ≥ 1.0.58（PR #1528，本地已升到 1.0.65）且在飞书开发者后台开启该 Console Event。lark-cli 输出扁平结构，`_handle_card_action` 从顶层取 `action_tag`（button/select/input/checker）、`action_value`（JSON 字符串）、`action_name`、`form_value`、`card_content`（原卡片 userDSL）、`token`（30 分钟有效，最多 2 次卡片更新）、`chat_id`/`message_id`/`open_id`。

当前实现：记日志 + 兜底回执（`action_value.cmd == "test"` 时回一张绿色确认卡，验证链路用）。后续可据 `action_value` 路由到具体工作流，用 `lark-cli api POST /open-apis/interactive/v1/card/update` 配合 `token` 更新原卡片（按钮审批/分步表单等场景）。

调试：飞书里发 `/test-card` 命令，bot 回一张带「🔘 点我测试」按钮的蓝色卡片；点按钮后若后台已开启 Console Event，会收到绿色确认卡（链路打通）。若点按钮无反应，先去飞书开发者后台 → 事件订阅 → 开启 `card.action.trigger`。

### 当前限制

- 仅处理 `text` 类型消息，图片/文件等消息类型静默忽略。

---

## 启动速度优化

延迟导入重量级模块（`anthropic`、`openai` 只在实际发起对话时加载），加上 `uv` 的依赖缓存，`ethan` 命令冷启动到第一次响应已降至约 0.16s（相比优化前的 7.6s）。

`ethan serve` 同样避免在模块加载阶段触发重型 import。飞书 SDK `lark_oapi` 因加载大量业务域 model 包（acs/corehr/hire/calendar/…）单次 import 约 40s，若在 `api.py` 模块级挂 `webhook.py` 的 webhook 路由会直接卡死冷启动。对策：

- `api.py` 不 `include_router` 任何 lark 路由；飞书接入走 `events.py` 的 WebSocket 子进程模式，在 lifespan 里启动。
- `send.py` / `stream.py` 里所有 `lark_oapi` 都是**函数内 lazy import**（首次用到才加载），模块级 import 不触发。
- `api.py` 用 `importlib.util.find_spec("lark_oapi")` 轻量探测是否安装，不触发完整 import。

这样 `from ethan.interface.api import app` 约 1.6s，`ethan serve restart` 端口探测在 15s 内通过，不再误报「端口未就绪」。
