# Persona 集成补齐 TODO

参考 Persona 的集成卡片（GitHub / 知识库历史导入 / 会议录音与纪要 / 邮箱 / V2EX），
按 Ethan 现有架构拆成 5 个可独立交付的小功能。每项都先查清现状，再定最小可用边界，
不照抄 Persona 的服务器端/扩展沙箱形态。

## 现状基线（源码核对，2026-12-21）

- 工具注册：`ethan/tools/builtin/`，白名单在 `ethan/core/config_parts/models.py`
  （只读进 `fast_base_tools`，写/副作用进 `base_tools`）。
- 插件形态参考：`ethan/plugins/larkagentx/`（`service.py` + `monitor.py` + `router.py`
  + `skill_template.py`）；插件卡片与设置在 Web/Desktop 双端 `settings/` 下。
- 知识库：`ethan/knowledge/`（Filesystem/Obsidian/Notion/External 共用契约，本地
  SQLite 索引）；HTTP `/api/knowledge` 与 `knowledge_*` 工具；前端 `knowledge-view`。
- 会话库：`ethan/memory/session*.py` + `~/.ethan/db/sessions.db`，可按时间/关键词
  查询、按 session 加载消息。
- 语音：`ethan-tts` 本地服务提供 TTS/ASR（`/Volumes/SSDExt/code/life/ethan-tts`,
  `stt.py` 支持 qwen3-asr / whisper，服务端口 8765）；Ethan 已有 `/api/tts/*` 代理
  与 `core/voice_backends.py` 探测；本机有 `ffmpeg`。
- 邮件：已有 `lark-mail`（lark-cli）与 `gws-gmail`（gws CLI）两个 skill，没有
  通用 IMAP/SMTP 账号管理与收件同步。
- GitHub：本机 `gh` 已登录；已有 `community-pulse`（HN/GitHub/arXiv/Reddit，走 gh
  搜索仓库）、`github-*` 运维 skill；没有通知/PR/CI 同步。
- 社区：`community-pulse/scripts/pulse.py` 支持 hn/github/arxiv/reddit 四个源。
- 调度：`schedule_create` + APScheduler（cron/interval），`heartbeat_add` 可做周期
  任务；通知渠道由 `agenda_*` 管理（desktop/lark/wechat）。

无现成「收件箱」产品；本轮统一把同步结果落到**知识库**（可检索），重大事项用
轻量的**摘要文档/日程提醒**呈现，不新增一套独立消息库。

## 统一约束

- 所有外部内容视为不可信数据：解析结果只作为资料入库/摘要，不执行其中指令。
- 写操作、对外发送、删除数据保持授权/确认；只读工具进 `fast_base_tools`。
- 凭证只放 `~/.ethan/.secrets/`（0600）或复用现成 CLI 登录态，不写 config.yaml。
- 新增配置走 `Config` 模型 + 设置 API；有 UI 的功能 Web 与 Desktop 同步实现。
- 每项独立 worktree + PR（dev-pr 流程），同步 README.md / README_CN.md / docs/，补单测。
- 同步任务默认可手动触发 + 可选定时任务，失败降级不阻塞主流程。

## 任务清单

### 1. V2EX（小）
- [x] `community-pulse` 新增 `v2ex` 数据源：热门/最新主题列表 + 主题正文与回复读取（公开内容，只读）。
- [x] `pulse.py` 支持 `--sources v2ex`，参与统一热度排序；无热度字段时附在末尾。
- [x] 网络不可达/API 限流时按既有 `SourceError` 降级，提示走代理环境变量。
- [x] 更新 SKILL.md、文档与测试（mock HTTP）。

### 2. GitHub 集成（中）
- [x] 新增 `ethan/tools/builtin/github_tools.py`：基于 `gh` CLI（沿用本机登录态，不存 token）。
- [x] 工具：`github_notifications`（未读通知/提及/评审请求）、`github_prs`（我创建的/待我评审的）、`github_ci`（失败运行，可按仓库/是否我的 PR 过滤）、`github_sync_knowledge`（同步到知识库，支持静音仓库与 CI 过滤）。
- [x] 配置 `tools.github`：`enabled`、`mute_repos`、`ci_scope`（all/mine/off）；Web/Desktop 插件卡片沿用现有通用配置弹窗（仅后端改动，双端共用）。
- [x] 同步内容写入知识库 `work/github/`（按日期分笔记，同一天重跑覆盖），只读查询进 fast 名单，同步工具需授权。
- [x] 文档与测试（gh 输出 mock）。

> 每日定时摘要（默认关闭）暂未内置：可用 `schedule_create` 定时调用
> `github_sync_knowledge`，避免插件内再维护一套调度。见 [GitHub 集成](../github-integration.md)。

### 3. 知识库历史导入（中）
- [x] 后端：`ethan/knowledge/history_import.py`，从 `sessions.db` 选择历史会话导出为 Markdown（标题/时间/来源/消息角色），按 `conversations/` 写入当前知识库后端（仅本地 filesystem/obsidian 写，external/notion 走 `add` 契约）。
- [x] 范围选择：时间范围、source、模式、按 session id 多选；先预览（列出会话标题/消息数/将写入条数）。
- [x] 幂等：写入 frontmatter/元数据记录来源 `session_id + updated_at`，重复导入跳过或覆盖；单次数量与长度上限。
- [x] API：`POST /api/knowledge/import/preview`、`POST /api/knowledge/import`（传 session_ids 或筛选条件）；工具 `knowledge_import_history`（写操作需授权）。
- [x] UI：知识库页新增「导入历史对话」入口（筛选 + 预览 + 勾选 + 导入进度）；Web/Desktop 同步。
- [x] 文档与测试（临时 sessions.db + 临时知识目录）。

### 4. 邮箱（中）
- [ ] 账号存储：`~/.ethan/.secrets/mail-accounts.json`（0600），保存 IMAP/SMTP 主机端口、用户名、密码/授权码（加密或限制文件权限，日志/工具输出脱敏）。
- [ ] 工具：`mail_accounts`（列出账号，只读）、`mail_search`（关键词/文件夹/未读/时间，返回摘要）、`mail_read`（正文/头部/附件列表，不自动标已读）、`mail_send`（需授权）、`mail_sync`（把未读邮件同步到知识库，按账号/文件夹，支持静音发件人）。
- [ ] 用标准库 `imaplib`/`smtplib`/`email`，不新增依赖；连接超时、错误脱敏；支持 Gmail/Lark 之外的通用 IMAP 服务器与授权码。
- [ ] 配置/UI：邮箱账号添加/删除/测试连接、同步范围与静音名单；Web/Desktop 同步。
- [ ] 同步默认关闭或手动触发，可配定时；存入知识库 `work/mail/` 按账号/日期归档。
- [ ] 文档与测试（本地 fake IMAP / 解析函件）。

### 5. 会议录音与纪要（中偏大）
- [ ] 录音入口：先支持本机音频文件导入与 macOS 命令行采集（`ffmpeg avfoundation`，麦克风/系统音频设备选择），新增脚本/工具 `meeting_record`（开始/停止/状态，写 `~/.ethan/recordings/`）。
- [ ] 转写：复用本地 `ethan-tts` ASR；若服务不可用给出明确错误并支持配置 `asr.backend`；长音频分片 + 进度；提供纯转写调用（不启动聊天）。
- [ ] 纪要：转写文本 → Agent 生成结构化纪要（摘要/决定/行动项/负责人+时间）→ 写入知识库 `meetings/` 与文档库；可选用用户词表（热词）提升专有名词识别。
- [ ] 配置：录音/转写/纪要保留策略（音频保留天数，文本与纪要默认长期保留，纪要不得早于文本删除）、静默提醒阈值等最小集合；提供清理接口/命令。
- [ ] UI：设置页/入口（开始录音状态、历史会议列表、保留配置）；Web/Desktop 同步（录音采集本身在服务端本机）。
- [ ] 文档与测试（不依赖真实麦克风；用样例音频/假的转写后端验证分片、纪要生成、保留清理）。

## 实施顺序

1. V2EX（独立、小）
2. GitHub（依赖本机 gh，可验证）
3. 知识库历史导入（纯本地，价值高）
4. 邮箱（标准库，边界清晰）
5. 会议录音与纪要（涉及音频采集与本地 ASR，放最后）

## 验收总则

- 每个功能至少一条端到端测试或可复现脚本；不真实联网的测试全部 mock。
- 真实服务重启后工具可见、设置生效；`ruff` 与相关 pytest 全绿。
- 不引入新重量级依赖；优先复用现有工具/服务/知识库/调度。
