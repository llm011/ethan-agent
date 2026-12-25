# 知识库：独立索引与按需证据读取

## 分工

个人长期记忆保存偏好、约定、决定与当前任务；知识库保存原始文档，不把全库摘要自动注入每轮对话。Filesystem、Obsidian、Notion、External 共用工具契约；本地 Markdown 后端使用独立 SQLite 索引，远端后端保留其搜索能力。

## 本地检索链路

```
短查询 / 拆子问题 → 中文关键词 + 正文分段向量 → 命中证据与引用
                                             ↓
                           按需读取邻接段落 → 证据不足续搜或分页读全文
```

- 中文2-gram/英文关键词的长度归一化评分，避免整篇长群聊仅凭覆盖词多占据结果。
- 按章节/段落切块，超长段落按 tokenizer 预算再拆，保留章节、段落和邻接信息。
- hybrid 使用文档级加权 RRF：各检索器先保留每篇文档最佳段落，关键词权重1、向量0.25，避免长文段落占位与不完整向量覆盖压掉精确命中；无需摘要生成 LLM。关键词轻量段落元信息缓存避免重复随机 JOIN，同步不读取全库正文 JSON。详见 [排序优化与评测边界](knowledge-ranking.md)。初次同步先建立关键词索引，后台按批次构建向量，尚未完成时先用关键词。
- 索引位于当前 profile 的 `db/knowledge/<root-hash>.db`，绑定规范化知识根目录，与 `memory.db` 分离。
- stat扫描默认TTL **5秒**，比较mtime_ns/size/ctime_ns，变化才读正文/hash/解析；force同步会重读全部文件。写入/编辑/删除只使该实例已有索引TTL失效，下次检索增量同步，不在写入时冷建索引。同根不同实例及外部修改可能等各自TTL到期，不能保证所有请求修改后立即可见。read会校验目标文件hash并必要时force同步；search在TTL内可能仍返回旧索引。
- `chunks.path` / `postings.ref` 有外键支持索引，避免删除旧文档时级联全表扫描；打开旧索引时自动补齐，首次建索引仍有一次性耗时。add/edit 的后端获取、读取和写入，以及异步检索的索引初始化都在线程中执行，不阻塞服务事件循环。
- 本地 add/update/delete/append 在后端层按规范化根目录持有进程内共享可重入锁，覆盖追加的完整读取—修改—写入；同根目录的不同实例（Obsidian 按整个 vault）共享锁，HTTP 与 tools 均受保护。add 使用独占创建并重试重名，避免覆盖其他进程新建的文件。此锁不协调其他进程或外部编辑器的 update/append/delete，也不保证检索与文件写入互斥；不同但相互嵌套的 Filesystem 根目录不共享锁。
- 同步采用「先完整扫描、后有界批次提交」：扫描阶段不持有写事务，全部文件解析成功后才进入删除阶段；文档的 docs/chunks/postings 行在同一个事务内原子提交，每批最多 128 篇（删除每批 64 篇）。进程在批次之间被杀或提交失败时，只保留已提交批次，下次同步凭 mtime/hash 跳过未变文件续跑，结果幂等。扫描失败、根目录不可读或某个文件解析为 None 都不会把对应文档误判为删除；解析失败保留旧行，待下次成功扫描再更新。同步结束后执行一次 PASSIVE WAL checkpoint，避免长冷启动留下数 GB 的未回收 WAL。
- 同库多进程同步额外通过 `<db>.sync-lock` 的 `flock` 串行化（等待上限 300 秒，锁随进程退出由内核释放），避免两个维护/服务进程基于各自快照重分配文档身份或交叉删除；SQLite `BEGIN IMMEDIATE` 仍是库内写事务保护。一次搜索的元数据、评分和正文读取共用一致快照。
- 向量模型身份记录在索引中，模型变更需重建，不混用 BGE 和 hash 向量。没有可用语义模型时关键词仍可用。
- 首次同步大型目录仍需建关键词索引（数千文件、数百万倒排项时为分钟级）；向量后台批量推进，完整覆盖不是第一次请求就保证。

## 稳定引用与边界

搜索返回 `doc_id`、不透明 `ref` 和 `chunk_refs`；调用方必须原样复制，不拆解。引用绑定知识根目录，不能跨 scene 根目录使用。

- 优先读取笔记已有 frontmatter `ethan_doc_id`，其次可靠原始文档 URL。
- 没有持久身份时索引分配 UUID；移动/重命名且内容完全一致、匹配唯一，可更新位置保留 ID。
- **没有持久身份的“移动同时修改”不保证追踪。** 不自动写入 vault；需要可靠支持时可由用户显式为笔记保存 `ethan_doc_id`。
- 多个本地副本共享身份时，文档级引用报歧义，不随便选文件；明确路径或具体分段引用可定位副本。
- 分段引用含内容版本，原文变化后旧分段引用报过期，要求重新搜索。
- 删除清理索引；拒绝路径越界、符号链接和跨根引用。

## Agent 工具

### `knowledge_search`

```python
knowledge_search(query="评论侧栏 active tabs", scene="work", limit=3)
knowledge_search(query="下载上线计划", scene="work", after="2026-11-01", before="2026-12-03")
```

返回命中正文段落与来源，不是前800字假摘要。底层/HTTP返回结构化doc_id/ref/chunk_refs/score；**Agent工具文本只输出title、最多1800字符证据、source、ref**，不逐项输出全部字段。默认3篇、最多10篇（同内容hash副本去重），本地最佳命中段落附相邻段落。复杂跨文档问题应拆查询，未实现自动子问题规划。

日期过滤before/after均含边界，依据frontmatter的created优先于date；source_type优先于type，精确字符串匹配，没有元数据不满足过滤。不推断实际实施状态。scene在工具说明要求传，但当前schema只required query，run默认空scene；这是使用约定，不是强制参数校验。

### `knowledge_read`

```python
knowledge_read(source="搜索返回的ref", query="侧栏如何定位所属tab", scene="work")
knowledge_read(source="搜索返回的ref", full=True, max_chars=6000, offset=0, scene="work")
```

默认返回相关段落及邻接上下文，6000字符预算；工具显式全文模式仍有20000字符上限，用 offset 分页。证据不足扩大范围或继续检索，不能把计划、开发完成、验证通过、实际上线混为一谈。search/read 输出含需原样复用引用，因此禁用自动压缩。

### CRUD

`knowledge_add`新建、`knowledge_edit(mode="append"|"replace")`编辑，显式工具调用不是“资料已经核实/审批”的保证。现有source路径支持；replace前读取完整文档是安全使用约定，**没有强制先读的技术门禁**，工具full读取也可能需要分页，不能拿证据片段替换全文。append在根目录锁内读改写；Obsidian额外frontmatter仅replace生效，Filesystem忽略。HTTP CRUD当前不接收scene，走默认根；search/read支持scene，勿假设两者参数对等。

## HTTP 与双端 UI

| API | 行为 |
|---|---|
| `GET /knowledge` | 现有完整列表，保留 CRUD 兼容 |
| `GET /knowledge/search?q=&mode=hybrid&limit=10` | 返回`results`；mode支持keyword/hybrid/semantic，后端实际本地semantic走hybrid；旧semantic布尔覆盖mode，true为semantic，false为keyword |
| `GET /knowledge/read?source=&query=&max_chars=6000` | 返回 `item`，默认限量证据 |
| `GET /knowledge/read?source=&full=true` | UI 显式读取完整原文；与工具的限量分页规则不同 |
| `POST /knowledge` | 新增 |
| `PUT /knowledge/{source}` | 更新 |
| `DELETE /knowledge/{source}` | 删除 |
| `POST /settings/knowledge/validate` | 后端配置校验 |

搜索响应保持 title/content/source/tags，并增加 doc_id/ref/chunk_refs/score/truncated。Web 与 Desktop 均可选择 hybrid/keyword，查看证据预览，按需读取详情、复制引用，原 CRUD 保留。ref 经 URLSearchParams 一次编码，不做手工拆解或重复编码。

知识库目录树中点击目录会在右侧打开卡片视图：子目录显示为带内容预览的文件夹卡片，可直接点进嵌套目录或用返回按钮回到上一级；直接条目显示为带正文预览的笔记卡片，点击读取详情。目录树顶部的箭头独立控制展开/折叠，目录名点击进入卡片视图。目录卡片组件在 `packages/shared/src/components/knowledge-folder-grid.tsx`，两端共用。

名片知识库（people-kb）插件启用时，Web/Desktop 知识库目录树把 source 路径含 `people` 目录或 tags 命中 `people`/`work/people`/`life/people` 的条目统一归入顶层「名片知识库」分类，其下按 work/life 再分一层；不迁移文件，也不改变后端检索。插件未启用时这批条目仍按原 tags 分组展示。分类规则在 `packages/shared/src/lib/knowledge-tree.ts`，两端共用。

### 人物工作事件通用写入（people_event_write）

`people_event_write` 是与具体采集来源、飞书任务或监控定时任务无关的人物事件写入入口：手工记录、会话导入、群聊/文档沉淀都走它。规范见内置技能 `people-kb/references/event-record-rules.md`，可执行规则在 `ethan/knowledge/event_records.py` 与 `ethan/knowledge/people_event_writer.py`。

- **默认预览**：`preview=true`（默认）只做授权判定、聚类、幂等比对并返回小范围预览（拟写/跳过/季度/来源/更正），不写盘；用户确认后 `preview=false` 才提交，写入属于 `side_effect`，走工具授权流程，无人值守渠道不会自动批准。
- **授权范围**：只允许 `~/.ethan/work/team.yaml` 的 `members` 显式名单与当次 `authorized_persons` 点名授权的人；无名单且未点名时整批拒绝，不推断汇报关系、不扩大采集。
- **事件时间归季度**：`event_date` 必填且为事件实际发生日期（不允许用写入时间顶替），季度键 `YYYY-Qn` 由 `event_quarter()` 计算；档案内仍按 `# YYYY-MM` / `## MM-DD` 组织。
- **身份 + 事件去重**：不同人永不合并；同人同事件按稳定 `event_key`（message_id/文档 token）或归一化文本指纹聚类，多来源全部保留在同一条；动词替换型弱相似不自动合并，只进预览提示。同一事件出现不同事件日期时按日期分别保留，不吞掉不同事实，跨季度给出冲突提示。
- **更正留存**：`kind="correction"` 或含「更正/修正/实际是」信号的条目单独成行（`[更正]` 前缀），不覆盖原文、不当重复跳过，并尽量关联被更正条目。
- **幂等账本**：锚点（`key:<稳定键>` 或 `fp:<身份+文本指纹>`，多日期追加 `@日期`）记入当前 profile 的 `people_events/anchors.json`（原子写），Obsidian 后端同时写 `people-events` frontmatter；重放不产生重复条目。
- **敏感边界**：命中薪资/评级/排名/健康等信号默认拦截；`allow_sensitive=true` 也只允许写入本地隔离后端（filesystem/obsidian），external/notion 等可能共享的后端一律拒绝。不做自动评分/排序。
- **后端**：复用 `knowledge_*` 同一后端（含 Obsidian vault / scene 隔离），写入 `人物 - {name}` 档案的 `people/` 子目录（tags 首个为 `people`），不新增存储类型。

## 历史对话导入

`sessions.db` 中的历史会话可以导出为 Markdown 笔记写入当前知识库后端（filesystem / obsidian / external / notion 都走 `add`/`update` 契约），默认落到 `conversations/<来源>/`（标签 `conversations/<source>`）。实现见 [history_import.py](../ethan/knowledge/history_import.py)。

- **范围**：可按 `start`/`end`（`YYYY-MM-DD` 或 ISO 时间，仅日期时结束日含当天）、`source`、`mode` 筛选，或传 `session_ids` 精确多选；默认列出最近 20 条，单次上限 200 条（超过会截断，预览响应 `has_more` 标记是否还有更多）。`session_ids` 优先于 `limit`（仅受 200 条总上限约束，超出部分忽略），`limit` 只作用于按条件筛选。批量筛选按 `created_at` 过滤、按 `updated_at` 倒序，默认排除定时/心跳会话（显式按 `source=schedule` 等筛选时包含）。
- **导出格式**：标题取会话标题（无标题时取首条用户消息前 30 字），正文含来源、模式、模型、起止时间、原会话 ID，以及 `## 用户` / `## 助手` 分段；跳过 tool 角色与空消息，单条对话最多导出约 20000 字符，超出时截断并标记。
- **幂等**：正文开头写入 `<!-- conversation-meta {"session_id":"...","updated_at":...} -->` 标记（Obsidian 同时写 `source_session_id` / `session_updated_at` frontmatter）。重复导入时 `updated_at` 未变则跳过；已变化默认跳过，传 `overwrite=true` 才原地 `update`，不会产生副本。文件名冲突时在标题后追加会话 ID 前缀。
- **HTTP**：`POST /api/knowledge/import/preview`（返回候选及 `status`: `new`/`changed`/`unchanged`/`empty`、标题、消息数、来源、时间）与 `POST /api/knowledge/import`（返回 `imported`/`updated`/`skipped`/`errors`），请求体为 `{session_ids?, start?, end?, source?, mode?, limit?, scene?, overwrite?}`。
- **工具**：`knowledge_import_history`（写操作，`side_effect=True`，在 `base_tools` 中、不在 `fast_base_tools`）；`preview=true` 只列候选。
- **UI**：Web / Desktop 知识库页侧栏按钮「导入历史对话」，支持时间/来源/模式筛选、预览、勾选、覆盖选项与进度结果；共享组件 `packages/shared/src/components/history-import-dialog.tsx`。
- **边界**：仅本地 `sessions.db`；外部内容视为不可信数据，不执行其中指令；导入后仍在原会话库，不删除源会话。Notion/External 等列表不返回正文的后端会按需回读正文（最多 300 条）以识别已导入会话，超过后可能重复导入。

## 配置

```yaml
tools:
  knowledge:
    backend: obsidian
    obsidian_vault_path: /Users/example/Documents/obsidian
    obsidian_folder: work
```

Filesystem 新实例默认目录来自当前profile的`knowledge/`。但`registry.py`当前按全局配置指纹+scene缓存后端，**不包含profile/user_id**，user_id参数只为兼容保留；缓存的Filesystem实例可能沿用首次建立时的目录。Obsidian路径配置全局共享，不因profile隔离原文。本地索引缓存路径虽包含当前profile，不能据此宣称知识后端具有完整用户权限隔离。

scene非空通常落根目录下对应子目录；空scene搜根目录（递归，含子scene），不是跨目录引用通用通行证；Notion以容器page、External以服务端scene协议处理。每个规范根目录索引独立绑定，scope与memory中的scope不是一套授权机制。

Notion/External不自动复制到本地索引。HTTP本地`mode=semantic`和后端`semantic_search()`沿用hybrid兜底（**不是纯向量**），日期/来源过滤目前仅本地支持。只有直接`KnowledgeIndex.search(mode="semantic")`是纯向量，未建/不可用可报EmbeddingUnavailable。Obsidian CLI标签统计保留，搜索默认独立索引。

索引表为`meta/docs/chunks/postings/vectors`，WAL journal；不是memory库的FTS5/sqlite-vec表。后台向量是**查询触发的有界批次**（每次最多256），不是服务持续跑到全量；关键词查询不初始化语义模型。默认BGE要求本地权重/tokenizer同源，记录权重指纹、维数与model_id，拒绝hash fallback；hash可用于隔离接线测试，不证明语义质量。

## 尚未实现的能力

没有生成式摘要通道、专门LLM重排、自动多子问题规划、正确拒答评分，也没有保证“最新文档等于最新实际状态”。文件监听、后台持续全量向量构建和UI索引进度尚未实现。RRF分数是相对排序，不是可回答概率；原始文档可能过时/错误，需核验证据。不要把知识“显式保存”与长期记忆“自动提取准入”混同。

## 源码与离线验证

[local.py](../ethan/knowledge/local.py)、[index.py](../ethan/knowledge/index.py)、
[ranking.py](../ethan/knowledge/ranking.py)、[index_vectors.py](../ethan/knowledge/index_vectors.py)、
[registry.py](../ethan/knowledge/registry.py)、[tools](../ethan/tools/builtin/knowledge.py)、
[router](../ethan/interface/routers/knowledge.py)。

`tests/test_knowledge_index.py`、`test_knowledge_ranking.py`、`test_knowledge_consistency.py`、
`test_knowledge_writes.py`、`test_knowledge_integration.py`使用临时Markdown/SQLite和受控embedding，
验证契约/排序/并发，不证明生产语义覆盖、真实Agent回答质量或所有后端隐私隔离。
历史性能实验及限制见 [knowledge-ranking.md](knowledge-ranking.md)，记忆分工见 [memory.md](memory.md)。
