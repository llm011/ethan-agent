# 文档级检索融合与性能优化

## 问题

原实现先对所有段落排名并等权 RRF，最后才按文档去重。长文多个段落消耗排名位置；只有部分段落构建向量时，向量覆盖文档获得额外优势，精确关键词命中容易被稀释。

## 改进

1. 各检索器先取每篇文档的最佳证据段落，再做文档级 weighted RRF；不同段落不重复投票。
2. 关键词候选存在时权重1、语义0.25；无关键词候选时语义权重改为1，并非把整个向量库全部返回。每文档每通道最佳段落投一票，`weight/(60+rank)`相加；代表证据优先采用关键词最佳段落，无词法才用语义段落。只有直接`KnowledgeIndex.search(mode="semantic")`是纯向量；HTTP/LocalIndexMixin的semantic入口沿用hybrid兜底。权重当前是代码常量，不是配置项、通用最优值或论文保证。
3. 关键词只读 postings(ref,tf)，段落路径/长度在一致读快照内缓存，避免每个词大量随机 JOIN 大段落行。缓存根据持久版本和 SQLite data_version 失效。
4. 同步只读取旧文档轻量身份/stat信息，不把全库正文JSON拉入内存；最终命中文档才加载正文payload。同步仍在检索前台，默认5秒stat TTL；同实例写入使已有索引TTL失效，其他实例/外部修改可能等TTL到期。search并非全局修改/删除立即可见，read另外核验文件hash。不承诺已彻底解决长停顿。

不增加模型调用，不写 Obsidian 原文，不换模型空间，不改变 API 或引用；Web/Desktop 共用后端。

## 评测与边界

**下列是原文历史实验记录，不是本次HEAD审计重测。** 本次仅核验源码/临时库回归，
没有读取正式索引、私人题目或复验原始报告；不能把原文“当前”理解为当前生产指标。
原实验记录使用正式索引的隔离快照，固定58题；只改实验快照。58题为开发集，另24题
未用于该次调参，但仍非独立盲测。58题中的命中分母52排除6条无答案候选；
单篇目标不穷尽其他正确证据。命中率是检索指标，不是最终回答准确率。

原58题混合top3为30/52，本轮文档级融合为50/52，关键词保持50/52。新24题原混合6/24、本轮23/24，关键词23/24。最终58题暖查询中位0.131s、P95 0.620s，首题0.679s；原基线分别0.361s、1.431s、22.706s。顺序、OS缓存影响速度，不能把冷启动变化全部归因于代码。

融合权重消融（语义0/0.25/0.5/1）在这两组题上都是50/52与23/24，因此目前证明的是文档级去重的收益，没有证明0.25是最优，也没有证明向量带来额外命中。需要补同义改写/无词面重合题与完整向量覆盖再评估。

检索日志记录同步、锁等待、词法、语义和总时间，仅记录查询长度、不记录私有查询正文；去掉LocalIndexMixin.hybrid_search里重复sync，确保总时间覆盖同步。

6条无答案候选仍返回文档，不做基于RRF分数的虚假置信阈值。RRF分数不等于可回答概率；召回结果需要证据核验。不完整向量覆盖、缓存重建和前台同步尚有后续优化空间。

## 当前源码与可复验边界

- [ranking.py](../ethan/knowledge/ranking.py)：关键词是独立postings上的BM25式长度归一化，
  不是memory.db的FTS5。文档先按path折叠，再RRF；最终search还按内容hash去重副本。
- [index.py](../ethan/knowledge/index.py)：读快照覆盖元数据/评分/证据；同步在BEGIN IMMEDIATE
  内读取旧身份，向量/同步更新持久vector_version，其他连接写入由data_version检测。
- [local.py](../ethan/knowledge/local.py)：后台向量每次查询触发最多256条，不保证初次/持续全库覆盖。
  [index_vectors.py](../ethan/knowledge/index_vectors.py)要求本地模型身份，不混hash fallback。
- 离线`tests/test_knowledge_ranking.py`、`test_knowledge_consistency.py`、`test_knowledge_index.py`
  只验证受控临时库排序/一致性/引用等；不复现上述私人样本速度与命中率，不增加付费判官。

用户工具与HTTP契约、scope/引用、profile缓存边界见 [knowledge.md](knowledge.md)。

## 相关实践

- Cormack, Clarke, Buettcher (SIGIR 2009), Reciprocal Rank Fusion：融合不同排序，而非对原始分数简单相加。https://doi.org/10.1145/1571941.1572114
- BEIR：跨数据集评测强调词法检索仍是强基线，单一任务的提升不能直接泛化。https://arxiv.org/abs/2104.08663
- Pyserini / Anserini：可复现稀疏和稠密检索实验。https://github.com/castorini/pyserini

以上为设计参考，不表示论文验证了本实现权重。后续应补全向量覆盖、扩充独立题集，再决定是否引入reranker、学习融合或查询改写；暂不增加高延迟付费重排。
