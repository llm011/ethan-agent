"""Offline progress-card lifecycle, isolation, security and transport tests."""
import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from ethan.interface.channels.lark import progress
from ethan.interface.channels.lark.progress import ProgressCard
from ethan.providers.base import ToolEvent


@pytest.fixture
def transport(monkeypatch):
    send = AsyncMock(return_value="om_progress")
    edit = AsyncMock(return_value=True)
    monkeypatch.setattr(progress, "_send_interactive_card", send)
    monkeypatch.setattr(progress, "_edit_interactive_card", edit)
    return send, edit


def event(name="shell", state="start", id="a", **kwargs):
    return ToolEvent(name, kwargs.pop("args_summary", ""), state, tool_call_id=id, **kwargs)


def serialized(card):
    return json.dumps(card, ensure_ascii=False)


def panels(card):
    return [e for e in card["body"]["elements"] if e["tag"] == "collapsible_panel"]


def run(coro):
    return asyncio.run(coro)


def test_start_immediate_and_parallel_id_pairing(transport):
    async def check():
        p = ProgressCard("chat", "reply", "session")
        await p.start()
        assert transport[0].await_count == 1
        assert transport[0].call_args.args[0] == "chat"
        assert transport[0].call_args.args[2] == "reply"
        await p.start()
        await asyncio.gather(
            p.tool_event(event(id="one", args_summary="one")),
            p.tool_event(event(id="two", args_summary="two")),
            p.tool_event(event(name="search", id="three")),
        )
        await p.tool_event(event(id="two", state="done", result_preview="second result"))
        assert p._calls["one"].state == "running"
        assert p._calls["three"].state == "running"
        assert p._calls["two"].result == "second result"
        card = p._card()
        assert "另外 1 并行" in serialized(card)
        assert all(panel["expanded"] is False for panel in panels(card))
        for panel in panels(card):
            assert panel["header"]["icon"]["token"] == "right_outlined"
            assert panel["header"]["icon_position"] == "right"
            assert panel["header"]["icon_expanded_angle"] == 90
            assert "点击展开/收起" not in panel["header"]["title"]["content"]
            assert "border" not in panel
        assert "总耗时" in card["body"]["elements"][-1]["content"]
        await p.tool_event(event(id="two"))
        assert p._calls["two"].state == "done"
        await p.finish()
    run(check())


def test_cancelled_tool_is_terminal_and_visible(transport):
    async def check():
        p = ProgressCard("chat")
        await p.start()
        await p.tool_event(event(id="cancel-me"))
        await p.tool_event(event(id="cancel-me", state="cancelled"))
        assert p._calls["cancel-me"].state == "cancelled"
        assert "已取消" in serialized(p._card())
        await p.finish()
        assert p._calls["cancel-me"].state == "cancelled"
    run(check())


def test_cancelled_initial_send_preserves_message_for_finish(transport):
    async def check():
        entered, release = asyncio.Event(), asyncio.Event()

        async def delayed_send(*args):
            entered.set()
            await release.wait()
            return "om_after_cancel"

        transport[0].side_effect = delayed_send
        p = ProgressCard("chat")
        task = asyncio.create_task(p.start())
        await entered.wait()
        task.cancel()
        await asyncio.sleep(0)
        release.set()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert p._message_id == "om_after_cancel"
        await p.finish("cancelled")
        assert transport[1].call_args.args[0] == "om_after_cancel"
        assert "已取消" in serialized(transport[1].call_args.args[1])
        assert p._heartbeat_task is None
    run(check())


def test_no_name_fallback_for_missing_or_unknown_ids(transport):
    async def check():
        p = ProgressCard("chat")
        await p.start()
        await p.tool_event(event(id="known"))
        await p.tool_event(event(id="unknown", state="done"))
        await p.tool_event(event(id="", state="done"))
        assert p._calls["known"].state == "running"
        assert p._calls["unknown"].state == "done"
        assert len(p._calls) == 3
        await p.finish()
    run(check())


def test_redaction_and_no_markdown_injection(transport):
    async def check():
        p = ProgressCard("chat")
        await p.start()
        await p.tool_event(event(
            args_summary='curl --token=ARGSECRET <at id=all></at> [click](https://evil)',
            intent="token=INTENTSECRET ` ``` ** surprise",
        ))
        await p.tool_event(event(state="error", result_preview="Authorization: Bearer RESULTSECRET"))
        raw = serialized(p._card())
        for secret in ["ARGSECRET", "INTENTSECRET", "RESULTSECRET"]:
            assert secret not in raw
        # 原失败 code_block 迁成安全围栏后，块内 [redacted] 是纯文本，无需转义。
        # 注入检查只针对非 code 段；仍验证块存在、且原始秘密在整卡中消失。
        import re
        markdown = "\n".join(
            e["content"] for e in p._card()["body"]["elements"] if e["tag"] == "markdown"
        )
        fences = list(re.finditer(r"(?m)^(`{3,})plain\n[\s\S]*?\n\1(?=$|\n)", markdown))
        assert len(fences) == 1
        assert "Authorization: Bearer [redacted]" in fences[0][0]
        outside_code = re.sub(r"(?m)^(`{3,})plain\n[\s\S]*?\n\1(?=$|\n)", "", markdown)
        assert "[redacted]" not in outside_code
        assert "[click](https://evil)" not in outside_code
        assert "<at" not in outside_code
        assert "redacted" in raw
        assert "<at" not in raw
        assert "[click](https://evil)" not in raw
        assert "❌" in raw
        assert not panels(p._card())  # errors are visible outside collapsible panels
        await p.finish()
    run(check())


@pytest.mark.parametrize("state,expected", [
    ("done", "interrupted"), ("error", "error"),
    ("cancelled", "cancelled"), ("interrupted", "interrupted"),
])
def test_finish_closes_running_and_awaits_heartbeat(transport, state, expected):
    async def check():
        p = ProgressCard("chat")
        await p.start()
        task = p._heartbeat_task
        await p.tool_event(event())
        await p.finish(state)
        assert task.done()
        assert p._heartbeat_task is None
        assert p._calls["a"].state == expected
        assert all(c.state != "running" for c in p._calls.values())
        before = len(p._calls)
        await p.tool_event(event(id="late"))
        assert len(p._calls) == before
        await p.finish(state)
    run(check())


def test_heartbeat_edits_without_plan_reads_or_new_sends(transport, monkeypatch):
    async def check():
        monkeypatch.setattr(progress, "_HEARTBEAT_SECONDS", 0.001)
        load = Mock(side_effect=AssertionError("heartbeat must not load plans"))
        monkeypatch.setattr(progress, "_load_plan", load)
        p = ProgressCard("chat", session_id="session")
        await p.start()
        for _ in range(30):
            if transport[1].await_count:
                break
            await asyncio.sleep(0.001)
        assert transport[1].await_count >= 1
        assert transport[0].await_count == 1
        assert not load.called
        await p.finish()
        count = transport[1].await_count
        await asyncio.sleep(0.004)
        assert transport[1].await_count == count
    run(check())


def test_failed_send_disables_heartbeat_and_edits(transport):
    async def check():
        transport[0].return_value = None
        p = ProgressCard("chat")
        await p.start()
        assert p._heartbeat_task is None
        await p.tool_event(event())
        await p.finish()
        assert transport[0].await_count == 1
        assert transport[1].await_count == 0
    run(check())


def test_transport_exceptions_do_not_break_finish(transport):
    async def check():
        p = ProgressCard("chat")
        await p.start()
        transport[1].side_effect = RuntimeError("offline")
        await p.tool_event(event())
        await p.finish("cancelled")
        assert p._finished and p._heartbeat_task is None
        p2 = ProgressCard("chat")
        transport[0].side_effect = RuntimeError("offline")
        await p2.start()
        await p2.finish()
    run(check())


def test_plan_session_isolation_and_actual_statuses(transport, monkeypatch, tmp_path):
    monkeypatch.setattr("ethan.tools.builtin.plan._PLANS_DIR", tmp_path)
    (tmp_path / "default.json").write_text(json.dumps({"steps": [{"desc": "default secret"}]}))
    (tmp_path / "other.json").write_text(json.dumps({"steps": [{"desc": "other secret"}]}))
    (tmp_path / "local.json").write_text(json.dumps({"steps": [
        {"desc": "token=PLANSECRET", "status": "done"},
        {"desc": "future step", "status": "pending"},
    ]}))
    async def check():
        p = ProgressCard("chat", session_id="local")
        await p.start()
        assert not p._plan  # don't read previous-turn plans at start
        await p.tool_event(event(name="plan_read", state="error"))
        assert not p._plan
        await p.tool_event(event(name="shell", id="shell", state="done"))
        assert not p._plan
        await p.tool_event(event(name="plan_update", id="failed_plan", state="done",
                                 result_preview="plan_update 失败：当前会话还没有 plan"))
        assert not p._plan
        await p.tool_event(event(name="plan_read", id="read", state="done"))
        raw = serialized(p._card())
        assert "计划完成 1/2" in raw and "pending 1" in raw
        assert "当前步骤" not in raw
        assert all(secret not in raw for secret in ["PLANSECRET", "default secret", "other secret"])
        (tmp_path / "local.json").write_text(json.dumps({"steps": [
            {"desc": "real current", "status": "in_progress"},
        ]}))
        await p.tool_event(event(name="plan_update", id="update", state="done"))
        assert "当前步骤：real current" in serialized(p._card())
        no_session = ProgressCard("chat")
        await no_session.start()
        await no_session.tool_event(event(name="plan_read", state="done"))
        assert not no_session._plan
        await no_session.finish()
        await p.finish()
    run(check())


def test_monotonic_elapsed_and_fixed_terminal_duration(transport, monkeypatch):
    clock = [10.0]
    monkeypatch.setattr(progress.time, "monotonic", lambda: clock[0])
    async def check():
        p = ProgressCard("chat")
        await p.start()
        clock[0] = 25
        assert "总耗时 15s" in serialized(p._card())
        await p.finish()
        clock[0] = 100
        assert "总耗时 15s" in serialized(p._card())
    run(check())


def test_bounds_recent_success_running_errors_and_plan(transport):
    async def check():
        p = ProgressCard("chat")
        await p.start()
        for i in range(65):
            await p.tool_event(event(id=f"ok{i}", args_summary="x" * 5000, intent="i" * 5000))
            await p.tool_event(event(id=f"ok{i}", state="done", result_preview=f"recent{i} " + "r" * 5000))
        for i in range(15):
            await p.tool_event(event(id=f"running{i}"))
        for i in range(12):
            await p.tool_event(event(id=f"error{i}", state="error"))
        p._plan = [{"desc": "p" * 360, "status": "pending"} for _ in range(100)]
        card = p._card()
        raw = serialized(card)
        assert "省略 35 个成功项" in raw
        assert "省略 7 个运行项" in raw
        assert "省略 4 个失败" in raw
        assert "省略 70 个计划步骤" in raw
        assert "recent64" in raw and "recent0 " not in raw
        def count(value):
            if isinstance(value, dict):
                return int("tag" in value) + sum(count(v) for v in value.values())
            if isinstance(value, list):
                return sum(count(v) for v in value)
            return 0
        assert count(card) <= 200
        assert len(raw) < 100_000
        for call in p._calls.values():
            call.args = call.intent = call.result = "<" * 360
        hostile = p._card()
        assert len(serialized(hostile)) < 100_000
        def texts(value):
            if isinstance(value, dict):
                if value.get("tag") == "markdown":
                    yield value["content"]
                for child in value.values():
                    yield from texts(child)
            elif isinstance(value, list):
                for child in value:
                    yield from texts(child)
        assert all(len(text) <= 901 for text in texts(hostile))
        await p.finish()
    run(check())


def test_patch_helper_uses_raw_card_and_returns_failure(monkeypatch):
    from ethan.interface.channels.lark import send
    patch = Mock(return_value=SimpleNamespace(success=lambda: True))
    client = SimpleNamespace(im=SimpleNamespace(v1=SimpleNamespace(message=SimpleNamespace(patch=patch))))
    monkeypatch.setattr(send, "_lark_client", lambda: client)
    async def check():
        card = {"schema": "2.0", "body": {"elements": []}}
        assert await send._edit_interactive_card("message", card)
        request = patch.call_args.args[0]
        assert request.message_id == "message"
        assert json.loads(request.request_body.content) == card
        patch.side_effect = RuntimeError("failed")
        assert not await send._edit_interactive_card("message", card)
        monkeypatch.setattr(send, "_lark_client", lambda: None)
        assert not await send._edit_interactive_card("message", card)
        assert not await send._edit_interactive_card("", card)
    run(check())
