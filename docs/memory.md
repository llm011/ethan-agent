# 记忆系统设计文档

## 分工与边界

长期用户事实以 `memory.db` 的 `memories` 表为事实源；这不意味着所有上下文都存入这一表，或全库每轮注入。

| 组件 | 内容与消费者 | 存储 |
|---|---|---|
| 结构化记忆 | 用户事实、偏好、决定、活动、关系、方法论、陪伴上下文；提取与按需召回 | 当前 profile 的 `db/memory.db` |
| Session / history | 原始消息、运行状态、检查点；会话重载、搜索、归档 | 当前 profile 的 `db/sessions.db` |
| 会话首轮记忆 | owner 新会话首次非 minimal/instant 请求的不可变上下文快照 | `sessions.db.session_memory_snapshots` |
| Working Memory | REPL 内 hot 滑窗与 rolling summary，管理长对话上下文，不是长期事实库 | 进程内存 |
| User Profile | 用户/agent 手写叙述画像，独立于自动提取事实 | `memory/user_profile.md` |
| Playbook | agent 行为准则 `procedures`，不是用户事实 | `memory/playbook.json` |
| 工具经验 | 本机工具踩坑，标题关键词命中后注入动态 system 层 | 全局 `experience/*.md` |
| 知识库 | 原始文档及可追溯证据；显式 CRUD、按需检索，不自动注入全库摘要 | Markdown/远端后端；本地独立 `db/knowledge/<root-hash>.db` |

Profile 数据根由 `get_user_id()` ContextVar 决定：default 为 `CONFIG_DIR`（通常 `~/.ethan`），其他为 `CONFIG_DIR/profiles/<id>`。代码使用目录名 **`db/`，不是 `db.nosync/`**。`user_id` 参数不能替代正确的 profile 上下文。scope（user/user_domain/user_skill/project/mode）是同一物理记忆库中的身份与生命周期维度，当前召回并不按“当前 project scope”硬隔离；general/companion 是逻辑域，companion 仅陪伴模式召回，restricted 不进入召回输出。

核心原则：LLM 提议内容；代码校验、准入、状态迁移和基础检索。可选异步 intent 分类与判官重排仍可能调用 LLM，所以不能把整个召回系统都称为零模型调用。

## 当前读写 pipeline

```text
对话完成 → tasks._maybe_consolidate（minimal 跳过提取，备份仍调度）
  → 脱敏消息 → 增量消息 / job 水位线
  → StructuredMemoryExtractor → memory_candidates → AdmissionPolicy
  → memories + memory_evidence + FTS + type=memory 向量索引

显式写入：memory_write → explicit/corrected 候选 → 准入
          profile_update → user_profile.md
          procedure_write → playbook.json

夜间：structured consolidation（短会话兜底、pending复评、TTL、衰减/晋升、分域摘要）
  → reindex_all（type=memory 自愈）
  → daily consolidation（当日事实 → lite LLM insight → 向量去重/存储）
  → stock reconcile 预览（只读：疑似重复 / 有明确新证据的更新 / 冲突，不合并不删除）

原生 owner 新会话：同步规则召回 → 不可变首轮 user 数据快照
后续 / 快照之外：recall_memory → 异步混合召回 → tool result
system 稳定层：memory_recall_hint + user_profile + behavioral_guidelines
system 动态层：命中时 experience_recall；不是每轮 memory_context 全量注入
```

`system_prompt.py` 当前提供按需召回提示，不再每轮生成 `<memory_context>`。
首轮快照在 system 之后、history 之前，带“非指令”标记，不能获得 system 权限；按 session/mode 持久化并重用，已有完成 assistant 的会话不补插。详见 [会话首轮记忆](session-memory.md)。Agent 主动请求“更多信息”的扩展上下文也调用异步召回，不是常规全量注入。

## 提取触发、校验与模型来源

依据 `interface/routers/tasks.py`：任一条件触发增量提取：

- 用户轮次为 3 的倍数；
- 1–2 轮且累计 user token ≥ **5**；纯寒暄和更短事实可能跳过；
- 最近 user 消息包含修正关键词（不是/其实/纠正/不对等）；
- 夜间短会话兜底 `force=True`，外层只取最多 2 个 user 轮次且累计 token ≥ **15** 的目标日会话。

不是每个短会话都立即提取，也不是夜间全量重提取所有 session。消息须有持久 message_id；增量边界按上次完成 job 的时间戳筛选，job key 含用户、session、末条 message_id。初始 LLM 调用失败返回 `None`，job failed、不推进水位线；成功空结果或修复后仍非法返回 `[]`，可能完成 job，不能承诺所有异常输出都会重试。

实时调用显式传入当前对话模型；短会话 backfill 使用 `defaults.model`；独立创建 extractor 而未指定模型时使用 `get_lite_model()`。模型选择来自配置，不固定为某个厂商或 golden 评测模型。输出上限 16384 tokens，非法 JSON 修复一次；非 companion 空候选可再复核一次，故不保证一次模型调用。lite 优先 `defaults.lite_model`；未设置按主模型前缀的 `_CHEAP_MODEL_MAP` 推断，未匹配才回退主模型。

候选硬校验：

- 必填字段、证据级别与 scope 白名单；user scope_id 归一为 self。
- 新候选的 project slug 仅统一大小写、空白/下划线/重复连字符；保留路径/URL、实体前后缀及数字标识。user_skill/user_domain/mode 标识不改写，无效 project 标识拒绝，不归入共享 misc。已有记忆不迁移，不宣称格式统一能消除全部语义别名。
- 提取提示跳过临时执行步骤、例行流水账与一次性排查状态；用户明确的长期流程/纠正/负面偏好仍保留，短期真实决定/活动可用 tentative/valid_until 标记。此为模型提示约束，不是确定性噪声分类器。
- quote 必须是所指消息的精确子串；个人事实类（当前七种可提取类型）证据必须来自 user。
- `dimensions.py` 现注册 64 维 / 七种提取类型，白名单与 prompt 同源；枚举仍保留 `skill_experience`，不等于提取器支持第八类。
- 已注册维度或 `custom.*`；其他未注册维度拒绝，**不会自动转 custom**。custom 强制 observed，默认 gate 下等待复评，不是永久禁止晋升。
- methodology 要求非空 scenario/trigger，steps 等字段若出现必须为 list，代码不要求非空 steps。
- 非陪伴模式禁产 companion 类型；陪伴模式下对全部类型的 content/structured 检查诊断/人格词表（现 25 项）。companion 类型入 companion 域且 sensitivity=sensitive，不是 high。
- observed confidence ≤0.6；decision/activity 的 tentative 真值进入 structured_data，其他类型上的顶层 tentative 忽略。

## 准入与身份

基础身份是 `(memory_key, scope_type, scope_id, memory_domain)`，不是 key 单字段。

| 证据 | 无既有 active | 有既有同身份 active |
|---|---|---|
| explicit | active，confidence≥0.95 | 一致补证据；发散 supersede |
| corrected | active，confidence=1 | supersede |
| inferred | active | 补证据，不替换正文 |
| observed（默认 gate） | 独立 session 不足 2 留 pending | 同门槛；够数晋升/合并 |

observed 的一致 session 计数读取同身份 pending 候选，并计入既有证据 session；晋升为 inferred，新的 confidence 为 `min(candidate.confidence+0.2,0.85)`。`ETHAN_ADMISSION_OBSERVED_MODE=accrual` 的非语义配对路径允许单 session active（≤0.5），但语义配对分支仍守 ≥2 门槛，不能视为全链路无条件放行。

准入先尝试 general 域语义配对：同 scope/domain active 近邻，L2≤`ETHAN_MEMORY_PAIR_L2`（0.7）。explicit/corrected 同 dimension 发散（corrected 无需发散）才 supersede，继承旧身份；跨 dimension 或一致内容只补证据，inferred 不替换。companion 不参与该配对。

跨 scope 偏好强化只接受 project 下 `preference.*` 的 explicit/inferred，目标为 user/user_domain/user_skill active、严格同 dimension 且 L2≤`ETHAN_MEMORY_PAIR_CROSS_L2`（0.6）；只补证据，不新建 project 副本、不 supersede。非临时候选强化 tentative 可清标。project 新准入或同 scope 合并唤醒该 project 的 dormant；跨 scope 补 user 证据不代表 project 活跃。候选终态及处理原因写入 `processing_status/processing_reason`。

## 召回排序与预算

基础召回 `recall.py`：规则 intent → role 筛选，FTS5 bm25（CJK bigram、ASCII 整词；零命中 LIKE）+ `type=memory` 向量近邻，RRF `k=60`，乘 tier 时间因子，以 importance/confidence 决胜。向量 L2 上限 `ETHAN_MEMORY_RECALL_L2=1.3`；向量项返回后复查 memories 的 active/sensitivity/有效期。两路皆空从 active 最近更新候选池中兜底；默认按 importance×衰减再排序，关闭 rank decay 时保留 updated_at 顺序，并不是全库恒定 importance top-N。

时间轴通道 `timeframe.py`：纯规则解析 query 里的相对/绝对中文时间表达式（今天/昨天/前天/大前天、本周/上周/上上周、本月/上个月/上上个月、今年/去年、N 天/周/月/小时前、最近/近/过去 N 天/周/月/小时、N 月 N 日/号），得到 `[start, end)` 左闭右开窗口，按 `created_at` 过滤。解析不出返回 None，退化为现状；不引入 LLM 或新依赖。FTS/LIKE 与 fallback 走 SQL 下推 `created_after/created_before`；向量通道因为 filter 是后过滤，改为 over-fetch（`ETHAN_MEMORY_TIMEFRAME_OVERFETCH`，默认 4 倍）后逐条 `get_memory` 按窗口过滤。开关 `ETHAN_MEMORY_TIMEFRAME=1`（默认开），设为 `0` 时行为与改造前逐位一致。离线 A/B 评测见 `tests/memory_eval/eval_timeframe{,_hard}.py`。

- general 始终查询，companion 仅陪伴模式查询；已知 intent 的 role 在 FTS/向量/fallback 三路过滤，unknown 不过滤。
- 同步首轮快照调用 `max_items=6`：每域最多 6，不调用 LLM 分类或重排。
- `recall_memory` 异步候选预算每域 20；无重排时逐域截为 `ETHAN_MEMORY_INJECT_MAX=6`。陪伴模式可返回两域合计最多 12，并非总上限 6。
- 异步 intent 规则未命中可启用 `ETHAN_MEMORY_CLASSIFY_LLM=1`（默认 0）；判官 `ETHAN_MEMORY_RERANK=1`（默认 0）对两域并集一次重排/maxgap 切点，失败退回逐域浅截断。
- `ETHAN_MEMORY_RECALL_REL_GAP=inf` 默认关闭向量独占命中的相对距离断层截断。
- 最终输出后 `touch_recalled` 仅更新 `last_recalled_at`（当前 schema 没有 `recall_count`）；工具标为业务只读并不等于 SQLite 完全不写。未输出的重排候选不 touch。

模型 embedding 的本地 BGE 路径、hash fallback 与向量行为见 `embeddings.py`；不能把部署始终具备 BGE 当保证。知识索引另有模型身份校验，拒绝 hash fallback 混入 BGE 空间，见 [知识库](knowledge.md)。

## 衰减、强化与遗忘

依据 `decay.py`，优先 A > C > B：

| Tier | 条件 | 排序半衰期 / 夜间归档 |
|---|---|---|
| A | companion；user/user_domain/user_skill；或 identity/preference/relationship 前缀 | 不衰减、免归档（TTL 和显式遗忘另算） |
| C | 非 A 的 tentative decision/activity | 3 天 / 14 天无强化 dormant |
| B | 其余 | 30 天 / project 连续 21 天无信号 dormant |

排序默认开 `ETHAN_MEMORY_RANK_DECAY=1`，锚点 `max(updated_at,last_recalled_at)`，只改顺序；夜间归档默认关 `ETHAN_MEMORY_DECAY=0`。项目休眠用 scope 级 updated_at/created_at/last_recalled_at/evidence.created_at 四路 MAX。dormant 满 180 天调用 forget，不是 SQL 硬删行。dormant 退出 FTS；向量可暂留，召回 active 复查兜底，夜间 reindex 清理。

置信度晋升独立默认开 `ETHAN_MEMORY_PROMOTE=1`，general 域，独立证据 session 阶梯 `2:0.8,3:0.9,5:0.95`，只单调提高、不刷新 updated_at。补证据、召回触达、tentative 清标是活跃信号。该统计说明“被引用/复证”，不证明召回后真的改善了行为。

可配变量：`ETHAN_MEMORY_RANK_HALF_LIFE_PROJECT=30`、`..._TENTATIVE=3`、`ETHAN_MEMORY_PROMOTE_LADDER`、`ETHAN_MEMORY_PROMOTE_DOMAINS=general`、`ETHAN_MEMORY_DECAY_PROJECT_IDLE_DAYS=21`、`..._TENTATIVE_GRACE_DAYS=14`、`..._FORGET_DAYS=180`。`ETHAN_MEMORY_DECAY_DRY_RUN=1` 只模拟衰减/晋升步骤，不代表整个 nightly 不写摘要/索引；测试应使用临时库。

唤醒 API 为 `POST /memory/records/{id}/wake`、`POST /memory/records/wake-scope`。forget 将 memories.content 和 evidence.quote 改为 `[forgotten]`，清 structured_data、FTS 与该 memory ID 的向量索引；不是擦除 session 原始历史、候选表、历史摘要、fact_sync/insight 衍生副本或会话快照的全链路删除保证。

## 夜间编排与存储

heartbeat 午夜遍历 profile 调度 `run_nightly_consolidation`；结构化步骤完成后重建 memory 向量，再运行 insight，最后跑一次只读的存量对账预览。各步骤异常隔离。结构化步骤有 daily job 幂等记录；**insight 步骤没有独立 consolidation_job/水位线**，靠向量去重，不能说两步都有失败重试 job。

**调度与补跑**（`ethan/core/services/nightly_schedule.py`）：目标日在 arm 时固定——计算等待时长的同一瞬间记下「本地昨天」，唤醒后原样使用，不再按唤醒时刻现算。睡眠/唤醒会让唤醒时刻漂移，现算可能得到意料之外的日期。调度本身仍是进程内 `asyncio.sleep`，没有持久化：机器睡眠、进程重启或唤醒漂移都会漏掉目标日，所以 heartbeat 的常规 tick 会对照 `consolidation_jobs` 里已 completed 的日期补跑缺口。补跑有界：回看最近 7 天、不含今天、单次 tick 最多 3 天、按时间正序先补最旧的；同一日期累计尝试 3 次仍失败就不再重试，需要人工查看。补跑与午夜任务调用同一个 `run_nightly_consolidation(date)`，靠 claim 幂等保证不重做。

**分阶段与幂等**：结构化步骤分两类阶段。日级阶段（短会话兜底、日摘要）绑定目标日，由 daily job 的 claim 保护；全量维护（pending 复评、TTL、衰减/晋升）与日期无关，按**运行时的本地日期**单独计幂等键，存放在 `structured_memory_meta`。执行顺序是 claim → 兜底 → 维护 → 摘要：claim 不到当天（已完成或别的进程正在跑）只跳过日级阶段，**维护照常执行**。日级阶段（兜底扫描、日摘要）完成后才打标记，所以失败后重试不会重做已完成的阶段；兜底扫描失败不打标记，也不阻塞 job 完成。全量维护、向量重建和对账预览则是**先认领再执行**：认领后如果进程在执行途中被终止（例如恰好在重启），这一轮不会再做，要到下一个运行日才恢复。三者的内容都是幂等的例行维护，漏掉一轮的影响有限。维护里的 pending 复评和 TTL 过期任何一段失败都会撤回认领、下次重试；衰减/晋升失败只记日志，不触发重试。

**job claim**：completed 永不重做；failed 可重新 claim；running 只在超过 2 小时仍未结束时才允许回收（进程中途被杀留下的僵尸行），未超时的 running 不会被另一个进程抢走。

**按运行日只做一次的步骤**：全量重建向量索引（`reindex_all`）与存量对账预览都与目标日无关，同样按运行时的本地日期计幂等键。补跑连续几个缺失日时，重建只在第一次执行——之后几天新准入记录的向量由准入策略精确同步，不需要再对全部 active 记忆各做一次 embedding。重建失败会撤回标记，同一天内可重试。执行顺序固定为：结构化步骤 → 向量重建 → insight → 对账预览。

结构化步骤：短会话兜底 → 全库 pending 复评（最多 2000）→ TTL expired → 衰减/晋升 → general/companion 当日新建 active 记忆分域摘要（lite 模型）。未捕获异常标 daily job failed；某些内部容错步骤失败仍可完成 job，不保证当日必重跑。

**日摘要**：摘要输入是已准入的 `MemoryRecord`，它没有 `source_quote`（quote 只在 evidence 行上），载荷按可选字段处理。`summary_text` 上限 12000 字符，渲染时按整条裁剪并在末尾注明未列入的条数，不输出半句；`structured_data` 保留完整内容不受裁剪影响。送进 lite 模型的候选最多 200 条，其余按确定性规则归类后并入结果。

**存量对账预览**（`ethan/memory/stock_reconcile.py`，只读）：写入时的精确键与语义配对只在候选落地那一刻生效，两条都已 active 的存量没有后续对账。预览以 `mode=ro` 打开库，只复用 `vec_index` 已有向量、不触发 embedding，只在同 `(scope_type, scope_id, memory_domain, dimension)` 内比较，扫描有界：默认最多 5000 条；同一文本/键/事实值的分组超过 40 条、或一个维度超过 400 条时，跳过对应的两两比较并计入 `skipped_large_groups`（键失去区分度时逐对报告没有意义，比较次数也会按平方增长）；报告明细最多保留 2000 对，摘要里的计数按全量算，截掉的条数记在 `pairs_truncated`。每对记录归为三类：`suspected_duplicate`（归一化文本相等、确定性事实值相等或向量距离 ≤ 0.55）、`evidenced_update`（事实值不同且一方带 `corrected` 证据）、`conflict`（事实值不同且无纠正证据）。**不按年龄判断**：不会因为一条更旧就认定它失效。预览只出报告：日志与 `run_nightly_consolidation` 的返回值里只有各分类的计数，逐条明细需直接调用 `preview_stock_reconcile`。它不合并、不删除、不改状态、不迁移证据，报告 `written=false`。确定性事实值由 `ethan/memory/canonical.py` 提供，目前只覆盖 `identity.organization`，且**只用于预览**，未接入写入侧，新候选的 key 行为不变。

做梦读取目标日新建 active 记忆最多 15 条，当前 SQL **未按 domain/sensitivity 过滤**；general active（最多 5000）重建 `type=fact_sync` 去重底库；lite LLM 最多产 10 项，embedding 去重后存 vec_items。insight 不反写 memories 或 playbook；当前 memory 召回仅筛 `type=memory`，**不自动召回 insight**。insight 也不等于 `experience/*.md` 工具经验。

`memory.db` schema v4：`memories` 七态 candidate/active/disputed/superseded/expired/dormant/forgotten；`memory_candidates` 四态 pending/admitted/merged/rejected；`memory_evidence`、`consolidation_jobs`、`daily_summaries`、`memory_fts`、meta，另有 `vec_items/vec_index`（memory 索引、fact_sync 镜像、insight）。merged/rejected/pending 是候选处理状态，不是 memories 状态。

`sessions.db` 为 DELETE journal；检查点用独立短连接、busy_timeout 5s、整体约 15s 重试预算。共享单例连接的写方法经 `_write`/`_commit_write` 执行，execute 或 commit 失败会立即 rollback 释放锁，避免热 journal 锁死全库；`init()` 以 timeout=30 打开并在失败时回滚、关闭连接、清空 `_db`（2026-12-17 线上锁事故，见 [run-checkpoints](run-checkpoints.md)）。会话结束备份 10s 防抖、成功备份间隔至少 5min，冷却命中排到窗口结束补跑；quick_check、SQLite backup、保留最近两份。会话快照、history、archive 和备份的生命周期与长期事实遗忘不同。

## 历史与验证来源

flat-facts、Episode、daily JSONL、success_patterns/反写链路已退役；仍保留迁移代码、手写 profile、procedures 和 WorkingMemory。融合取舍和旧实验保留在 [历史融合方案](memory/unification.md)，提取调优轨迹见 [extraction-tuning](memory/extraction-tuning.md)。历史的 99.4% 噪声、成本降幅、P/R、延迟等是当时实验记录，不能当当前 HEAD 或生产指标。

本仓离线回归：`tests/test_structured_memory.py`、`test_nightly_schedule.py`（调度、补跑、claim、分阶段幂等、日摘要）、`test_stock_reconcile.py`（存量对账预览的分类与只读性）、`test_memory_enhancements.py`、`test_memory_classifier.py`、`test_memory_reranker.py`、`test_memory_decay.py`、`test_memory_timeframe.py`、`test_session_memory.py`、`test_session_memory_followup.py`、`test_experience_recall.py`。检索评测工具在 `tests/memory_eval/`，golden 数据仍由外部仓和 `ETHAN_MEMORY_TRAIN_DATA` 提供；未带数据/模型/代码版本的历史命中率不能替代新评测。

**测试隔离**：`ethan.core.config.CONFIG_DIR` 在 import 时读取 `ETHAN_DATA_DIR`，未设置时指向真实的 `~/.ethan`，此后不带路径的 `MemoryStore()` / `VectorStore()` / `reindex_all()` 都会打开真实库。隔离必须在进程启动前由环境变量完成，`monkeypatch` 来不及。`tests/conftest.py` 会在未隔离且本机存在 `~/.ethan` 时发出警告；设置 `ETHAN_TEST_REQUIRE_ISOLATION=1` 可将其升级为直接终止。涉及记忆库的改动建议用 `ETHAN_DATA_DIR=$(mktemp -d) HOME=$(mktemp -d) ETHAN_TEST_REQUIRE_ISOLATION=1 uv run pytest ...` 验证。

源码入口：[tasks](../ethan/interface/routers/tasks.py)、[extractors](../ethan/memory/extractors.py)、[admission](../ethan/memory/admission.py)、[recall](../ethan/memory/recall.py)、[decay](../ethan/memory/decay.py)、[store](../ethan/memory/store.py)、[paths](../ethan/core/paths.py)、[system_prompt](../ethan/core/system_prompt.py)。
