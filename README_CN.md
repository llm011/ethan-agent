# Ethan Agent

召回改进实验保留词法相关性分差，并加入标题字段、候选证据覆盖重排；仍在评测，不代表已达到90%召回。见 [召回实验](docs/knowledge-recall.md)。

本地知识检索先按文档聚合最佳词法/向量段落，再以关键词优先权重融合；缓存轻量段落元信息，避免重复随机 JOIN，同步不再读取全库正文 JSON。Web/Desktop 共用后端，见 [排序优化与评测边界](docs/knowledge-ranking.md)。

文件写入/编辑通过代码生成校验回执，支持不落盘预览、可选版本检查和写后精确字节回读；Web/Desktop 共用后端，原有授权不变。范围与边界见 [执行控制层](docs/execution-harness.md)。

Web/Desktop Markdown 表格禁用横向边缘回弹，保留正常横滑与纵向滚动链，并使用主题背景兜底。验证方式及原生 WebView 边界见 [表格横滑](docs/table-overscroll.md)。

Web/Desktop 分享对话默认宽度自适应、窗口两侧留白，支持可视化 Markdown 编辑；关闭角色与时间也隐藏底部署名。桌面图片复制走原生剪贴板，Web 需 HTTPS/localhost 与剪贴板权限。见 [对话分享](docs/interface.md#对话分享)。

流式回复逐片原样累积，保留重复 Markdown 标记、标点及文字；回放去重只按事件 ID，不按正文内容。共享后端同时修复 Web/Desktop 及其他渠道。见 [流式正文保真](docs/chat-stream-replay.md)。

调度器单次空闲等待最多 30 秒，休眠恢复后重新核对任务时间；只检查任务库，不调用模型。电脑休眠期间不能执行任务，暂停及错过触发策略保持不变。见 [调度器](docs/scheduler.md)。

一个轻量、可扩展的个人 AI Agent，用 Python 构建。设计为在自有硬件上持久运行，具备随时间增长的记忆、定时任务和可插拔的工具/技能系统。

定时执行会话按 `source=schedule` 分类（兼容旧标题前缀），重命名后仍只进入定时菜单；创建任务的普通聊天保持独立。Web/Desktop 同步，见 [定时会话隔离](docs/scheduler.md)。

Web/Desktop 定时任务页顶部支持按任务名称或内容实时前端过滤，搜索覆盖当前分类的暂停、远期任务，清空后恢复原日期视图。见 [定时任务搜索](docs/schedule-filter.md)。

Web/Desktop：Ctrl+F / Cmd+F 查找当前对话完整历史的字面文本，显示匹配数、精确定位上一处/下一处，Escape 关闭后重开保留查询；保留原 Markdown、卡片与阅读标注，支持思考和 actions 参数/结果的渲染文字。见 [对话内查找](docs/conversation-find.md)。

Web/Desktop 与 Android 的 actions 列表、单条工具详情展开后均可在底部收起；iOS 工具详情提供相同入口。收起只改变展示，不会取消运行中的工具。

工具调用兼容：DSML 前缀与标签名之间允许空白（如 `｜｜DSML｜｜ invoke`），保持参数原文，避免工具调用泄漏到聊天正文。见 [Provider 兼容说明](docs/providers.md#文本型工具调用网关把-tool-call-序列化成了正文)。

Ethan 融合了 [OpenClaw](https://github.com/openclaw/openclaw)（结构化 agent loop、分层记忆）、[Hermes Agent](https://github.com/NousResearch/hermes-agent)（自我进化技能、记忆整合）和 [nanobot](https://github.com/HKUDS/nanobot)（极简内核、可读代码）的设计理念。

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
SSE 重连带 `Last-Event-ID` 与 `run_id`，Web/Desktop 只补收新事件，不重复正文，也不会把旧流接到新一轮。
看门狗只诊断静默并兜底异常退出，不再因长工具无输出而自动杀任务；用户停止与系统中断分别落库。
见 [回复流恢复](docs/chat-stream-replay.md)。
官方 DeepSeek 已知端点/型号的带工具请求不会因最近一轮空 reasoning 丢弃较早思考；真实 SDK→本地 HTTP→临时 SQLite 回归覆盖原文配对与篡改400，仅是离线契约，不证明官方线上或 Trae 透传验收。见 [协议边界](docs/agent-loop.md#deepseek-历史回传与离线-http-契约)。

持久原生会话按 iteration、授权前与单个工具完成保存检查点；续跑保留完成事实，未知副作用禁止自动重放。
外部内核不自动重连原进程。见 [运行检查点](docs/run-checkpoints.md)。

## 定时任务成本

Web/Desktop 定时任务支持近 7 天成本报表，展示真实输入与缓存 token、最终运行次数及平均工具步数；按消息精确归因，无法归因的历史明确提示。见 [成本报表](docs/schedule-cost.md)。

原生 OpenAI 兼容响应默认附带仅数字/布尔的缓存字段覆盖观测；既有 token 与 UI 不变，缺字段不再视为真实零缓存。无需额外请求，不记录提示词、哈希或身份信息。见 [缓存字段覆盖](docs/schedule-cost.md#缓存字段覆盖观测)。

只读验收脚本 `scripts/observe_agent_loop_acceptance.py` 校验缓存样本计数与完整覆盖，旧三字段 usage 明确为 unknown；默认单次、不发模型请求、不装 cron，未满 72 小时不会通过。见 [只读验收采样](docs/schedule-cost.md#只读验收采样)。

## 安全事件与心跳检查

外部事件默认关闭；显式启用并配置专用 HMAC 后支持 GitHub push/CI 与受限告警，仅生成无工具人工复核摘要。
GitHub 已记录签名正文按 body 摘要去重，改 delivery id 不重复唤醒；空回复失败关闭，不调用无策略重试。
旧账本无法追溯未保存正文的摘要。可选本地变化检查跳过无变化心跳；未配置时保留原周期任务。
见 [事件触发](docs/event-triggers.md)。

Web / Desktop 回复恢复按本流占位 ID 与服务器消息 ID 归并，保留合法旁路与不同轮相同正文；fresh-page 收尾后不接受迟到刷新。SSE 重连带 `Last-Event-ID` 与 `run_id`，只补收新事件，不重复正文，也不会把旧流接到新一轮。看门狗只诊断静默并兜底异常退出，不再因长工具无输出而自动杀任务；用户停止与系统中断分别落库。见 [回复流恢复](docs/chat-stream-replay.md)。源码回归不代表具体用户会话已确诊或已部署。

会话崩溃恢复仅在真实 API 启动时按配置用户（含默认用户）执行一次，先于渠道、心跳及调度器启动：将遗留 running 消息/后台任务标为 interrupted；维护连接、重复 init 与单例重连不改变活跃运行。保留部分结果供手动继续，不自动重放。见 [启动恢复](docs/session-startup-recovery.md)。

## 特性

**多内核**
- 内核决定「由谁执行这一轮对话」：原生内核用 Ethan 的全部能力，外部内核（DSH / Claude Code / OpenCode / Antigravity / Codex / Pi）把执行权交给对应 CLI
- **外部内核能用 Ethan 的工具**：经 `/kernel-tools` MCP 端点注入 58 个工具（搜索、知识库、文件、OCR、技能、记忆），`shell` 与改人格/配置的工具永不暴露
- **简报表与技能感知**：光挂工具不够——外部内核看不到 Ethan 的系统提示词，不知道「有哪些技能」「何时该召回记忆」。派发时前置技能索引 + 按 Skill frontmatter（`trigger` / `modes` / `channels` / `category`）每轮自动匹配注入 + 记忆召回/写入提示；同时通过 `defaults.kernel.inject_context`（默认 `rules_profile`）注入 `soul.md`（安全红线与主人准则）、`user_profile.md` 与纠错准则，支持切换为 `full`（含 `identity.md` 与模式人设）或 `off`
- **附图**：外部内核的 ACP 传输层基本都声明 `promptCapabilities.image=false`（dsh 实测直接拒收 inline 图片），所以图片存盘后只附本地绝对路径，不指定读取工具——拒收的是传输格式，不是模型不能识图
- 注入不污染用户环境：`mcp_servers` 是 ACP `new_session()` 的每次调用参数，不写入 `~/.dsh` / `~/.claude`
- 详见 [内核架构](docs/kernel-architecture.md)

**记忆体系**
- **结构化长期记忆**（`memory.db`，用户事实的唯一事实源）：短会话（<3 轮）即时提取、之后每 3 轮增量提取带原文 quote 佐证的候选（quote 必须是用户消息精确子串），确定性准入——explicit 立即生效，observed 需 ≥2 个独立 session 复证才晋升。64 个维度 × 7 大类（个人信息/偏好/活动/决定/关系/方法论/陪伴），支持 TTL 过期、supersede 纠正链、遗忘脱敏
- **语义召回与去重**：FTS5 + BGE 向量双通道（RRF 融合）供给唯一的 `<memory_context>` 注入块；准入时向量近邻配对，按确定性规则 merge/supersede（"住在深圳"和"家在深圳南山"不会各存一条）
- **记忆衰减与强化**：纯确定性 tier 规则（零 LLM）——身份/偏好/陪伴记忆豁免不衰减；闲置 21 天的项目 scope 批量归档（dormant，保留可唤醒）；"先试试"类临时决定按 3 天半衰期快速沉底；跨 session 反复发生的证据自动阶梯晋升置信度。价值由未来行为投票：复现即强化，长期无信号即归档
- **维度注册表**：提取 prompt 的维度说明与校验白名单由同一份声明式注册表生成——扩展维度不再需要手写 prompt
- 热区/温区滑动窗口维持长对话上下文（REPL），廉价模型自动压缩较早内容
- **输入长度防护**：每次调模型前按字符估算全量输入（system + 历史），超过可配置预算（上游硬上限扣 5% 余量，`ETHAN_MAX_INPUT_CHARS` / `ETHAN_INPUT_LIMIT_MARGIN_PCT`）就从最旧轮次开始裁剪（在 user 消息边界切割，不拆散 tool_call/tool 配对）。若上游仍返回长度越界 400（如 DashScope `Range of input length should be [1, 997952]`），agent 会自动裁剪历史重试一次，而不是把 `provider_error` 原文抛给用户
- 行为准则 Procedures：从用户纠正中自动学习，每次对话加载（`playbook.json`）
- 用户画像 Profile：叙事型文档，按章节存储个人语言、目标、约定等（`user_profile.md`）；含「基础特征」「心理与情绪」等章节
- **主动写记忆**：Agent 在对话中识别到可记忆信息时调用 `memory_write`——写入走同一条候选→准入管道（同一个库、同样的证据语义）
- **记忆浏览页**（Web / 桌面端 / Android）：各列表下滑自动加载下一页（事实 / 结构化记忆 / 永久记忆；流程刻意不分页，理由见 [docs/interface.md](docs/interface.md)），双击 tab 回到该列表顶部

**做梦——夜间记忆沉淀（"做梦" / dream）**
- 每晚 0 点跑一次统一沉淀（`run_nightly_consolidation`）：重提取当日 session、跨 session 复评 pending 候选、过期清理、分域日摘要、重建记忆向量索引——然后"做梦"：把白天跨 session 的信号（重复需求 ≥3 次、错误、成功路径）精炼成永久洞察，与刚准入的记忆做 sqlite-vec 去重
- 苏念（companion）情感记忆隔离在苏念模式（独立域，其他模式绝不召回）；诊断/临床标签用词表硬拒绝
- **反写机制**：洞察按类型分流——repetition/error 反写为结构化候选走准入管道，success_path 进 `playbook.json`，无需单独的读取链路
- **fact_sync 镜像**：每次做梦前，把 active 记忆/playbook 内容全量镜像到向量库（type=`fact_sync`），让 insight 的 L2 去重天然覆盖已有记忆；镜像每次全量重建
- **永久保留**：洞察不会被自动删除；`last_accessed` 仅作活跃度观察，不作为淘汰依据（memory.db 体量天然可控，每条洞察约 15KB）
- **sessions.db 轮转**：完整消息历史增长快，sessions.db 超 10 MB 时用 `VACUUM INTO` 原子快照到 `~/.ethan/archive/sessions.{start}~{end}.db`（文件名带日期跨度），保持 active db 轻量，旧会话仍可按日期查归档
- **手动归档（设置 → 数据管理）**：可按「1 个月 / 3 个月 / 半年前」把旧会话备份成独立文件并从主库移除，为主库瘦身；执行前先预览命中的会话数与时间范围，备份文件名自带日期跨度（`sessions.{start}~{end}.db`），设置页列出已有备份，后续将支持从备份恢复；置顶会话永不归档
- **聊天附件落盘**：上传的文档（md / pdf / 代码等，单文件 50MB）落在 `~/.ethan/uploads/<session_id>/`，数据库只存元数据（`messages.files`：name / path / rel_path / size / media_type），不存正文；刷新后附件 chip 仍在，`.md` / `.html` 在右侧预览面板打开、图片全屏查看、其余点击下载；由 `GET /api/assets/uploads/{session_id}/{filename}` 提供访问，删会话时连带清理

**陪伴倾听模式 · 苏念（《臣服实验》心理咨询师）**  *（内置技能，无需安装）*
- 在聊天界面一键切换「苏念 · 陪伴倾听」（或 CLI 里 `/mode 苏念`），从工作助手变成一位年轻温柔的女性陪伴者，熟读《臣服实验》、深谙道法自然
- 该模式下 Agent 先赞许安抚、深度倾听、陪伴而非急于解决问题——说话像真人、温柔口语，拒绝 AI 腔
- 陪伴模式下，后台自动把「心理与情绪」（情绪/压力源/什么能安抚你/内心感受）整理进画像；基础特征由你在设置页「我的画像」里填写

**法律专家模式 · legal-assistant（按需安装）**
- 切换到「法律专家」模式后，单个 `legal-assistant` 技能即覆盖案件研判、诉讼分析、合同审查、法律文书/方案生成、商标专利知产、案件流程管理、法律检索与可视化——按「任务动词 + 业务条线」路由到对应 playbook，不堆几十个子技能
- **零污染**：法律技能用 `modes: [法律]` 标记，仅在法律模式生效；正常工作模式下完全不进上下文
- **自动安装（按需）**：首次切到法律模式若未安装，Agent 会**自动从仓库拉取并安装** `legal-assistant`（会先告知「正在安装」，不静默联网；装失败则提示手动 `ethan skill add legal`）。法律内容不随主仓库分发，遵循上游 CC-BY-NC 非商用许可
- **手动安装**：命令行直接 `ethan skill add legal` 一键装（= `llm011/ethan-legal-skill/skills/legal-assistant`）
- **`/mode` 切换**：CLI（REPL）和飞书等渠道均可用 `/mode 法律` 切入、`/mode default` 切回默认；模式名无法识别时保持当前模式不变。模式持久化在会话上，恢复会话自动还原

**Skill 技能系统**
- 触发词匹配，自动注入 system prompt 引导行为
- 语义路由器（BGE INT8 + LR 头）在关键词之上补召回，换个说法也能命中——内置，依赖随 `pip install ethan-agent` 安装；BGE 模型首次使用时自动下载（~24MB）
- 内置 `article-to-video`：把主题、文章、本地 Markdown/TXT 文件或公开 URL 生成带可配置 TTS 配音（默认 Edge TTS，也可用本地 `ethan-tts`）、时间轴字幕和 Open Motion 动效的 MP4；支持分领域视觉（金融域 K线图 + 黄色关键词标注 + 可复用的虚拟人立绘角色包），并可选 MiniMax H3 动态 presenter 管线（在 `~/.ethan/skills/article-to-video/h3-comfyui.env` 配置 ComfyUI workflow 地址后启用）：小雨动作/口型作为前景，菜单和数据由确定性画面恢复；Web 与 Desktop 文件卡片均可直接播放和下载，媒体依赖首次使用时按需安装
- `fast_path: true` 触发后走毫秒级快速路径，适合全屋智能等高频控制
- `channels: [lark, web]` 按渠道过滤，Skill 只在指定场景下生效
- `modes: [法律]` 按对话模式过滤，Skill 只在指定模式下生效（空 = 所有模式）
- Skill 命中统计与纠正收集，积累后 Heartbeat 自动用廉价模型更新 Skill 内容
- Agent 可在对话中即时创建新 Skill（`skill_create` 工具）

**功能安装对照表** —— 哪些开箱即用、哪些需要额外安装：

| 功能 | 状态 | 启用方式 |
|---|---|---|
| 苏念陪伴模式 | 内置 | `/mode 苏念` 或聊天界面切换——无需安装 |
| 默认技能（channels、lark-im、deepwiki、article-to-video、use-browser、agent-browser、dev-browser、tab-declutter 等） | 内置 | 首次运行自动复制 |
| 记忆系统、定时任务、工具、Web UI | 内置 | `ethan serve` 启动后即用 |
| 语义路由器（更聪明的技能匹配） | 内置 | 首次使用自动下载 BGE 模型（~24MB）——`ethan router pull` 可预拉取 |
| Tavily 网页搜索 | 可选插件 | `ethan plugin add tavily`（需要 API Key） |
| 自建 SearXNG | 可选插件 | `ethan plugin add searxng`（或用 `deploy/docker-compose.searxng.yml`） |
| 法律专家模式（legal-assistant） | 可选技能 | `ethan skill add legal`（或首次 `/mode 法律` 时自动安装） |
| 其他社区技能 | 可选技能 | `ethan skill add <repo>`——见 [Skill Hub](https://github.com/llm011/ethan-agent/tree/main/ethan/defaults/skills) |

**两档智能路由**
- **fast**：命中关键词 / Skill 触发词 → 极简 prompt + 仅 fast_path 工具 + 可选 lite 模型
- **full**：其余全部（含「写 / 分析 / 重构」等强制 full 信号）→ 完整 prompt + 全部工具

**Loop 控制**
- 卡死检测：连续 3 轮调用相同工具+参数（或连续 2 轮同一报错）时，注入强制反思提示（要求 `<diagnosis>` 诊断并换路），而不是一路空转到迭代上限
- 优雅收尾：反思 2 次仍卡住、或跑满迭代上限时，最后一轮禁用工具，让模型生成「已完成 / 卡点 / 需你提供什么」的收尾报告——不再返回 `[max tool iterations reached]` 死字符串

**定时任务与后台任务**
- 对话中创建 cron 或 interval 任务，SQLite 持久化，重启自动恢复
- 遇到网络故障且未产出内容时按 1 / 3 / 7 分钟延迟重跑，扛过短时断网（VPN/代理切换、网关抖动）
- `heartbeat.md`：写入自然语言任务，系统定期自动执行
- 后台任务：把耗时长任务丢到后台独立会话异步执行，不阻塞当前对话；完成后结果回灌（飞书推回原会话，web 在主会话顶部任务条浮现）。后台会话不进侧边栏/「全部会话」（避免一次任务扇出的多条占满列表），入口是主会话顶部任务条与 `/background-tasks` 页（可查看/终止，侧边栏带运行中数量角标）

**工具系统**
- Shell 执行、Web 搜索（默认 DuckDuckGo，可配置切换 Tavily 或自建 SearXNG，见 `deploy/docker-compose.searxng.yml`）、Web 抓取、文件读写、知识库检索
- 敏感/副作用操作（shell、写文件、读密钥）执行前请求授权；Web 弹授权卡片、REPL 走 y/N，同一会话授权过一次后不再重复询问
- 工具结果超 4000 字自动用廉价模型压缩摘要
- 同参数重复调用自动命中轮次内缓存，不重复执行

**Prompt Caching**
- system prompt 分稳定层/动态层，稳定层缓存 5 分钟，token 成本降至 0.1×

**会话打开速度**
- Agent 读到的图片落盘到 `~/.ethan/assets/images/<session_id>/`，卡片只存相对路径，不再内联 base64——这正是以前点开会话要等好几秒的原因
- 消息**按页加载**：首屏只取最近 30 条，向上滚动时再加载更早的页（`GET /sessions/{session_id}` 的 `limit` / `before`，配 `has_more` / `oldest_id` 当游标）。实测最大的真实会话，打开从 1602ms / 9.06MB 降到 10ms / 304KB
- 流式与分页安全共存：一轮生成结束后把新的末尾并入已加载的历史，而不是整表替换——用户上滚翻出来的更早几页不会凭空消失
- 打开会话先渲染本地缓存（Web 走 IndexedDB、桌面端走 localStorage），网络结果后台覆盖；历史遗留的内联 base64 卡片在启动时一次性转成资产路径
- 分页结果**只合并进已有缓存、绝不覆盖**——缓存是整个会话的语义，写入最近 30 条会把离线可读的历史降级成残页（更早历史永久不可达）

**多渠道**
- 飞书执行卡片：原生折叠运行/完成操作、计划进度与总耗时；SDK 接入 CardKit 实时答案流，接口不可用时回退普通卡片。过程不污染答案，取消/失败明确收尾；完成态步骤展开、过程浅灰折叠、独立彩色终态与易读耗时；展开明细复用原有工具解析器与边界处理，仅适配卡片组件格式，详见 [执行卡片](docs/lark-progress-cards.md)。
- 飞书服务启停联动清理当前应用的闲置事件总线；共享消费者存在时不强杀。开发模式 `ETHAN_NO_WATCHDOG=1` 不操作正式总线。
- CLI REPL、Web UI（Next.js）、**Android App**（Kotlin/Compose）、飞书（WebSocket 长连接，无需公网 IP）
- 飞书鉴权自动引导：当依赖用户身份的调用（如 `--as user` 读群背景上下文）遇到鉴权类错误（99991663 / 99991661 / `need_user_authorization`）时，机器人会向该会话发一张红色引导卡片，指引用户执行 `lark-cli auth login --domain im` 重新授权。同一群 5 分钟内只发一次；网络/参数/not-found 等非鉴权错误不触发。
- 飞书多事件订阅 + 卡片按钮回调：每个 EventKey（收消息 / 已读回执 / reaction / `card.action.trigger`）各跑一个 `lark-cli event consume` 子进程，独立断线重连；交互卡片按钮点击通过 `_handle_card_action` 回路，支持按钮驱动的工作流。

**浏览器控制（真实 Chrome）**
- 在任意渠道（Web / 飞书 / CLI）对话中，操作 ethan 所在机器上的真实 Chrome —— 安装内置的 `browser-extension`，填上 ethan 的 WebSocket 地址，agent 即获得 `browser_session` / `browser_tab` / `browser_page` 三个工具
- agent-browser 风格：可访问性树 snapshot + ref map，click/fill/type/press/select/scroll/hover、截图、键鼠事件、页面 `eval`，全部经 Chrome DevTools Protocol 执行
- session 绑定对话（按对话隔离）；同一 session 内页面操作串行、不同 session 并行；闲置 30 分钟后 release（保留用户 tab）
- 会话级一次性授权：本对话第一次调用 browser 工具询问一次，批准后该对话所有操作（含 `eval`）放行
- 全量标签清单保护：`browser_tab(user_list)` 省略 favicon；响应超过 18,000 字符（低于上下文单条工具结果 20,000 字符封顶）时完整清单落盘，返回有界预览并明确标记截断、数量和文件路径。批量整理前必须分页读完；落盘失败也保持预览有界并明确提示失败
- 传输仅用 WebSocket（扩展 → ethan），无需 native messaging host；详见 [docs/browser-control-plan.md](docs/browser-control-plan.md)

**桌面控制（macOS，基于 cua-driver）**
- 在任意渠道（Web / 飞书 / CLI）控制本机 macOS 桌面——截图、点击、输入、拖拽、滚动、启动应用、打开 URL
- 基于 [trycua/cua](https://github.com/trycua/cua)；连接本地后台服务 `cua-driver`（监听 `localhost:8000`），无需虚拟机
- 截图结果直接传给视觉模型，agent 看到屏幕后决定下一步操作
- `ethan server install` 自动安装并注册 `cua-driver` 为 launchd 服务；也可手动安装：`curl -fsSL .../install.sh | bash && cua-driver install`
- 可选 Python SDK：`pip install 'ethan-agent[computer]'`（cua-computer）；未安装时工具自动不可见，不影响其他功能
- **Docker 容器场景**：cua-driver 依赖 macOS Accessibility API 无法在容器内运行，需在宿主机上额外部署 `cua-bridge`（TCP→UDS 桥）；容器内 ethan 通过 `host.docker.internal` 访问。一键安装：`curl -fsSL https://raw.githubusercontent.com/llm011/ethan-agent/main/deploy/cua-bridge/install.sh | bash`，详见 [docs/computer-use-bridge.md](docs/computer-use-bridge.md)
---

## 安装

需要 Python 3.12+ 环境：

```bash
pip3 install ethan-agent
```

设置 API Key 后直接启动：

```bash
# 任意 OpenAI 兼容接口（OpenAI / DeepSeek / OpenRouter / Gemini / Ollama 等）
ethan provider set openai_compat --api-key sk-xxx --base-url https://api.openai.com/v1
ethan model default gpt-5.4   # 或 gemini-2.5-flash 等

# 或者 Anthropic 官方接口
ethan provider set anthropic --api-key sk-ant-xxx

# 或者智谱 GLM（内置预设，自动填好 base_url/type/抗缓存 + 注册 glm-5.2 等）
ethan provider set glm --api-key <你的GLM key>
ethan model default glm-5.2
# （所有内置预设见 `ethan provider presets`）

ethan
```

> 💡 **首次运行向导**：如果直接运行 `ethan` 而没先配置 provider，会启动交互式引导，依次让你选 provider（默认 OpenAI 兼容）、填 Base URL、填 API Key，最后填默认模型 ID。

> ⚠️ **已经在运行？** 如果 `ethan serve`、桌面端或 `ethan web` 已经启动，改完 `ethan provider set` / `ethan model default` 后要**重启**它。运行中的服务会把配置缓存在内存里，不重启不会读取 `~/.ethan/config.yaml` 的新改动。

> 💡 **提示**: 运行 `ethan` 命令将在终端中启动交互式对话 REPL。当 `ethan serve` 运行时，Web UI 会内置托管在 `8900` 端口，运行 `ethan` 时会自动在浏览器中打开。你也可以随时运行 `ethan web` 来单独打开 Web 界面。

首次运行会自动初始化 `~/.ethan/`，写入默认技能和系统文件。

### 桌面端（可选）

不想用浏览器？从 [GitHub Releases](https://github.com/llm011/ethan-agent/releases) 下载桌面客户端：

- **macOS**：`.dmg`——按 CPU 选对应的包（`aarch64` = Apple Silicon，`x86_64` = Intel）
- **Windows**：`.msi` 或 `.exe`（x86_64）

桌面端把 Web UI 包成原生窗口——启动后填上你的 `ethan serve` 地址（本地或远程都行），再用 token 登录即可。

Web / Desktop 恢复登录时，仅在已保存的非空 token 验证成功后修复图片认证 Cookie；验证失败或空 token 不写 Cookie，恢复期间的注销/新登录不会被旧结果覆盖。见 [图片认证恢复](docs/image-auth-recovery.md)。

---

## 快速开始（Docker，适合服务器部署）

单容器部署：API 和 Web UI 同在 8900 端口，数据通过 bind mount 持久化到宿主机的 `~/.ethan/`（方便查看/备份/迁移，并和本机 `pip` 装的 `ethan` 共享同一份数据目录）。另带一个 SearXNG 容器提供网页搜索。**无需克隆代码库。**

### 前置条件

- Docker 20.10+
- Docker Compose v2

### 1. 下载配置文件

```bash
mkdir ethan-agent && cd ethan-agent
# 自包含变体：直接拉官方镜像，无需 clone 代码
curl -o docker-compose.yml https://raw.githubusercontent.com/llm011/ethan-agent/main/deploy/docker-compose.yml
curl -o .env.example https://raw.githubusercontent.com/llm011/ethan-agent/main/deploy/.env.example
# （可选）SearXNG 配置
mkdir -p searxng && curl -o searxng/settings.yml https://raw.githubusercontent.com/llm011/ethan-agent/main/deploy/searxng/settings.yml
```

### 2. 配置

把 `.env.example` 复制为 `.env`，填入 API Key（至少配一个 provider）：

```bash
cp .env.example .env
# 编辑 .env —— 设置 ANTHROPIC_API_KEY 或 OPENAI_API_KEY + OPENAI_BASE_URL
```

> 💡 **提示**：你也可以跳过 `.env`，直接进容器交互式配置 provider —— 见第 4 步。

### 3. 启动

```bash
docker compose up -d
docker compose logs -f ethan   # 启动日志会打印 🔑 Web UI Token
```

### 4. 获取 Web UI Token

启动日志会打印 token，如果错过了，可以用以下任一方式获取：

```bash
# 推荐的首次运行方式：进容器跑 ethan TUI。
# 会主动打印 token；若尚未配置 provider，还会进入交互式向导
# （选 provider → base_url → api_key → 默认模型）。
docker exec -it ethan-agent ethan
```

或者直接查 token：

```bash
docker exec -it ethan-agent ethan web token
# 或从挂载的配置文件读取
grep auth_token ~/.ethan/config.yaml
```

### 5. 访问

- **Web UI**：http://localhost:8900  （用第 4 步拿到的 token 登录）
- **API**：http://localhost:8900
- **健康检查**：http://localhost:8900/health
- **SearXNG（网页搜索）**：http://localhost:8888

### 6. 常用命令

```bash
docker compose logs -f ethan          # 查看日志
docker compose restart ethan          # 重启服务
docker compose pull && docker compose up -d  # 更新到最新版本
docker compose down                    # 停止
```

> **一键装法律专家模式**：在 `docker compose up` 前设 `ETHAN_INSTALL_SKILLS=legal`（或起容器后 `docker compose exec ethan-agent ethan skill add legal`），即可装好 `legal-assistant` 技能；Web 端模式下拉切到「⚖️ 法律专家」即生效。

### 6. 多用户（可选）

Ethan 支持多用户共享一个实例，记忆（结构化记忆 / procedures / sessions）、skills、知识库按用户完全隔离，互不可见。System prompt 和 provider 配置全局共享。

在 `config.yaml` 中预置用户（每个用户绑定一个 `web_token` 用于浏览器登录，和 `api_keys` 用于 `/v1/chat/completions` API 调用 —— 两者都解析到同一个 `user_id`）：

```yaml
users:
  - id: admin              # 稳定标识符，同时是数据目录名（建议用纯英文）
    name: Admin
    web_token: admin_pass  # 浏览器登录
    api_keys: [sk-ethan-admin-key]  # 程序调用 API
    is_admin: true
  - id: alice
    name: Alice
    web_token: alice_pass
    api_keys: [sk-ethan-alice-key]
    is_admin: false
```

若 `users` 为空（或缺失），Ethan 会自动生成一个 `admin` 用户，其 `web_token` 复用 `network.auth_token` —— 现有单用户部署零配置即可升级。首次启动时，现有全局数据会迁移到 admin 用户目录（原文件保留作备份，迁移幂等）。

---

## 本地开发 / 从源码安装

### 前置条件

- Python 3.12+
- [uv](https://docs.astral.sh/uv/) 包管理器
- Node.js 20+（仅 Web UI 需要）

### 安装

```bash
# PyPI 安装
pip install ethan-agent

# 或从源码
git clone https://github.com/llm011/ethan-agent.git
cd ethan-agent
uv sync
```

### 语义路由器（让技能匹配更聪明，内置）

默认情况下，Ethan 用关键词匹配来决定启用哪个技能。在此之上，**内置**的语义路由器（BGE INT8 + LR 头）补了一层召回，换个说法也能命中（比如不说「发飞书」而说「给客户带句话」也能触发飞书技能）。

依赖（`onnxruntime` / `tokenizers` / `numpy`）随 `pip install ethan-agent` 安装，无需额外步骤。BGE 模型（~24MB）首次使用时自动下载并缓存到本地：

```bash
# 预拉取模型（可选——不手动跑也行，首条消息会自动下载）
ethan router pull

# 确认状态
ethan router status                    # 显示「✓ 路由器就绪」即可
```

- **优雅降级**：模型还没下好或离线时，自动退回关键词匹配，不影响任何功能。
- 模型托管在 GitHub，首次用到时自动下载并缓存到本地，之后离线可用。

### 配置

```bash
ethan provider set anthropic --api-key sk-ant-xxx
# 或者 OpenAI 兼容 API
ethan provider set openai_compat --api-key sk-xxx --base-url https://api.example.com/v1
```

> ⚠️ 改完 provider / model 配置后，记得重启正在运行的 `ethan serve` / 桌面端 / `ethan web`——服务会把配置缓存在内存里，不重启不会生效。

### 运行

```bash
# 交互式 REPL
ethan

# 启动 Web 界面并在浏览器打开
ethan web
# (支持用 `--port 8900` 指定自定义端口，用 `--url` 快速打开指定页面)

# 管理 Web 界面登录凭证
ethan web token          # 查看当前 token
ethan web token --rotate # 重新生成并覆盖 token

# 单轮对话
ethan -p "今天有什么提醒？"

# 指定模型
ethan -m claude-opus-4-6

# 恢复上次会话
ethan -r last

# 启动 API + Web 服务
ethan serve
```

### Web UI 开发模式

```bash
cd web
npm install
npm run dev   # http://localhost:3000 (开发模式，API 仍在 8900 端口)
```

> ⚠️ 改了 `web/` 之后**必须重新 build 并替换 `ethan/web_dist`**，否则新前端路由不会生效——
> 这个目录在 `.gitignore` 里、不随代码走。典型症状：代码已合并新路由，但点进会话详情页一片空白
> （后端数据完好、前端也不报错）。服务启动时会自检产物是否落后于 `web/` 源码并打 WARNING。
>
> ```bash
> pnpm build:web && rm -rf ethan/web_dist && cp -r web/out ethan/web_dist
> # 静态目录在启动时 mount，改完要重启服务
> ```

### Android App

原生移动端客户端，位于 `app/android/`。需要 Android SDK 35 和 JDK 17+。

```bash
cd app/android
./gradlew assembleDebug
# APK: app/build/outputs/apk/debug/app-debug.apk
```

首次启动时配置服务器地址（如 `http://<你的NAS>:8900`）和 Access Token（`~/.ethan/config.yaml` 中的 `network.auth_token`）。完整功能清单见 [app/android/PRD.md](./app/android/PRD.md)。

### macOS 开机自启（launchd）

```bash
./deploy/install.sh
# 或使用内置命令：
ethan server install    # 安装并启动
ethan server status     # 查看状态（会提示多实例冲突）
ethan server restart    # 重启（等待 /api/health 就绪，未就绪则非零退出）
ethan server stop       # 停止
ethan server uninstall  # 卸载
```

> ⚠️ **同一时间只能有一个 ethan 实例在跑。真正的冲突判据是「谁打开了同一个
> `sessions.db`」，不是端口。** `sessions.db` 用 DELETE journal 模式，写锁**全库
> 排他**——两个实例哪怕端口不同照样互锁。表现：日志刷 `database is locked`；严重时
> 一个写事务卡住不提交，`sessions.db-journal` 一直不释放，**连纯 SELECT 都
> `database is locked`**——用户侧就是**「打开某个会话一直加载」**。
>
> 重复启动现在会**立刻被拒**（退出码 1），三种情况都挡：已有 serve 正启动或已监听
> 同一端口（`flock` 文件锁，错误里带持有者 `pid=`）、端口上已有健康实例、**或**
> 另一个实例（哪怕端口不同）开着同一个 `sessions.db`。锁是原子的，两个进程同时启动
> 也只会有一个人活下来，不会再出现「都跑完 lifespan 才撞 Errno 48 + 僵尸进程」。
> 开发/测试要绕过（worktree 跑测试时库和常驻服务是同一个文件）→ 设
> `ETHAN_NO_WATCHDOG=1`（锁仍在，但按端口 + 数据目录分桶）；确认要强行启动 →
> `ethan serve --force`（**不推荐**，真的会锁冲突，且不加载锁）。
>
> `ETHAN_NO_WATCHDOG` **只认 `1`**，写 `=0` 不算关闭。
>
> 服务起不来或反复掉线时依次排查：`ethan server status`、
> `lsof -p <pid> | grep sessions.db`、`ls -la ~/.ethan/db/sessions.db-journal`
> （存在且长时间不消失 = 有卡死的写事务）、`cat /tmp/ethan/watchdog.log`、
> `tail -f ~/.ethan/logs/api.err.log`。
>
> **watchdog 会退役**：非 launchd 启动会留下一个独立 watchdog，它只认端口、不认主人。
> 若拉起它的那个 serve 已退出（典型：换成 launchd 托管在别的端口），它本来会无限复活
> 幽灵实例。退役阈值现在分两种：
>
> - **孤儿 watchdog**（自己启动时端口上就没有任何监听者）：只要一次「拉起来但在 30s 内
>   没健康」就**主动退出**（`ORPHAN_RESURRECT_ATTEMPTS`，默认 1）。这才是幽灵场景的
>   根治点——幽灵实例其实**能起来**（它只是和主实例抢同一个 `sessions.db`），所以光靠
>   「拉起失败次数」永远到不了阈值。
> - **正常服役的 watchdog**（启动时端口上有主实例）：**连续** `MAX_RESURRECT_ATTEMPTS`
>   （默认 5）次拉起失败才退役，且**复活成功会清零计数**，所以偶发崩溃的正常实例不会
>   被误退役。
>
> 真正的崩溃仍由上层 supervisor（launchd `KeepAlive` / 手动 `ethan serve`）或它自己继续
> 重启。
>
> 另注：launchd 的 `maxfiles` 默认只有 **256**，对 ethan 偏低（Lark 监听 + 微信轮询 +
> 浏览器 WebSocket + 多个 SQLite 连接）。耗尽会报 `Errno 24: Too many open files`，
> 可能落在 SQLite 提交路径上把写事务卡住。plist 模板现在显式把
> `SoftResourceLimits`/`HardResourceLimits` 放到 65536。

---

## 架构

```
ethan/
├── core/
│   ├── agent.py          # ReAct loop，两档路由（fast/full）
│   ├── config.py         # YAML 配置（~/.ethan/config.yaml）
│   └── heartbeat.py      # 心跳系统，定期维护任务
├── providers/
│   ├── anthropic.py      # Claude 原生协议 + Prompt Caching
│   └── openai_compat.py  # OpenAI 兼容协议
├── memory/
│   ├── working.py        # 热/温滑动窗口（会话内压缩）
│   ├── store.py          # 结构化记忆存储（memories/evidence/candidates/jobs/FTS）
│   ├── extractors.py     # LLM 候选提取（quote 溯源）
│   ├── admission.py      # 确定性准入 + 语义配对
│   ├── dimensions.py     # 维度注册表（白名单 + prompt 生成）
│   ├── recall.py         # 混合召回（FTS + 向量,RRF）
│   ├── memory_vectors.py # memories 的 BGE 向量索引
│   ├── nightly_consolidation.py # 夜间统一沉淀（结构化 + 做梦）
│   ├── procedures.py     # 行为准则（从纠正中学习）
│   └── consolidator.py   # 廉价模型压缩器
├── skills/
│   ├── loader.py         # 加载（目录格式 + 旧格式兼容）
│   ├── registry.py       # 匹配（含 channel 过滤）+ stats
│   ├── stats.py          # 命中统计 + 纠正记录
│   ├── updater.py        # 用廉价模型自动更新 Skill 内容
│   └── generator.py      # 从会话自动生成新 Skill
├── tools/
│   ├── registry.py           # 注册表 + 并发执行 + 轮次缓存
│   ├── result_compressor.py  # 超长结果摘要压缩
│   └── builtin/
│       ├── memory_write.py   # 主动写 Facts
│       ├── procedure_write.py # 主动写行为准则
│       ├── profile_update.py  # 更新用户画像
│       ├── skill_create.py    # 对话中创建 Skill
│       └── lark_tools.py      # 飞书 CLI 封装（日历 / 群消息 / 消息发送）
├── scheduler/
│   └── cron.py           # APScheduler + SQLite
└── interface/
    ├── api.py            # FastAPI + SSE 流式
    ├── repl.py           # CLI REPL
    └── lark_events.py    # 飞书 WebSocket
```

---

## 记忆体系

结构化记忆管道（提取 → 准入 → 召回 → 夜间沉淀）+ 若干卫星存储：

| 组件 | 内容 | 存储 |
|----|------|------|
| 结构化记忆 | 带原文佐证、确定性准入的用户事实 | `~/.ethan/memory/memory.db` |
| 洞察（做梦） | 跨 session 模式（重复需求/错误/成功路径） | `~/.ethan/memory/memory.db`（向量库） |
| 行为准则 | 从用户纠正中学习的规则 | `~/.ethan/memory/playbook.json` |
| 用户画像 | 叙事型个人信息（目标、短语、约定） | `~/.ethan/memory/user_profile.md` |
| 热区/温区 | 最近 N 轮 + 滚动摘要（会话内压缩） | 内存 |

短会话（<3 轮）即时提取、之后每 3 轮增量一次（主模型）；会话内压缩**批量触发**（而非逐轮），使用自动推断的廉价模型（Claude 用户用 Haiku，Gemini 用户用 Flash Lite）。

Agent 通过 `memory_write`、`procedure_write`、`profile_update` 工具在对话中主动写入各层，无需等待下一个压缩周期。

夜间统一沉淀（做梦）在每晚 0 点自动运行：当日 session 重提取复评 → 过期清理 → 分域日摘要 → 采集的跨 session 信号经廉价模型精炼 → sqlite-vec L2 去重 → 写入 `memory.db`，repetition/error 反写为结构化候选走准入、success_path 进 `playbook.json`。详见 [记忆系统设计文档](docs/memory.md)。

---

## Skill 技能系统

Skill 从 `~/.ethan/skills/` 加载。首次运行时，包内默认技能（channels、deepwiki、lark-im、lark-shared、skills-manager、article-to-video、use-browser、agent-browser、dev-browser、tab-declutter 等）会自动复制到该目录。

支持目录格式（`<name>/SKILL.md` + `references/` 子目录）和旧版单文件 `.md` 格式。命中目录格式 skill 时，注入的 context 会附上 `references/*.md` 的文件名 + 一行摘要清单，让模型知道有哪些细节文档可查——再用 `skill_read(name=..., file="references/<name>.md")` 按需拉具体内容（pull-based，不全量灌入正文）。

```markdown
---
name: deploy-checklist
trigger: deploy|ship|发布
description: 发布前检查清单
fast_path: true       # 命中 trigger 时走 fast 轨
channels:             # 空 = 所有渠道；列表 = 限制渠道
  - web
version: "1.0"
---

发布前步骤：
1. 运行测试
2. 检查未提交的改动
3. ...
```

Skill 会累积命中次数和用户纠正记录。当纠正达到阈值（默认 2 条），Heartbeat 任务用廉价模型将纠正合并进 Skill 文件。

内置 `article-to-video` 可将主题、文章正文、本地 Markdown/TXT 文件或公开 URL 制作为 MP4：模型生成结构化剧本和分镜，可配置的 TTS 后端逐场景生成配音与字幕（默认 Edge TTS，可切换成本机安装的 `ethan-tts`），Open Motion 根据真实语音时长渲染代码生成动效。支持分领域视觉：金融域提供 K线图（含布林带与点位标注）、黄色关键词标注，以及可复用的虚拟人立绘角色包（用随技能附带的 prompt 包在 GPT image 2 出图后导入 `~/.ethan/assets/library/`）。成片通过 Web/Desktop 文件卡片直接播放或下载，制作文件另行交付；`edge-tts`、Playwright（Open Motion 渲染依赖）和 FFmpeg 均在首次使用时按需安装，不进入 Ethan 的 Python 主依赖；本地 `ethan-tts` 后端不联网、也不需要额外 Python 依赖。

---

## 工具扩展

工具完全可插拔，无需修改 agent loop：

```python
from ethan.tools.base import BaseTool

class MyTool(BaseTool):
    name = "my_tool"
    description = "执行某些有用操作"
    fast_path = False   # True 则在 fast 轨下也可用
    cacheable = False   # True 则同参数调用命中轮次内缓存
    no_compress = False # 若输出含需原样回传的 ID/ref/结构化数据，置 True

    parameters = {"type": "object", "properties": {...}, "required": [...]}

    async def run(self, **kwargs) -> str:
        return "结果"
```

在 `cli.py` 注册后，LLM 会在合适时机自动调用。

> **`no_compress`**：工具输出超过 4000 字会先被廉价模型压成摘要再喂给主模型。输出是给模型「读」的散文（网页、日志）就保持关闭；若输出里含模型需要**原样回传**的数据——ID、ref、路径、结构化 JSON——则置 `True`，否则摘要会丢掉这些 token，模型拿到结果却无法操作。

内置工具还包括 `ui_card`：把结构化信息渲染成卡片，比纯文字更直观。高频类型（对比 / 排行 / 统计 / 时间轴）走后端固定模板——模型只填结构化数据，样式稳定一致；自定义卡片仍可手写。渲染按渠道分叉、共享同一套结构化 `card` 数据：Web 端用 `@a2ui/react` 渲染 [A2UI](https://a2ui.org/)、REPL 走文本降级、飞书则渲染成原生 interactive 卡片（在「工具用 post、结果用流式卡片」的基础输出之上的增量美化）。格式细节放在按需读取的 `ui-card` skill 里，system prompt 保持精简。

### 交互式图表（MCP Apps / SEP-1865）

`generate_chart` 工具在 Web 端渲染**可交互**的 Chart.js 图表（bar / line / pie / doughnut / horizontalBar / radar），遵循 [MCP Apps](https://modelcontextprotocol.io/) 的 UI 资源约定（SEP-1865）：

- UI 模板注册为 `ui://` 资源（`ethan/tools/ui_resources.py`），通过 `GET /api/ui-resources`（列出）和 `GET /api/ui-resources/read?uri=…`（读取 HTML + `_meta` CSP）对外暴露。
- 工具结果只携带 `{uri, data}`——**不内联 HTML**。Web 前端（即 MCP host）按 URI 拉取模板一次并缓存，在 sandbox iframe 中渲染，再通过 `postMessage`（JSON-RPC `init`）把图表数据打进去。模板与数据分离，正是 MCP Apps 的核心。
- 同时保留 [quickchart.io](https://quickchart.io/) 的 PNG 作为降级，非 Web 渠道（如飞书）拿到静态图片。

图表持久化在 assistant 消息上（`mcp_apps` 列），刷新页面后仍能重新渲染。

---

## CLI 命令

```
ethan                              启动交互式 REPL
ethan -p "..."                     单轮对话
ethan -m MODEL                     指定模型
ethan -r last                      恢复上次会话
ethan serve                        启动 HTTP API 服务（前台运行）
ethan serve stop                   停止后台运行的 serve 进程

# 重启 / 开机自启属于 `ethan server`（launchd 托管），不是 `ethan serve`
ethan server status                查看服务运行状态
ethan server restart               重启后台服务
ethan server install|uninstall     安装 / 卸载开机自启

ethan acp                          ACP stdio 服务（JSON-RPC；供 Multica 等拉起）

ethan model list|add|remove|default
ethan provider list|set
ethan session list|show|delete
ethan skill list|show|add|create
ethan schedule list|remove|pause|resume
ethan trust add|list|remove       信任目录白名单（写入免授权提示）
```

### ACP / Multica 接入

`ethan acp` 实现 [ACP](https://agentclientprotocol.com) v1（stdio 上的 JSON-RPC），ACP 客户端可以把 Ethan 作为 runtime 直接拉起——例如给 Multica 注册 custom runtime profile：`--protocol-family kimi --command-name ethan`。工具授权走 ACP `request_permission` 流程（无头 daemon 自动按「本会话允许 → 允许一次 → 拒绝」应答）。详见 [docs/acp-server.md](docs/acp-server.md)。

---

## HTTP API

知识库 add/edit 在线程中执行；本地写入仅使扫描 TTL 失效，下次检索增量同步，不再强制扫描全库。SQLite 外键支持索引使级联清理只定位受影响记录；旧数据库打开时自动补齐索引（首次构建有一次性耗时）。本地 add/update/delete/append 按规范化根目录跨后端实例共享进程内写锁，add 使用独占创建避免重名覆盖；其他进程或外部编辑器的修改不由此锁串行化。详见[知识库文档](docs/knowledge.md)。

```bash
GET  /health                    # 健康检查
GET  /models                    # 可用模型列表
POST /chat                      # 对话（stream: true 开启 SSE 流式）
GET  /sessions                  # 会话列表
GET  /sessions/{session_id}             # 会话详情（含消息历史）
GET  /memory/facts              # 记忆列表，分页（limit/offset/total）
GET  /memory/records            # 结构化记忆，分页（可按 type/domain/status 过滤）
GET  /memory/records/search     # 结构化记忆检索（无 id 直查，走 search/summaries）
GET  /skills                    # Skill 列表
POST /skills                    # 创建 Skill
POST /skills/evolve             # 手动触发 Skill 自动更新
GET  /schedule                  # 定时任务列表
GET  /system-prompt-preview     # 当前 system prompt 预览
GET  /channels                  # 渠道列表
GET  /knowledge/search          # 中文关键词 + 正文分段混合检索
GET  /knowledge/read            # 稳定引用读取证据；full=true 显式读全文
GET  /ui-resources              # MCP Apps UI 资源（SEP-1865）：列出
GET  /ui-resources/read?uri=    # MCP Apps UI 资源：读取 HTML + _meta
```

---

## 配置

所有配置存储在 `~/.ethan/config.yaml`：

```yaml
providers:
  anthropic:
    api_key: sk-ant-xxx
    base_url: https://api.anthropic.com   # 可选
    proxy: null                           # provider 级别代理
  openai_compat:
    api_key: sk-xxx
    base_url: https://api.openai.com/v1

models:
  - id: claude-sonnet-4-6
    provider: anthropic
    description: Claude Sonnet 4.6
    alias: [sonnet]
  - id: gpt-4o
    provider: openai_compat
    alias: [gpt]

network:
  proxy: http://127.0.0.1:7890           # 全局代理

server:                                  # ethan serve（HTTP API + Web UI）的监听地址
  host: 0.0.0.0                          # 只想本机访问可改成 127.0.0.1
  port: 8900                             # 显式 --port 仍优先；改后需重启 serve 生效

defaults:
  model: claude-sonnet-4-6
  agent_name: Ethan
  max_tokens: 4096
  max_tool_iterations: 10
  routing:
    fast_rules:
      - name: 智能家居控制
        keywords: ["关*灯", "开*灯", "播放音乐"]
        tools: ["shell"]
        skills: ["home-assistant-control"]
```

`.env` 中的环境变量会覆盖 config 文件中的值（适合管理密钥）。

### 配置目录结构

```
~/.ethan/
├── config.yaml          # 主配置（Provider、模型、路由）
├── system/
│   ├── identity.md      # Agent 身份（名字、角色）
│   ├── soul.md          # 行为原则（主动写记忆的指令在这里）
│   ├── naming.md        # 对话命名规则（注入标题生成 prompt）
│   └── heartbeat.md     # 心跳任务（自然语言定义）
├── experience/          # 工具踩坑记录（按需检索，不全文注入 prompt）
├── memory/
│   ├── memory.db        # 结构化记忆 + 证据链 + 洞察 + 向量索引
│   ├── playbook.json  # 行为准则
│   └── user_profile.md  # 用户画像（叙事型）
├── skills/              # 用户自定义 Skill
│   └── <name>/
│       └── SKILL.md
└── sessions.db          # 会话历史（SQLite）
```

---

## 特色功能测试清单

以下功能可以逐一测试验证：

### 记忆体系

```bash
# 1. 主动写记忆：Agent 自动识别并记录（走候选→准入管道）
发送："我叫 Alex，是一名 iOS 工程师"
验证：sqlite3 ~/.ethan/memory/memory.db "SELECT memory_type,dimension,content FROM memories WHERE status='active'" | grep Alex

# 2. 主动写行为准则
发送："以后你回复我，请用简短的语气，不要废话"
验证：cat ~/.ethan/memory/playbook.json | python3 -m json.tool

# 3. 用户画像
发送："你可以用 Roots run deep 这个短语来激励我坚持"
验证：cat ~/.ethan/memory/user_profile.md

# 4. 纠正学习
发送一段回复 → "不对，应该用 XXX 方式"
验证：cat ~/.ethan/memory/playbook.json

# 5. 跨会话记忆（Facts 是否被加载）
重启 Agent，询问："你还记得我叫什么名字吗？"
```

### Skill 系统

```bash
# 1. 手动创建 Skill，验证触发
cat > ~/.ethan/skills/test-skill/SKILL.md << 'EOF'
---
name: test-skill
trigger: 测试技能|test skill
description: 这是一个测试技能
---
当用户触发这个技能时，回复：「技能已激活」
EOF
发送："测试技能"，观察回复

# 2. Fast Path Skill（加 fast_path: true）
在 Skill frontmatter 加 fast_path: true，然后发送触发词
比较响应速度与普通对话的差异（TTFT 应 < 1s）

# 3. Agent 自动创建 Skill
发送："我经常需要查询 HA 里的设备状态，帮我把这个查询流程保存为一个技能"
验证：ls ~/.ethan/skills/
```

### 定时任务

```bash
# 1. 创建定时提醒
发送："每天早上 9 点提醒我查看今日任务"
验证：ethan schedule list  # 或 Web UI 的 Schedule 页面

# 2. Heartbeat 任务
编辑 ~/.ethan/system/heartbeat.md，写入：
"每次运行时，检查今天是否有未完成的重要任务并汇总"
等待 10 分钟后查看是否有执行记录
```

### 工具调用

```bash
# 1. Web 搜索
发送："今天人民币对美元汇率是多少"
验证：工具调用时间轴应显示 web_search

# 2. Shell 执行
发送："查看当前目录下有哪些文件"
验证：shell 工具被调用，返回文件列表

# 3. 工具结果压缩（需要大量输出的命令）
发送："执行 find / -name '*.log' 2>/dev/null | head -100"
验证：回复开头应有 [摘要，原始输出 N 字] 前缀
```

### 路由与缓存

```bash
# 1. Fast Path 速度测试
发送："关灯"（或其他在 fast_keywords 里的词）
观察 REPL 状态栏或 Web UI 的 TTFT 数值，应 < 500ms

# 2. Prompt Caching 验证
连续发 2 条消息，查看第 2 条的 ⚡cache 数字
若 >0 则缓存命中

# 3. 会话打开速度验证
让 Agent 读一张本地图片，再点回该会话
DevTools Network 里 GET /sessions/{session_id} 的响应体应是几百 KB 量级（不是 MB）
卡片图片走 assets/images/ 路径，而不是 data:image/png;base64 开头

# 4. 长会话分页验证
点开一个几百条以上的会话，看 GET /sessions/{session_id}?limit=30 的首屏请求——
响应体应只有最近 30 条，约几百 KB；向上滚动时再发带 before=<oldest_id> 的请求
翻到头（回到第一条 user 消息）后不再发请求（响应里 has_more=false）
```

### 知识库

```bash
# 添加条目
发送："帮我记录：HA 的 REST API 地址是 http://192.168.1.x:8123"

# 语义检索
发送："我之前记录的 HA 地址是什么？"
```

---

## Roadmap

### ✅ 已完成

**核心 Agent**
- [x] 多模型 Provider（Anthropic + OpenAI 兼容：Gemini、GPT、Ollama 等）
- [x] ReAct agent loop + 流式输出
- [x] 两档路由：fast / full，工具结果压缩，轮次内去重缓存
- [x] Prompt Caching（Anthropic 稳定层 cache_control，成本降至 0.1×）

**记忆体系（五层）**
- [x] 热/温/冷三层滑动窗口 + 廉价模型批量压缩
- [x] 结构化 Facts（置信度 + 矛盾检测）
- [x] 行为准则 Procedures（从用户纠正中学习）
- [x] 用户画像 UserProfile（叙事型，五章节文档）
- [x] 主动写记忆（`memory_write`、`procedure_write`、`profile_update`、`skill_create`）
- [x] Memory context 隔离（防污染标签）

**Skill 系统**
- [x] 双来源加载（内置 + 用户自定义）+ 渠道过滤（channels 字段）
- [x] fast_path 标记、Skill 命中统计、纠正收集、自动更新（Updater）
- [x] 会话结束后后台自动生成 Skill（Hermes 风格）
- [x] 内置语义路由器（BGE INT8 + LR 头，macro F1 0.851）在关键词之上补召回；缺失时静默退回关键词。同一套依赖也驱动 memory.db 的语义去重
- [x] 内置技能：home-assistant、lark-im、channels、deepwiki

**工具**
- [x] shell、web_search、web_fetch、file_read/write/list、rg、fd
- [x] 知识库（sqlite-vec 语义检索）、定时任务管理、ACP 委派 Claude Code
- [x] 文档库：`doc_save`/`doc_list` 把 Agent 产出的文档收进 `~/.ethan/documents/` 按主题成树，可在「文档」页浏览/收藏，并一键跳回产出该文档的对话

**定时任务**
- [x] cron + interval，SQLite 持久化，重启自动恢复
- [x] heartbeat.md：自然语言定义周期任务，系统自动执行

**渠道与 API**
- [x] Web UI（Next.js）：对话时间轴（工具行并排展示模型生成耗时 + 工具执行耗时）、记忆管理、技能、定时、知识库、文档库、设置
- [x] Android App（Kotlin/Compose）：移动端客户端，聊天 SSE、会话、记忆、设置等
- [x] 飞书 WebSocket（无需公网 IP）
- [x] OpenAI 兼容 Completions API（`/v1/chat/completions`）+ API Key 管理
- [x] Docker 部署 + macOS launchd 自启

---

### 🚀 规划中

**体验增强**
- [x] **消息引用**：悬浮气泡显示引用按钮 → 输入框显示引用预览条；引用块以 `> [引用 ...]` 前缀注入给模型，原始消息干净入库
- [ ] **用户设置**：头像上传、显示名称，显示在对话气泡中
- [x] **定时任务引导**：Agent 识别对话中模糊的周期性需求，主动列出 1-2-3 候选定时方案让用户选（明确指令则直接创建）
- [ ] **复杂定时任务样例**：每日简报、设备巡检、定时知识整理等开箱即用模板

**渠道扩展**
- [ ] **企业微信（WeCom）**：接入企业微信应用消息，与飞书渠道并列
- [ ] **移动端适配**：底部 Tab 导航、触摸手势、键盘弹起适配

**Coding Agent 集成**
- [x] **多内核运行时（7 个内核）**：除原生 `ethan` 外，支持在设置页或 `defaults.kernel.default` 切换 `claude_code` / `dsh` / `opencode` / `antigravity` / `codex` / `pi`。其中 `dsh`、`opencode`（`opencode acp`）、`antigravity`（`agy acp --process-per-session`）和 `claude_code`（`--mcp-config`）支持按会话注入 `/kernel-tools` MCP 共享 Ethan 的工具与技能，不污染外部 CLI 全局配置
- [x] **ACP 持续对话优化**：`delegate_coding` 按「Coding Agent × 工作目录」持久化 session_id。三套后端（Claude Code / OpenCode / Codex）现都走 JSON 事件流 + 会话续接，解析为 sub_steps，Web UI 时间轴折叠展示、最终结果高亮。Codex 复用 Ethan 的 cliproxy provider；超时优雅终止并清掉会话，避免续接到卡住的 thread
- [x] **镜像会话**：每次 `delegate()` 落成一条真正的 Ethan 会话（`source` 用真实工具名 codex/claude/opencode），记录下发的 query + Coding Agent 回复 + 步骤，并注册为 RunManager run，委派过程可经 SSE 实时观看
- [x] **沉浸式工具模式**：对话 mode 可切到 Codex / Claude Code / OpenCode；切入后整条会话每句话都直接续接该工具（同一工具 session、按会话隔离工作目录），既能临时 delegate，也能沉浸式持续对话。在镜像会话里直接发消息也会自动续接对应工具
- [ ] **MCP client 完善**：连接外部 MCP server，自动注册工具

**长期**
- [ ] **域隔离（Space）**：生活 / 工作 / 项目记忆独立，防止混杂
- [ ] **异步中断**：长任务执行中感知新消息，在工具调用间隙响应
- [ ] **Obsidian 接入**：读写 Obsidian vault 作为知识库

---

## 文档

完整文档站：**[llm011.github.io/ethan-agent](https://llm011.github.io/ethan-agent/)**（与 Ethan Web UI 内置"文档"页面一致）

核心文档：
- [记忆系统](docs/memory.md) — 五层架构、做梦沉淀、fact_sync
- [Agent Loop](docs/agent-loop.md) — 双轨路由、记忆注入
- [架构总览](docs/architecture.md) — 系统组件、数据流
- [心跳机制](docs/heartbeat.md) — 后台维护、午夜循环
- [ACP Server](docs/acp-server.md) — 把 Ethan 作为 ACP runtime 拉起（Multica 等）

所有文档源文件在 [`docs/`](./docs/) 目录，push 到 main 后自动部署。

---

## 贡献者

<!-- ALL-CONTRIBUTORS-LIST:START -->
<a href="https://github.com/llm011/ethan-agent/graphs/contributors">
  <img src="https://contrib.rocks/image?repo=llm011/ethan-agent" />
</a>
<!-- ALL-CONTRIBUTORS-LIST:END -->

---

## 许可证

MIT
