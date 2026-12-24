"""OpenAI 兼容层流式 tool_calls 参数合并兜底（_merge_tool_arguments）回归。

背景：标准 OpenAI 流的 `function.arguments` 是分片增量（`{"city": ` / `北京` / `}`），
原样拼接即可。但部分网关（Codex 转换层、自研中转、Responses→chat 转换层、重试/
缓存代理）会在后续 chunk（常见于 finish 帧或 usage 帧）**重发完整参数 JSON**。
旧逻辑无脑 `+=` 会拼出 `{"city":"北京"}{"city":"北京"}`，`json.loads` 失败后被静默
吞成 `{}` —— 工具照常执行但参数全空，极难排查。

本文件钉住：
- `_merge_tool_arguments` 纯函数的各种组合（增量 / 重复快照 / 整份新快照 / 半截片段）；
- `OpenAICompatProvider.stream_chat` 端到端：标准增量 + usage 帧、finish 帧重发完整
  快照（修复前会变 `{}`）、codex 式 finish 帧空 delta 且无后续 usage 帧（#651 回归）；
- 解析失败时 warn 一次（带工具名/模型/截断 args），不再完全静默。
"""
from __future__ import annotations

import asyncio
import logging
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

from ethan.core.config import ProviderConfig
from ethan.providers._responses import _merge_tool_arguments
from ethan.providers.base import Message
from ethan.providers.openai_compat import OpenAICompatProvider

# ── 1. 纯函数：_merge_tool_arguments ────────────────────────────────────


class TestMergeToolArguments:
    def test_standard_incremental_fragments_concat_unchanged(self):
        """标准增量多段拼接：与旧 `+=` 结果完全一致。"""
        out = ""
        for frag in ['{"city":', ' "北京",', ' "unit": "c"}']:
            out = _merge_tool_arguments(out, frag)
        assert out == '{"city": "北京", "unit": "c"}'

    def test_empty_existing_takes_incoming_verbatim(self):
        assert _merge_tool_arguments("", '{"a": 1}') == '{"a": 1}'
        assert _merge_tool_arguments("", '{"a":') == '{"a":'  # 半截也原样保留

    def test_empty_incoming_keeps_existing(self):
        assert _merge_tool_arguments('{"a":', "") == '{"a":'

    def test_full_json_then_same_full_json_is_not_duplicated(self):
        """先给完整 JSON 再完整重发同一 JSON → 结果只有一份。"""
        once = _merge_tool_arguments("", '{"city": "北京"}')
        twice = _merge_tool_arguments(once, '{"city": "北京"}')
        assert twice == '{"city": "北京"}'

    def test_full_json_repeated_with_whitespace_difference_not_duplicated(self):
        once = _merge_tool_arguments("", '{"city": "北京"}')
        assert _merge_tool_arguments(once, ' {"city": "北京"} ') == '{"city": "北京"}'

    def test_full_json_then_new_full_json_replaces(self):
        """旧完整参数 + 新完整参数：直接拼不合法 → 采用新快照。"""
        existing = '{"city": "上海"}'
        assert _merge_tool_arguments(existing, '{"city": "北京"}') == '{"city": "北京"}'

    def test_partial_existing_then_full_new_json_replaces(self):
        """不完整片段（如被截断的半截）+ 后续完整新 JSON → 采用新快照。"""
        assert _merge_tool_arguments('{"city": "北', '{"city": "北京"}') == '{"city": "北京"}'

    def test_partial_existing_then_continuation_is_still_concat(self):
        """半截参数（如 `{"city":"`）后面来的是分片续写，不能被误判为重发。"""
        out = _merge_tool_arguments('{"city":"', '北京"}')
        assert out == '{"city":"北京"}'

    def test_partial_incoming_is_never_treated_as_snapshot(self):
        """半截 incoming（不是完整 JSON 容器）一律按增量拼接。"""
        assert _merge_tool_arguments('{"a": 1}', '"}') == '{"a": 1}"}'
        assert _merge_tool_arguments("", '{"city":"') == '{"city":"'
        # 两个都是半截、拼起来也半截 → 原样拼
        assert _merge_tool_arguments('{"a":', ' "x",') == '{"a": "x",'

    def test_existing_is_full_json_and_incoming_is_valid_continuation(self):
        """existing 已恰好是完整 JSON 时，普通增量分片照常拼接（不替换）。

        这是「拿不准就保持旧行为」的边界：只有 incoming 自身是完整容器才会走替换判定。
        """
        assert _merge_tool_arguments('{"a": 1}', '}') == '{"a": 1}}'
        assert _merge_tool_arguments("{}", " ") == "{} "

    def test_array_snapshots_also_supported(self):
        assert _merge_tool_arguments("", "[1, 2]") == "[1, 2]"
        assert _merge_tool_arguments("[1, 2]", "[1, 2]") == "[1, 2]"
        assert _merge_tool_arguments("[1, 2]", "[3]") == "[3]"

    def test_non_container_json_is_not_treated_as_snapshot(self):
        """标量 / null 不是「完整参数快照」形态，不能替换已有内容。"""
        assert _merge_tool_arguments('{"a": 1}', "null") == '{"a": 1}null'
        assert _merge_tool_arguments('{"a": 1}', '"str"') == '{"a": 1}"str"'

    def test_trailing_garbage_after_container_is_not_snapshot(self):
        assert _merge_tool_arguments('{"a": 1}', '{"b": 2} oops') == '{"a": 1}{"b": 2} oops'


# ── 2. 端到端：OpenAICompatProvider.stream_chat ─────────────────────────


def _chunk(content=None, tool_calls=None, finish_reason=None, usage=None):
    delta = SimpleNamespace(
        content=content, tool_calls=tool_calls, reasoning_content=None, model_extra={},
    )
    choice = SimpleNamespace(delta=delta, finish_reason=finish_reason)
    return SimpleNamespace(choices=[choice], usage=usage)


def _tc(index, tool_id=None, name=None, arguments=None):
    fn = SimpleNamespace(name=name, arguments=arguments)
    return SimpleNamespace(index=index, id=tool_id, function=fn)


class _FakeEventStream:
    def __init__(self, events):
        self._events = list(events)
        self.closed = False

    def __aiter__(self):
        return self

    async def __anext__(self):
        if not self._events:
            raise StopAsyncIteration
        return self._events.pop(0)

    async def aclose(self):
        self.closed = True


class _FakeUsage:
    prompt_tokens = 10
    completion_tokens = 5
    total_tokens = 15
    prompt_tokens_details = None
    completion_tokens_details = None


class _FakeChoiceLessChunk:
    def __init__(self, usage=None):
        self.choices = []
        self.usage = usage


class _ProviderHarness:
    @staticmethod
    def make(events, model="test-model"):
        cfg = ProviderConfig(api_key="test-key", base_url="https://relay.test/v1")
        p = OpenAICompatProvider(cfg, model)
        client = MagicMock()
        client.chat.completions.create = AsyncMock(return_value=_FakeEventStream(events))
        p._client = client
        return p

    @staticmethod
    def collect(provider):
        async def run():
            out = []
            async for c in provider.stream_chat([Message(role="user", content="hi")]):
                out.append(c)
            return out

        return asyncio.run(run())


class TestStreamChatArgumentsEndToEnd:
    def test_scenario_a_standard_incremental_with_standalone_usage(self):
        """场景 A：标准增量分片 + 独立 usage 帧 → tool_calls 参数完整。"""
        events = [
            _chunk(content="", tool_calls=[_tc(0, "tc1", "get_weather", '{"city":')]),
            _chunk(content="", tool_calls=[_tc(0, None, None, ' "北京"')]),
            _chunk(content="", tool_calls=[_tc(0, None, None, "}")]),
            _chunk(content=None, tool_calls=None, finish_reason="tool_calls"),
            _FakeChoiceLessChunk(usage=_FakeUsage()),
        ]
        chunks = _ProviderHarness.collect(_ProviderHarness.make(events))
        finals = [c for c in chunks if c.is_final]
        assert len(finals) == 1
        assert [(c.id, c.name, c.arguments) for c in finals[0].tool_calls] == [
            ("tc1", "get_weather", {"city": "北京"})
        ]
        # finish 帧（非 final）也带着同一份快照，参数同样是完整 dict
        mid = [c for c in chunks if c.tool_calls and not c.is_final]
        assert mid and mid[0].tool_calls[0].arguments == {"city": "北京"}

    def test_scenario_b_finish_frame_resends_full_arguments_snapshot(self):
        """场景 B：首帧给完整 arguments，finish 帧又重发同一完整 arguments。

        修复前 args_raw 被拼成 `{"city": "北京"}{"city": "北京"}` → json.loads 失败
        → arguments 变成 `{}`。现在应识别为重复快照，最终仍是原 dict。
        """
        events = [
            _chunk(content="", tool_calls=[_tc(0, "tc1", "get_weather", '{"city": "北京"}')]),
            _chunk(
                content=None, tool_calls=[_tc(0, "tc1", "get_weather", '{"city": "北京"}')],
                finish_reason="tool_calls",
            ),
            _FakeChoiceLessChunk(usage=_FakeUsage()),
        ]
        chunks = _ProviderHarness.collect(_ProviderHarness.make(events))
        finals = [c for c in chunks if c.is_final]
        assert finals and finals[-1].tool_calls, "usage final chunk 应带上累积的 tool_calls"
        assert finals[-1].tool_calls[0].arguments == {"city": "北京"}
        assert finals[-1].tool_calls[0].arguments != {}

    def test_scenario_b2_finish_frame_resends_updated_full_snapshot(self):
        """旧（不完整）参数 + finish 帧给完整新快照 → 采用新快照而非拼坏。"""
        events = [
            _chunk(content="", tool_calls=[_tc(0, "tc1", "get_weather", '{"city": "北')]),
            _chunk(
                content=None, tool_calls=[_tc(0, "tc1", "get_weather", '{"city": "北京"}')],
                finish_reason="tool_calls",
            ),
            _FakeChoiceLessChunk(usage=_FakeUsage()),
        ]
        chunks = _ProviderHarness.collect(_ProviderHarness.make(events))
        finals = [c for c in chunks if c.is_final]
        assert finals[-1].tool_calls[0].arguments == {"city": "北京"}

    def test_scenario_c_codex_finish_frame_empty_delta_no_usage_frame(self):
        """场景 C（#651 回归）：codex 式 finish 帧 delta 为空、无后续 usage 帧。

        provider 在 finish 帧 yield 一个 is_final=False 的快照 chunk，之后流结束；
        调用方（agent_generation）据此拿到工具。这里确认 stream_chat 层也只产出
        那一帧、参数完整（配合 #651 的 agent_generation 逻辑一起拿到工具）。
        """
        events = [
            _chunk(content="", tool_calls=[_tc(0, "tc1", "get_weather", '{"city":')]),
            _chunk(content="", tool_calls=[_tc(0, None, None, ' "北京"}')]),
            _chunk(content=None, tool_calls=None, finish_reason="tool_calls"),
        ]
        chunks = _ProviderHarness.collect(_ProviderHarness.make(events))
        assert len(chunks) == 1
        chunk = chunks[0]
        assert chunk.is_final is False, "与 #651 结论一致：真实 codex 流没有 is_final chunk"
        assert chunk.finish_reason == "tool_calls"
        assert [(c.id, c.name, c.arguments) for c in chunk.tool_calls] == [
            ("tc1", "get_weather", {"city": "北京"})
        ]

    def test_scenario_c2_codex_repeated_snapshot_without_usage_frame(self):
        """codex 式流里 finish 帧空 delta，且前面某帧把完整参数重复发了两遍。"""
        events = [
            _chunk(content="", tool_calls=[_tc(0, "tc1", "get_weather", '{"city": "北京"}')]),
            _chunk(content="", tool_calls=[_tc(0, None, None, '{"city": "北京"}')]),
            _chunk(content=None, tool_calls=None, finish_reason="tool_calls"),
        ]
        chunks = _ProviderHarness.collect(_ProviderHarness.make(events))
        assert len(chunks) == 1
        assert chunks[0].tool_calls[0].arguments == {"city": "北京"}

    def test_two_tools_interleaved_arguments_are_isolated(self):
        """两个不同工具的参数按 index 隔离，互不干扰（一个重发快照也不影响另一个）。"""
        events = [
            _chunk(content="", tool_calls=[_tc(0, "a", "get_weather", '{"city":')]),
            _chunk(content="", tool_calls=[_tc(1, "b", "get_time", '{"tz": "UTC"}')]),
            _chunk(content="", tool_calls=[_tc(0, None, None, ' "北京"}')]),
            _chunk(content="", tool_calls=[_tc(1, None, None, '{"tz": "UTC"}')]),  # b 重发快照
            _chunk(content=None, tool_calls=None, finish_reason="tool_calls"),
        ]
        chunks = _ProviderHarness.collect(_ProviderHarness.make(events))
        calls = {c.id: c for c in chunks[-1].tool_calls}
        assert calls["a"].arguments == {"city": "北京"}
        assert calls["b"].arguments == {"tz": "UTC"}

    def test_bad_arguments_json_warns_once_with_context(self, caplog):
        """最终仍解析失败的参数：不再静默变 {}，warn 一次带模型/工具名/截断 args。"""
        bad = '{"city": "北京"}{"city": "北京"' + ("x" * 500)
        events = [
            _chunk(content="", tool_calls=[_tc(0, "tc1", "get_weather", bad)]),
            _chunk(content=None, tool_calls=None, finish_reason="tool_calls"),
            _FakeChoiceLessChunk(usage=_FakeUsage()),
        ]
        with caplog.at_level(logging.WARNING, logger="ethan.providers.openai_compat"):
            chunks = _ProviderHarness.collect(_ProviderHarness.make(events, model="m-test"))
        warns = [r for r in caplog.records if "tool arguments JSON parse failed" in r.getMessage()]
        assert len(warns) == 1, f"同一工具同一串只应 warn 一次，实际 {len(warns)}"
        msg = warns[0].getMessage()
        assert "m-test" in msg and "get_weather" in msg
        assert len(msg) < 500, "args_raw 应被截断（前 200 字符）"
        assert chunks[-1].is_final is True
        assert chunks[-1].tool_calls[0].arguments == {}
