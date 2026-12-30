# Ethan Agent

Web 与桌面端的侧栏列表、文件预览面板和对话区（包括消息流自身的竖向滚动条，以及消息里横向溢出的代码块、表格、搜索卡片轮播的横向滚动条）在未滚动时隐藏：滚动时显示，停止后短暂延迟再隐藏。滚动条槽位保留，内容不会位移；滚动仍走原生滚动条，滚轮、触控板和键盘不受影响。设置页、弹窗等其他滚动区域保持常显。预览面板与对话区中指针停在滚动条上时滑块也会显示；侧栏因右缘被拖拽调宽手柄覆盖，不支持这一行为。HTML 预览是例外：它在沙箱 iframe 内滚动，外层规则覆盖不到，其滚动条保持不变。对话区以外的滚动条（如阅读模式、分享页）同样不受影响：自动隐藏只在被对话容器统一驱动的范围内生效。

Web 和桌面端的展开式 Markdown 编辑器最高占视口高度的一半，长内容在编辑区内滚动。侧栏的会话列表和导航可独立滚动，底部的服务切换和设置保持可用。

Web 和桌面端的普通聊天输入框中，草稿图片缩略图浮在对话区底部，不挤占对话的可见区域；缩略图间隙和右侧空白能看到对话，也不拦截下层控件的点击。点击缩略图可放大预览，也可以用移除按钮删掉图片。

Web 和桌面端的聊天输入框统一在外层显示焦点。运行中「补充信息」按 Enter 提交、Shift+Enter 换行，提交失败不会丢失草稿。任务结束前未接受的补充文字可在同一标签页回到原会话找回，不覆盖普通草稿。若无法安全区分服务地址或标签页存储不可用，请在刷新或离开页面前复制。

原生任务的无配置代理、明确启用视觉的 HTTPS OpenAI 兼容模型完整响应后，Web 和桌面端可补充静态图片及可选说明。图片和说明仅向该轮确认的模型提交一次，不参与恢复或重放，若未收到确认，会明确提示结果未知，不会自动重发。模型回复和工具输出仍照常进入会话历史。

名片知识库新增与来源无关的人物工作事件写入入口 `people_event_write`：默认只出只读小范围预览，写入受 `team.yaml` 显式名单或当次点名授权闸门保护，按事件发生时间归季度，身份+事件去重并保留多来源、更正单独留存，稳定事件键/内容指纹保证幂等；不依赖飞书任务或任何监控任务。见 [人物事件写入规则](docs/knowledge.md#人物工作事件通用写入people_event_write)。

配置字段改回默认值现在会正确保存。此前这次修改会被丢弃，导致移除配置型插件或把设置改回默认值时提示成功、盘上却仍是旧值。见 [配置保存语义](docs/config-save.md)。

插件管理支持移除陪伴倾听等预设技能，复用技能删除标记，避免重启自动恢复；Web/Desktop操作反馈改为toast，不挤占顶部。见 [插件移除](docs/plugin-removal.md)。

Web/Desktop 记忆页的陪伴标签页跟随陪伴倾听插件启用状态显示/隐藏，界面命名统一为「陪伴倾听」；名片知识库插件启用时，知识库目录树把 people 档案（路径含 `people/` 或 tags 命中 people）归入顶层「名片知识库」分类，不迁移文件。见 [知识库 UI](docs/knowledge.md#http-与双端-ui)。

用于在自有硬件上持久运行的个人 AI Agent：原生或外部执行内核、可插拔工具与技能、本地记忆和知识库、定时任务，以及 Web、桌面、移动端和聊天渠道。

本地 knowledge_search 默认走关键词；标题字段和邻接证据重排改进词法检索。评测结果和边界见 [召回优化](docs/knowledge-recall.md)。冷查询优化新增轻量覆盖索引与路径/段落序号索引，减少元数据扫描、邻接证据读取时访问大正文行；旧库有一次性建索引成本，见 [冷查询实验](docs/knowledge-cold-search.md)。已有本地索引检索读取已提交只读快照，关键词同步在后台执行；工具/API明确同步或失败状态。首次空库建立索引和严格 knowledge_read 仍同步；关键词同步改为有界批次提交、跨进程互斥、中断可幂等续跑且不完整扫描不误删，见 [索引解耦](docs/knowledge-async-sync.md)。

[![PyPI](https://img.shields.io/pypi/v/ethan-agent)](https://pypi.org/project/ethan-agent/)
[![Python](https://img.shields.io/badge/python-3.12+-blue.svg)](https://www.python.org/)
[![License](https://img.shields.io/badge/license-MIT-blue)](LICENSE)

[English](README.md) · [完整文档索引](docs/README.md) · [系统架构](docs/architecture.md)

> 本文描述仓库实现，不代表所有可选后端已经安装、客户端已经发布或特定机器已经部署。历史计划与评测记录在文档索引中单独标识。源码版本以 `pyproject.toml` 为准，公开版本以 GitHub/PyPI 为准，不维护容易落后的固定版本徽章。

## 快速开始

需要 Python 3.12+。

```bash
pip install ethan-agent
ethan setup
ethan                       # 交互式 REPL
ethan -p "介绍这个仓库的结构"
ethan serve                 # 前台 API + 已构建的 Web UI
```

服务默认监听 `0.0.0.0:8900`，本机访问 `http://localhost:8900`。可配置 `server.host` / `server.port` 或显式 CLI 参数；`ETHAN_SERVER_HOST` / `ETHAN_SERVER_PORT` 最后覆盖解析结果。对公网开放前应配置认证及网络访问控制。

```bash
ethan serve --host 127.0.0.1 --port 8900
ethan web token             # 只在本机查看登录 token，不要公开
```

macOS 后台服务管理：

```bash
ethan server install
ethan server status
ethan server restart
ethan server stop
ethan server uninstall
```

`serve` 运行应用，`server` 管理 launchd 安装；不是同一组命令。详见 [安装](docs/installation.md)、[快速上手](docs/quickstart.md)、[发布与部署](docs/release.md)。

### Docker

使用 [`deploy/`](deploy/) 下的配置，或选定 Release 中实际提供的部署文件。基础 compose 与 SearXNG 变体不同，基础部署不等于已经启用搜索服务。

```bash
mkdir ethan-agent && cd ethan-agent
curl -o docker-compose.yml https://raw.githubusercontent.com/llm011/ethan-agent/main/deploy/docker-compose.yml
curl -o .env.example https://raw.githubusercontent.com/llm011/ethan-agent/main/deploy/.env.example
cp .env.example .env
# 配置 Provider、访问控制及持久化数据挂载
docker compose up -d
```

镜像为 `ghcr.io/llm011/ethan-agent`。检查实际挂载与认证配置；不要让容器与本机服务同时打开同一份运行中的会话数据库。详见 [安装指南](docs/installation.md)。

## 架构与执行

- `ethan/interface/`：CLI、API 路由、渠道适配、流式传输。
- `ethan/kernel/`：原生/外部内核选择，以及受支持外部内核的 Ethan 工具桥。
- `ethan/core/agent.py`：原生 Agent 门面；`agent_loop.py` 负责共享循环编排。生成、授权、工具执行、循环控制和上下文策略拆在独立模块。
- `ethan/core/agent_factory.py`：统一构建工具注册表；`ethan/tools/registry.py`：工具执行。工具可按需激活，不是每次都广播全量。
- `ethan/memory/`、`ethan/knowledge/`、`ethan/skills/`：分别管理不同类型的记忆、参考资料与技能。
- `ethan/core/services/`、`ethan/scheduler/`：后台维护与调度。

原生 `chat` 与 `stream_chat` 共用编排，保留各自传输策略。工具调用、结果与 reasoning 协议历史不同于最终 assistant 汇总。检查点保留已完成事实；中断后未知副作用不能自动重放。模型若承诺即时动作（「我这就读/查/更新」）却以纯文本收尾、未发工具调用，主循环最多给一次定向续执行提醒；补偿后仍只承诺不执行时，消息落 `incomplete` 并提供「继续执行」，不伪装成正常完成、主动停止或网络断流。流式回放按事件/运行 ID 去重，不删除合法重复正文。服务内 Agent 的 shell 拒绝常见自重启命令；启动恢复明确说明进程重启造成的中断，不把它当成网络退避失败。持久恢复队列与独立恢复器可在服务恢复后续跑符合条件的任务；未知副作用需要确认，用户主动停止的工作不自动重放。详见 [持久续跑](docs/durable-run-recovery.md)。

Web 和桌面端在工具名称旁显示调用目的。新运行中明确汇报的进展按顺序显示在回复底部，收起操作列表或还没有最终回答时也能看到。旧记录没有明确汇报标记时，不补显示。长条目默认显示两行，文字可选中；点末尾按钮可展开已有文字。旧的过程说明仍保留在工具详情里。向上阅读时，新进展不会把视图拉回底部。

shell 命令执行期间，Web 和桌面端可以展开工具卡片查看到目前为止的输出；这些输出经过清洗，只发给有权查看该会话的客户端，不会被存储或逐字回放。Web 和桌面端在聊天流长时间收不到数据时会尝试重连。切回仍在生成的会话时，继续展示原回复，旧流不会再插入第二个气泡。服务内 Agent 的 shell 也会拒绝常见的停止当前运行的命令。

详见 [Agent Loop](docs/agent-loop.md)、[协议历史](docs/wire-transcripts.md)、[运行检查点](docs/run-checkpoints.md)、[启动恢复](docs/session-startup-recovery.md)、[回复流恢复](docs/chat-stream-replay.md)。

### 多内核

| 内核 | 执行方式 | Ethan 工具桥 |
|---|---|---|
| `ethan` | 原生循环 | 原生注册表 |
| `claude_code` | Claude CLI | MCP 配置 |
| `dsh` / `opencode` / `antigravity` | 外部 CLI，经 ACP | 按会话注入 MCP servers |
| `codex` / `pi` | 外部 CLI | 当前适配器未实现共享 |

可用性取决于已安装 CLI 与协议能力。工具共享走 `/kernel-tools`，配置为 `defaults.kernel.share_tools`（`all` / `readonly` / `off`）；即使 `all` 也有禁止暴露清单。上下文注入配置为 `defaults.kernel.inject_context`（`rules_profile` / `full` / `off`）。共享工具数量不是固定接口承诺。

详见 [内核架构](docs/kernel-architecture.md)、[ACP 委派](docs/acp.md)、[Ethan ACP Server](docs/acp-server.md)。

## 记忆、知识与经验

几种存储相关，但不能混为一谈：

| 组件 | 职责 |
|---|---|
| 会话历史与工作上下文 | 消息、协议历史、摘要与运行进度 |
| 结构化记忆 | 有证据的用户事实、确定性准入、纠正链、生命周期与相关性召回 |
| 用户画像与行为准则 | 叙事画像、从纠正中学习的行为规则 |
| 工具经验 | 按需检索的踩坑笔记，不全文注入 |
| 知识库 | 参考文档、独立索引、分段检索与稳定证据引用 |

提取器对新候选的项目标识仅做保守格式归一化，不删实体名称、不改已有记忆；减少执行流水账，同时保留用户明确的长期规则和真实短期决定，详见 [记忆系统](docs/memory.md)。

符合条件的原生 owner 会话首轮准备一次持久化、不可变的记忆快照，以用户数据进入上下文，与 System Prompt 分离；后续可以按需调用召回工具。**不是每一轮重新注入完整 system memory_context。** 外部内核走自己的简报与工具桥，不自动等同于原生快照路径。

提取模型只提议候选，证据校验与准入由代码控制。阈值、例外和作用域详见 [记忆系统](docs/memory.md)，不概括成“所有事实都必然写入/召回”。夜间沉淀、存储洞察与 active 记忆召回是不同机制。

夜间沉淀在安排时固定目标日，并按幂等的阶段执行，重试不会重复已完成的步骤。常规心跳还会在有界窗口内补跑漏掉的日子。最后一步是只读的存量对账预览，报告 active 记忆之间的疑似重复、有纠正证据支持的更新和冲突；它不合并、不删除，也不把记忆标记为过时，并且不按年龄做判断。

阅读顺序：[会话首轮记忆](docs/session-memory.md) → [记忆系统](docs/memory.md) → [工具经验](docs/experience.md)；参考资料另见 [知识库](docs/knowledge.md)、[排序与评测](docs/knowledge-ranking.md)。历史设计保留在 [`docs/memory/`](docs/memory/)。

## 工具、技能与路由

工具覆盖文件/Shell、搜索、知识库、记忆、计划、调度、浏览器、文档交付与可选集成。实际注册受 toolset、渠道、模式、依赖与配置影响，名称及契约以 [工具系统](docs/tools.md) 为准。

- 目录技能采用 `<name>/SKILL.md` 和 frontmatter；兼容旧单文件技能。
- 关键词/语义匹配、mode/channel 过滤与激活影响本次请求加载的技能和工具。
- `fast` / `full` 是路由决策，不是固定毫秒级 SLA；不确定信号保持保守。
- 超长散文结果可压缩；需要原样回传 ID、ref 或结构化数据的工具用 `no_compress` 保护。
- 工具权限、渠道/内核守卫与路由、卡片展示分别负责不同边界。

详见 [技能](docs/skills.md)、[路由](docs/routing.md)、[语义路由](docs/semantic-router.md)、[模式](docs/modes.md)、[执行控制层](docs/execution-harness.md)。

## 渠道与后台任务

- **Web**：Next.js UI，通过 API 工作；生产服务挂载已构建静态产物。
- **Desktop**：Vite/React/Tauri 客户端，共享业务组件，但不等于 Web 的同一份构建。
- **设计系统**：Web/Desktop 共享基础控件正在分批适配 [`@llm011/prism-ui`](https://www.npmjs.com/package/@llm011/prism-ui) 0.3.1，同时保留 Ethan 的 variant、主题和无障碍契约；迁移是增量的，不替换所有原生控件。 输入框/文本域保持原生表单、重置与输入法组合语义；头像原语保持尺寸与兜底语义；Checkbox/Switch/Select/Badge/Card/Separator/Alert/RadioGroup/ConfirmDialog（AlertDialog）/Progress/Spinner/文档表格外壳已接入 Prism（保留 Ethan 的 variant、对话框与原生表单/reset 契约）；业务里剩余的原生 `<input type="checkbox">` 与自绘 `role="switch"` 开关已全部迁到共享 Checkbox/Switch 原语；聊天、侧边栏、会话管理与知识库域的原生 `<button>` 已迁到共享 Button，新增共享 `RadioGroup` 原语（`@ethan/shared/ui/radio-group`，底层 Prism 0.3.1 的 RadioGroup，含「按钮式分段」变体）替代手写 `role="radiogroup"`，日程/议程/设置页剩余的原生 `<button>` 也已迁到共享 Button（Select 分组与定位适配、保留项与例外、Tooltip 与 DropdownMenu 已接入 Prism 0.3.1，Popover/Sheet/Command 仍需适配 见 [Prism 迁移文档](docs/prism-ui-migration.md)）。
- **多 Server 连接**：Web/Desktop 侧栏与 Android 抽屉/「Server 连接」页可管理多个带独立 Token 的命名 Ethan 服务。保存前先用 `POST /api/auth` 验证候选地址；切换时清空 Server 级缓存与会话草稿，并重启/重载客户端，避免不同服务间串状态。旧版单个地址/Token 会在首次启动时自动迁移为 `default` 连接。
- **Android/iOS**：原生客户端；源码变化不等于已安装新包或已完成真机验收。
- **飞书**：`lark-cli` 消费事件、SDK 发消息。执行卡片把每次工具调用作为一条步骤逐条追加展示，并把计划、折叠明细与终态分开；最终答案在流结束后以普通 Markdown/post 消息发送，失败时降级普通 post；明细直接复用旧解析器。
- **微信**：iLink 适配器；Web/Desktop 设置页展示登录状态并启停渠道，扫码登录在终端执行（`ethan channel add wechat` / `ethan wechat login`）。
- **CLI/ACP**：REPL 和 stdio 集成；Orca 经 ACP 接入的会话记 `source=orca`，Web/Desktop 会话列表的渠道筛选支持「ACP / Orca」聚合查看（`acp`/`orca`/`pi_bridge`/`orca-pi`，含历史老数据）。
- **Pi 兼容层（`ethan-pi`）**：独立命令行入口（`ethan/pi_bridge/`），对外实现 Pi 的 CLI 参数、v3 `.jsonl` 会话格式和 `--mode rpc` JSON-lines 协议，供 Orca 等 Pi 兼容客户端通过覆盖 `pi` 命令直接接入 Ethan，无需修改客户端代码。支持位置 prompt、交互终端、`--session` 会话恢复，并把会话写入 `~/.pi/agent/sessions/`（或 `PI_CODING_AGENT_DIR` 指向目录）供历史扫描。安装包（如 `pip install -e .`）后生成 `ethan-pi` 脚本；`ethan-pi --version` 输出 Pi 兼容版本号 `1.5.2` 以通过客户端版本探测，原有 `ethan` 命令行为完全不变。详见 [Pi 兼容层](docs/pi-bridge.md) 与 `docs/interface.md`。
- **会话归档浏览：** Web/Desktop「全部对话」底栏空间足够时，分页居中、「加载已归档会话」靠右；放不下时自动换行，加载归档的状态更新不会移动操作按钮；窗口很矮时底栏可单独滚动。只读浏览与跨归档搜索见 [接口层](docs/interface.md)。

Web/Desktop 日程支持有序多标签、项目背景色、标签筛选，以及带描述的批量添加。每条提醒可选择桌面通知、飞书消息或两者；通知发出与事情完成相互独立。内置 `agenda` 技能指导 Agent 从截图/清单提取节点，用一次 `agenda_add(events=[...])` 批量添加，时间不明确时先确认。批量勾选与完成状态控件位于每行末尾操作区，标题与卡片内容左缘对齐。使用方法和运行条件见 [日程管理](docs/agenda.md)。

定时任务、heartbeat 维护、外部事件和即时后台任务各有生命周期。源码默认值不同于用户保存配置；电脑休眠时不能执行任务。

Web/Desktop 定时任务支持创建/编辑多个标签与 OR 标签筛选（工作/生活保留为内置标签）。已暂停任务默认隐藏，可打开“显示已暂停”。自定义标签决定稳定淡色卡片背景，优先于工作/生活基础色。详见[定时任务搜索与标签](docs/schedule-filter.md)。定时会话顶部显示对应任务条，点击打开完整详情弹窗（查看全部字段，编辑名称/分类/标签/cron/内容，暂停/恢复/立即触发），并可跳回 `/schedule?job=<id>` 定位高亮该任务。

定时任务还支持一个任务配置多个 cron 时间段（`crons` 取并集，如白天每 5 分钟、晚上每小时）；Web/Desktop 弹窗点「添加时间段」新增一行，多个时间段之间不能重叠（存在共同触发时刻会被后端 400 拒绝，弹窗即时提示并禁用保存），单个 cron 用法不变。

详见 [接口层](docs/interface.md)、[飞书卡片](docs/lark-progress-cards.md)、[调度器](docs/scheduler.md)、[心跳](docs/heartbeat.md)、[后台任务](docs/background-tasks.md)、[事件触发](docs/event-triggers.md)。

可选插件 **LarkAgentX** 可把个人飞书/Lark 网页会话接入受限的 Ethan 桥接：把固定上游版本安装到 `~/.ethan/plugins/larkagentx/`（上游无根目录 LICENSE，仅学习研究、使用非官方协议有风险），只向启用它的 profile 投放 Skill，启用后 Web/Desktop 设置页出现 LarkAgentX 设置，支持手动管理记忆，且不返回凭证、cookie、token、端口或 PID。启用后主 agent 还可通过 `larkagentx_*` 工具列出账号/会话、读取消息、管理记忆、查看/更新账号设置、按会话开关触发，并经授权发送消息；也可以手动编辑账号 `account.json` 的 `settings` 字段做账号级覆盖，插件约 3 秒内热生效、无需重启。详见 [LarkAgentX 插件](docs/larkagentx.md)。

可选 **GitHub** 集成复用本机已登录的 `gh` CLI（Ethan 不保存 token）：提供 `github_notifications`、`github_prs`、`github_ci` 三个只读工具，以及把未读通知与失败 Actions 归档到知识库 `work/github/` 的 `github_sync_knowledge`。在插件页或 `tools.github` 开启，可配置静音仓库与失败 CI 范围（`all`/`mine`/`off`）。详见 [GitHub 集成](docs/github-integration.md)。

历史对话可导入知识库：Web 与 Desktop 知识库页侧栏有「导入历史对话」按钮，可按时间/来源/模式筛选、预览候选、勾选会话并查看导入进度。导入的对话落在 `conversations/<来源>/`，正文带元信息标记，重复导入会跳过未变化的会话，已更新的默认跳过、勾选覆盖后才原地更新；详见 [知识库](docs/knowledge.md#历史对话导入) 与 `knowledge_import_history` 工具。

浏览器控制经 Ethan 扩展和服务端 WebSocket 桥操作真实浏览器。桌面控制、TTS/ASR 各有独立运行依赖，详见 [浏览器](docs/browser/overview.md)、[桌面控制桥](docs/computer-use-bridge.md)、[搜索](docs/web-search.md)、[语音](docs/tts.md)。

## 配置与数据

默认根目录 `~/.ethan`，`ETHAN_DATA_DIR` 可改根目录。配置、Provider 与 system 模板全局共享；命名 profile 的数据在 `profiles/<user_id>/`，空/default profile 原地使用根目录。不是所有卫星存储都按 profile 隔离，具体以各模块为准。

```text
<root>/
  config.yaml
  system/
  db/sessions.db
  db/memory.db
  memory/user_profile.md
  memory/playbook.json
  experience/
  knowledge/
  skills/
  uploads/
  profiles/<user_id>/...
```

路径主要以 `ethan/core/paths.py` 为准。旧的根目录 `sessions.db` 和 `memory/memory.db` 是迁移源，不是当前主位置。

```yaml
server:
  host: 127.0.0.1
  port: 8900

defaults:
  model: your-model-id
  kernel:
    default: ""                  # 原生，或可用内核名
    share_tools: all
    inject_context: rules_profile

tools:
  knowledge:
    backend: filesystem          # 其他后端需要各自配置
```

Provider 可通过 `ethan setup` 或 provider/model 命令配置。不要把真实密钥放进示例、提交文件或共享日志。详见 [密钥管理](docs/secrets.md)、[隐私说明](docs/privacy-policy.md)。

### API

应用 API 通常带 `/api` 前缀；`/v1/chat/completions`、`/v1/models`、`/v1/task-review`、`/mcp`、`/kernel-tools` 与浏览器 WebSocket 是独立集成入口。OpenAI 兼容客户端可用 `/v1/chat/completions` 的同一把 API Key 调用 `GET /v1/models`，查看能被 completions 解析回对应配置项的模型标识。该列表不是完整调用白名单，也不保证上游可达。`/v1/task-review` 是只读、无工具、无状态的盘点推理入口，使用自己的 key scope（`network.task_review_keys`），与 completions key 互不通用。见 [task review](docs/quickstart.md#task-reviewpost-v1task-review)。

```text
GET  /api/health
POST /api/chat
GET  /api/sessions
GET  /api/memory/records
GET  /api/knowledge/search
GET  /api/schedule
```

精确 schema 与启用路由可查看运行服务的 `/docs` OpenAPI 页；它不同于仓库文档站。

## 开发与验证

```bash
git clone https://github.com/llm011/ethan-agent.git
cd ethan-agent
uv sync --group dev
ETHAN_NO_WATCHDOG=1 uv run pytest tests/ -q
uv run ruff check ethan tests
```

开发使用独立 worktree 与数据目录。`ETHAN_NO_WATCHDOG=1` 避免生产 watchdog/PID 接管，但不会自动把所有测试变成无副作用沙箱。优先运行相关测试；全仓库含可选集成测试。Mock/fixture 通过不代表生产验收。

```bash
pnpm install
pnpm build:web
pnpm build:desktop
# Web 生产产物需安装到 ethan/web_dist，之后重启服务
# Desktop 原生分发需 Tauri 构建，后端重启不会重新打包客户端
```

Web/Desktop 业务改动需双端同步。详见 [安装与开发](docs/installation.md)、[发布](docs/release.md)及仓库开发规范。

## 文档

[完整索引](docs/README.md) · [逐篇审计记录](docs/documentation-audit.md)

当前实现文档与历史计划、研究、评测记录分开。性能数字只有在原始版本、数据集和环境中才有意义，不是对所有用户的服务保证。

## 许可证

仓库采用 MIT；可选依赖与第三方材料保留各自许可证，见 [第三方声明](THIRD_PARTY_NOTICES.md)。
