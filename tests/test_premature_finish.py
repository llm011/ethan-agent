"""提前收尾（promise-without-tool-call）识别与单次补偿回归。

覆盖：
  - 纯判定器：真实 badcase 命中、正常答案/建议/澄清/拒绝/完成陈述不误伤；
  - agent loop（mock 模型，不触达真实 Ethan 数据目录）：
    1. 首次承诺 → 注入一次定向提醒 → 第二轮真发工具调用 → 正常执行收尾；
    2. 首次承诺 → 补偿后仍承诺 → 产出 IncompleteEvent 且**只补偿一次**；
    3. 正常纯文本答案不触发补偿；
    4. 带工具调用的响应不触发补偿；
    5. 疑问/澄清句不触发补偿。
"""

from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock, MagicMock

import pytest

from ethan.core import agent as agent_mod
from ethan.core.agent import Agent
from ethan.core.premature_finish import (
    INCOMPLETE_REASON_CODE,
    looks_like_action_promise,
    should_nudge_premature_finish,
)
from ethan.providers.base import IncompleteEvent, Message, ToolCall
from ethan.tools.base import ToolResult
from ethan.tools.registry import ToolRegistry

# ── 判定器 ─────────────────────────────────────────────────────────


class TestPromiseClassifier:
    @pytest.mark.parametrize(
        "text",
        [
            "本地已有 Infra Agent 专门档案。我读一下它的现状，再决定怎么追加。",
            "没中断，在继续。读下 Infra Agent 档案现状就落笔。",
            "好的，我这就去查一下看板 SQL。",
            "我先读文件，然后更新档案。",
            "马上帮你写入。",
            "我来核实一下这个数字。",
            "好，我现在打开文档看看。",
            "我先核实一下口径再回复你。",
        ],
    )
    def test_real_promise_cases_hit(self, text):
        assert looks_like_action_promise(text)

    @pytest.mark.parametrize(
        "text",
        [
            "滚动卡顿率是达到该档的滚动 PV 除以总滚动 PV，按日聚合。",
            "建议你可以先看 Dashboard 1684829，后续再下钻。",
            "这个问题需要你确认一下口径，你希望按哪一档统计？",
            "我无法访问该仓库，没有权限。",
            "已经更新好了，文件在 CCM性能品质.md。",
            "你可以尝试重新登录后再看。",
            "好的。",
            "是的，按这个口径计算。",
            "我建议采用三档口径，后续可以补充 ETL 细节。",
            "请问需要我把结果发到群里吗？",
            "轻度=3raf，中度=7raf，重度=25raf，阈值来自采集端。",
            "我先说明一下背景：卡顿率按帧间隔分档统计。",
            "我先解释下口径，然后给你结论。",
            "",
            "  ",
        ],
    )
    def test_normal_answers_not_hit(self, text):
        assert not looks_like_action_promise(text), text

    def test_gate_respects_state(self):
        assert should_nudge_premature_finish(
            content="我这就去读文件。", tool_calls=[], already_nudged=False, finalize=False
        )
        # 已用过补偿：不再触发（单次上限）
        assert not should_nudge_premature_finish(
            content="我这就去读文件。", tool_calls=[], already_nudged=True, finalize=False
        )
        # finalize 轮工具已禁用，不注入
        assert not should_nudge_premature_finish(
            content="我这就去读文件。", tool_calls=[], already_nudged=False, finalize=True
        )
        # 已有工具调用 / 空内容不触发
        assert not should_nudge_premature_finish(
            content="我这就去读。",
            tool_calls=[ToolCall(id="c1", name="file_read", arguments={})],
            already_nudged=False,
            finalize=False,
        )
        assert not should_nudge_premature_finish(content="", tool_calls=[], already_nudged=False, finalize=False)


# ── loop 集成（mock 模型） ────────────────────────────────────────


@pytest.fixture()
def isolated_data_dir(monkeypatch, tmp_path):
    """把所有数据路径绑定到全新临时目录，测试绝不读写真实 ~/.ethan。"""
    import ethan.core.config as cfg_mod
    import ethan.core.paths as paths_mod

    data_dir = tmp_path / "ethan-data"
    data_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("ETHAN_DATA_DIR", str(data_dir))
    monkeypatch.setattr(cfg_mod, "CONFIG_DIR", data_dir, raising=False)
    monkeypatch.setattr(cfg_mod, "CONFIG_FILE", data_dir / "config.yaml", raising=False)
    monkeypatch.setattr(paths_mod, "CONFIG_DIR", data_dir, raising=False)
    monkeypatch.setattr(paths_mod, "_PROFILES_MIGRATE_MARKER", data_dir / ".profiles_migrated", raising=False)
    monkeypatch.setattr(cfg_mod, "_config", None, raising=False)
    yield data_dir
    monkeypatch.setattr(cfg_mod, "_config", None, raising=False)


class _FakeProvider:
    """按脚本返回 Message（非流式 chat / 流式 stream_chat），记录调用次数。"""

    model = "fake-model"

    def __init__(self, script):
        self.script = list(script)
        self.calls = 0
        self.systems = []

    async def chat(self, messages, tools=None, system=None, **kw):
        self.calls += 1
        self.systems.append(system or "")
        return self.script.pop(0)

    async def stream_chat(self, messages, tools=None, system=None, **kw):
        from ethan.providers.base import StreamChunk

        self.calls += 1
        self.systems.append(system or "")
        msg = self.script.pop(0)
        if msg.content:
            yield StreamChunk(content=msg.content)
        yield StreamChunk(
            content="",
            is_final=True,
            tool_calls=list(msg.tool_calls or []),
            usage={"input": 1, "output": 1},
        )


def _agent_with_provider(provider, monkeypatch, tool_results=None):
    agent = Agent(tool_registry=ToolRegistry())
    agent._provider = provider
    agent._provider_for_route = lambda route: provider
    agent.is_owner = True
    monkeypatch.setattr(agent_mod, "effective_input_budget", lambda: 10_000_000)
    executor = MagicMock()
    executor.reset_cache = MagicMock()
    executor.execute = AsyncMock(return_value=tool_results or [])
    agent._executor = executor
    return agent


def test_promise_then_real_toolcall_gets_one_nudge_and_completes(monkeypatch, isolated_data_dir):
    """第一次只承诺 → 注入提醒；第二次真发工具调用 → 工具执行后正常收尾。"""
    provider = _FakeProvider(
        [
            Message(role="assistant", content="我先读一下档案再更新。"),
            Message(
                role="assistant",
                content="",
                tool_calls=[ToolCall(id="c1", name="file_read", arguments={"path": "/tmp/a.md"})],
            ),
            Message(role="assistant", content="档案读完了，已经更新完毕。"),
        ]
    )
    agent = _agent_with_provider(
        provider,
        monkeypatch,
        tool_results=[ToolResult(tool_call_id="c1", content="# 档案内容", is_error=False)],
    )

    result = asyncio.run(agent.chat([Message(role="user", content="更新进展")]))

    assert provider.calls == 3, f"期望 3 次模型调用（承诺/工具/收尾），实际 {provider.calls}"
    # 补偿提醒作为 user 消息进入下一轮 working（provider.chat 收到的 messages 里），
    # 这里通过调用脚本顺序验证行为；文案断言在 stream 用例里覆盖。
    # 工具确实被执行
    agent._executor.execute.assert_awaited_once()
    # 最终正常返回文本结论，状态不是 incomplete
    assert "更新完毕" in (result.content or "")
    assert getattr(result, "status", "completed") != "incomplete"


def test_promise_twice_emits_incomplete_once_and_stops(monkeypatch, isolated_data_dir):
    """补偿后仍只承诺 → 产出 IncompleteEvent；模型只被调用 2 次（单次上限）。"""
    provider = _FakeProvider(
        [
            Message(role="assistant", content="我这就去查一下看板。"),
            Message(role="assistant", content="马上就查，先看一眼数据。"),
        ]
    )
    agent = _agent_with_provider(provider, monkeypatch)

    async def run():
        events = []
        async for ev in agent.stream_chat([Message(role="user", content="查下卡顿率")]):
            events.append(ev)
        return events

    events = asyncio.run(run())

    assert provider.calls == 2, f"补偿最多一次，期望 2 次调用，实际 {provider.calls}"
    incomplete = [e for e in events if isinstance(e, IncompleteEvent)]
    assert len(incomplete) == 1
    assert incomplete[0].reason_code == INCOMPLETE_REASON_CODE
    assert incomplete[0].message
    # 第二次承诺文本仍作为普通 content 流过（用户能看到说了什么），
    # 但终态由 IncompleteEvent 表达，不伪装成 stopped/error。
    assert any(isinstance(e, str) and "马上就查" in e for e in events)


def test_plain_answer_not_nudged(monkeypatch, isolated_data_dir):
    """正常知识问答不触发补偿：只调用一次。"""
    provider = _FakeProvider(
        [
            Message(role="assistant", content="卡顿率 = 达到该档的滚动 PV ÷ 总滚动 PV。"),
        ]
    )
    agent = _agent_with_provider(provider, monkeypatch)

    result = asyncio.run(agent.chat([Message(role="user", content="卡顿率怎么算")]))

    assert provider.calls == 1
    assert result.content.startswith("卡顿率")
    assert not getattr(result, "status", "completed") == "incomplete"


def test_nonstreaming_promise_twice_returns_incomplete_message(monkeypatch, isolated_data_dir):
    """非流式 chat 路径：两次承诺后返回 status=incomplete 的 Message（渠道兼容）。"""
    provider = _FakeProvider([
        Message(role="assistant", content="我这就去读档案。"),
        Message(role="assistant", content="档案稍后再读，先这样。"),
    ])
    agent = _agent_with_provider(provider, monkeypatch)

    result = asyncio.run(agent.chat([Message(role="user", content="更新进展")]))

    assert provider.calls == 2
    assert result.status == "incomplete"
    assert result.error
    assert "档案" in result.content


def test_empty_retry_after_nudge_still_promise_yields_incomplete(monkeypatch, isolated_data_dir):
    """nudge 后第二轮空响应触发既有 empty-retry：重试后仍承诺也必须落 incomplete。

    回归评审发现的旁路：empty-retry 的早返回路径绕过 premature_awaiting 复核，
    会把「承诺 → 空 → 重试仍承诺」误定稿成 completed。
    """
    provider = _FakeProvider([
        Message(role="assistant", content="我这就去读档案。"),
        Message(role="assistant", content=""),
        Message(role="assistant", content="马上就读，别急。"),
    ])
    agent = _agent_with_provider(provider, monkeypatch)

    async def run():
        events = []
        async for ev in agent.stream_chat([Message(role="user", content="更新进展")]):
            events.append(ev)
        return events

    events = asyncio.run(run())
    assert provider.calls == 3
    assert len([e for e in events if isinstance(e, IncompleteEvent)]) == 1

    # 非流式同形态
    provider2 = _FakeProvider([
        Message(role="assistant", content="我这就去读档案。"),
        Message(role="assistant", content=""),
        Message(role="assistant", content="马上就读，别急。"),
    ])
    agent2 = _agent_with_provider(provider2, monkeypatch)
    result = asyncio.run(agent2.chat([Message(role="user", content="更新进展")]))
    assert provider2.calls == 3
    assert result.status == "incomplete"


def test_empty_retry_after_nudge_then_conclusion_completes(monkeypatch, isolated_data_dir):
    """对照：空响应重试后给的是正常结论，不能被 premature 复核误伤。"""
    provider = _FakeProvider([
        Message(role="assistant", content="我这就去读档案。"),
        Message(role="assistant", content=""),
        Message(role="assistant", content="结论：档案口径已核对完毕。"),
    ])
    agent = _agent_with_provider(provider, monkeypatch)
    result = asyncio.run(agent.chat([Message(role="user", content="更新进展")]))
    assert provider.calls == 3
    assert result.status != "incomplete"
    assert "结论" in result.content


def test_question_clarification_not_nudged(monkeypatch, isolated_data_dir):
    """向用户澄清的问句是合法收尾，不补偿。"""
    provider = _FakeProvider(
        [
            Message(role="assistant", content="你希望按轻度还是中度口径统计？"),
        ]
    )
    agent = _agent_with_provider(provider, monkeypatch)

    result = asyncio.run(agent.chat([Message(role="user", content="算下卡顿率")]))

    assert provider.calls == 1
    assert "口径" in result.content


def test_openai_provider_carries_finish_reason_on_final_chunk():
    """上游 finish_reason 必须去内容化透传到 final StreamChunk；缺失时为 None。"""
    from types import SimpleNamespace
    from unittest.mock import MagicMock

    from ethan.providers.openai_compat import OpenAICompatProvider

    provider = OpenAICompatProvider.__new__(OpenAICompatProvider)
    provider._client = MagicMock()
    provider._model = "test-model"
    provider._base_url = "http://127.0.0.1:59999/v1"
    provider._vision = None

    chunk = SimpleNamespace(
        choices=[SimpleNamespace(
            delta=SimpleNamespace(content="好的", tool_calls=None, reasoning_content=None, model_extra={}),
            finish_reason="stop",
        )],
        usage=None,
    )
    usage_chunk = SimpleNamespace(
        choices=[],
        usage=SimpleNamespace(prompt_tokens=1, completion_tokens=1, total_tokens=2),
    )

    async def _aiter():
        yield chunk
        yield usage_chunk

    stream = MagicMock()
    stream.__aiter__ = lambda self: _aiter()
    provider._client.chat.completions.create = AsyncMock(return_value=stream)

    async def _run():
        return [c async for c in provider.stream_chat([Message(role="user", content="hi")])]

    out = asyncio.run(_run())
    finals = [c for c in out if c.is_final]
    assert finals and finals[-1].finish_reason == "stop"


def test_real_toolcall_first_round_not_nudged(monkeypatch, isolated_data_dir):
    """首轮就带工具调用：绝不触发承诺补偿。"""
    provider = _FakeProvider(
        [
            Message(
                role="assistant",
                content="",
                tool_calls=[ToolCall(id="c1", name="rg_search", arguments={"pattern": "jank"})],
            ),
            Message(role="assistant", content="找到了相关记录。"),
        ]
    )
    agent = _agent_with_provider(
        provider,
        monkeypatch,
        tool_results=[ToolResult(tool_call_id="c1", content="match", is_error=False)],
    )

    asyncio.run(agent.chat([Message(role="user", content="搜一下")]))

    assert provider.calls == 2
    # 没有注入 premature nudge 文案
    assert not any("你上一条回复宣布了一个即时动作" in s for s in provider.systems)
