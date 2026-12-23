# Prompt Caching 设计文档

Anthropic Provider 对 system prompt 进行稳定层/动态层分割，利用 Claude 的 Prompt Caching 功能降低高频调用的 token 成本。

---

## 核心思路

system prompt 中有大量内容在多轮对话间几乎不变（identity、soul、tools_reference、available_skills），每次调用都重新传输和计费是浪费。Anthropic 的 Prompt Caching 允许将内容块打上 `cache_control: ephemeral` 标记，5 分钟内重复使用时只需支付 **0.1× 的 input token 费用**（写入缓存时收 1.25× 一次，后续命中均为 0.1×）。

---

## 分割策略

文件：`ethan/providers/anthropic.py`，函数 `_split_system_for_cache()`

分割点：`Current time:` 字符串。

![Prompt Caching 分割策略](./images/caching-split.jpg)
<!-- diagram-source
```
[稳定层]                         ← 打 cache_control: ephemeral
<soul>...</soul>
<identity>...</identity>
<persona_override> / <mode_identity>（按 mode 可选）
<agent_protocols>...</agent_protocols>
<tools_reference>...</tools_reference>       ← full 档最大单一来源
intent 调用说明（_INTENT_SYSTEM_INSTRUCTION）
<documents_protocol> / <image_protocol>（按条件）
<available_skills>...</available_skills>     ← 技能简表，合并为单个块（仅 full 档）
<memory_recall_hint>（仅 owner，准静态）
<user_profile>（准静态：仅用户/模型更新时才变）
<behavioral_guidelines>（procedures 累积，准静态）

─── Current time: 2026-06-12 10:30:00 ───  ← 分割点

[动态层]                         ← 不缓存，每次新鲜传输
workspace 路径 / Current model
<relevant_skills> / <matched_skills_brief>（关键词匹配，按 query 变化）
<mode_hint>（按 mode 与安装状态变化）
<memory_signal>（按当前 query 检测）
<runtime_context> / <previous_run_summary>（按条件）
```
-->

稳定层内容包括 `system/soul.md`、`system/identity.md`、`system/agent.md`、工具使用参考和技能简表。只有 Full Path 注入 `system/tools.md`；文件超过 4,000 字符时改用内置参考。实际缓存命中率取决于上游、前缀变化、工具集与调用间隔，不能仅据本地分层推断极高命中率。技能简表（`<available_skills>`）是**一个**块：曾同时在稳定层和动态层各拼一个同名块，已合并；现在整体位于稳定层。

`memory_recall_hint`、`<user_profile>`、`<behavioral_guidelines>` 是**准静态**块：`caching.md` 旧版把它们归为动态层并称「每轮都会变化」，但它们只在用户或模型更新配置时才变（`user_profile` 来自 `system/user_profile.md`，`behavioral_guidelines` 是 procedures 的累积纠正规则）。2026-11-25 的提示词重排（计划条目 2）把它们移入稳定层，扩大缓存命中区。intent 调用说明和 `<documents_protocol>` 同理移入稳定层。

动态层只保留真正每轮/每次变化的内容：当前时间、关键词匹配的 Skill 结果、mode 提示、记忆信号、运行时上下文和上一轮摘要。

**注意**：代码仍发送完整请求，缓存不减少传输字节、不释放上下文窗口；上游缓存可能影响首 token 延迟，不能从本地分块代码断言一定无延迟收益。0.1×/1.25× 是 Anthropic 官方默认 ephemeral 输入命中/写入价格语义，不保证兼容网关支持或每次命中。29.7K tokens（system 17.3K + 当时 41 个工具 schema 12.4K）是历史测量，不是当前固定开销；当前实际体积用 `python -m tests.bench_prompt_size` 测量，随运行时文件、模式、技能与工具配置变化。

---

## 实现细节

```python
def _build_system_blocks(system: str) -> list[dict]:
    stable, dynamic = _split_system_for_cache(system)
    blocks = []
    if stable:
        blocks.append({
            "type": "text",
            "text": stable,
            "cache_control": {"type": "ephemeral"},
        })
    if dynamic:
        blocks.append({"type": "text", "text": dynamic})
    return blocks
```

该函数在 `chat()` 和 `stream_chat()` 中均用于 system；`ProviderConfig.disable_prompt_cache=true` 时改发 system 字符串，并取消工具 schema 的缓存标记。默认还会在转换后的**第一个工具定义**附 `cache_control: ephemeral`（`AnthropicProvider._convert_tools()`），不只是 system 分块。

---

## Cache Token 统计

`UsageStats.add()` 同时累计两种缓存 token：

```python
self.cache_tokens += (
    usage.get("cache", 0)
    + usage.get("cache_read", 0)       # 命中缓存，读取计费
    + usage.get("cache_creation", 0)   # 首次写入缓存计费
)
```

CLI 状态栏显示的 `⚡N` 即为此值，代表本次会话累计缓存涉及的 token 总量。

---

## 与双轨推理的协同

两条轨道都能命中缓存，但方式略有不同：

- **Fast Path**：稳定层包含 soul/identity、模式覆盖、agent_protocols、文档/intent 说明及按条件加入的画像/准则/记忆提示；不再注入旧 top-5 facts，不包含 full 的 tools_reference。块更短不自动证明命中率高
- **Full Path**：稳定层包含完整的 identity/soul/tools_reference 和全部 Skill 列表，缓存的 token 量更大，节省更显著

在 `ethan serve` 长期运行场景下，同一 identity.md 内容会在所有请求之间复用，是否节省以及节省量仍取决于实际命中、缓存重建与所用模型/网关价格，不能仅按调用频率线性推算。

---

## 成本估算示例

假设稳定层 = 2000 token，每小时调用 30 次：

| 场景 | 稳定层费用/小时 | 说明 |
|------|----------------|------|
| 无缓存 | 2000 × 30 × 单价 | 每次全量计费 |
| 有缓存 | (2000 × 1.25 + 2000 × 0.1 × 29) × 单价 | 首次写入 1.25×，后续 0.1× |
| 节省比例 | ~86% | 高频调用下节省显著 |

实际节省取决于 5 分钟内的调用密度（缓存有效期 5 分钟，超时后重新写入）。

---

## 局限性

- 仅 Anthropic Provider 显式执行本文 `cache_control` 分块。OpenAI 兼容 provider 不发送该分割标记，但上游可能自动缓存；`providers/_responses.py` / `_usage_observation.py` 解析 cache 字段及原始字段覆盖证据，不能把缺字段默认 0 当作已测零命中。
- 缓存有效期为 5 分钟（Anthropic 规格）。长时间空闲后的第一次调用会重新写入缓存，成本稍高。
- `system/identity.md` 内容变化（如修改 system prompt）会使缓存失效，下一次调用重新写入。
