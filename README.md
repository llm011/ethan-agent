# Ethan Agent v2

Experimental recall improvements protect lexical relevance gaps and add title-field evidence plus bounded candidate coverage reranking. These changes are under evaluation, not a claim of 90% recall; see [recall experiments](docs/knowledge-recall.md).

Local knowledge search fuses best-per-document lexical/vector candidates with lexical-first weights and caches lightweight chunk metadata to avoid repeated random joins. Sync reads identity/stat metadata, not every document body. Shared Web/Desktop backend; see [ranking and evaluation limits](docs/knowledge-ranking.md).

File writes/edits now return code-generated verification receipts, support nonmutating previews and optional version checks, and reread exact bytes after writing. Shared backend behavior covers Web/Desktop; existing consent remains unchanged. See [execution harness and limits](docs/execution-harness.md).

Web/Desktop Markdown tables disable horizontal edge overscroll while keeping normal horizontal scrolling and vertical scroll chaining, with theme-aware background fallback. See [table scrolling](docs/table-overscroll.md) for verification and native WebView limits.

Web/Desktop conversation sharing defaults to a window-fitting preview with margins and visual Markdown editing. Turning off role/time also hides attribution; desktop image copying uses the native clipboard, while Web requires HTTPS/localhost and clipboard permission. See [sharing](docs/interface.md#对话分享).

Streaming replies preserve every text delta verbatim, including repeated Markdown delimiters and punctuation; replay deduplication uses event IDs, not text content. This shared backend fix covers Web/Desktop and other channels. See [stream integrity](docs/chat-stream-replay.md).

Scheduler idle waits are capped at 30 seconds to recheck wall-clock deadlines after sleep. This checks only the job store, not models; sleeping computers cannot execute tasks, and existing pause/misfire policies remain unchanged. See [scheduler](docs/scheduler.md).

> 个人 AI Agent —— 多内核驱动、可插拔工具、跨端（Web / Desktop / Android）

Web/Desktop schedules offer live frontend filtering by task name or content, including paused and future tasks in the selected scene. Clear the query to restore the original date view. See [schedule search](docs/schedule-filter.md).

Web/Desktop: Ctrl+F / Cmd+F finds literal text across the full current conversation, with match counts, exact previous/next highlighting and Escape to close; reopening keeps the query. Original Markdown, cards and reading annotations stay intact; rendered thoughts and actions parameters/results are searchable. See [conversation find](docs/conversation-find.md).

Expanded actions lists and individual tool details offer a bottom collapse control in Web/Desktop and Android; iOS tool details offer the same control. Collapsing only changes the view and never cancels a running tool.

Tool-call compatibility: DSML tags accept whitespace between the prefix and tag name (e.g. `｜｜DSML｜｜ invoke`), preserving arguments instead of leaking the call into chat text. See [provider compatibility](docs/providers.md#文本型工具调用网关把-tool-call-序列化成了正文).

[![Version](https://img.shields.io/badge/version-1.0.0b6-orange)](https://pypi.org/project/ethan-agent/)
[![License](https://img.shields.io/badge/license-MIT-blue)](LICENSE)
[![Python](https://img.shields.io/badge/python-3.12+-blue.svg)](https://www.python.org/)

---

## 🚀 快速开始

```bash
# 安装
pip install ethan-agent

# 交互式 REPL
ethan

# 单轮对话
ethan -p "帮我看下这个仓库的结构"

# 启动 Web/API 服务（前台）
ethan serve

# 装成开机自启的后台服务（macOS launchd）
ethan server install

# 服务管理
ethan server status      # 查看状态
ethan server restart     # 重启
ethan server stop        # 停止
ethan server uninstall   # 卸载开机自启
```

服务默认监听 `8900`。启动后浏览器打开 `http://localhost:8900` 即可使用 Web 界面。

Web / Desktop 恢复登录时，仅在已保存的非空 token 验证成功后修复图片认证 Cookie；验证失败或空 token 不写 Cookie，恢复期间的注销/新登录不会被旧结果覆盖。见 [图片认证恢复](docs/image-auth-recovery.md)。

Web / Desktop 回复恢复按本流占位 ID 与服务器消息 ID 归并，保留合法旁路与不同轮相同正文；fresh-page 收尾后不接受迟到刷新。SSE 重连带 `Last-Event-ID` 与 `run_id`，只补收新事件，不重复正文，也不会把旧流接到新一轮。看门狗只诊断静默并兜底异常退出，不再因长工具无输出而自动杀任务；用户停止与系统中断分别落库。见 [回复流恢复](docs/chat-stream-replay.md)。源码回归不代表具体用户会话已确诊或已部署。

Session crash recovery runs once per configured user (including the default profile) during real API startup, before channels, heartbeat or scheduling start. It marks stale running messages/background tasks interrupted; maintenance connections, repeated init and singleton reconnects leave live runs untouched. Partial results remain available for manual continuation; no automatic replay. See [startup recovery](docs/session-startup-recovery.md).

### Docker 部署（服务器 / NAS）

```bash
# 从 release 下载部署文件，或用仓库里的 deploy/ 目录
curl -LO https://github.com/llm011/ethan-agent/releases/latest/download/docker-compose.yml
curl -LO https://github.com/llm011/ethan-agent/releases/latest/download/.env.example
cp .env.example .env    # 按需改端口、数据目录

docker compose up -d
```

镜像：`ghcr.io/llm011/ethan-agent:latest`（linux/amd64 + linux/arm64）。
`deploy/` 下还有 `docker-compose.nas.yml`（群晖等 NAS）与 `docker-compose.searxng.yml`（自带搜索后端）。

> **`ethan serve` 与 `ethan server` 是两件事**：
> `serve` 在前台跑 API 服务（子命令只有 `stop`）；
> `server` 管理 macOS launchd 后台服务（`install` / `uninstall` / `restart` / `stop` / `status`）。

---

## 原生循环结构

各项优化的合并与验证证据见 [优化计划最新记录](docs/agent-loop-optimization-plan.md#本轮源码复核与补完2026-11-26)；源码完成不代表三天线上收益已验收。
只读观察 #499、缓存字段覆盖 #500、受控 A/B #501 与覆盖分类 #502 均已合并；#500 原始缓存 hook 已随 Backend b56 部署。2026-11-26 三题合成问答共9次真实调用（A6/B3、均score2，B无额外召回），只证明强制首轮召回A对照下的受控结果，保留此前两次失败。72小时、缓存≥80%、工具错误≤1%与生产用户持续质量仍未通过；历史cache=0不证明上游真零命中。
Web 成本报表已部署；Backend 已部署含 #501/#502 的 main `4d56ccb0`，重启后匿名 health=ok、版本 b57；Desktop b54 arm64 app/DMG 已实际构建、安装并完成本地严格签名验证，未打断当前应用、下次启动才生效，无公开发版或公证。心跳仍 disabled/15分钟，不自动启用。分项证据与边界见 [继续真实验收](docs/agent-loop-optimization-plan.md#继续真实验收2026-11-26未把实现冒充达标)。

`Agent.chat` 与 `stream_chat` 共用七步编排，生成/工具执行保留各自传输政策；
不通过公开流式接口拼接替代 chat。循环核心各文件均 ≤700 行，详见 [Agent Loop](docs/agent-loop.md)。

新 owner 会话首轮准备一次本地记忆快照，独立于 System Prompt 并跨重启重用；
非主人/minimal/instant 不准备，后续仍可按需 recall。见 [首轮记忆](docs/session-memory.md)。
离线 A/B probe 支持 `--baseline-mode natural`：A 关闭快照但不强制召回，B 正常准备快照，双方工具/系统策略/采样相同；默认仍为 `controlled`。报告显式标注模式，仅覆盖三题合成 fixture；新增能力与 dry/stub 测试不代表自然模式真实模型或生产质量已验收。
新报告顶层 `rubric_version=v2`：拒绝任何层级重复 JSON 键，学习三题分钟须为正整数且非 bool；保持精确 facts、候选与总额门槛，出行费用仍可为小数。匿名 rubric 原因及每调用工具可用/返回数量仅用于未来诊断；历史未标版本报告为 legacy v1，不改写或重评分，也不能解释过去未保存答案的失败。

默认 `ethan/defaults/system/agent.md` 正文由 7,051 精简至 5,948 字符，低于 6,000 字符预算；保留危险操作分级、密钥访问限制与知识写入分流，仅调整发布模板，不覆盖用户运行时定制文件。详见 [系统提示词构建](docs/agent-loop.md#系统提示词构建_build_system)。

## RouteDecision

路由同时记录 `fast/full` 档位和 `strong/medium/weak` 信号强度：明确技能命中提前装载正文与引用工具，
不确定时保守 full，不改变迭代预算，也不放宽非主人权限。关键词仅 `*` 为通配，其他字符按字面匹配。
详见 [路由决策](docs/routing.md)。

原生多工具轮的 reasoning 与 tool-call ID 单独持久化，最终 UI 汇总消息与 wire 历史同事务提交；
下一请求只展开完整配对轮次。见 [协议历史](docs/wire-transcripts.md)。
官方 DeepSeek 已知端点/型号的带工具请求不会因最近一轮空 reasoning 丢弃较早思考；真实 SDK→本地 HTTP→临时 SQLite 回归覆盖原文配对与篡改400，仅是离线契约，不证明官方线上或 Trae 透传验收。见 [协议边界](docs/agent-loop.md#deepseek-历史回传与离线-http-契约)。

持久原生会话按 iteration、授权前与单个工具完成保存检查点；续跑保留完成事实，未知副作用禁止自动重放。
外部内核不自动重连原进程。见 [运行检查点](docs/run-checkpoints.md)。

定时执行会话按 `source=schedule` 分类（兼容旧标题前缀），重命名后仍只进入定时菜单；创建任务的普通聊天保持独立。Web/Desktop 同步，见 [定时会话隔离](docs/scheduler.md)。

## 定时任务成本

Web/Desktop 定时任务支持近 7 天成本报表，展示真实输入与缓存 token、最终运行次数及平均工具步数；按消息精确归因，无法归因的历史明确提示。见 [成本报表](docs/schedule-cost.md)。

原生 OpenAI 兼容响应默认附带仅数字/布尔的缓存字段覆盖观测；既有 token 与 UI 不变，缺字段不再视为真实零缓存。无需额外请求，不记录提示词、哈希或身份信息。见 [缓存字段覆盖](docs/schedule-cost.md#缓存字段覆盖观测)。

只读验收脚本 `scripts/observe_agent_loop_acceptance.py` 校验缓存样本计数与完整覆盖，旧三字段 usage 明确为 unknown；默认单次、不发模型请求、不装 cron，未满 72 小时不会通过。见 [只读验收采样](docs/schedule-cost.md#只读验收采样)。

## 安全事件与心跳检查

外部事件默认关闭；显式启用并配置专用 HMAC 后支持 GitHub push/CI 与受限告警，仅生成无工具人工复核摘要。
GitHub 已记录签名正文按 body 摘要去重，改 delivery id 不重复唤醒；空回复失败关闭，不调用无策略重试。
旧账本无法追溯未保存正文的摘要。可选本地变化检查跳过无变化心跳；未配置时保留原周期任务。
见 [事件触发](docs/event-triggers.md)。

## 🧠 多内核

内核决定「由谁执行这一轮对话」。原生内核用 Ethan 的全部能力；外部内核把执行权
交给对应 CLI（Claude Code / Codex / OpenCode / Antigravity / DSH / Pi），各有自己的模型与工具。

| 内核 | 需要 | 可用 Ethan 的工具 |
|---|---|---|
| `ethan` | 内置 | ✅ 原生 |
| `claude_code` | `claude` CLI | ✅ 经 MCP 注入 |
| `dsh` | `dsh` CLI | ✅ 经 ACP `mcp_servers` 注入 |
| `opencode` | `opencode` CLI | ✅ 经 ACP `mcp_servers` 注入 |
| `antigravity` | `agy` CLI | ✅ 经 ACP `mcp_servers` 注入 |
| `codex` | `codex` CLI | ❌ 仅自带工具 |
| `pi` | `pi` CLI | ❌ 仅自带工具 |

**「可用 Ethan 的工具」是什么意思**：外部内核保留自己的大脑（规划/推理），但通过
`/kernel-tools` 这个 MCP 端点拿到 Ethan 的 58 个工具——搜索、知识库、文件、OCR、
技能与记忆（`skill_list` / `skill_read` / `recall_memory` / `memory_write`）等。
于是它既能用自己擅长的能力，又能用 Ethan 的手脚干活。

光把工具挂上去还不够：外部内核看不到 Ethan 的系统提示词，不知道「有这些技能」
「该在什么时候召回记忆」。所以派发时还会前置：
1. **简报表与每轮技能匹配**：技能索引 + 按 Skill frontmatter（`trigger` / `modes` /
   `channels` / `category`）每轮自动匹配并注入 `<relevant_skills>` 或
   `<matched_skills_brief>` + 「涉及个人上下文先调 `ethan_recall_memory`」+「值得长期记住的事调
   `ethan_memory_write`」。没共享工具的内核（Codex / Pi）不带这部分，免得教它们调不存在的工具。
2. **分层上下文注入（`defaults.kernel.inject_context`）**：默认 `rules_profile`
   注入 `soul.md`（主人权限/安全红线/密钥铁律）、`user_profile.md`（我的画像）与
   `<behavioral_guidelines>`（纠错准则），保留外部内核原生语气；也可在设置页切为
   `full`（连同 `identity.md` 与模式人设一起注入）或 `off`（关闭）。

**附图**：外部内核的 ACP 传输层基本都声明 `promptCapabilities.image=false`（dsh
实测直接拒收 inline 图片），所以图片不走 base64，而是**存盘后附本地绝对路径**。
只给位置，不指定用什么工具读——拒收的是传输格式，不是模型不能识图。

注入不污染用户环境：`mcp_servers` 是 ACP `new_session()` 的每次调用参数，
不写入 `~/.dsh` / `~/.claude`。DSH 自带的工具全部保留，只多出 `mcp__ethan__*` 前缀的那批。

**切换内核**：设置页「AI 内核」标签，或

```bash
curl -X POST localhost:8900/api/kernels/select \
  -H "Authorization: Bearer $TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"kind": "dsh"}'
```

依赖缺失时**自动安装**；装不上则拒绝切换并保留原内核（返回 409）。

详见 [内核架构](docs/kernel-architecture.md)。

---

## 🧬 记忆体系

`memory.db` 是用户事实的唯一事实源，不是简单向量库：

- **增量提取**：短会话（<3 轮）即时提取；之后每 3 轮提取带 **原文 quote 佐证**的候选
  （quote 必须是用户消息的精确子串，防止模型臆造）
- **确定性准入**：`explicit`（用户明说）立即生效；`observed`（观察推断）需
  ≥2 个独立 session 复证才晋升
- **分层维度**：`preference.tools` / `decision.chosen` / `activity.project` /
  `methodology.execution_workflow` 这类点分维度（实测在用 80+ 个），带置信度与重要度
- **可回溯**：`evidence_level` 区分 explicit / inferred / corrected；
  支持 TTL 过期、`supersede` 纠正链（改了哪条、什么时候改的）、遗忘脱敏

记忆不是塞进 prompt 就完事——召回经过语义路由，只取当前问题相关的部分。

详见 [记忆](docs/memory.md) · [语义路由](docs/semantic-router.md)。

---

## 🎭 模式

模式是**人格/语气**切换，与内核正交：

- 工作助手（默认）
- 精简模式
- 法律专家
- 苏念 · 陪伴倾听

---

## 🛠️ 工具

内置 60+ 工具，按需广播（fast / full 路由档）。

| 类别 | 工具 |
|---|---|
| 搜索 | `web_search`（searxng → deepseek → tavily → duckduckgo → bing）、`web_fetch`、`image_search` |
| 文件 | `file_read` / `file_write` / `file_edit` / `file_list` / `deliver_file` |
| 文档 | `doc_save` / `doc_list` / `doc_read` |
| 知识库 | `knowledge_search` / `knowledge_add` / `knowledge_update` |
| 记忆 | `memory_write` / `memory_search` / `profile_update` |
| 日程 | `schedule_create` / `schedule_list` / `dida_*` |
| 编程 | `code_read` / `code_write` / `code_analyze` / `code_run` / `code_assistant` |
| 浏览器 | `browser_session` / `browser_tab` / `browser_page` / `browser_client` |
| 桌面 | `computer_use` / `desktop_notify` / `desktop_countdown` |
| 多模态 | `ocr_extract_text` / `generate_chart` / `read_image` |
| 其他 | `get_weather` / `lunar_calendar` / `ui_card` / `ask_user` |

工具输出超过 4000 字符会自动压缩，但含 ID/路径/结构化数据的工具（`no_compress`）
原样透传——压缩会把 ID 搅成散文，模型就没法用了。

详见 [工具系统](docs/tools.md)。

---

## 🗣️ 语音

TTS / ASR 后端可配置：

- **edge-tts** — 在线，零安装，跨平台
- **ethan-tts** — 本地，离线、可克隆音色，需要 Apple Silicon + MLX

选本地后端时会**先做系统预检**：非 Apple Silicon 直接拒绝，零安装动作。
服务启动由选择动作触发，不需要敲命令。

详见 [语音](docs/tts.md)。

---

## 🔌 渠道

- **Web** — 内置，浏览器直接访问
- **Desktop** — Tauri 2 应用，支持自动更新
- **Android** — APK，与 Web/Desktop 共享后端
- **飞书** — 机器人，需 `lark-cli`；服务启停联动清理当前应用的闲置事件总线，共享消费者存在时不强杀
- **飞书执行卡片** — 原生折叠运行/完成操作、计划进度与总耗时；SDK 接入 CardKit 实时答案流，接口不可用时回退普通卡片。过程不污染答案，取消/失败明确收尾；完成态步骤展开、过程浅灰折叠、独立彩色终态与易读耗时；展开明细复用原有工具解析器与边界处理，仅适配卡片组件格式。详见 [执行卡片](docs/lark-progress-cards.md)。
- **微信** — iLink 协议
- **CLI** — REPL 交互
- **ACP** — stdio JSON-RPC，供编辑器/IDE 拉起

---

## 📡 API

所有接口在 `/api` 下（表中的路径需加此前缀）：

```bash
GET  /health                      # 健康检查
GET  /models                      # 可用模型列表
POST /chat                        # 对话（stream: true 开启 SSE 流式）
GET  /sessions                    # 会话列表
GET  /sessions/{session_id}       # 会话详情（含消息历史）
GET  /memory/facts                # 记忆列表，分页（limit/offset/total）
GET  /memory/records              # 结构化记忆，分页（可按 type/domain/status 过滤）
GET  /memory/records/search       # 结构化记忆检索
GET  /skills                      # Skill 列表
POST /skills                      # 创建 Skill
POST /skills/evolve               # 手动触发 Skill 自动更新
GET  /schedule                    # 定时任务列表
GET  /system-prompt-preview       # 当前 system prompt 预览
GET  /channels                    # 渠道列表
GET  /knowledge/search            # 中文关键词 + 正文分段混合检索
GET  /knowledge/read              # 稳定引用读取证据；full=true 显式读全文
GET  /ui-resources                # MCP Apps UI 资源：列出
GET  /ui-resources/read?uri=      # MCP Apps UI 资源：读取 HTML + _meta
GET  /kernels                     # 内核列表与可用性
POST /kernels/select              # 切换内核
POST /kernels/context-mode        # 设置外部内核上下文注入档位（off/rules_profile/full）
GET  /tts/backends                # 语音后端可用性
POST /tts/select                  # 切换语音后端
```

交互式文档：服务启动后访问 `/docs`。

Knowledge add/edit runs off the event loop; local writes invalidate the scan TTL for the next incremental retrieval rather than forcing a full-vault scan. SQLite foreign-key indexes keep cascaded cleanup bounded to affected rows; existing databases gain these indexes on open (a one-time build cost). Local add/update/delete/append share a process-local canonical-root lock across backend instances; add uses exclusive creation to avoid filename overwrites. Other-process/external-editor edits are not serialized. See [knowledge docs](docs/knowledge.md).

---

## ⚙️ 配置

全部在 `~/.ethan/config.yaml`，也可用 `ethan setup` 交互式配置。

```yaml
defaults:
  model: provider/model-id
  kernel:
    default: ""                    # "" = 原生 Ethan；可选 dsh / claude_code / opencode / antigravity / codex / pi
    task_rules: {}                 # {"coding": "claude_code"} 按任务类型选内核
    share_tools: all               # all | readonly | off —— 外部内核能用多少 Ethan 的工具
    inject_context: rules_profile  # off | rules_profile | full —— 外部内核上下文注入粒度

network:
  auth_token: "..."        # Web/API 认证
  base_url: ""             # 对外可达地址（内核注入工具时用）

tts:
  backend: edge-tts        # edge-tts | ethan-tts
```

数据目录 `~/.ethan/`：

```
config.yaml          配置文件
db/sessions.db       会话与消息
db/memory.db         长期记忆
system/              tools.md / soul.md / agent.md 等提示词文件
experience/          工具踩坑记录（按需检索，不全文注入 prompt）
memory/              user_profile.md / playbook.json
skills/              自定义技能
knowledge/           知识库
```

---

## 🧪 开发

```bash
git clone https://github.com/llm011/ethan-agent
cd ethan-agent
uv sync --extra dev

pytest tests/ -q          # 1880+ 测试
ruff check .              # lint
python -m tests.bench_prompt_size   # prompt 体积护栏
```

前端（Web / Desktop 双端必须同步）：

```bash
pnpm install
pnpm build:web            # Next.js 静态导出 → ethan/web_dist
pnpm --dir desktop build  # Desktop 前端
pnpm --dir desktop tauri build   # 打桌面安装包
```

⚠️ 改了 `web/` 之后**必须重新 build 并替换 `ethan/web_dist`**，否则新前端路由不会生效——
这个目录在 `.gitignore` 里、不随代码走。典型症状：代码已合并新路由，但点进会话详情页一片空白
（后端数据完好、前端也不报错）。服务启动时会自检产物是否落后于 `web/` 源码并打 WARNING。

Android：

```bash
cd app/android
./gradlew assembleDebug   # 产物：app/build/outputs/apk/debug/
```

详见 [贡献与开发](docs/quickstart.md)。

---

## 🗺️ Roadmap

### 已完成

- 多模型 Provider（Anthropic + OpenAI 兼容：DeepSeek、Gemini、Ollama、聚合网关等）
- ReAct agent loop + 流式输出 + 工具时间线
- 两档路由 fast / full；工具结果超长自动压缩；轮次内去重缓存
- Prompt Caching（Anthropic 稳定层 `cache_control`，命中部分成本 0.1×）
- 分层记忆（工作记忆压缩 → 结构化 fact → 叙事画像）+ 语义召回
- Skill 系统（内置 + 用户自定义 + 渠道过滤）
- 多内核运行时（7 个内核，DSH / Claude Code / OpenCode / Antigravity 可共享 Ethan 工具）
- 定时任务、心跳、后台任务
- 多渠道（Web / Desktop / Android / 飞书 / 微信 / CLI / ACP）
- TTS / ASR 可配置后端（在线 edge-tts / 本地 ethan-tts）

### 待办

- `tools.md` 结构性拆分（当前全文注入，占 prompt 六成）
- Codex / Pi 的 Ethan 工具共享（各自有硬阻碍，详见内核文档）
- Android 端真机验证

---

## 📖 文档

- [架构](docs/architecture.md) · [agent loop](docs/agent-loop.md) · [缓存](docs/caching.md)
- [内核架构](docs/kernel-architecture.md) · [ACP](docs/acp.md) · [ACP server](docs/acp-server.md)
- [工具](docs/tools.md) · [技能](docs/skills.md) · [语义路由](docs/semantic-router.md)
- [记忆](docs/memory.md) · [知识库](docs/knowledge.md) · [定时任务](docs/scheduler.md)
- [渠道与接口](docs/interface.md) · [安装](docs/installation.md) · [快速上手](docs/quickstart.md)

---

## 📄 License

MIT License - 详见 [LICENSE](LICENSE)

---

**版本**: 1.0.0b6
**维护**: Ethan Team
