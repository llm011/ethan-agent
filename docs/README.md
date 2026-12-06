# Ethan Agent 文档索引

> 本文档体系随代码同步更新。每个模块都有对应的设计文档，记录架构决策和使用方式。

---

## 当前能力

- **多模型支持**：Claude、Gemini、OpenAI 兼容协议（OpenRouter、Ollama 等），通过配置文件按 model id 路由，支持流式输出与 tool_use
- **四层记忆系统**：Session 持久化 + 热/温/冷滑动窗口 + 用户画像 + Episodic memory，核心是**确定性与概率性分离**——规则驱动的信号检测器保证记忆写入/召回 100% 命中（不依赖 LLM 自觉），LLM 只负责判断"记什么内容"；Facts 带 tags 支持按当前对话关键词语义召回；心跳任务自动抽取成功路径（正反馈）和挖掘重复需求（FDE 主动建议）
- **Skill 系统**：从 `~/.ethan/skills/*.md` 加载，YAML frontmatter 声明触发关键词，自动注入 system prompt；内置 lark-cli 系列技能
- **定时任务**：APScheduler（cron + interval），SQLite 持久化，支持通过对话创建任务，Web/CLI 均可管理
- **Web UI**：基于 Next.js App Router 的路径路由（`/chat`、`/memory`、`/knowledge`、`/schedule`、`/skills`、`/settings`），流式渲染、Markdown 高亮、深色/浅橙主题切换、移动端适配
- **飞书/Lark 集成**：WebSocket 长连接接入（无需公网 IP），支持 Markdown post 格式渲染、流式占位回复（buffer 积累再 patch）、THINKING 表情、新用户 onboarding
- **Fast Path 路由**：轻量意图检测，简单命令（智能家居控制等）走极简 Prompt + 最快模型，跳过完整 Agent Loop
- **网络搜索工具**：内置 `web_search`（DuckDuckGo 搜索，免费无需 API Key）和 `web_fetch`（抓取网页正文），让 Agent 随时获取互联网实时信息
- **浏览器自动化**：三层能力——`use-browser`（主技能，经 Ethan Browser 扩展操作本机真实 Chrome，复用用户 cookie/登录态）、`agent-browser`（兜底，零依赖 Rust CLI + 内置独立 Chrome，`snapshot` 输出省 token，适合单步操作）、`dev-browser`（沙箱 JS + 完整 Playwright API，适合复杂多步流程），均按需安装、用户装完即有
- **文件系统搜索**：rg（ripgrep）和 fd 作为内置工具，供 Agent 在本地文件系统中高效检索代码和文件
- **ACP 集成**：`delegate_coding` 工具 / `ethan code` 命令将复杂编码任务委派给 Claude Code / OpenCode / Codex；Claude Code 支持按工作目录续接多轮会话，工具调用过程解析为 sub_steps 在 Web UI 折叠展示
- **知识库**：本地 Markdown 知识库 + sqlite-vec 语义检索（embedding 索引），支持 search/read/add/edit（追加+替换）/delete
- **CLI (REPL)**：交互式会话管理，支持 `/sessions`、`/resume`、`/new` 等斜杠命令；会话来源标签（web/repl/lark）；自动生成标题；新用户 onboarding
- **桌面端**：基于 Tauri 的原生桌面应用，支持 macOS（aarch64 + x86_64）和 Windows，内嵌 Web UI、独立窗口、应用图标；CI 自动构建并发布到 GitHub Release

---

## 文档列表

| 文档 | 描述 |
|------|------|
| [架构总览](./architecture.md) | 整体系统架构、模块关系图、数据流 |
| [Agent Loop](./agent-loop.md) | 核心循环设计、参考来源、ReAct 模式详解 |
| [Provider 层](./providers.md) | 多模型接入、Anthropic / OpenAI 协议适配 |
| [工具系统](./tools.md) | Tool 抽象、注册表、执行器、内置工具（shell、web_search、web_fetch、file、rg、fd）、MCP 接入 |
| [工具经验沉淀](./experience.md) | `~/.ethan/experience/*.md` 按需检索，踩坑记录不再全文注入 prompt |
| [记忆系统](./memory.md) | 四层记忆（Session/工作记忆/画像/情节）、信号检测器、语义召回、成功路径、FDE 需求挖掘 |
| [文档库](./documents.md) | Agent 产出文档的统一落盘（`~/.ethan/documents/`）、目录约定、越界防护、doc_save/doc_list 工具、文档页交互、历史文档迁移 |
| [Skill 系统](./skills.md) | Skill 加载、关键词匹配注入、自动生成 |
| [对话模式](./modes.md) | Mode 机制、身份覆盖、按对话模式过滤技能、法律专家模式按需安装 |
| [法律专家模式](./legal-mode.md) | legal-assistant 技能详解：能力范围、架构链路、按需安装、来源许可 |
| [调度器](./scheduler.md) | 定时任务、cron + interval、SQLite 持久化 |
| [后台任务](./background-tasks.md) | 即时长任务异步执行、独立会话、按渠道回灌、终止、会话不进常规列表、主会话任务条 + 任务中心 Web 交互 |
| [接口层](./interface.md) | CLI (REPL)、HTTP API (SSE)、命令行工具、Web UI 路由、桌面端（Tauri） |
| [ACP 集成](./acp.md) | 外部 Coding Agent 委派协议、Claude Code / OpenCode / Codex 接入、多轮会话、sub_steps 解析 |
| [ACP Server](./acp-server.md) | Ethan 作为 ACP runtime 被拉起（`ethan acp`）：协议映射、Multica 接入、consent 桥接、渠道差异 |
| [安装指南](./installation.md) | pip / Docker / 源码 / 桌面端（macOS + Windows）四种安装方式 |
| [发版流程](./release.md) | 版本号来源、tag 触发、四条发布流水线、**踩过的 5 个坑**、客户端更新检测 |
| [Computer Use Bridge](./computer-use-bridge.md) | Docker 容器内 ethan 操控宿主机桌面（cua-bridge TCP→UDS 桥） |
| [浏览器控制 · 总览与架构](./browser/overview.md) | 调用链总览、三段链路职责、端到端时序、代码地图 |
| [浏览器控制 · 传输层与协议](./browser/transport-protocol.md) | WebSocket 选型、JSON-RPC 信封、method/error 表、req-id 配对、超时/断连、last-wins |
| [浏览器控制 · 扩展内核 (CDP/AX)](./browser/extension-internals.md) | SW 保活、CDP attach 缓存、AX 快照算法、ref 生命周期、各动作 CDP 实现 |
| [浏览器控制 · 会话/并发/安全](./browser/session-security.md) | 会话绑定隔离、per-session 锁、idle release、鉴权/授权/归属、截图清理、eval 边界 |
| [浏览器控制 · 设计决策记录](./browser-control-plan.md) | grill 阶段确定的 10 项关键决策(Q1–Q10)及其理由 |
| Feishu/Lark 集成 | WebSocket 长连接、消息格式、onboarding 流程（见 `ethan/interface/channels/lark/events.py`） |
