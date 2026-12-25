# Ethan Agent 文档索引

> 当前实现以仓库代码为准。本轮逐篇核对记录见 [文档审计](documentation-audit.md)。设计提案、旧版本发布说明与评测记录不等于当前运行状态；源码默认值也不等于用户已有配置。

## 发布入口边界

仓库链接可直接阅读嵌套文档。当前生产 Pages 流程是 `.github/workflows/deploy-docs.yml` 构建 Next.js 静态站，不由 `mkdocs.yml` 驱动；MkDocs 导航只是可选配置。内置 `/api/docs` 列表/读取当前只支持顶层 Markdown，嵌套章节不能据此宣称在所有客户端已完整可达。静态数据脚本会生成子目录内容，但不代表导航与路由已完整接通。

## 先看哪里

- **新用户**：[安装](installation.md) → [快速上手](quickstart.md) → [配置与接口](interface.md)。
- **开发者**：[架构](architecture.md) → [内核](kernel-architecture.md) → [Agent Loop](agent-loop.md) → [工具](tools.md)。
- **记忆整理**：[会话首轮记忆](session-memory.md) → [结构化记忆](memory.md) → [工具经验](experience.md)。知识库另见 [参考资料与索引](knowledge.md)，不要把参考文档混作用户事实。
- **任务恢复**：[协议历史](wire-transcripts.md) → [检查点](run-checkpoints.md) → [启动恢复](session-startup-recovery.md) → [流式回放](chat-stream-replay.md)。
- **部署**：[发布与部署](release.md)、[密钥](secrets.md)、[隐私](privacy-policy.md)。

## 当前系统与执行链

| 文档 | 内容 |
|---|---|
| [架构](architecture.md) | 系统模块、主要调用链与持久化职责 |
| [内核](kernel-architecture.md) | 原生/外部内核、工具共享、注入与能力差异 |
| [Agent Loop](agent-loop.md) | 原生共享编排、生成、工具政策与循环控制 |
| [Provider](providers.md) | 模型协议、工具调用兼容与错误处理 |
| [工具](tools.md) | 注册/激活、执行、压缩与权限 |
| [执行控制层](execution-harness.md) | 文件操作预览、版本校验与回执 |
| [缓存](caching.md) | 本地缓存与上游 Prompt Caching 的不同边界 |
| [路由](routing.md) | fast/full 与信号强度 |
| [语义路由](semantic-router.md) | 本地语义匹配及降级 |
| [技能](skills.md) | 加载、触发、渠道/模式过滤、更新 |
| [技能组合](smart-bundles.md) | 按需组合能力与限制 |
| [模式](modes.md) / [法律模式](legal-mode.md) | 模式切换、安装与内容边界 |

## 记忆、知识与持久运行

| 文档 | 内容 |
|---|---|
| [会话首轮记忆](session-memory.md) | 以用户数据准备一次快照，不是逐轮 system 注入 |
| [结构化记忆](memory.md) | 提取、证据、准入、召回、衰减/强化、存储 |
| [提取调优](memory/extraction-tuning.md) | 调优记录及当前实现对照 |
| [记忆统一](memory/unification.md) | 统一设计、实施状态与历史边界 |
| [工具经验](experience.md) | 按需检索的踩坑笔记 |
| [知识库](knowledge.md) | 后端、文档分块、检索与证据引用 |
| [知识排序](knowledge-ranking.md) | 本地排序优化与评测边界 |
| [历史对话导入](knowledge.md#历史对话导入) | 会话导出 Markdown、幂等与预览 |
| [协议历史](wire-transcripts.md) | 逐轮 wire transcript 与最终 UI 消息 |
| [运行检查点](run-checkpoints.md) | 完成事实、续跑条件与副作用边界 |
| [启动恢复](session-startup-recovery.md) | 启动对账与遗留运行评估 |
| [持久续跑](durable-run-recovery.md) | 恢复队列、独立恢复器及副作用边界 |
| [回复流恢复](chat-stream-replay.md) | SSE 游标、运行 ID 与前端归并 |

## 自动化与后台工作

| 文档 | 内容 |
|---|---|
| [调度器](scheduler.md) | 定时任务、持久化与睡眠恢复 |
| [日程管理](agenda.md) | 项目标签、通知渠道、批量添加与完成状态 |
| [任务成本](schedule-cost.md) | 成本归因、缓存观测与验收边界 |
| [任务筛选](schedule-filter.md) | 前端按名称/内容过滤 |
| [心跳](heartbeat.md) | 周期维护与可选检查 |
| [后台任务](background-tasks.md) | 即时异步任务、取消与渠道回灌 |
| [外部事件](event-triggers.md) | 签名、去重及受限处理 |
| [GitHub 集成](github-integration.md) | gh CLI 通知/PR/CI 查询与知识库归档 |

## 渠道、界面与外部能力

| 文档 | 内容 |
|---|---|
| [接口层](interface.md) | CLI/API/Web/Desktop 与入口 |
| [Prism UI 迁移盘点](prism-ui-migration.md) | 正式包版本、覆盖清单、批次与缺口 |
| [ACP 委派](acp.md) / [ACP Server](acp-server.md) | Ethan 调外部 Agent 与作为 runtime 的区别 |
| [飞书执行卡片](lark-progress-cards.md) | 折叠过程、完成态、旧渲染复用与 CardKit |
| [LarkAgentX 插件](larkagentx.md) | 受限飞书桥接、安装生命周期、Skill 投放与安全边界 |
| [文档库](documents.md) | 产出文档落盘、检索与交付 |
| [对话内查找](conversation-find.md) | 完整历史搜索与定位 |
| [图片认证恢复](image-auth-recovery.md) | 登录恢复与图片认证状态 |
| [表格横滑](table-overscroll.md) | 横向滚动与端侧边界 |
| [浏览器总览](browser/overview.md) | 扩展、服务端与工具调用链 |
| [浏览器协议](browser/transport-protocol.md) | WebSocket 信封、配对与断连 |
| [浏览器扩展内核](browser/extension-internals.md) | CDP/AX、ref 与扩展生命周期 |
| [浏览器会话与安全](browser/session-security.md) | 归属、并发与授权 |
| [桌面控制桥](computer-use-bridge.md) | 容器访问宿主机桌面能力 |
| [网页搜索](web-search.md) | 搜索后端、回退与正文抓取 |
| [语音](tts.md) | TTS/ASR 后端与安装限制 |

## 安装、发布与安全

[安装](installation.md) · [快速上手](quickstart.md) · [发布](release.md) · [密钥](secrets.md) · [隐私](privacy-policy.md)

## 历史设计、计划与评测

这些文件保留决策过程，不作为现行操作手册；各篇有代码现状或后续文档入口。没有证据的性能数字不升级为当前保证。

- [架构 v2 设计](architecture-v2.md)
- [Agent Loop 优化记录](agent-loop-optimization-plan.md)
- [执行控制层计划](plans/execution-harness.md)
- [浏览器设计决策](browser-control-plan.md)
- [早期优化计划](optimization-plan.md)
- [Palantir 启发提案](palantir-inspired-improvements.md)

根目录旧重构、研究、发布记录在 [审计清单](documentation-audit.md) 中单独归类。使用这些材料时先核对版本、实现状态与测试环境。
