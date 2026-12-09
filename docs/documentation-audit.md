# 文档逐篇审计记录

## 范围与证据

本轮基线为 `acff6de8`（b93），清单覆盖该版本已跟踪的 **363 篇 Markdown**，不包含 node_modules、运行时用户记忆、未提交代码、未跟踪研究材料。项目代码是事实源；用户提供的记忆参考文档读取 revision 12，仅参考分工与管道结构，未照抄、未把其性能数据冒充当前指标。

根入口、docs、移动端、Web 与评测说明逐篇对照源码；历史设计/发布草稿保留并标为历史。默认技能与系统模板是运行资产，不为了“都改”机械改写：项目耦合入口做语义核验，第三方参考、书籍及许可原文保留，结构核验不冒充第三方 API 的完整联网验收。

完整机器清单：[documentation-audit.json](documentation-audit.json)。每篇记录状态、源码路径、修正摘要；默认参考还区分 verification_level/semantic_reviewed。**updated 是改动状态，不代表全套外部依赖运行验证通过。**

## 本轮统一口径

- 原生循环、外部内核、工具桥、渠道和持久化分别说明，纠正失效源码路径。
- 记忆、会话首轮快照、画像/准则、经验、知识索引分开；不再统一称为“四/五层全量注入”，也不保证所有候选必然写入/召回。
- 旧 `memory/memory.db` 与根 `sessions.db` 为迁移源，当前 profile 主库在 `db/`。
- 源码默认、用户已保存配置、某次部署状态和历史 benchmark 分开，不把旧版本/性能写成现行保证。
- 当前 Pages 是 Next.js 构建；MkDocs 配置不是生产发布源，内置文档 API 子目录可达性有明确限制。
- README 双语同步，导航区分现行说明、历史记录；修正本机 file:// 链接为可移植引用。

## 逐篇项目文档

| 文件 | 状态 | 核验/修正摘要 |
|---|---|---|
| [CLAUDE.md](../CLAUDE.md) | verified | worktree实际版本与AGENTS规范已同步，读取并核对端口、锁、watchdog开关、uv.lock要求；未改变行为规范。 |
| [DEEPSEEK_FULLSTACK_RESEARCH.md](../DEEPSEEK_FULLSTACK_RESEARCH.md) | historical | 顶部标明2026-11-14调研与环境/PID/临时文件仅历史，补Search/Fetch/OCR已接线对照与最新入口；未重新验证上游API/价格，不把历史实施指令和ASR/TTS设想当当前事实。 |
| [ETHAN_V2_RESTRUCTURE_PLAN.md](../ETHAN_V2_RESTRUCTURE_PLAN.md) | historical | 顶部统一历史中间态、测试数/CI/prompt不是现行验收；对照七内核、OpenCode ACP共享变化，指向kernel-architecture和隔离测试，不运行会污染真实会话的E2E，保留复盘正文。 |
| [OPTIMIZATION_SUMMARY.md](../OPTIMIZATION_SUMMARY.md) | historical | 顶部标明2026-11-13历史报告、未重测覆盖率/性能/CI，补当前前端与Android入口、Desktop无Zustand依赖和后续死代码清理复盘；原始成果主张不改写；已退役设计指南改为历史路径文本并指向当前架构入口。 |
| [PLAN.md](../PLAN.md) | historical | 顶部标明旧架构与勾选不是现行事实，补kernel/shared、Docker单容器、db路径、微信/MCP最新入口，保留原文依赖版本和旧待办。 |
| [PULL_REQUEST_TEMPLATE.md](../PULL_REQUEST_TEMPLATE.md) | historical | 标为旧v0.5.395 PR草稿，不是通用模板或当前性能验收；修复发布说明和设计入口链接。 |
| [README.md](../README.md) | updated | 重建入口摘要，移出历史部署/指标流水账，纠正主数据路径、工具名、安装命令与客户端部署边界；记忆以当前实现分工解释。 |
| [README_CN.md](../README_CN.md) | updated | 与英文入口同步；撤销旧四/五层混用、固定工具数、过时主路径、性能保证及发布状态，详述实际模块入口。 |
| [RELEASE_NOTES_v0.5.395.md](../RELEASE_NOTES_v0.5.395.md) | historical | 顶部标明旧版发布原文、性能/覆盖率/无重大问题未重测，给最新Release/安装/发版入口和后续清理对照；不篡改当时内容、不再建议特意升级旧版。 |
| [THIRD_PARTY_NOTICES.md](../THIRD_PARTY_NOTICES.md) | updated | 保留许可原文，明确JS锁文件实际位置和不能约束Python/CLI运行时。 |
| [app/android/OPTIMIZATION_REPORT.md](../app/android/OPTIMIZATION_REPORT.md) | historical | 保留原优化报告，标注未注册 Repository/不存在的 Optimized 路径；真实性能数字、测试和完整无障碍未验收。 仅只读源码/配置核验，未执行应用构建或设备验证。 |
| [app/android/PRD.md](../app/android/PRD.md) | updated | 更新导航、记忆四 Tab、调度创建/触发、技能保存 API、版本与构建；保留验收需求并区分原生能力现状。 仅只读源码/配置核验，未执行应用构建或设备验证。 |
| [app/android/README.md](../app/android/README.md) | updated | 修正 Koin/Ktor/KMP 目录、SDK/JDK/实际命令及安全后端连接；列清现有功能与未交付边界。 仅只读源码/配置核验，未执行应用构建或设备验证。 |
| [app/android/TASKS/KMP-ROADMAP.md](../app/android/TASKS/KMP-ROADMAP.md) | historical | 保留分期历史；core/shared 迁移已存在，三个 iOS target 不等于 XCFramework 或 Flutter/SwiftUI 接入。 仅只读源码/配置核验，未执行应用构建或设备验证。 |
| [app/android/TASKS/README.md](../app/android/TASKS/README.md) | historical | 保留历史分工，补全各 Track 当前状态、迁移路径和 iOS 独立 Flutter 边界；旧绝对链接改可移植源码链接。 仅只读源码/配置核验，未执行应用构建或设备验证。 |
| [app/android/TASKS/track-0-infra.md](../app/android/TASKS/track-0-infra.md) | historical | 核对 CI SDK/JDK、tag/手动发布、签名和 pyproject 版本读取，日志 ViewModel 已迁 shared。 仅只读源码/配置核验，未执行应用构建或设备验证。 |
| [app/android/TASKS/track-1-network.md](../app/android/TASKS/track-1-network.md) | historical | 主要扩展 API 已存在；当前 Ktor/shared/Koin 替换旧路径，PPT 需项目 path，API 不等于 UI 全覆盖。 仅只读源码/配置核验，未执行应用构建或设备验证。 |
| [app/android/TASKS/track-10-mobile-native.md](../app/android/TASKS/track-10-mobile-native.md) | historical | 应用锁/分享/更新/JSON 缓存已接入；无 FCM、Room、聊天 SSE 前台服务，不推断完整平板交付。 仅只读源码/配置核验，未执行应用构建或设备验证。 |
| [app/android/TASKS/track-2-chat-ui.md](../app/android/TASKS/track-2-chat-ui.md) | historical | 聊天 Stop/Resume/探活/Inject/队列/草稿已接入；保留旧交互方案但注明普通发送排队和独立 Inject。 仅只读源码/配置核验，未执行应用构建或设备验证。 |
| [app/android/TASKS/track-3-memory-ui.md](../app/android/TASKS/track-3-memory-ui.md) | historical | 四 Tab、过滤编辑确认、分页与沉淀摘要已存在；Episodes 不在 UI，历史验收不代表本次测试。 仅只读源码/配置核验，未执行应用构建或设备验证。 |
| [app/android/TASKS/track-4-schedule-ui.md](../app/android/TASKS/track-4-schedule-ui.md) | historical | 已创建/触发/同步阶段动作；当前时间线为任务竖轴附阶段流，导入导出/飞书及编辑 UI 未据 API 算完成。 仅只读源码/配置核验，未执行应用构建或设备验证。 |
| [app/android/TASKS/track-5-settings-ui.md](../app/android/TASKS/track-5-settings-ui.md) | historical | Fast Rules/Tool Tiers/知识验证/飞书依赖与主题已接入，另有应用锁、清缓存、kernel/voice；默认 system。 仅只读源码/配置核验，未执行应用构建或设备验证。 |
| [app/android/TASKS/track-6-sessions-knowledge-skills-ui.md](../app/android/TASKS/track-6-sessions-knowledge-skills-ui.md) | historical | 会话增强、知识标签、技能分组存在；知识编辑预览/搜索高亮和技能演化不视为交付。 仅只读源码/配置核验，未执行应用构建或设备验证。 |
| [app/android/TASKS/track-7-shared-components.md](../app/android/TASKS/track-7-shared-components.md) | historical | 组件/主题/路由已存在，代码无语法高亮、Mermaid 依赖 CDN、灯箱无双击或相册保存实现。 仅只读源码/配置核验，未执行应用构建或设备验证。 |
| [app/android/TASKS/track-8-new-modules.md](../app/android/TASKS/track-8-new-modules.md) | historical | 三个模块及路由已存在；PPT ViewModel 空项目 path 使完整加载不能认证，标注组件存在不等于 Chat 已集成。 仅只读源码/配置核验，未执行应用构建或设备验证。 |
| [app/android/TASKS/track-9-integration.md](../app/android/TASKS/track-9-integration.md) | historical | 现行抽屉/Koin 路由已注册；More 无后台入口，服务为 APK 下载非 SSE，HTTP 全局放行，版本构建读取。 仅只读源码/配置核验，未执行应用构建或设备验证。 |
| [app/ios/README.md](../app/ios/README.md) | updated | 修正工具链/设备 ID/目录命令、恢复登录与 advisory auth/mock-token 真实行为、LAN 地址和独立 Flutter/KMP 边界。 仅只读源码/配置核验，未执行应用构建或设备验证。 |
| [app/ios/ios/Runner/Assets.xcassets/LaunchImage.imageset/README.md](../app/ios/ios/Runner/Assets.xcassets/LaunchImage.imageset/README.md) | verified | LaunchScreen 仍引用 LaunchImage，图片资产齐全；从 app/ios 打开 ios/Runner.xcworkspace 命令适用，无需强改。 仅只读源码/配置核验，未执行应用构建或设备验证。 |
| [docs/README.md](README.md) | updated | 重建当前/历史分类与记忆阅读路径；指出Next.js Pages流程与顶层API文档读取限制，不宣称MkDocs发布。 |
| [docs/acp-server.md](acp-server.md) | updated | 修正权限option、cwd、未知会话、取消和落库边界；外部客户端行为不作为保证。 |
| [docs/acp.md](acp.md) | updated | 区分CLI委派与标准ACP，修正自动检测、续接、profile路径与旧模式路由。 |
| [docs/agent-loop-optimization-plan.md](agent-loop-optimization-plan.md) | historical | 逐节阅读并保留历史基线、计划、失败与验收台账；新增HEAD总注区分旧行号/部署与现状，短文本去重已撤销，检查点不是重放/reattach，旧机器/服务命令和main小改许可不适用现行工作流，未补造线上收益。 |
| [docs/agent-loop.md](agent-loop.md) | updated | 修_get_route失实入口、instant仅流式、准静态prompt层；缓存键排intent/encode且仅cacheable，现行压缩10000/2500/完整输入/失败原文；统一max迭代并保留极端Chat字符串兜底，历史图与测试行数标注为历史。 |
| [docs/architecture-v2.md](architecture-v2.md) | historical | 保留全部历史提案，显式标伪代码/Redis/统一服务/性能/兼容迁移未证实；补当前实际路径，设计版本不是部署与验收证据。 |
| [docs/architecture.md](architecture.md) | updated | 补当前HTTP/内核/七步主链，区分历史图示与原生/外部执行；修正心跳与知识库路径、统一迭代/工具广播、配置技术栈及缓存费用/延迟边界。 |
| [docs/background-tasks.md](background-tasks.md) | updated | 修正持久化、内核分派与授权；注明实时注册表多用户隔离和停止回执限制 |
| [docs/browser-control-plan.md](browser-control-plan.md) | history | 保留早期计划，明确History并链接现状，不假定旧设计已实现。 |
| [docs/browser/extension-internals.md](browser/extension-internals.md) | updated | 校正保活、模块拆分、AX常量、截图格式及特权页注入限制，实测标为历史。 |
| [docs/browser/overview.md](browser/overview.md) | updated | 更新五工具、offscreen调用链、运行态和非严格隔离边界。 |
| [docs/browser/session-security.md](browser/session-security.md) | updated | 明确探针重新绑定不构成跨用户隔离，区分显式attach检查与直接调用恢复，校正清理及截图权限。 |
| [docs/browser/transport-protocol.md](browser/transport-protocol.md) | updated | 更新实际线上方法、15秒心跳、pong超时、退避和多客户端路由边界。 |
| [docs/caching.md](caching.md) | updated | 核对准静态分层，补首个工具定义cache标记与disable_prompt_cache；Fast不再top5 facts，旧29.7K为历史数据，缓存可能影响上游延迟但不减少本地传输，OpenAI自动缓存/缺字段unknown与显式Anthropic分块区分。 |
| [docs/chat-stream-replay.md](chat-stream-replay.md) | updated | 核实逐片正文不去重与event/run/message身份规则，补实际GET SSE接线；204为当前用户不可见run而非全局无运行，非零游标无run_id返回400，缓冲仅进程内、不跨重启恢复执行。前端测试本轮未重跑，仅核对源码与后端正文回归。 |
| [docs/computer-use-bridge.md](computer-use-bridge.md) | updated | 校正插件名、args字段、Docker检测、焦点缓存和无鉴权TCP安全边界；未执行真实桌面验证。 |
| [docs/conversation-find.md](conversation-find.md) | updated | 补充现行实现证据，历史实测不冒充本次执行，不推断移动端已实现。 |
| [docs/documents.md](documents.md) | updated | 区分doc_save与文件树类型，修正Bearer鉴权、profile覆盖及人工迁移边界。 |
| [docs/event-triggers.md](event-triggers.md) | updated | 签名/去重/限流/无工具原生执行与HEAD一致；原24项验收标为历史 |
| [docs/execution-harness.md](execution-harness.md) | updated | 验证预览/可选SHA256/精确回读/取消等待线程与receipt检查点，补真正实现路径及历史本轮含义；保留非强制审批、无回滚/fsync/外部进程隔离与全工具verifier边界。 |
| [docs/experience.md](experience.md) | updated | 更正实际按标题关键词长度计分而非中英文、首条超长不截断故2000非硬上限、mtime_ns+文件名缓存及顶层扫描；说明未命中仅零注入非零计算、不会自动校验版本/准入，与insight/事实/profile/procedures/history/knowledge区别；原prompt膨胀数字标历史。 |
| [docs/heartbeat.md](heartbeat.md) | updated | 补齐并行维护、admin归属、heartbeat子集、20K护栏、默认2点和午夜开关 |
| [docs/image-auth-recovery.md](image-auth-recovery.md) | updated | 校正AuthProvider实际路径、POST /api/auth与Cookie适用资源范围。 |
| [docs/installation.md](installation.md) | updated | 修正预发布安装、模型先注册、桌面仅前端、Docker同端口单容器与bind mount、workspace工具链、db路径、默认8900及独立数据/无watchdog测试规范；明确Token与挂载凭据边界。 |
| [docs/interface.md](interface.md) | updated | 修正实际接口、鉴权、生命周期与双端情况，保留历史排障并标识；复核API表全部34组方法/路径，knowledge/search纠正为GET。 |
| [docs/kernel-architecture.md](kernel-architecture.md) | updated | 修正OpenCode/Antigravity继承consent声明、原生续接、动态工具数量、上下文缓存与失败退化；明确dispatch配置默认优先task_rules的实际调用语义、可用性不等于运行中切换及外部权限/超时边界。 |
| [docs/knowledge-ranking.md](knowledge-ranking.md) | updated | 核实文档先折叠再weighted RRF和词法优先证据、无词法语义权重1而非全库返回、权重代码常量；区分直接索引纯semantic与HTTP hybrid、修正TTL立即可见承诺；58/24题速度/命中标历史未重测，解释52分母排除6无答案，补快照/缓存/向量批次与离线回归边界。 |
| [docs/knowledge.md](knowledge.md) | updated | 核实独立db/表/WAL与查询触发256向量批次、5s TTL非跨实例立即可见、HTTP/backend semantic实为hybrid；澄清registry配置+scene缓存无profile导致Filesystem可沿用首次目录，不能宣称权限隔离；补Agent文本1800证据与HTTP结构字段差别、日期含边界与frontmatter优先级、scene非schema硬要求、replace无先读门禁及CRUD不传scene。 |
| [docs/lark-progress-cards.md](lark-progress-cards.md) | updated | 补充执行/答案卡片实际模块，明确飞书专属UI与共享后端事件边界。 |
| [docs/legal-mode.md](legal-mode.md) | updated | 外部playbook/许可清单标历史未联网核实；安装与模型软约束不冒充代码保证 |
| [docs/memory.md](memory.md) | updated | 按HEAD重构架构：首轮不可变user快照与后续recall工具替代每轮system memory_context；明确profile/db路径、scope非项目硬隔离、短会话5/15 token门槛、模型配置/推断来源、候选四态与记忆七态、custom可晋升与accrual配对例外、分域召回预算和衰减默认值；更正insight无独立job且不接入当前召回、做梦SQL未按域/敏感度过滤，forget不是所有派生/历史副本擦除；历史指标不冒充当前基线。 |
| [docs/memory/extraction-tuning.md](memory/extraction-tuning.md) | historical | 保留优化轨迹与P/R/F1，明确历史、不同评测子集及未复验原始报告；新增HEAD对照，核实注册表/诊断护栏/空结果与JSON修复语义、实时与backfill门槛及模型来源、custom和observed例外，区分提取评测与准入/召回/回答质量。 |
| [docs/memory/unification.md](memory/unification.md) | historical | 保留旧双管道、五PR取舍/路线图/实施数字，整篇标历史；前置现状对照解释已退役项、快照/工具读路径、门槛/模型/维度/语义配对、两类状态、nightly实际job边界、insight不反写不召回、物理db路径、衰减开关与派生存储遗忘边界。 |
| [docs/modes.md](modes.md) | updated | 核对minimal白名单与模式表；区分安装prompt和下拉即时安装，补Desktop与会话继承限制 |
| [docs/optimization-plan.md](optimization-plan.md) | historical | 逐份阅读后只新增顶部历史定位与最新入口、现行runtime/checkpoint对照和隔离测试警示；保留原文目标数字、伪代码、时间和当时待办，不追认性能。 |
| [docs/palantir-inspired-improvements.md](palantir-inspired-improvements.md) | historical | 顶部标明历史优先级快照，对照结构化记忆、授权、MCP client/server和多内核已存在，区分接口存在与本体/审计设想完成；修复consent.py为相对源码链接，正文历史方案保留。 |
| [docs/plans/execution-harness.md](plans/execution-harness.md) | historical | 保留原计划，第一阶段注明源码已实现且不是本次编码部署；对象/参数/版本绑定审批与其他执行器verifier仍是未实施后续阶段。 |
| [docs/privacy-policy.md](privacy-policy.md) | updated | 删除全部数据仅本机/仅localhost/仅存两项的错误承诺；对照0.8.2补全广域权限、可配置远端、AI上游转发、页面缓存/标签历史与服务端持久化，以及明文传输边界。 |
| [docs/providers.md](providers.md) | updated | 修异步非流式命名、路由config/type与斜杠顺序、代理优先级、自定义provider扩展要求；现行连接6次582秒退避而非2次，分层fallback不混为统一1次；移除厂商绝对限制、403概率/成功率及默认路径错误，型号示例不代表线上可用。 |
| [docs/quickstart.md](quickstart.md) | updated | 修正--pre、模型注册及Anthropic协议、CLI自动Web行为、Docker地址、全部/api前缀、Web Token与completions Key区别；补混合搜索和心跳非精确cron边界，移除易漂移的行数保证。 |
| [docs/release.md](release.md) | updated | 核对tag/lock版本来源、自动bump过滤与无dispatch事实、worktree显式发版流程、Android/Desktop可能跳过构建、不同Node工具链和六项updater校验；不发版、不联网检验历史CI。 |
| [docs/routing.md](routing.md) | updated | 修正strong非fast技能优先、20候选预算、强信号完整正文扫描和默认工具；缓存/时延非保证 |
| [docs/run-checkpoints.md](run-checkpoints.md) | updated | 明确只有当前DB已存session自动占位、run_checkpoints与兼容列同事务、15秒总锁重试预算；补真实resume URL/CAS回退和stopped不满足中断接口，wire优先级、unknown副作用禁止自动重放、终态到渠道定稿仍存在成本窗口。 |
| [docs/schedule-cost.md](schedule-cost.md) | updated | 核对精确消息归因与滚动窗口；修正缺库零聚合和示例SQL类型/空状态；区分历史验收 |
| [docs/schedule-filter.md](schedule-filter.md) | updated | 双端前端字面过滤一致；补源码和鉴权列表边界 |
| [docs/scheduler.md](scheduler.md) | updated | 修正db路径、星期名称、参数非互斥、自动渠道回灌与无人值守授权 |
| [docs/secrets.md](secrets.md) | updated | 修正模块路径、ETHAN_DATA_DIR、单值大写env键、旧格式不注入、set-env默认覆盖和<secret:name>脱敏；说明明文存储、权限容错、授权绕过与精确匹配局限，不读取或打印用户凭据。 |
| [docs/semantic-router.md](semantic-router.md) | updated | 区分缺模型时跳过构建与显式预拉；旧medium退役；训练数据标历史 |
| [docs/session-memory.md](session-memory.md) | updated | 更正6000只限memory正文非包装后快照、同步每域6与异步工具预算不同、空快照不注入消息、touch统计仍写SQLite；补物理库、history与事实区别及纠正/forget不刷新快照边界；保留历史A/B但不复验，明确当前followup两项fixture缺_broadcast_cache失败，离线命令加watchdog开关。 |
| [docs/session-startup-recovery.md](session-startup-recovery.md) | updated | 核实普通init/维护不恢复、API启动在producer前按profile独立连接恢复、失败回滚与重复恢复语义；补真实lifespan→session_recovery接线，不声称确诊具体生产会话或部署。 |
| [docs/skills.md](skills.md) | updated | 修正整树同步/profile、依赖extra、无fast_skill_triggers、浏览器分工、外部HA、纠正未接线和frontmatter丢失 |
| [docs/smart-bundles.md](smart-bundles.md) | updated | 重写为历史原型；生产无bundles配置/管理入口/接线，不再冒充落地与收益 |
| [docs/table-overscroll.md](table-overscroll.md) | updated | 核对双端实际CSS，将临时报告与实测明确标为历史，保留WKWebView验收限制。 |
| [docs/tools.md](tools.md) | updated | 修正shell120秒/只读免授权、lark content实参与渠道注册、双端超级权限及广播不等于禁用 |
| [docs/tts.md](tts.md) | updated | 修正媒体600秒/空音色与环境优先级；补朗读8000字鉴权WAV、独立backend策略和语音管理接口 |
| [docs/web-search.md](web-search.md) | updated | 重写实际provider优先/DeepSeek/3轮180秒熔断、Wallhaven免SearXNG、禁startpage与compose路径；旧网络数据标历史 |
| [docs/wire-transcripts.md](wire-transcripts.md) | updated | 核对逐轮reasoning/call-id配对与独立最终事务，修检查点尚待计划的过时说法；分别保留全空历史探针与后继236字符入口接受证据，不推导官方线上或网关上游原文透传。 |
| [paper_work/router_dataset/README.md](../paper_work/router_dataset/README.md) | updated | multi-prototype为历史对照，LR已是当前路径；类别配额不冒充实际数据规模，floor按元数据。 |
| [tests/memory_eval/README.md](../tests/memory_eval/README.md) | updated | 核实runner参数/外部数据/RecallResult.text，明确0-LLM不等于零依赖或生产验收。 |
| [web/AGENTS.md](../web/AGENTS.md) | updated | Next.js参考目录为可选，不能要求总存在；补实际workspace/static export与双端规则。 |
| [web/CLAUDE.md](../web/CLAUDE.md) | updated | 构建验证改为根目录pnpm build:web，明确后端重启不重新构建Web。 |
| [web/README.md](../web/README.md) | updated | 替换create-next-app默认说明，记录真实workspace命令、静态导出、Web/Desktop区别、文档发布流程。 |

## 默认模板与技能参考

273 篇默认资产逐份清单在 JSON 中：67 篇技能入口/运行模板已作语义对照，其中 32 篇依赖外部 CLI/API 的可用性或契约标为 `blocked-reference`，不宣称外部运行验证完成；206 篇第三方参考/书籍/许可只做结构检查并保留原文。结构检查只验证可读取和引用/名称线索，不替代官方契约或完整语义核验。3 篇默认技能修正项目接入命令或旧工具名，已检查部署副本无运行时补充块后同步。

## 验证边界

本轮不修改业务代码，不覆盖用户自定义 system 模板，不读取真实记忆数据库，不执行移动端打包或用户应用操作。链接、配置示例、源码依据与相关离线测试分别验证；构建/CI/部署结果在 PR 中记录，不能以文档编辑等同上线成功。
