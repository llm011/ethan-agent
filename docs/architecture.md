# 架构总览

## 当前执行主链与兼容边界

HTTP 对话由 `ethan/interface/routers/chat.py` 建立 `ChatRun`，经 `producers.py` 兼容门面进入 `producer_native.py`；`ethan/kernel/dispatch.py::build_runner()` 选择执行内核。原生内核复用已构造的 Agent，`Agent.chat/stream_chat` 经独立传输政策调用 `ethan/core/agent_loop.py::run_loop()`；外部内核走各自 ACP/CLI，不运行这套原生循环。

原生持久会话由 `core/checkpoint_lifecycle.py` / `core/run_checkpoint.py` 记录检查点；最终 UI 消息与逐轮 wire 由 `memory/session_messages.py` / `session_wire.py` 同事务提交。`RunManager` 的 SSE 缓冲是进程内回放，不是跨重启执行队列，也不自动重放未知副作用。下方图片与 diagram-source 保留早期原生 ReAct 示意，不代表所有渠道、内核都经过相同链路。

## 设计目标

Ethan 是个人 AI Agent，可单轮运行或长期常驻。核心使用 `asyncio`；文件 I/O、部分 SQLite 写入等通过后台线程执行，不是所有操作都纯异步。核心目标：

- **多模型**：同时支持 Claude（Anthropic 原生协议）和 GPT/本地模型（OpenAI 兼容协议）
- **记忆**：跨会话的持久记忆 + 自动压缩 + 结构化记忆管道
- **Skill**：可手写、可从经验自动生成的知识模块
- **调度**：定时任务、心跳机制
- **工具**：Shell、文件、Web、MCP 协议扩展
- **多端**：CLI / Web UI / 飞书 / 桌面端（Tauri，macOS + Windows）

---

## 模块全景

![模块全景](./images/architecture-overview.jpg)
<!-- diagram-source
```
┌──────────────────────────────────────────────────────────────────┐
│                          Interface 层                             │
│ CLI (REPL) │ FastAPI (HTTP/SSE) │ Web UI (Next.js 16) │ Desktop │ Lark │
└───────────┴────────────────────┴─────────────────────┴─────────┴─────┘
                        │ 用户输入 / 定时触发
                        ▼
             ┌──────────────────────┐
             │   Fast-path Router   │  ← 简单命令在此短路，不进 Agent Loop
             └──────────┬───────────┘
                        │ 复杂请求
                        ▼
┌─────────────────────────────────────────────────────────┐
│                    Core Agent Loop                       │
│         ReAct：Thought → Action → Observation → …       │
└──┬─────────────┬──────────────┬──────────────┬──────────┘
   │             │              │              │
   ▼             ▼              ▼              ▼
┌──────┐   ┌─────────┐   ┌──────────┐   ┌──────────┐
│Memory│   │ Skills  │   │  Tools   │   │Scheduler │
│ 系统  │   │  系统   │   │   系统   │   │  调度器  │
└──────┘   └─────────┘   └────┬─────┘   └──────────┘
                               │
                ┌──────────────┼──────────────┐
                ▼              ▼              ▼
         ┌──────────┐  ┌────────────┐  ┌──────────────┐
         │ Provider │  │ Knowledge  │  │ Search Tools │
         │ 层       │  │ Base       │  │ (rg / fd)    │
         │Anthropic │  │(sqlite-vec)│  └──────────────┘
         │OpenAI    │  └────────────┘
         └──────────┘
```
-->

---

## 各模块职责

### Provider 层 (`ethan/providers/`)
负责与 LLM API 通信，屏蔽不同厂商协议的差异。对上层只暴露统一的 `BaseProvider` 接口。
→ 详见 [providers.md](./providers.md)

### Core Agent Loop (`ethan/core/agent.py` / `ethan/core/agent_loop.py`)
`agent.py` 保留公共接口与兼容 re-export；`agent_loop.py` 是 chat/stream 共用的七步编排，生成与工具政策分别在 `agent_generation.py`、`agent_tool_phase.py`。协调 Provider、Tools、Memory、Skills，仅描述原生内核。
→ 详见 [agent-loop.md](./agent-loop.md)

### 工具系统 (`ethan/tools/`)
定义 `BaseTool` 抽象，通过 `ToolRegistry` 注册，由 `ToolExecutor` 并发执行。
→ 详见 [tools.md](./tools.md)

### 记忆系统 (`ethan/memory/`)
核心是结构化记忆管道（`memory.db` 是唯一事实源），周围保留 4 个卫星组件：Session / Working Memory / User Profile / Playbook。
 详见 [memory.md](./memory.md) 与新旧对比 [memory/unification.md](./memory/unification.md)

### Skill 系统 (`ethan/skills/`)
从 Markdown 文件加载 Skill，注入 system prompt。支持从经验自动生成新 Skill（Hermes 风格）。
→ 详见 [skills.md](./skills.md)

### 调度器 (`ethan/scheduler/`)
基于 APScheduler，支持 cron 表达式和 interval。Job 持久化到 SQLite，重启后自动恢复。
→ 详见 [scheduler.md](./scheduler.md)

### Web UI (`web/`)
Next.js 16 App Router 构建的浏览器界面，通过 FastAPI SSE 与后端通信。路由包括 `/chat`、`/chat/[id]`、`/memory`、`/knowledge`、`/schedule`、`/skills`、`/sessions`、`/settings`、`/channels`。消息气泡显示 TTFT 耗时，流式工具调用过程实时渲染。

### 桌面端 (`desktop/`)
基于 Tauri 2 的原生桌面应用，内嵌 Web UI（React 19 + Vite 构建），支持 macOS（aarch64 + x86_64）和 Windows。CI 在打 `v*` tag 时通过 `publish-desktop.yml` 自动构建并发布到 GitHub Release。详见 [interface.md](./interface.md)。

### 飞书 / Lark 集成 (`ethan/interface/channels/lark/events.py`)
基于 **WebSocket 长连接**方案：`ethan serve` 启动时自动调用 `lark-cli event consume im.message.receive_v1` 建立长连接，无需公网 IP。收到消息后先加 THINKING 表情确认收到，随后流式回复——工具进度走 post 富文本气泡、最终回答走 interactive 卡片（流式编辑）；`ui_card` 工具产出的自定义卡片（对比/排行/统计/时间轴）作为增量额外补发一条 interactive 卡片。`chat_id` → `session_id` 映射持久化到 JSON 文件。实现按职责拆分到同目录子模块：`render`（消息渲染）、`send`（收发 IO）、`stream`（消息处理 + Agent 流式回复），`events` 仅保留事件消费循环与 start/stop 生命周期并 re-export 公共符号。
→ 详见 [interface.md](./interface.md)

### Fast-path Router
原生路由由 `core/routing.py::evaluate_route()` 返回 fast/full 及 strong/medium/weak 信号强度；medium 不是旧的字数中轨。fast/full 共用 `defaults.max_tool_iterations`，分别采用配置白名单与按需工具激活，不默认广播全量工具。精简模式单独使用 minimal 白名单；流式还有 instant 短路，非流式没有新增该分支。
→ 详见 [routing.md](./routing.md)

### 心跳系统 (`ethan/core/services/heartbeat.py`)
系统内部维护任务，启动时作为后台 asyncio 任务运行，每 N 分钟执行一次：画像分区压缩、执行 `~/.ethan/system/heartbeat.md` 中定义的周期性任务。与用户管理的 Scheduler（APScheduler）独立运行。（长期记忆的去重与复评由结构化记忆管道的准入与夜间统一沉淀负责，见 memory.md）
→ 详见 [heartbeat.md](./heartbeat.md)

### 知识库 (`ethan/knowledge/`)
`registry.py::get_knowledge_backend()` 按配置选择 filesystem / obsidian / external / notion 后端，与长期记忆库分离。本地索引提供关键词、向量与混合检索（`index.py`、`index_vectors.py`、`ranking.py`），具体能力取决于后端；Agent 通过 `tools/builtin/knowledge.py`，HTTP 通过 `interface/routers/knowledge.py` 的 `/api/knowledge/search` 与 `/api/knowledge/read` 访问有界证据。

### Prompt Caching (`ethan/providers/anthropic.py`)
Anthropic Provider 按 `Current time:` 将 system prompt 分块；画像、纠正准则和记忆提示属于分界点之前的准静态层，命中技能正文等位于动态层。未禁用缓存时稳定块及首个工具定义附 `cache_control: ephemeral`。Anthropic 官方默认 5 分钟 ephemeral 缓存的命中输入单价为 0.1×（写入另计），兼容网关不保证该语义或命中。请求仍完整发送、不释放上下文窗口；延迟与费用收益须实测，旧 29.7K tokens 为历史样本，当前体积用 `python -m tests.bench_prompt_size` 测量。
→ 详见 [caching.md](./caching.md) 与 [agent-loop.md](./agent-loop.md) 的系统提示词构建章节

---

## 数据流（早期原生对话示意）

下图不是当前调用栈：当前实际循环入口是 `core/agent_loop.py`，工具执行器仍位于 `tools/registry.py`；收尾抽取由 `interface/routers/tasks.py::_maybe_consolidate()` 编排结构化记忆，而非所有回复固定每 3 轮执行旧 consolidator。CLI 不必经过 HTTP producer，外部内核也不必调用 Ethan Provider。

![数据流](./images/architecture-dataflow.jpg)
<!-- diagram-source
```
用户输入
   │
   ▼
[interface/cli.py] 构造 Message(role="user", content=...)
   │
   ▼
[core/agent.py] Agent.chat(messages)
   ├─ 从 SkillRegistry 选取相关 Skill → 追加到 system prompt
   ├─ 从 Memory 加载工作记忆
   │
   ▼
[providers/manager.py] create_provider(model) 路由到对应 Provider
   │
   ▼
[providers/anthropic.py 或 openai_compat.py] 调用 LLM API
   │
   ▼
返回 Message
   ├─ 如果 is_tool_call → [tools/registry.py] ToolExecutor 并发执行
   │       └─ tool 结果追加到 messages，继续循环
   └─ 如果是普通回复 → 返回给用户
                    └─ [memory/consolidator.py] 每3轮触发记忆压缩
```
-->

---

## 技术选型

| 用途 | 库 | 版本 | 理由 |
|------|----|------|------|
| 异步运行时 | `asyncio` | Python 运行时 | 事件循环；不要求安装 uvloop |
| Claude API | `anthropic` | 0.109+ | 官方 SDK，streaming + tool_use |
| OpenAI 兼容 | `openai` | 2.41+ | base_url 可配置，覆盖 GPT/Ollama |
| 定时任务 | `APScheduler` | 3.x | 成熟，SQLite 持久化 |
| 数据持久化 | `SQLite` + `aiosqlite` | — | 零依赖，本地足够 |
| 配置管理 | Pydantic `BaseModel` + YAML + `python-dotenv` | — | config.py 显式合并配置与环境覆盖，不是 pydantic-settings API |
| HTTP API | `FastAPI` + `uvicorn` | — | 异步，SSE/WebSocket streaming |
| 包管理 | `uv` | 0.11+ | 速度快，已安装 |

---

## 目录结构

```
ethan-ai/
├── ethan/
│   ├── core/
│   │   ├── agent.py          # Agent 公共接口与兼容门面
│   │   ├── agent_loop.py     # 原生七步循环（chat/stream共用编排）
│   │   ├── config.py         # 全局配置（Pydantic）
│   │   └── services/
│   │       ├── heartbeat.py  # 系统心跳
│   │       ├── nightly_schedule.py  # 夜间记忆整理的调度纯逻辑（固定目标日 + 有界补跑）
│   │       └── onboarding.py # 新用户引导
│   ├── providers/
│   │   ├── base.py           # 抽象 Provider 接口
│   │   ├── anthropic.py      # Claude 原生 SDK（含 Prompt Caching）
│   │   ├── openai_compat.py  # OpenAI 兼容协议
│   │   └── manager.py        # Provider 路由
│   ├── memory/
│   │   ├── session.py        # Session 持久化（SQLite + 轮转归档）
│   │   ├── working.py        # 三层工作记忆（hot/warm/cold）
│   │   ├── consolidator.py   # 记忆压缩（廉价模型）
│   │   ├── store.py          # MemoryStore（结构化记忆唯一事实源，替代已退役的 FactStore）
│   │   ├── extractors.py     # StructuredMemoryExtractor（<3 轮即时 + 每 3 轮主模型增量提取 JSON 候选）
│   │   ├── admission.py      # AdmissionPolicy（确定性准入：explicit/observed/corrected 决策）
│   │   ├── recall.py         # build_structured_recall（FTS5 + BGE 向量混合召回，RRF 融合）
│   │   ├── records.py        # 维度注册表 + prompt 生成（声明式扩展，custom.* 兜底）
│   │   ├── dimensions.py     # 64 维度白名单与场景结构体
│   │   ├── nightly_consolidation.py  # 夜间统一沉淀（结构化复评 + 做梦合并为单一编排）
│   │   ├── structured_consolidation.py  # 结构化每日沉淀（重提取 / pending 复评 / TTL / 日摘要）
│   │   ├── daily_consolidation.py  # 做梦：信号精炼 → insight → embedding 去重 → 入向量库
│   │   ├── stock_reconcile.py  # 存量对账预览（只读：疑似重复 / 有纠正证据的更新 / 冲突）
│   │   ├── canonical.py    # 确定性事实值（任职组织等），目前只供只读预览使用
│   │   ├── memory_vectors.py # memory 向量索引重建（自愈漂移）+ 准入语义配对
│   │   ├── legacy_migration.py # 旧 facts.json → memories 一次性幂等迁移
│   │   ├── procedures.py     # ProcedureStore（行为准则 playbook，success_patterns 已退役）
│   │   ├── signals.py        # 信号检测 + 关键词提取
│   │   ├── persistent.py     # 持久化基类
│   │   ├── api_keys.py       # memory API 鉴权
│   │   ├── vector_store.py   # sqlite-vec 向量存储
│   │   ├── embeddings.py     # Embedding 生成（BGE-small-zh INT8 512-dim）
│   │   └── session_wire.py   # 逐轮协议历史的原子保存
│   ├── knowledge/            # 知识库后端与独立本地索引
│   ├── kernel/               # 原生 / ACP / CLI 执行内核
│   ├── skills/
│   │   ├── loader.py         # 双来源加载（内置 + 用户）
│   │   ├── registry.py       # 关键词匹配 + 语义补召回 + 注入
│   │   ├── router.py         # 可选语义路由器（BGE INT8 + LR 头）
│   │   ├── generator.py      # 从经验自动生成 Skill
│   │   ├── channels/         # 内置 Skill：渠道管理
│   │   ├── lark-im/          # 内置 Skill：飞书 IM 操作
│   │   └── home-assistant/   # 内置 Skill：智能家居控制
│   ├── tools/
│   │   ├── base.py           # BaseTool 抽象
│   │   ├── registry.py       # ToolRegistry + ToolExecutor
│   │   └── builtin/
│   │       ├── shell.py      # Shell 命令执行
│   │       ├── file.py       # 文件读写列出
│   │       ├── web.py        # 网页抓取
│   │       ├── web_search.py # DuckDuckGo 搜索
│   │       ├── rg_search.py  # ripgrep 全文搜索
│   │       ├── fd_find.py    # fd 文件查找
│   │       ├── schedule.py   # 定时任务管理
│   │       ├── knowledge.py  # 知识库工具
│   │       └── acp.py        # 委托 Coding Agent
│   ├── scheduler/
│   │   └── cron.py           # APScheduler（SQLite 持久化）
│   ├── acp/
│   │   ├── __init__.py       # ACP 复杂度判断 + 委托执行（三套 Coding Agent JSON 流 + 多轮续接）
│   │   └── mirror.py         # 委派镜像会话（落 Ethan session + 注册 RunManager run 实时推送）
│   └── interface/
│       ├── cli.py            # Typer CLI（含延迟导入优化）
│       ├── api.py            # FastAPI HTTP + SSE
│       ├── repl/             # 交互式 REPL（prompt_toolkit）
│       ├── channels/
│       │   ├── lark/         # 飞书 Bot（WebSocket 长连接）
│       │   └── wechat/       # 微信接入
│       └── commands/         # 子命令（model/provider/session/skill/schedule）
├── web/                      # Next.js 16 Web UI
├── desktop/                  # Tauri 2 桌面应用（React 19 + Vite + Rust）
│   ├── src/                  # 前端源码（复用 web/ 组件）
│   ├── src-tauri/            # Rust 后端 + tauri.conf.json + Cargo.toml
│   └── package.json
├── docs/                     # 本文档体系
├── .env                      # API Key 配置（不入 git）
└── PLAN.md                   # 开发计划
```
