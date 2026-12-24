"""响应解析：把 OpenAI Chat Completions 的非流式 choice / usage 转成 ethan 的 Message。

从 openai_compat.py 拆出。工具调用兜底解析委托 _text_toolcalls，usage 解析纯函数。
OpenAICompatProvider 在类上保留同名方法作薄转发，故对外行为与拆分前完全一致。
"""
from __future__ import annotations

import json
import math

from ethan.providers._text_toolcalls import (
    _MARKED_TOOL_RE,
    _strip_marked_tool_blocks,
    parse_dsml_tool_calls,
    parse_marked_text_tool_calls,
    parse_text_tool_calls,
)
from ethan.providers.base import Message, ToolCall


def _valid_cache_count(value) -> bool:
    """Presence means a usable upstream count, not a default or malformed value."""
    return (isinstance(value, (int, float)) and not isinstance(value, bool)
            and value >= 0 and (isinstance(value, int) or math.isfinite(value)))


def parse_usage(usage) -> dict:
    """解析 usage，统一读取 OpenAI 标准 + DeepSeek 专有的缓存字段。

    各家返回结构：
    - OpenAI 标准：prompt_tokens_details.cached_tokens
    - DeepSeek 官方：prompt_cache_hit_tokens / prompt_cache_miss_tokens
      （同时也会在 prompt_tokens_details.cached_tokens 回填，两者取一致值）
    - 火山 ARK：prompt_tokens_details.cached_tokens

    返回统一字段：input/output/cache，其中 cache = 命中缓存的 token 数。
    附加 cache_usage.cache_reported 只观测有效字段是否存在，不改变旧数值计算。
    """
    usage_dict = {
        "input": getattr(usage, "prompt_tokens", 0) or 0,
        "output": getattr(usage, "completion_tokens", 0) or 0,
        "cache": 0,
    }
    # OpenAI 标准 / ARK 隐式缓存的 cached_tokens
    ptd = getattr(usage, "prompt_tokens_details", None)
    if ptd:
        usage_dict["cache"] = getattr(ptd, "cached_tokens", 0) or 0
    # DeepSeek 专有字段（优先级高于标准字段，若两者不一致以专有字段为准）
    hit = getattr(usage, "prompt_cache_hit_tokens", None)
    if hit and hit > usage_dict["cache"]:
        usage_dict["cache"] = hit
    raw_reported = getattr(usage, "_ethan_cache_reported", None)
    # SDK field sets preserve keys, not original types; coerced values cannot
    # establish raw presence without our per-response conversion observation.
    known = isinstance(raw_reported, bool)
    reported = raw_reported if known else False
    usage_dict["cache_usage"] = {"cache_reported": reported, "cache_presence_known": known}
    return usage_dict


def _is_complete_json_container(text: str) -> bool:
    """text 是否为一份完整、非空的 JSON 对象或数组（且不含尾随垃圾）。

    只认 {...} / [...] 两种容器：标量、半截片段、"null" 之类都不是上游会重发的
    「完整参数快照」形态，一律不参与合并判定。
    """
    s = text.strip()
    if len(s) < 2 or s[0] not in "{[" or s[-1] != ("}" if s[0] == "{" else "]"):
        return False
    try:
        parsed = json.loads(s)
    except (json.JSONDecodeError, ValueError):
        return False
    return isinstance(parsed, (dict, list))


def _merge_tool_arguments(existing: str, incoming: str) -> str:
    """合并流式 tool_calls 的一段 function.arguments（增量分片 vs 整份快照重发）。

    标准 OpenAI 流里 arguments 是分片增量（'{"city": ' / '北京' / '}'），原样拼接。
    但部分网关（Codex 转换层、自研中转、Responses→chat 层、重试/缓存代理）会在
    后续 chunk（常见于 finish 或 usage 帧）重发**完整**参数 JSON，或把已累积的
    整份快照再发一遍；无脑 `+=` 会拼出 '{"city":"北京"}{"city":"北京"}'，后续
    json.loads 失败被静默吞成 {}，表现为「工具执行了但参数全空」。判定规则：

    1. existing 为空 → 直接取 incoming（原样）。
    2. existing == incoming 且 incoming 本身是合法 JSON → 重复快照，保持原样。
    3. incoming 是一份完整的 JSON 对象/数组（`_is_complete_json_container`），
       且 `existing + incoming` 拼起来不合法 JSON（说明这两段不可能是一条流里
       的连续分片，而是「旧内容 + 新整份快照」）→ 用 incoming 替换 existing，
       即最新快照为准。前提：正常分片流里 existing 不可能是「互不相干的完整
       JSON」——一个工具参数的顶层只有一个对象，不会出现 `{"a":1}` + `{"b":2}`
       这种连续两份完整参数；真出现了那也是网关把两份快照都发过来了，以新的为准。
    4. 其余一律按原样增量拼接 —— 拿不准时保持旧行为，绝不误伤合法分片：
       - existing 为空时 incoming 即使不完整也直接保留（同 1）；
       - 两段都是半截片段时 incoming 不满足完整容器，照常拼接；
       - 正常分片拼到一半绝不是完整合法 JSON（前提：existing 本身在分片过程中
         不是互不相干的完整 JSON，见 3 的联合解析——已经能拼成合法 JSON 时
         incoming 再是完整容器也不会被替换，例如分片 `{"a":1` + `}` 中 `}` 不是容器）。
    """
    if not existing:
        return incoming
    if not incoming:
        return existing
    incoming_stripped = incoming.strip()
    if existing.strip() == incoming_stripped and _is_complete_json_container(incoming_stripped):
        return existing
    if _is_complete_json_container(incoming_stripped):
        try:
            json.loads(existing + incoming)
        except (json.JSONDecodeError, ValueError):
            # 拼不合法 + incoming 自身完整 → 上游重发了整份新快照，以最新为准
            return incoming
    return existing + incoming


def parse_choice(choice, usage=None) -> Message:
    msg = choice.message
    tool_calls = []
    if msg.tool_calls:
        for tc in msg.tool_calls:
            try:
                args = json.loads(tc.function.arguments)
            except (json.JSONDecodeError, AttributeError):
                args = {}
            tool_calls.append(ToolCall(id=tc.id, name=tc.function.name, arguments=args))

    # Fallback：某些模型/中转偶尔不返回标准 tool_calls，而是把工具调用写成文本。
    # 支持两种格式：
    # 1. Gemini 经 cliproxy: `call:default_api:shell{command:...,intent:...}`
    # 2. DeepSeek DSML: `<｜｜DSML｜｜tool_calls>...<｜｜DSML｜｜invoke name="...">...`
    content_text = msg.content or ""
    if not tool_calls and content_text:
        parsed = parse_dsml_tool_calls(content_text) or parse_text_tool_calls(content_text)
        if parsed:
            tool_calls = parsed
            content_text = ""
        else:
            marked = parse_marked_text_tool_calls(content_text)
            if marked or _MARKED_TOOL_RE.search(content_text):
                tool_calls = marked
                content_text = _strip_marked_tool_blocks(content_text)

    usage_dict = None
    if usage:
        usage_dict = parse_usage(usage)

    # reasoning_content（思考过程）：DeepSeek reasoning 模型 / 兼容 thinking 的中转
    # 会在非流式响应的 message.reasoning_content 里返回。必须原样挂到 Message 上，
    # 下一轮请求回传——否则带 tools 的 thinking 模式请求会 400：
    # 「The reasoning_content in the thinking mode must be passed back to the API.」
    reasoning = getattr(msg, "reasoning_content", None) or None

    return Message(
        role="assistant",
        content=content_text,
        tool_calls=tool_calls,
        usage=usage_dict,
        reasoning=reasoning,
    )
