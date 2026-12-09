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
- 统计扫描有短 TTL，正文只在文件变化时解析；写入/编辑/删除后仅使已有索引的 TTL 失效，下次检索增量同步，不在写入时冷建索引或强制读取全库。外部修改在下次同步时进入索引。
- `chunks.path` / `postings.ref` 有外键支持索引，避免删除旧文档时级联全表扫描；打开旧索引时自动补齐，首次建索引仍有一次性耗时。add/edit 的后端获取、读取和写入，以及异步检索的索引初始化都在线程中执行，不阻塞服务事件循环。
- 本地 add/update/delete/append 在后端层按规范化根目录持有进程内共享可重入锁，覆盖追加的完整读取—修改—写入；同根目录的不同实例（Obsidian 按整个 vault）共享锁，HTTP 与 tools 均受保护。add 使用独占创建并重试重名，避免覆盖其他进程新建的文件。此锁不协调其他进程或外部编辑器的 update/append/delete，也不保证检索与文件写入互斥；不同但相互嵌套的 Filesystem 根目录不共享锁。
- 多进程同步在读取旧索引前取得 SQLite 写事务，避免并发冷同步重分配文档身份；一次搜索的元数据、评分和正文读取共用一致快照。
- 向量模型身份记录在索引中，模型变更需重建，不混用 BGE 和 hash 向量。没有可用语义模型时关键词仍可用。
- 首次同步大型目录仍需建关键词索引；向量后台批量推进，完整覆盖不是第一次请求就保证。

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

返回命中正文段落与来源，不是前800字假摘要。限制最多10篇。复杂跨文档问题应拆成多个查询；日期过滤依据文档元数据，不推断实际实施状态。`source_type` 精确匹配文档 frontmatter 来源分类；没有元数据的文档不满足过滤条件。

### `knowledge_read`

```python
knowledge_read(source="搜索返回的ref", query="侧栏如何定位所属tab", scene="work")
knowledge_read(source="搜索返回的ref", full=True, max_chars=6000, offset=0, scene="work")
```

默认返回相关段落及邻接上下文，6000字符预算；工具显式全文模式仍有20000字符上限，用 offset 分页。证据不足扩大范围或继续检索，不能把计划、开发完成、验证通过、实际上线混为一谈。search/read 输出含需原样复用引用，因此禁用自动压缩。

### CRUD

`knowledge_add` 新建、`knowledge_edit(mode="append"|"replace")` 编辑，写入由用户/Agent明确调用。现有 source 路径仍支持；本地编辑前需读取完整文档，不能拿证据片段替换全文。

## HTTP 与双端 UI

| API | 行为 |
|---|---|
| `GET /knowledge` | 现有完整列表，保留 CRUD 兼容 |
| `GET /knowledge/search?q=&mode=hybrid&limit=10` | 返回 `results` 证据列表；mode 支持 keyword/hybrid/semantic；旧 semantic 布尔参数保留，true 对应 semantic |
| `GET /knowledge/read?source=&query=&max_chars=6000` | 返回 `item`，默认限量证据 |
| `GET /knowledge/read?source=&full=true` | UI 显式读取完整原文；与工具的限量分页规则不同 |
| `POST /knowledge` | 新增 |
| `PUT /knowledge/{source}` | 更新 |
| `DELETE /knowledge/{source}` | 删除 |
| `POST /settings/knowledge/validate` | 后端配置校验 |

搜索响应保持 title/content/source/tags，并增加 doc_id/ref/chunk_refs/score/truncated。Web 与 Desktop 均可选择 hybrid/keyword，查看证据预览，按需读取详情、复制引用，原 CRUD 保留。ref 经 URLSearchParams 一次编码，不做手工拆解或重复编码。

## 配置

```yaml
tools:
  knowledge:
    backend: obsidian
    obsidian_vault_path: /Users/example/Documents/obsidian
    obsidian_folder: work
```

Filesystem 默认目录为当前 profile 的 `knowledge/`。Obsidian 使用已有 vault 与 folder；scene 延续既有目录隔离规则。Notion/External 不自动复制到本地索引。远端后端的 semantic 搜索（包括列表查询）沿用其 `semantic_search` 协议，本地 semantic 仍走 hybrid 兜底；日期与来源过滤目前仅本地后端支持。Obsidian CLI 的标签统计能力保留，搜索默认走独立本地索引，不再依赖 CLI 搜索。

## 尚未实现的能力

没有生成式摘要通道、专门 LLM 重排、自动多子问题规划、正确拒答评分，也没有保证“最新文档等于最新实际状态”。这些由后续真实 Agent 评测决定是否添加。文件监听、后台持续全量向量构建和 UI 索引进度也可后续完善。
