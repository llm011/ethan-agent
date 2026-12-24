"""流式 tool_calls 累积 + 纯空白回复不当作最终答复（治本回归）。

线上两个 badcase（都已实测核实）：
1. **codex 通道（buddy-proxy/gpt-6.3-astra）工具调用被整段丢掉**
   codex 的流帧序列是：内容帧 → tool_calls（name + 空 arguments）→ 后续帧
   tool_calls（arguments 分片）→ `finish_reason="tool_calls"` 但 delta 为空
   （不重发 tool_calls）→ 独立 usage 帧（choices 为空）→ [DONE]。
   `agent_generation.StreamTransport.generate` 以前只取「最后一个 is_final 的
   chunk」的 tool_calls —— codex 的 final chunk 是空 tool_calls，于是前面已经
   累积好的调用被整段丢掉：模型每轮只吐一段文字就结束（messages 26177/26179/
   26181 全是 tool_steps=0、status=completed）。
2. **flomo 会话空回复**
   模型最后一轮 content 只有两个换行（"\n\n"）且带 2 个未执行的 shell tool_calls。
   `agent_loop` 流式分支用的是 `has_content = bool(response.content)`（不 strip），
   "\n\n" 被当成有效最终回复直接 return，tool_calls 从未被 dispatch；producer 又
   用 `collector.full`（"\n\n"）落成 status=completed 的空回复。

这个测试文件同时钉住：
- 累积（accumulation）行为：按整条流的快照对齐，不重复、不覆盖、不串；
- 收尾判定：纯空白不算内容、无工具时该走 nudge 而不是直接 return；
- 非流式路径不回归；
- 正常纯文本回复不会被误判成空而无限 nudge。
"""
from __future__ import annotations

import asyncio
from types import SimpleNamespace

from ethan.core import agent as agent_mod
from ethan.core import agent_generation
from ethan.core.agent import Agent, UsageStats
from ethan.providers.base import Message, StreamChunk, ToolCall
from ethan.tools.base import ToolResult
from ethan.tools.registry import ToolRegistry

# ── 测试装配 ───────────────────────────────────────────────────────────


class _ScriptProvider:
    """按预设「帧脚本」产出 StreamChunk；记录请求里带了什么工具。"""

    model = "script"

    def __init__(self, script):
        self.script = list(script)
        self.calls = 0
        self.seen_tools = []

    async def stream_chat(self, messages, tools=None, system=None, **kw):
        self.calls += 1
        self.seen_tools.append(tools)
        item = self.script[min(self.calls - 1, len(self.script) - 1)]
        if isinstance(item, Exception):
            raise item
        chunks = item
        for chunk in chunks:
            if chunk is None:
                continue
            yield chunk

    async def chat(self, messages, tools=None, system=None, **kw):
        self.calls += 1
        return Message(role="assistant", content="收尾正文")


def _wire_provider(monkeypatch, provider, max_iters=20):
    """构造一个足够完整的 Agent，走 run_loop（流式）真实路径。"""
    agent = Agent.__new__(Agent)
    agent._provider = provider
    agent._lite_provider = None
    agent._registry = ToolRegistry()
    agent._executor = _RecordingExecutor()
    agent.usage = UsageStats()
    agent.session_id = ""
    agent.last_matched_skills = []
    agent._skills = None
    agent._system_files = {}
    agent._mode = ""
    agent.is_owner = False
    agent._stream_score_win = {}
    agent._select_route = lambda msgs: ("full", "SYSTEM", [], max_iters)
    agent._provider_for_route = lambda route: provider
    agent._broadcast_tools = lambda ts: list(ts)
    agent._build_extended_memory = _async_value("memory")
    agent._build_all_tools_brief = lambda: "tools"
    agent._build_all_skills_brief = lambda: "skills"
    monkeypatch.setattr(agent_mod, "effective_input_budget", lambda: 10_000_000)
    return agent


class _RecordingExecutor:
    def __init__(self):
        self.calls = []

    def reset_cache(self):
        pass

    async def execute(self, calls):
        import copy

        self.calls.extend(copy.deepcopy(calls))
        return [ToolResult(tool_call_id=c.id, content="ok", is_error=False) for c in calls]


def _async_value(value):
    async def fn(*args, **kwargs):
        return value

    return fn


def _collect(agent, messages=None):
    messages = messages or [Message(role="user", content="帮我查一下北京天气")]

    async def go():
        return [ev async for ev in agent.stream_chat(messages)]

    return asyncio.run(go())


def _wire_state(provider, messages=None):
    """最小 LoopState 替身，直接测 StreamTransport.generate 的累积。"""
    messages = messages or [Message(role="user", content="帮我查一下北京天气")]
    return SimpleNamespace(
        provider=provider,
        working=list(messages),
        tools_list=[],
        image_stripped=False,
        length_trimmed=False,
        same_model_retried=False,
        empty_retried=False,
        response=None,
        generated_wire=None,
        final_chunk=None,
        finish_reason=None,
        wire_transcript=[],
        gen_ms=0,
    )


def _wire_agent_for_transport(provider):
    return SimpleNamespace(
        session_id="s_test_stream_toolcalls",
        usage=UsageStats(),
        _provider=provider,
        _get_timeout_fallback=lambda *a, **k: None,
        _parse_stream_text_tool_calls=lambda content: [],
    )


async def _drain(gen):
    return [event async for event in gen]


# ── 1. 核心复现：codex 的帧序列 ─────────────────────────────────────────


class TestCodexFrameSequence:
    """codex 通道：finish 帧 delta 为空，usage 帧 choices 为空，tool_calls 只在前面。

    2026-12-25 实测（ethan 的 OpenAICompatProvider 直连 127.0.0.1:8787 的
    gpt-6.3-astra codex 通道，带 get_weather 工具）：真实 stream_chat 只产出
    **1 个 StreamChunk**——tool_calls 已带齐（id/name/arguments 完整）、
    finish_reason="tool_calls"，但 is_final=False、usage=None，随后流就结束了
    （没有独立 usage 帧，也没有 is_final=True 的 final chunk）。
    所以旧逻辑 `calls = final.tool_calls if final else []` 里 final 是 None，
    calls 恒为 []，工具调用整段丢掉（线上 messages 26177/26179/26181 的 tool_steps=0）。
    """

    def test_single_non_final_frame_with_tool_calls_is_kept(self):
        """真实 codex 流：只有一帧 is_final=False 带 tool_calls，之后流结束。"""
        call = ToolCall(id="tc1", name="get_weather", arguments={"city": "北京"})
        provider = _ScriptProvider([
            [
                StreamChunk(content="", tool_calls=[call], is_final=False,
                            finish_reason="tool_calls"),
            ]
        ])
        agent = _wire_agent_for_transport(provider)
        state = _wire_state(provider)
        transport = agent_generation.StreamTransport()
        asyncio.run(_drain(transport.generate(agent, state, None, "SYSTEM")))

        assert state.final_chunk is None, "真实 codex 流没有 is_final chunk"
        assert state.response.is_tool_call is True, "final 为 None 时也不能丢掉累积的 tool_calls"
        assert [(c.id, c.name, c.arguments) for c in state.response.tool_calls] == [
            ("tc1", "get_weather", {"city": "北京"})
        ]

    def test_final_chunk_without_tool_calls_keeps_accumulated_calls(self):
        """finish 帧与 usage 帧都不带 tool_calls 时，response 仍应拿到前面累积的调用。"""
        call = ToolCall(id="tc1", name="get_weather", arguments={"city": "北京"})
        provider = _ScriptProvider([
            [
                StreamChunk(content="", tool_calls=[call]),
                StreamChunk(content="", tool_calls=[call], is_final=False,
                            finish_reason="tool_calls"),
                StreamChunk(content="", tool_calls=[], is_final=True,
                            usage={"input": 10, "output": 5}),
            ]
        ])
        agent = _wire_agent_for_transport(provider)
        state = _wire_state(provider)
        transport = agent_generation.StreamTransport()
        asyncio.run(_drain(transport.generate(agent, state, None, "SYSTEM")))

        assert state.response is not None
        assert state.response.is_tool_call is True, "codex 的 finish 帧不带 tool_calls 也不能丢调用"
        assert len(state.response.tool_calls) == 1
        assert state.response.tool_calls[0].name == "get_weather"
        assert state.response.tool_calls[0].arguments == {"city": "北京"}

    def test_codex_style_arguments_split_across_frames_concat(self):
        """arguments 分多帧到达：要拼起来，不是覆盖；name 只在首段有也要保留。"""
        # 帧序列：首帧 name + 空 arguments → 后续帧只带 arguments 分片 → finish 空帧
        provider = _ScriptProvider([
            [
                StreamChunk(content="", tool_calls=[
                    ToolCall(id="tc1", name="get_weather", arguments={}),
                ]),
                StreamChunk(content="", tool_calls=[
                    ToolCall(id="tc1", name="", arguments={"city": "北京"}),
                ]),
                StreamChunk(content="", tool_calls=[
                    ToolCall(id="tc1", name="", arguments={"unit": "celsius"}),
                ]),
                StreamChunk(content="", is_final=True, finish_reason="tool_calls"),
            ]
        ])
        agent = _wire_agent_for_transport(provider)
        state = _wire_state(provider)
        transport = agent_generation.StreamTransport()
        asyncio.run(_drain(transport.generate(agent, state, None, "SYSTEM")))

        assert state.response.is_tool_call is True
        calls = state.response.tool_calls
        assert len(calls) == 1, "同一个 id 的多帧分片必须合并成一条调用"
        assert calls[0].name == "get_weather", "name 只在首段出现，不能被后续空 name 覆盖"
        assert calls[0].arguments == {"city": "北京", "unit": "celsius"}

    def test_later_non_empty_argument_overrides_placeholder(self):
        """首帧给占位空值、后帧补真值：后到的非空值要覆盖，不能被先到空值占住。"""
        provider = _ScriptProvider([
            [
                StreamChunk(content="", tool_calls=[
                    ToolCall(id="tc1", name="get_weather", arguments={"city": ""}),
                ]),
                StreamChunk(content="", tool_calls=[
                    ToolCall(id="tc1", name="", arguments={"city": "北京"}),
                ]),
                StreamChunk(content="", is_final=True, finish_reason="tool_calls"),
            ]
        ])
        agent = _wire_agent_for_transport(provider)
        state = _wire_state(provider)
        transport = agent_generation.StreamTransport()
        asyncio.run(_drain(transport.generate(agent, state, None, "SYSTEM")))

        assert state.response.tool_calls[0].arguments == {"city": "北京"}

    def test_multiple_tools_interleaved_do_not_mix(self):
        """多工具并发调用（index 0/1 交错到达）不能串。"""
        provider = _ScriptProvider([
            [
                StreamChunk(content="", tool_calls=[ToolCall(id="a", name="get_weather", arguments={"city": "北京"})]),
                StreamChunk(content="", tool_calls=[ToolCall(id="b", name="get_time", arguments={"tz": "UTC"})]),
                StreamChunk(content="", tool_calls=[ToolCall(id="a", name="", arguments={"unit": "c"})]),
                StreamChunk(content="", tool_calls=[ToolCall(id="b", name="", arguments={"fmt": "iso"})]),
                StreamChunk(content="", is_final=True, finish_reason="tool_calls"),
            ]
        ])
        agent = _wire_agent_for_transport(provider)
        state = _wire_state(provider)
        transport = agent_generation.StreamTransport()
        asyncio.run(_drain(transport.generate(agent, state, None, "SYSTEM")))

        calls = {c.id: c for c in state.response.tool_calls}
        assert set(calls) == {"a", "b"}
        assert calls["a"].name == "get_weather"
        assert calls["a"].arguments == {"city": "北京", "unit": "c"}
        assert calls["b"].name == "get_time"
        assert calls["b"].arguments == {"tz": "UTC", "fmt": "iso"}

    def test_snapshot_repeated_on_finish_and_usage_is_not_duplicated(self):
        """provider 在 finish 帧/usage 帧重发同一批累计快照时，不能重复累积。"""
        call = ToolCall(id="tc1", name="get_weather", arguments={"city": "北京"})
        provider = _ScriptProvider([
            [
                StreamChunk(content="", tool_calls=[call]),
                StreamChunk(content="", tool_calls=[call], finish_reason="tool_calls"),
                StreamChunk(content="", tool_calls=[call], is_final=True, usage={"input": 1, "output": 1}),
            ]
        ])
        agent = _wire_agent_for_transport(provider)
        state = _wire_state(provider)
        transport = agent_generation.StreamTransport()
        asyncio.run(_drain(transport.generate(agent, state, None, "SYSTEM")))

        assert len(state.response.tool_calls) == 1, "累计快照重发不能变成多条调用"


# ── 2. 收尾判定：纯空白不算内容 ─────────────────────────────────────────


class TestBlankFinalReply:
    def test_whitespace_only_content_is_empty_not_final_answer(self, monkeypatch):
        """纯空白 content 且没有 tool_calls：不能当成有效最终回复直接 return。

        用 nudge 的常规兜底：第一次 generate 返回 "\n\n"，loop 应触发 nudge，
        第二轮给出真正答复（而不是把第一次的 "\n\n" 当最终回复）。
        """
        provider = _ScriptProvider([
            [
                StreamChunk(content="\n\n"),
                StreamChunk(content="", is_final=True, usage={"input": 3, "output": 1}),
            ],
            [
                StreamChunk(content="这是重试后的正常回答"),
                StreamChunk(content="", is_final=True, usage={"input": 3, "output": 2}),
            ],
        ])
        agent = _wire_provider(monkeypatch, provider)
        events = _collect(agent)

        text = "".join(e for e in events if isinstance(e, str))
        assert "这是重试后的正常回答" in text, "空白回复应触发 nudge 重试并拿到真回复"
        assert provider.calls >= 2, "空白回复不能直接当最终答复 return"

    def test_whitespace_with_tool_calls_is_dispatched_not_dropped(self, monkeypatch):
        """flomo 现场：content="\\n\\n" 但带 2 个 tool_calls → 必须 dispatch 工具。

        修复前：`has_content` 没 strip，"\n\n" 被当有效回复直接 return，两个
        shell 调用从未执行（tool_steps=0，最后落成空回复）。
        """
        shell_a = ToolCall(id="s1", name="shell", arguments={"cmd": "rm -f /tmp/claude-0/sp-summary.txt"})
        shell_b = ToolCall(id="s2", name="shell", arguments={"cmd": "rm -f /tmp/claude-0/sp-summary-2.txt"})
        provider = _ScriptProvider([
            # 第一轮：只有换行 + 两个工具调用（codex 风格：finish 帧空 tool_calls）
            [
                StreamChunk(content="\n\n"),
                StreamChunk(content="", tool_calls=[shell_a]),
                StreamChunk(content="", tool_calls=[shell_b]),
                StreamChunk(content="", is_final=True, usage={"input": 5, "output": 3}, finish_reason="tool_calls"),
            ],
            # 第二轮：工具执行完，模型给出收尾文本
            [
                StreamChunk(content="好的，两个文件都删掉了。"),
                StreamChunk(content="", is_final=True, usage={"input": 8, "output": 4}),
            ],
        ])
        agent = _wire_provider(monkeypatch, provider)
        events = _collect(agent)

        executed = [c.id for c in agent._executor.calls]
        assert "s1" in executed and "s2" in executed, "带 tool_calls 的空白回复必须走 dispatch_tools"
        text = "".join(e for e in events if isinstance(e, str))
        assert "两个文件都删掉了" in text

    def test_whitespace_only_no_tools_does_not_emit_blank_completed(self, monkeypatch):
        """连续空白（nudge 后仍空）→ 走兜底/重试，而不是把空白当 completed 落库。"""
        provider = _ScriptProvider([
            [StreamChunk(content="\n\n"), StreamChunk(content="", is_final=True, usage={"input": 1, "output": 1})],
        ])
        agent = _wire_provider(monkeypatch, provider)
        events = _collect(agent)

        text = "".join(e for e in events if isinstance(e, str))
        assert text.strip(), "不能产出纯空白回复（flomo 空回复现场）"
        # 模型反复给空白 → loop 不会拿 "\n\n" 当最终答复，最终文案来自重试/兜底
        # （mock provider 的 chat 返回「收尾正文」，或重试仍空时的兜底文案）。
        assert "收尾正文" in text or "空回复" in text or "没有生成" in text or "未生成" in text


# ── 3. 正常纯文本回复不误伤 ──────────────────────────────────────────────


class TestNormalTextReplyUnchanged:
    def test_plain_text_reply_ends_without_extra_nudge(self, monkeypatch):
        """正常纯文本回复：一轮结束，不触发 nudge（不能误触发无限 nudge）。"""
        provider = _ScriptProvider([
            [
                StreamChunk(content="北京的天气是晴，25 度。"),
                StreamChunk(content="", is_final=True, usage={"input": 5, "output": 8}),
            ],
        ])
        agent = _wire_provider(monkeypatch, provider)
        events = _collect(agent)

        text = "".join(e for e in events if isinstance(e, str))
        assert "北京的天气是晴，25 度。" in text
        assert provider.calls == 1, "正常纯文本回复不应再触发 nudge"

    def test_text_with_leading_trailing_whitespace_still_valid(self, monkeypatch):
        """带前后空白的正常回复（如 "\\n好的\\n"）仍算有内容。"""
        provider = _ScriptProvider([
            [
                StreamChunk(content="\n好的，已处理。\n"),
                StreamChunk(content="", is_final=True, usage={"input": 5, "output": 8}),
            ],
        ])
        agent = _wire_provider(monkeypatch, provider)
        _collect(agent)
        assert provider.calls == 1


# ── 4. 非流式路径不回归 ─────────────────────────────────────────────────


class TestNonStreamPathUnchanged:
    def test_chat_transport_uses_provider_message_tool_calls_directly(self):
        """ChatTransport 直接拿 provider.chat 的 Message，行为保持不变。"""
        call = ToolCall(id="c1", name="get_weather", arguments={"city": "北京"})
        response = Message(role="assistant", content="", tool_calls=[call])
        provider = SimpleNamespace(chat=_async_value(response))

        agent = SimpleNamespace(
            session_id="s_test_nonstream",
            usage=UsageStats(),
        )
        state = _wire_state(provider)
        transport = agent_generation.ChatTransport()
        asyncio.run(_drain(transport.generate(agent, state, None, "SYSTEM")))

        assert state.response is response
        assert state.response.tool_calls == [call]
        assert state.final_chunk is None


# ── 5. 累积辅助函数单测 ──────────────────────────────────────────────────


class TestReconcileSnapshot:
    def test_signature_prefers_id(self):
        a = ToolCall(id="x", name="n", arguments={"a": 1})
        b = ToolCall(id="x", name="n", arguments={"a": 2})
        assert agent_generation._signature(a) == agent_generation._signature(b)

    def test_reconcile_is_idempotent(self):
        acc = []
        call = ToolCall(id="x", name="n", arguments={"a": 1})
        assert agent_generation._reconcile_snapshot(acc, [call]) is True
        assert agent_generation._reconcile_snapshot(acc, [call]) is False
        assert len(acc) == 1

    def test_reconcile_adds_new_calls_from_later_snapshot(self):
        """快照里后出现的新调用（上游收尾补齐）要能补进来。"""
        acc = []
        a = ToolCall(id="a", name="na", arguments={})
        b = ToolCall(id="b", name="nb", arguments={})
        agent_generation._reconcile_snapshot(acc, [a])
        agent_generation._reconcile_snapshot(acc, [a, b])
        assert [c.id for c in acc] == ["a", "b"]

    def test_reconcile_keeps_distinct_calls_without_id(self):
        """无 id 时按 name+arguments 区分，不同调用的调用不能被误合并。"""
        acc = []
        a = ToolCall(id="", name="get_weather", arguments={"city": "北京"})
        b = ToolCall(id="", name="get_weather", arguments={"city": "上海"})
        agent_generation._reconcile_snapshot(acc, [a, b])
        assert len(acc) == 2


# ── 6. 端到端：run_loop 进入 dispatch_tools ─────────────────────────────


class TestLoopDispatchesAccumulatedTools:
    def test_loop_dispatches_codex_tool_calls_and_finishes(self, monkeypatch):
        call = ToolCall(id="tc1", name="get_weather", arguments={"city": "北京"})
        provider = _ScriptProvider([
            # 第一轮：codex 风格帧序列（finish 帧不带 tool_calls）
            [
                StreamChunk(content="", tool_calls=[call]),
                StreamChunk(content="", tool_calls=[call], finish_reason="tool_calls"),
                StreamChunk(content="", is_final=True, usage={"input": 10, "output": 5}),
            ],
            # 第二轮：收尾
            [
                StreamChunk(content="北京今天晴，25 度。"),
                StreamChunk(content="", is_final=True, usage={"input": 12, "output": 6}),
            ],
        ])
        agent = _wire_provider(monkeypatch, provider)
        events = _collect(agent)

        executed = [c.id for c in agent._executor.calls]
        assert "tc1" in executed, "loop 必须进入 dispatch_tools 执行工具而不是提前 return"
        text = "".join(e for e in events if isinstance(e, str))
        assert "北京今天晴，25 度。" in text


# ── 7. provider 层语义：chunk.tool_calls 是「累计快照」而非增量 ─────────


class TestProviderChunkToolCallsSemantics:
    """钉住 openai_compat.stream_chat 的真实语义，避免以后改错累积方向。

    关键结论（改动依据）：`StreamChunk.tool_calls` 是**当前整条流的累计快照**——
    provider 在 finish 帧与独立 usage 帧重发同一批 ToolCall 对象，而不是逐帧
    增量。所以 agent_generation 侧必须按快照对齐去重（幂等），不能当增量拼接，
    否则每帧重复追加 → 一条调用变多条。
    """

    @staticmethod
    def _chunk(content=None, tool_calls=None, finish_reason=None, usage=None):
        from types import SimpleNamespace

        delta = SimpleNamespace(
            content=content, tool_calls=tool_calls, reasoning_content=None, model_extra={},
        )
        choice = SimpleNamespace(delta=delta, finish_reason=finish_reason)
        return SimpleNamespace(choices=[choice], usage=usage)

    @staticmethod
    def _tc(index, tool_id=None, name=None, arguments=None):
        from types import SimpleNamespace

        fn = SimpleNamespace(name=name, arguments=arguments)
        return SimpleNamespace(index=index, id=tool_id, function=fn)

    @staticmethod
    def _make_provider(events):
        from unittest.mock import AsyncMock, MagicMock

        from ethan.core.config import ProviderConfig
        from ethan.providers.openai_compat import OpenAICompatProvider

        cfg = ProviderConfig(api_key="test-key", base_url="https://relay.test/v1")
        p = OpenAICompatProvider(cfg, "test-model")
        client = MagicMock()
        stream = _FakeEventStream(events)
        client.chat.completions.create = AsyncMock(return_value=stream)
        p._client = client
        return p

    @staticmethod
    def _collect(provider):
        async def run():
            out = []
            async for c in provider.stream_chat([Message(role="user", content="hi")]):
                out.append(c)
            return out

        return asyncio.run(run())

    def test_codex_frame_sequence_yields_accumulated_snapshot_on_finish_frame(self):
        """codex 帧：tool_calls 增量在普通帧 → finish 帧空 delta → usage 帧 choices 为空。

        provider 在 finish 帧 yield 的 chunk.tool_calls 是完整的累计快照（含 name
        和已拼好的 arguments），即使上游 finish 帧的 delta 里没有 tool_calls。
        """
        events = [
            self._chunk(content="", tool_calls=[self._tc(0, "tc1", "get_weather", "")]),
            self._chunk(content="", tool_calls=[self._tc(0, None, None, '{"city": "北京"}')]),
            self._chunk(content=None, tool_calls=None, finish_reason="tool_calls"),
            # 独立 usage 帧：choices 为空
            _FakeChoiceLessChunk(usage=_FakeUsage()),
        ]
        provider = self._make_provider(events)
        chunks = self._collect(provider)

        tool_chunks = [c for c in chunks if c.tool_calls]
        assert tool_chunks, "应该至少有一个带 tool_calls 的 chunk"
        # finish 帧的 chunk 带完整快照（name + arguments 已拼好）
        assert any(
            c.tool_calls and c.tool_calls[0].name == "get_weather"
            and c.tool_calls[0].arguments == {"city": "北京"}
            for c in tool_chunks
        ), "provider 应在 finish 帧输出累计快照（这是 agent_generation 侧按快照对齐的依据）"
        finals = [c for c in chunks if c.is_final]
        assert finals and finals[-1].tool_calls, "usage final chunk 重发 final_tool_calls 快照"

    def test_final_chunk_carries_cumulative_snapshot_not_incremental(self):
        """连续两个 finish 帧（先 finish 后 usage）拿到的是同一份快照（同对象），不是增量。"""
        events = [
            self._chunk(content="", tool_calls=[self._tc(0, "tc1", "get_weather", "")]),
            self._chunk(content="", tool_calls=[self._tc(0, None, None, '{"city": "北京"}')]),
            self._chunk(content=None, tool_calls=None, finish_reason="tool_calls"),
            _FakeChoiceLessChunk(usage=_FakeUsage()),
        ]
        provider = self._make_provider(events)
        chunks = self._collect(provider)

        finals = [c for c in chunks if c.is_final]
        assert len(finals) == 1
        assert [(c.id, c.name, c.arguments) for c in finals[0].tool_calls] == [
            ("tc1", "get_weather", {"city": "北京"})
        ]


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
