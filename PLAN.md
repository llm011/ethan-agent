# Ethan Agent 开发计划

> **历史规划快照，非现行功能 / 待办清单。** 正文保留当时的架构、勾选状态、依赖版本和实现建议；不能据此判断当前代码是否完成。
> 本次审计 HEAD 为 `1.0.0b93`。最新入口：[系统架构](docs/architecture.md)、[接口层](docs/interface.md)、[安装指南](docs/installation.md)、[技能](docs/skills.md)、[记忆](docs/memory.md)。
> 现状对照：运行时已含 `ethan/kernel/`，前端共享 `packages/shared/`；生产 Docker 已改为 API + Web UI 同端口单容器；会话 / 记忆数据库写入 `db/`；微信实现入口为 `ethan/interface/commands/wechat.py` 与 `ethan/interface/channels/`；MCP client / server 已有实现。下方旧路径、路由档位与“待实现”标签仅保留历史语境，不是重新实施的指令。

## 当前架构总览

```
ethan/
├── core/          # Agent Loop（ReAct，三档路由 fast/medium/full）+ config + heartbeat
├── providers/     # Claude 原生 + OpenAI 兼容（Gemini/GPT/Ollama），Prompt Caching
├── memory/        # 四层记忆：WorkingMemory + Facts + Procedures + UserProfile
├── skills/        # 双来源加载、channel 过滤、stats 统计、自进化（updater + generator）
├── tools/         # 插件化工具 + 结果压缩 + 轮次去重
├── scheduler/     # APScheduler + SQLite 持久化定时任务
├── defaults/      # 首次安装默认配置（identity/soul/agent/tools/heartbeat）
└── interface/     # CLI REPL + FastAPI + Web UI + 飞书 + OpenAI Completions API
```

---

## ✅ 已完成功能

### 核心 Agent Loop
- [x] ReAct 模式，流式输出 + tool_use 完整链路
- [x] 三档路由：fast（极简 prompt + fast_path 工具 + 2 次迭代）/ medium / full
- [x] 工具结果智能压缩（超 4000 字调廉价模型压缩）
- [x] 工具调用轮次内去重缓存（`cacheable` 字段控制）
- [x] System prompt 内存缓存（`_system_files`，避免每轮磁盘读取）
- [x] Prompt Caching（Anthropic 按 `Current time:` 分割稳定/动态层）

### Provider 层
- [x] Claude 原生协议（Anthropic SDK，含 Prompt Caching）
- [x] OpenAI 兼容协议（Gemini、GPT、Ollama、OpenRouter 等）
- [x] 按 model id / alias 路由，Provider 级代理
- [x] `max_tokens` 从 config 读取

### 记忆系统（五层）
- [x] WorkingMemory：热/温/冷三层滑动窗口，廉价模型批量压缩
- [x] Facts：结构化条目，置信度 + 矛盾检测 + 自动去重
- [x] Procedures：从用户纠正中学习行为准则
- [x] UserProfile：叙事型用户画像，分章节存储（`~/.ethan/memory/user_profile.md`）
- [x] 主动写记忆：`memory_write` / `procedure_write` / `profile_update` 工具，对话中即时写入
- [x] Memory context 隔离（`<memory_context>` / `<behavioral_guidelines>` 标签防污染）
- [x] REPL 记忆压缩异步化（fire-and-forget，不阻塞输入）
- [x] Heartbeat：10 分钟周期，facts 去重整理 + heartbeat.md 任务执行

### Skill 技能系统
- [x] 双来源加载：内置（`ethan/skills/`）+ 用户（`~/.ethan/skills/`），同名覆盖
- [x] 目录格式（`<name>/SKILL.md` + `references/`）+ 旧版单文件兼容
- [x] 触发词关键词匹配 + 通配符，自动注入 system prompt
- [x] `fast_path: true`：命中时走快速路径，不受消息长度限制
- [x] `channels` 字段：按渠道（web/lark/repl）过滤 Skill
- [x] Skill 命中统计（`stats.py`）+ 纠正收集，heartbeat 自动合并纠正到 Skill 内容
- [x] `skill_create` 工具：对话中即时创建新 Skill
- [x] 自动生成（`generator.py`）：会话结束后后台分析，廉价模型提炼 Skill
- [x] 内置技能：`home-assistant`、`lark-im`、`channels`、`deepwiki`

### 工具系统
- [x] 完全可插拔：实现 `BaseTool`，注册即用
- [x] 内置：shell、web_search（DuckDuckGo）、web_fetch、file_read/write/list、rg、fd
- [x] 内置记忆工具：memory_write、procedure_write、profile_update、skill_create
- [x] knowledge_add / knowledge_search（sqlite-vec 语义检索）
- [x] schedule_create / schedule_list / schedule_remove
- [x] ACP 工具：`ethan code` 委派 Claude Code / OpenCode via PTY

### 定时任务
- [x] cron + interval 两种模式，SQLite 持久化，重启自动恢复
- [x] 对话中创建：「每天 9 点提醒我查看邮件」
- [x] `heartbeat.md`：写入自然语言任务，系统定期自动执行

### 知识库
- [x] 本地 Markdown 文件目录（`~/.ethan/knowledge/`）
- [x] sqlite-vec embedding 向量索引，支持语义检索
- [x] `knowledge_add` / `knowledge_search` 工具

### Interface 层
- [x] CLI REPL：prompt_toolkit 底部状态栏、斜杠命令、流式输出
- [x] FastAPI HTTP API（`/chat` SSE 流式、session 管理、记忆、技能、调度等）
- [x] OpenAI 兼容 Completions API（`/v1/chat/completions`）+ API Key 管理
- [x] 飞书 WebSocket 长连接（无需公网 IP，THINKING 表情，markdown 渲染）

### Web UI（Next.js）
- [x] 对话页：流式渲染、工具调用时间轴（可折叠）、TTFT 展示
- [x] 工具调用时间轴：icon + 名称 + 参数 + 状态（running/done/error）+ 耗时，完成后自动折叠
- [x] Session 管理：侧边栏历史、全文搜索、会话重命名
- [x] Memory 页：Facts/Procedures 两 Tab，Markdown 渲染、编辑、删除
- [x] Skills 页：列表 + 内容预览 + 创建
- [x] Schedule 页：任务列表 + pause/resume/delete
- [x] Knowledge 页：列表 + 语义搜索 + 添加 + 删除
- [x] Settings 页：双栏结构，Agent 设置 / Provider 配置 / 系统提示词编辑（identity/soul/agent/tools/heartbeat）
- [x] Prompt 预览：system prompt + 工具 schema token 估算，工具 schema 只读展示
- [x] 暗色/浅橙主题切换

### 部署
- [x] Docker + docker-compose（backend + web 独立容器，数据卷持久化）
- [x] macOS launchd 自启（`deploy/install.sh` 自动替换路径）
- [x] 首次安装默认配置文件自动释放（`ethan/defaults/system/`）

---

## 🚧 待完成（按优先级）

### P0 核心体验
- [x] **`agent.md` 加入 system prompt 加载**：`_load_system_files()` 已加载 `"agent"`，`_build_system()` 注入为 `<agent_protocols>`，主动写记忆指令生效
- [x] **ACP 持续对话优化**：`delegate_coding` 支持 `--resume` 多轮会话（按「用户×工作目录」持久化 session_id），用 stream-json 解析 Coding Agent 的工具调用为 sub_steps；Web UI 时间轴折叠展示子步骤、最终结果高亮。Claude Code / OpenCode / Codex 三者均接入
- [x] **定时任务引导**：soul.md 增加模糊场景主动引导规则——明确指令直接调 schedule_create，模糊周期需求主动列 1-2-3 候选方案让用户选
- [x] **Profile 架构重构（hermes 式）**：default profile = `~/.ethan` 本身（向后兼容），命名 profile 走 `~/.ethan/profiles/<name>/`；ContextVar 替代 user_id 串参；system files 全局共享

### P1 功能完善
- [x] **消息引用**：Web UI 气泡悬浮显示引用按钮，输入框显示引用预览条；引用块以 `> [引用 ...]` 前缀注入给模型，原始消息干净入库
- [ ] **用户设置**：头像上传、显示名称，头像显示在对话气泡中
- [ ] **企业微信渠道**：参考 `lark_events.py`，接入企业微信 WebHook（WeCom）
- [ ] **复杂定时任务样例**：提供几个开箱即用的实用定时任务模板（每日简报、定时检查 HA 设备、定时知识库整理）
- [ ] **Home Assistant 完整集成**：fast_path Skill + HA REST API 工具，实现 ≤2s 智能家居控制

### P2 体验优化
- [ ] **移动端适配**：对话气泡宽度、底部 Tab 导航、触摸手势、键盘弹起适配
- [ ] **Skill 语义匹配**：当 skill 数量 > 20 时，考虑改 trigger 子串匹配为 embedding 语义匹配
- [ ] **知识库 Obsidian 接入**：读写 Obsidian vault（官方插件 + REST API）
- [ ] **facts 矛盾检测升级**：当前启发式误杀率较高，改为 heartbeat 时 LLM 判断

### P3 长期规划
- [ ] **域隔离（Space）**：FactStore / SkillRegistry / 知识库引入 `space` 维度（life/work/proj-xxx），防止记忆混杂
- [ ] **异步中断**：Agent 执行长任务时，感知新消息并在工具调用间隙响应
- [ ] **MCP client 完善**：连接外部 MCP server，自动注册工具

---

## 🏗 架构借鉴（openclaw / hermes 对比）

对比 hermes（`~/.hermes`，profile 模式）和 openclaw（`~/.openclaw/agents/<id>/`，agent+session 分离）后的可借鉴清单。

### 能力对比

| 维度 | ethan（现状） | hermes | openclaw |
|------|--------------|--------|----------|
| 多实例 | profiles/ per-profile（已重构） | profiles/ 完整独立 HOME | agents/<id>/ + session 分离 |
| default | ~/.ethan 本身（隐式，已实现） | ~/.hermes 本身 | agents/main |
| 切换 | ContextVar（已实现） | HERMES_HOME env + ContextVar | session key 路由 |
| agent vs session | 混淆 | 不区分 | **清晰分离** |
| 凭证 | config.yaml 静态 | auth.json + OAuth refresh + 冷却 | auth-profiles.json + 轮换 |
| 心跳 | 全局单一 | per-profile | per-agent + ack/dedup/静默 |
| 子进程凭证 | 无隔离 | per-profile home/ | sandbox |

### 已借鉴（本次完成）
- [x] **ContextVar 替代 user_id 串参**（hermes `hermes_constants.py`）
- [x] **default profile = 根目录**（hermes profile 模式）

### 可借鉴清单

**P1**
- [ ] **profile create/clone/export**（hermes `profiles.py:664-826`）：`ethan profile create/clone/delete/export/import`
- [ ] **per-profile HOME 隔离**（hermes `get_subprocess_home`）：ACP spawn 注入 HOME，隔离 git/ssh 凭证
- [ ] **channel→profile binding**（openclaw bindings）：lark 绑定到特定 profile 而非永远 default
- [ ] **per-profile 心跳**：`profiles/<name>/system/heartbeat.md` + 独立调度
- [ ] **auth.json 凭证存储**：API key/OAuth 抽到 per-profile，支持 refresh + 冷却

**P2**
- [ ] **心跳 ack/dedup/静默时段**（openclaw heartbeat-runner）：空回复跳过 + 重复抑制 + active hours
- [ ] **cron 工具集限制**（hermes）：定时触发的 agent 用 `toolset="schedule"` 子集，防递归建 cron
- [ ] **session scope: per-sender vs global**（openclaw）：lark 可选共享会话或 per-chat
- [ ] **profile 元数据 + 自动描述**（hermes profile.yaml）：description/role 供路由

**P3**
- [ ] **agent 与 session 分离**（openclaw agent-scope）：一个 profile 多 session，session key 路由
- [ ] **subagents 框架**（openclaw subagent-registry）：agent spawn 子 agent，带深度限制 + 工具 allowlist
- [ ] **per-profile 工具策略**（openclaw tool-policy）：profile 配置 tools.allow/deny
- [ ] **per-profile skill allowlist**（openclaw）：profile 配置 skill 子集

---

## 待重构

### repl.py 拆分（844 行 → 包）

`ethan/interface/repl.py` 单文件已膨胀到 800+ 行，职责过多（session 管理 + 主循环 + 流式渲染 + 斜杠命令 + onboarding + 配置编辑）。拆成 `ethan/interface/repl/` 包：

| 新文件 | 内容 | 来源行 |
|--------|------|--------|
| `repl/__init__.py` | 导出 `run_repl`/`run_once`/`ProfileSwitchException` | — |
| `repl/toolbar.py` | `_PT_STYLE`/`_make_toolbar`/`_shorten_path`/`_format_duration` | 35-120 |
| `repl/banner.py` | `_banner`/`_print_history` | 123-167 |
| `repl/slash_commands.py` | `_handle_slash_command`/`SlashCompleter`/`_SLASH_COMMANDS`/`ProfileSwitchException` | 55-86, 232-440 |
| `repl/onboarding.py` | `run_provider_setup`/`run_first_time_onboarding` | 384-475 |
| `repl/render.py` | 流式渲染逻辑（`_consume_stream` 闭包抽成函数）| 612-760 |
| `repl/core.py` | 瘦身后的 `run_repl`（session 恢复 + 主循环 + 退出清理）| 348-765 剩余 |

目标：`repl/core.py` < 200 行，无单文件超 600 行。

注意事项：
- `_consume_stream` 是 `run_repl` 内的闭包，依赖大量 nonlocal 变量（full/thought/first_chunk 等），拆分时需把这些状态收进一个 `StreamState` dataclass 传入
- `run_repl` 里直接操作 `store._db.execute` 绕过 SessionStore（570-574 行），顺手改用 `SessionStore.persist_inmemory(session)` 正规化
- `/config` 编辑器已拆到 `ethan/interface/config_editor.py`，`/token`/`/skills` 等小命令随 slash_commands.py 走

---

## 技术选型

| 用途 | 库 | 版本 | 状态 |
|------|----|------|------|
| 异步运行时 | `asyncio` + `uvloop` | 0.22+ | ✅ |
| Claude API | `anthropic` | 0.109+ | ✅ |
| OpenAI 兼容 | `openai` | 2.41+ | ✅ |
| CLI 框架 | `typer` | 0.26+ | ✅ |
| TUI / REPL | `prompt_toolkit` + `rich` | — | ✅ |
| 配置管理 | `pydantic` + `pyyaml` | 2.x | ✅ |
| 定时任务 | `APScheduler` | 3.x | ✅ |
| 数据持久化 | `aiosqlite` | — | ✅ |
| HTTP API | `FastAPI` + `uvicorn` | — | ✅ |
| 向量检索 | `sqlite-vec` | — | ✅ |
| Web UI | `Next.js` + `shadcn/ui` | 16+ | ✅ |
| 飞书 SDK | `lark-oapi` | — | ✅ |

---

## 微信接入（待实现）

参考 https://cloud.tencent.com/developer/article/2651968 ，用腾讯 `@tencent-weixin/openclaw-weixin` 的 HTTP API 协议（`@tencent-weixin/openclaw-weixin-cli` 只是安装器，实际逻辑要自己用 Python 实现 HTTP 调用）。

### 与飞书的关键区别
- 收消息：HTTP 长轮询 `ilink/bot/getupdates`（游标 `get_updates_buf` 增量同步，hold 35s），不是 WebSocket/CLI
- 发消息：HTTP POST `ilink/bot/sendmessage`
- 鉴权：扫码登录（`get_bot_qrcode` → 长轮询 `get_qrcode_status` 状态机 wait/scaned/expired/confirmed → 拿 `bot_token` + `ilink_bot_id`），凭证存 `~/.ethan/.secrets/weixin_token.json`（0600）
- 每次请求 Header：`AuthorizationType: ilink_bot_token`、`Authorization: Bearer <token>`、`X-WECHAT-UIN`: 随机 uint32 base64

### ⚠️ 体验限制
微信**不支持 patch/编辑已发送消息**（飞书的流式编辑效果做不到）。只能：
- 等 agent 完整回复后一次性 `sendmessage`（推荐，干净）
- 或发多条新消息追加（刷屏，不推荐）
- `ilink/bot/sendtyping` 只能发"正在输入"状态，不能更新内容

→ 微信渠道采用「sendtyping 指示 + 一次性发完整回复」策略，不做流式 patch。

### 实现要点
1. 新建 `ethan/interface/weixin_events.py`：长轮询收消息 + sendmessage 回复，结构对齐 `lark_events.py`
2. 新建 `ethan/interface/weixin_auth.py`：扫码登录流程（CLI 引导 `ethan channel add weixin`）
3. config 加 `weixin` 段（bot_token / ilink_bot_id / base_url）
4. `ethan channel add weixin` 引导扫码登录（检测/安装 weixin-cli？或纯 HTTP 实现）
5. api.py lifespan 启动 `start_weixin_listener()`
6. 复用 Agent + WorkingMemory + session 机制（channel="weixin"）
7. 支持 /command（与飞书共用一套命令逻辑）

### 命令实现（飞书 + 微信共用）
`/command` 在飞书/微信消息里识别，先于 agent 处理：
- `/new` — 清当前会话上下文（新建 session，保留飞书 chat→session 映射指向新 session）
- `/help` — 列出可用命令
- `/model <id>` — 切模型
- `/token` — 显示当前 web token
后续可扩展。命令解析逻辑抽到 `ethan/interface/channel_commands.py`，飞书/微信共用。
