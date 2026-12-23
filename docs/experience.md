# 工具经验沉淀（experience）

独立目录按需检索，替代往 `~/.ethan/system/tools.md` 全量追加踩坑记录。

## 背景

`~/.ethan/system/tools.md` 里的「工具经验沉淀」区块三周从 14K 涨到 25K，
因为每条踩坑记录都被全文注入每轮 system prompt——纯聊天也得为这些字付费，
prompt cache 命中率被持续拉低。

## 设计

经验位于 `CONFIG_DIR/experience/*.md`（通常 `~/.ethan/experience/`），仅在用户 query
命中标题关键词时注入 `<experience_recall>` 动态 system 层。未命中不增加经验文本，
但仍可能扫描目录/命中缓存，不能称为严格零计算开销；普通聊天也可能碰巧命中标题。
背景中的14K→25K是当时记录，不是当前prompt体积实测。

- 目录：全局共享（`CONFIG_DIR / "experience"`），不随 profile 变——这些经验绑定的是本机环境和工具版本。
- 文件：一个工具一个 `.md`，按 `## 标题` 分节，标题里带上工具名（`lark-cli` / `gws` / `ethan-tts`）。
- 检索：从**标题**提取英文标识符和连续中文段，过滤停用词，以 query 小写字符串包含匹配；正文不是关键词索引。无 LLM/embedding。实际权重按关键词长度：≥5字符计2分，其余1分（并非严格按中英文区分），默认取最高前3条。
- 预算：默认最多3个小节，按小节正文长度累计目标2000字符；**首条超长仍完整保留**，后续若会超预算就停止。拼接空行也不计入累计，故2000不是输出硬截断上限。调用方可覆盖max_entries；经验作者应主动保持单节短小。
- 缓存：文件名列表 + 每文件mtime_ns构成签名，增删/修改均失效；只扫目录顶层`*.md`，不递归。按二级标题切块，无二级标题的文件整篇视为一条，文件前言也可能形成单独条目。
- 注入位置：`system_prompt.py` 动态层（不破坏 prompt cache 稳定层）。

与记忆系统（`ethan/memory/`）的区别：经验按工具名/关键词精确命中，
不进语义召回池，不参与 decay/consolidation，不做 embedding。它也不同于
`memory.db`内夜间LLM生成的insight、手写profile、procedures、session history，以及
独立知识索引：没有自动学习/准入/来源证据链/失效判定，依赖作者维护工具版本和有效性。
当前查询参数传递由`system_prompt.py`完成，不保证“实际调用了某工具才注入”。

## 写入指引

工具专属的用法和踩坑记录写到 `experience/`，已有技能优先读 `skill_read`；任务执行结果留在回复或知识库。`tools.md` 只保留全局工具用法，除非用户明确要求，否则不写入，即使旧版 `agent.md` 有追加指令也不例外。Full Path 中该文件超过 4,000 字符就回退到内置参考；不删除、不截断原文件。迁移旧内容时应先完整归档，再将仍有效的经验分工具整理，避免把过期日志自动召回。

## 测试

- `tests/test_experience_recall.py`：关键词匹配、中英文混合标题、停用词过滤、
  上限截断、mtime 缓存失效。
- `tests/bench_prompt_size.py`：`tools_reference` 预算 4,000 字符。
- `tests/test_agent_write_guidance.py`：超限回退且不注入旧记录，小文件照常生效。

## 相关

- `ethan/core/experience.py` — 检索实现
- `ethan/core/paths.py:experience_dir()` — 目录路径
- `ethan/core/config.py:_init_experience_dir()` — 首次安装时创建目录
- `ethan/defaults/system/agent.md` — agent 自写指引
- [tools.md](tools.md) — system 文件与工具参考
- [memory.md](memory.md) / [knowledge.md](knowledge.md) — 记忆与知识分工
- [experience.py](../ethan/core/experience.py) / [system_prompt.py](../ethan/core/system_prompt.py) — 当前实现与注入入口
