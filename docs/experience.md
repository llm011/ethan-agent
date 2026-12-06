# 工具经验沉淀（experience）

独立目录按需检索，替代往 `~/.ethan/system/tools.md` 全量追加踩坑记录。

## 背景

`~/.ethan/system/tools.md` 里的「工具经验沉淀」区块三周从 14K 涨到 25K，
因为每条踩坑记录都被全文注入每轮 system prompt——纯聊天也得为这些字付费，
prompt cache 命中率被持续拉低。

## 设计

经验挪到 `~/.ethan/experience/*.md`，仅在用户 query 命中条目关键词时才注入对应小节，
纯聊天对话零开销。

- 目录：全局共享（`CONFIG_DIR / "experience"`），不随 profile 变——这些经验绑定的是本机环境和工具版本。
- 文件：一个工具一个 `.md`，按 `## 标题` 分节，标题里带上工具名（`lark-cli` / `gws` / `ethan-tts`）。
- 检索：纯字符串包含匹配，无 LLM/embedding 开销。英文 token 命中计 2 分，中文段命中计 1 分，取分数最高的前 3 条。
- 上限：最多 3 个小节、共 2000 字符。超了说明命中太宽泛，宁可少给。
- 缓存：按文件 mtime 失效，经验变更频率极低（几天一次）。
- 注入位置：`system_prompt.py` 动态层（不破坏 prompt cache 稳定层）。

与记忆系统（`ethan/memory/`）的区别：经验按工具名/关键词精确命中，
不进语义召回池，不参与 decay/consolidation，不做 embedding。

## 写入指引

`agent.md` 的「学到东西往哪写」表格已把踩坑记录（「XX 会失败/要加 YY 参数」）
指向 `experience/`，并明确禁止再追加进 `tools.md`。

## 测试

- `tests/test_experience_recall.py`：关键词匹配、中英文混合标题、停用词过滤、
  上限截断、mtime 缓存失效。
- `tests/bench_prompt_size.py`：`tools_reference` 预算从 36K 收紧到 18K，
  防止踩坑内容回涨。

## 相关

- `ethan/core/experience.py` — 检索实现
- `ethan/core/paths.py:experience_dir()` — 目录路径
- `ethan/core/config.py:_init_experience_dir()` — 首次安装时创建目录
- `ethan/defaults/system/agent.md` — agent 自写指引
- `docs/tools.md` — system 文件与工具参考
