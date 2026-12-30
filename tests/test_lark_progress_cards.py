"""Offline progress-card lifecycle, isolation, security and transport tests."""
import asyncio
import json
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from ethan.interface.channels.lark import progress
from ethan.interface.channels.lark.progress import ProgressCard
from ethan.providers.base import ToolEvent


class FakeEntity:
    """离线 CardEntity 替身：记录局部操作，按需模拟失败。"""

    def __init__(self, *, available=True, fail_append=False, send_unknown=False):
        self.available = available
        self.fail_append = fail_append
        self.send_unknown = send_unknown
        self.message_id = None
        self.initial = None
        self.appends = []  # (target_element_id, elements)
        self.patches = []  # (element_id, partial_element)
        self.replaced = None
        self.deleted = []

    @property
    def active(self):
        return bool(self.message_id)

    async def create(self, card, chat_id, reply_to_msg_id=""):
        if not self.available:
            return None
        if self.send_unknown:
            return None  # 模拟发送结果未知：没有 message_id，但消息可能已发出
        self.initial = card
        self.message_id = "om_entity"
        return self.message_id

    async def append(self, elements, target_element_id=""):
        self.appends.append((target_element_id, elements))
        return not self.fail_append

    async def patch(self, element_id, partial_element):
        self.patches.append((element_id, partial_element))
        return True

    async def delete(self, element_id):
        self.deleted.append(element_id)
        return True

    async def replace_all(self, card):
        self.replaced = card
        return True


@pytest.fixture
def transport(monkeypatch):
    send = AsyncMock(return_value="om_progress")
    edit = AsyncMock(return_value=True)
    monkeypatch.setattr(progress, "_send_interactive_card", send)
    monkeypatch.setattr(progress, "_edit_interactive_card", edit)
    # 默认 CardKit 不可用：沿用整卡 patch 路径，保持原有断言语义。
    monkeypatch.setattr(progress, "_CardEntity", lambda: FakeEntity(available=False))
    return send, edit


@pytest.fixture
def live(monkeypatch):
    """CardKit 可用：步骤逐条追加。自带发送 mock，不与 transport fixture 叠用。"""
    entities = []

    def factory(**kwargs):
        entity = FakeEntity(**kwargs)
        entities.append(entity)
        return entity

    monkeypatch.setattr(progress, "_CardEntity", factory)
    send = AsyncMock(return_value="om_progress")
    edit = AsyncMock(return_value=True)
    monkeypatch.setattr(progress, "_send_interactive_card", send)
    monkeypatch.setattr(progress, "_edit_interactive_card", edit)
    return entities


def event(name="shell", state="start", id="a", **kwargs):
    return ToolEvent(name, kwargs.pop("args_summary", ""), state, tool_call_id=id, **kwargs)


def serialized(card):
    return json.dumps(card, ensure_ascii=False)


def panels(card):
    return [e for e in card["body"]["elements"] if e["tag"] == "collapsible_panel"]


def run(coro):
    return asyncio.run(coro)


def test_spinner_mark_cycles_frames():
    frames = [progress._spinner_mark(i * progress._SPINNER_FRAME_SECONDS) for i in range(4)]
    assert len(set(frames)) == 4
    assert progress._spinner_mark(2.0) == progress._spinner_mark(0.0)


async def settled(p):
    """等后台刷新把当前状态写完（进度更新不阻塞 Agent 主循环，断言前需等待）。

    _flush_task 只在 finish 时清空，所以这里等的是「任务跑完」，而不是它变成 None。
    """
    for _ in range(200):
        async with p._lock:
            task = p._flush_task
        if task is None or task.done():
            return
        try:
            await asyncio.wait_for(asyncio.shield(task), timeout=2)
        except asyncio.TimeoutError:
            break
    raise AssertionError("progress flush did not settle")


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
        # 并行信息并入计数行；运行中的调用由步骤列表里的蓝色 ◉ 行标出
        assert "2 个并行进行中" in serialized(card)
        assert serialized(card).count("<font color='blue'>◉</font>") == 2
        # 步骤面板默认展开（过程逐条可见）；明细面板默认收起。
        step_panel, *detail_panels = panels(card)
        assert step_panel["element_id"] == "steps" and step_panel["expanded"] is True
        assert all(panel["expanded"] is False for panel in detail_panels)
        for panel in detail_panels:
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
        # 错误明细也会在步骤面板展示（已脱敏、已转义），同时在面板外直接可见。
        step_panel, *rest = panels(p._card())
        assert step_panel["element_id"] == "steps"
        assert not rest  # errors are visible outside collapsible panels
        assert "RESULTSECRET" not in serialized(step_panel)
        assert "Authorization: Bearer" in serialized(step_panel)
        assert "redacted" in serialized(step_panel)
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
        import re
        omitted_match = re.search(r"省略 (\d+) 个成功项", raw)
        assert omitted_match and int(omitted_match.group(1)) >= 35
        assert "15 个并行进行中" in raw
        assert "省略 4 个失败" in raw
        assert "省略 70 个计划步骤" in raw
        details_panel = next(panel for panel in panels(card) if panel.get("element_id") != "steps")
        details_raw = serialized(details_panel)
        assert "recent64" in details_raw and "recent0 " not in details_raw
        def count(value):
            if isinstance(value, dict):
                return int("tag" in value) + sum(count(v) for v in value.values())
            if isinstance(value, list):
                return sum(count(v) for v in value)
            return 0
        assert count(card) <= 200
        assert len(raw.encode("utf-8")) <= 30_720
        for call in p._calls.values():
            call.args = call.intent = call.result = "<" * 360
        hostile = p._card()
        assert len(serialized(hostile).encode("utf-8")) <= 30_720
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


# ── CardKit 局部更新：步骤逐条追加 ─────────────────────────────────────────────

def test_live_steps_append_one_row_per_call(live):
    async def check():
        p = ProgressCard("chat", "reply", "session")
        await p.start()
        entity = live[0]
        assert progress._send_interactive_card.await_count == 0, "CardKit 可用时不走普通卡片发送"
        assert entity.message_id == "om_entity" and p._live
        initial = entity.initial
        ids = [e.get("element_id") for e in initial["body"]["elements"]]
        assert ids[:2] == ["head", "steps"]
        assert initial["body"]["elements"][1]["expanded"] is True
        # 还没有工具调用时，面板里只有一行占位提示
        assert [e["element_id"] for e in initial["body"]["elements"][1]["elements"]] == ["placeholder"]

        await p.tool_event(event(id="one", args_summary="first"))
        await settled(p)
        await p.tool_event(event(name="search", id="two", intent="查天气"))
        await settled(p)
        assert [len(e) for _, e in entity.appends] == [1, 1]
        assert entity.deleted == ["placeholder"], "首个步骤上屏前移除占位行"
        assert all(target == "steps" for target, _ in entity.appends)
        first, second = (e[0] for _, e in entity.appends)
        assert first["element_id"] == "s0" and second["element_id"] == "s1"
        assert "terminal" in first["content"] and "查天气" in second["content"]
        assert "color='blue'" in first["content"]  # running

        await p.tool_event(event(id="one", state="done", result_preview="ok"))
        await settled(p)
        # 完成一个调用只改它自己那一行，不追加新行
        assert len(entity.appends) == 2
        patched = [eid for eid, _ in entity.patches]
        assert "s0" in patched
        row = dict(entity.patches)[ "s0"] if False else next(pe for eid, pe in entity.patches if eid == "s0")
        assert "color='green'" in row["content"] and "✓" in row["content"]
        head = [pe for eid, pe in entity.patches if eid == "head"][-1]
        assert "次工具" not in head["content"], "总调用数只应保留在底部执行过程面板"
        assert "执行中" in head["content"]
        await p.finish()
    run(check())


def test_live_steps_fall_back_to_full_patch_on_failure(live):
    async def check():
        p = ProgressCard("chat")
        await p.start()
        entity = live[0]
        entity.fail_append = True
        await p.tool_event(event(id="one"))
        await settled(p)
        assert not p._live, "局部更新失败后必须降级"
        assert progress._edit_interactive_card.await_count == 1
        assert progress._edit_interactive_card.call_args.args[0] == "om_entity"
        patched = progress._edit_interactive_card.call_args.args[1]
        assert any(e.get("element_id") == "s0" for e in patched["body"]["elements"][1]["elements"])
        # 降级后不再尝试局部通道
        await p.tool_event(event(id="two"))
        await settled(p)
        assert progress._edit_interactive_card.await_count == 2
        assert len(entity.appends) == 1
        await p.finish()
    run(check())


def test_live_finish_patches_terminal_state(live):
    async def check():
        p = ProgressCard("chat")
        await p.start()
        entity = live[0]
        await p.tool_event(event(id="one"))
        await settled(p)  # 先让「进行中」上屏，再取消
        await p.finish("cancelled")
        assert progress._edit_interactive_card.await_count == 0, "收尾仍走局部更新，不整卡重绘"
        head = [pe for eid, pe in entity.patches if eid == "head"][-1]
        assert "已取消" in head["content"]
        row = [pe for eid, pe in entity.patches if eid == "s0"][-1]
        assert "color='grey'" in row["content"]
    run(check())


def test_live_cancelled_initial_send_preserves_message(live):
    async def check():
        entered, release = asyncio.Event(), asyncio.Event()

        async def delayed(*args, **kwargs):
            entered.set()
            await release.wait()
            return "om_after_cancel"

        entity = FakeEntity()
        entity.create = delayed
        live.append(entity)
        monkey = progress._CardEntity
        progress._CardEntity = lambda: entity
        try:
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
        finally:
            progress._CardEntity = monkey
    run(check())


def test_slow_network_does_not_block_agent_loop(live):
    """核心保证：网络再慢，tool_event 也立即返回，Agent 主循环不被进度更新拖住。"""
    async def check():
        entity = FakeEntity()
        live.append(entity)
        progress._CardEntity = lambda: entity
        gate = asyncio.Event()
        calls = 0

        async def blocked(elements, target_element_id=""):
            nonlocal calls
            calls += 1
            await gate.wait()
            return True

        entity.append = blocked
        p = ProgressCard("chat")
        await p.start()
        started = time.monotonic()
        for i in range(20):
            await p.tool_event(event(id=f"c{i}"))
        elapsed = time.monotonic() - started
        assert elapsed < 0.2, f"tool_event blocked for {elapsed:.2f}s"
        assert len(p._calls) == 20, "内存状态立即更新"
        gate.set()
        await settled(p)
        # 20 个事件被合并：刷新循环按批发送，而不是每个事件一轮网络往返
        assert calls <= 2
        await p.finish()
    run(check())


def test_flush_error_falls_back_to_full_card_without_losing_steps(live):
    """局部刷新意外出错：卡片用整卡兜底，步骤不丢，且不会反复重试打网络。"""
    async def check():
        entity = FakeEntity()
        live.append(entity)
        progress._CardEntity = lambda: entity
        p = ProgressCard("chat")
        await p.start()
        await p.tool_event(event(id="one"))
        await settled(p)

        async def broken(elements, target_element_id=""):
            raise RuntimeError("socket closed")

        entity.append = broken
        await p.tool_event(event(id="two"))
        await settled(p)
        assert not p._live, "出错后关闭局部通道"
        # 整卡 patch 用内存里的完整状态，两条步骤都在
        patched = progress._edit_interactive_card.call_args.args[1]
        rows = patched["body"]["elements"][1]["elements"]
        assert [r["element_id"] for r in rows] == ["s0", "s1"]
        # 出错后不会自己反复重试：没有新的刷新任务在跑
        assert p._flush_task is None or p._flush_task.done()
        await p.finish()
    run(check())


def test_full_card_failure_stops_quietly(live):
    """整卡兜底也失败：安静停止，不抛异常、不无限重试，后续事件仍可再触发刷新。"""
    async def check():
        p = ProgressCard("chat")
        await p.start()
        entity = live[0]

        async def broken(elements, target_element_id=""):
            raise RuntimeError("socket closed")

        entity.append = broken
        progress._edit_interactive_card.side_effect = RuntimeError("offline")
        await p.tool_event(event(id="one"))
        await settled(p)
        assert p._flush_task is None or p._flush_task.done()
        # 网络恢复后，新事件能继续刷新
        progress._edit_interactive_card.side_effect = None
        await p.tool_event(event(id="two"))
        await settled(p)
        patched = progress._edit_interactive_card.call_args.args[1]
        rows = patched["body"]["elements"][1]["elements"]
        # 整卡用的是内存里的完整状态：两条步骤都在（与是否成功上屏过无关）
        assert len(rows) == 2
        assert "terminal" in rows[0]["content"] and "terminal" in rows[1]["content"]
        await p.finish()
    run(check())


def test_finish_waits_for_terminal_state_even_if_flush_was_running(live):
    """finish 时已有刷新在跑：仍要等到终态真正写出才返回。"""
    async def check():
        gate = asyncio.Event()

        async def blocked(elements, target_element_id=""):
            await gate.wait()
            return True

        p = ProgressCard("chat")
        await p.start()
        entity = live[0]
        entity.append = blocked
        await p.tool_event(event(id="one"))  # 刷新任务卡在 append 上
        finish_task = asyncio.create_task(p.finish("cancelled"))
        await asyncio.sleep(0.01)
        assert not finish_task.done()
        gate.set()
        await asyncio.wait_for(finish_task, timeout=2)
        head = [pe for eid, pe in entity.patches if eid == "head"][-1]
        assert "已取消" in head["content"]
        assert p._flush_task is None
    run(check())


def test_ambiguous_send_never_duplicates_progress_card(live):
    """实体消息发送结果未知时不补发：宁可没有进度卡片，也不让用户看到两张。"""
    async def check():
        entity = FakeEntity(send_unknown=True)
        live.append(entity)
        progress._CardEntity = lambda: entity
        p = ProgressCard("chat")
        await p.start()
        assert p._message_id is None and not p._live
        assert progress._send_interactive_card.await_count == 0
        # 没有卡片时后续事件不应报错
        await p.tool_event(event(id="one"))
        await p.finish()
    run(check())


def test_step_overflow_is_announced_in_live_mode(live):
    """步骤超过上限：局部模式下也要有一行提示，说明还有步骤没显示。"""
    async def check():
        p = ProgressCard("chat")
        await p.start()
        entity = live[0]
        for i in range(_MAX + 5):
            await p.tool_event(event(id=f"c{i}"))
        await settled(p)
        rows = [e for batch in entity.appends for e in batch[1]]
        assert len([r for r in rows if r["element_id"] != "overflow"]) == _MAX
        overflow = [r for r in rows if r["element_id"] == "overflow"]
        assert len(overflow) == 1
        assert "另有 5 个步骤未逐条展示" in overflow[0]["content"]
        # 提示行在最后
        assert rows[-1]["element_id"] == "overflow"
        await p.finish()
    run(check())


_MAX = progress._MAX_STEP_ROWS


# ── footer 局部更新 / 折叠条箭头 / 终态整卡定稿 ──────────────────────────────

def test_footer_is_patched_on_events_and_finalized(live):
    """底部状态行不能停在初始 0s：事件时 patch footer，finish 时整卡定稿。"""
    async def check():
        p = ProgressCard("chat")
        await p.start()
        entity = live[0]
        await p.tool_event(event(id="one"))
        await p.tool_event(event(id="one", state="done", result_preview="ok"))
        await settled(p)
        footer_patches = [pe for eid, pe in entity.patches if eid == "footer"]
        assert footer_patches, "工具事件应刷新 footer"
        assert "总耗时" in footer_patches[-1]["content"]
        await p.finish("done")
        assert entity.replaced is not None, "终态应整卡定稿以同步 header 颜色"
        final_footer = next(e for e in entity.replaced["body"]["elements"] if e.get("element_id") == "footer")
        assert "本轮执行已完成" in final_footer["content"]
        assert entity.replaced["header"]["template"] == "green"
    run(check())


def test_steps_panel_has_collapse_arrow(live):
    """步骤折叠条要有右侧箭头，和参考样式的可折叠条一致。"""
    async def check():
        p = ProgressCard("chat")
        await p.start()
        panel = p._card()["body"]["elements"][1]
        assert panel["element_id"] == "steps" and panel["expanded"] is True
        header = panel["header"]
        assert header["icon"]["token"] == "right_outlined"
        assert header["icon_position"] == "right"
        assert header["icon_expanded_angle"] == 90
        assert header["title"]["content"] == "执行步骤"
    run(check())


def test_heartbeat_does_not_patch_footer_every_frame(live):
    """0.5s 转帧心跳只刷 head，不重复刷 footer，避免请求翻倍。"""
    async def check():
        p = ProgressCard("chat")
        await p.start()
        entity = live[0]
        await p.tool_event(event(id="one"))
        await settled(p)
        before = sum(1 for eid, _ in entity.patches if eid == "footer")
        # 模拟一次纯心跳刷新（没有新事件）
        async with p._lock:
            p._dirty = True
            p._schedule_flush()
        await settled(p)
        after = sum(1 for eid, _ in entity.patches if eid == "footer")
        assert after == before, "纯心跳不应 patch footer"
        await p.finish()
    run(check())


def test_step_rows_preserve_legacy_detail_and_thinking(live, monkeypatch):
    """步骤行保留旧版详细程度：thinking 行、意图+括号参数、耗时与单行 ⏎ 预览。"""
    now = [10.0]
    monkeypatch.setattr(progress.time, "monotonic", lambda: now[0])

    async def check():
        p = ProgressCard("chat", "reply", "session")
        await p.start()
        entity = live[0]

        # 思考阶段去重：连续多次 thinking 只追加一行
        await p.thinking()
        await p.thinking()
        await settled(p)
        assert len(entity.appends) == 1
        assert entity.appends[0][1][0]["content"] == "<font color='grey'>*🤔 thinking...*</font>"

        # 1) skill_read: 有 intent + args + 多行结果 -> 换行转 ⏎ + ms 耗时
        await p.tool_event(event(
            name="skill_read", id="t1", intent="读取技能文档", args_summary="name=demo",
        ))
        await settled(p)
        s1 = entity.appends[1][1][0]
        assert "**📖 skill\\_read** · *读取技能文档* \\(name=demo\\)" in s1["content"]

        now[0] = 10.774
        await p.tool_event(event(
            name="skill_read", id="t1", state="done",
            result_preview="# doc/SKILL.md\n---\nname: demo",
        ))
        await settled(p)
        s1_done = [pe for eid, pe in entity.patches if eid == s1["element_id"]][-1]["content"]
        assert "774ms" in s1_done
        assert "\\# doc/SKILL.md ⏎ --- ⏎ name: demo" in s1_done

        # 2) browser_tab: JSON 结果转义花括号/方括号，无多余未转义结构
        now[0] = 11.0
        await p.tool_event(event(
            name="browser_tab", id="t2", intent="列出标签页", args_summary="action=list",
        ))
        now[0] = 12.25
        await p.tool_event(event(
            name="browser_tab", id="t2", state="done",
            result_preview='{"tabs": [{"id": "tab_1", "url": "https://example.com"}]}',
        ))
        await settled(p)
        s2_row = next(e for _, batch in entity.appends for e in batch if "browser\\_tab" in e["content"])
        assert "**🔧 browser\\_tab** · *列出标签页* \\(action=list\\)" in s2_row["content"]
        assert "1.2s" in s2_row["content"]
        assert "\\{" in s2_row["content"] and "\\}" in s2_row["content"]

        # 3) browser_session / browser_page + 报错结果：无 intent 且无 args 时不出现多余分隔符或空括号
        now[0] = 13.0
        await p.tool_event(event(name="browser_session", id="t3"))
        now[0] = 13.15
        await p.tool_event(event(
            name="browser_session", id="t3", state="error",
            result_preview="session error\npermission denied",
        ))
        await settled(p)
        s3_row = next(e for _, batch in entity.appends for e in batch if "browser\\_session" in e["content"])
        assert "**🔧 browser\\_session**  \n" in s3_row["content"]
        assert "()" not in s3_row["content"]
        assert "color='red'" in s3_row["content"]
        assert "150ms" in s3_row["content"]
        assert "session error ⏎ permission denied" in s3_row["content"]

        await p.finish("done", answer_ready=True)

    run(check())


def test_step_row_edge_cases_and_omission(transport):
    """无参数/仅参数/仅意图/超长含特殊字符均安全渲染，不制造假 thinking 行。"""
    async def check():
        p = ProgressCard("chat")
        await p.start()
        await p.tool_event(event(name="browser_page", id="p1", args_summary="action=snapshot"))
        await p.tool_event(event(name="browser_page", id="p1", state="done", result_preview="ok"))
        await p.tool_event(event(name="shell", id="p2", intent="仅意图无参数"))
        await p.tool_event(event(
            name="shell", id="p3",
            intent="超长意图 " + "**[evil](https://example.com)** " * 10,
            args_summary="token=SECRET " + "<at id=all></at> " * 10,
        ))
        await p.tool_event(event(
            name="shell", id="p3", state="done",
            result_preview="Authorization: Bearer TOKEN123\n" + "{key: 'val'}\n" * 30,
        ))
        card = p._card()
        steps_panel = next(panel for panel in panels(card) if panel.get("element_id") == "steps")
        steps_contents = "\n".join(
            elem["content"] for elem in steps_panel["elements"] if elem.get("tag") == "markdown"
        )
        assert "thinking..." not in steps_contents
        assert "**🔧 browser\\_page** · action=snapshot" in steps_contents
        assert "**💻 terminal** · *仅意图无参数*" in steps_contents
        assert "()" not in steps_contents
        assert "SECRET" not in steps_contents
        assert "TOKEN123" not in steps_contents
        assert "<at" not in steps_contents
        assert "[evil](https://example.com)" not in steps_contents
        for elem in steps_panel["elements"]:
            if elem.get("tag") == "markdown":
                assert len(elem["content"]) <= 901
        await p.finish()

    run(check())


@pytest.mark.parametrize("case_name,intent_ch,args_ch,res_ch", [
    ("ascii_full", "i", "a", "r"),
    ("cjk_emoji_full", "测", "参", "结"),
    ("hostile_special_full", "<", "{", "&"),
])
def test_80_row_full_load_utf8_budget_and_newest_detail(transport, case_name, intent_ch, args_ch, res_ch):
    """80 行满载（3 种最坏 case）+ 30 计划 + 8 失败 + 30 明细，整卡严格 <= 30,720 bytes 且保留最新详情。"""
    async def check():
        p = ProgressCard("chat")
        await p.start()
        for i in range(72):
            await p.tool_event(event(
                name="skill_read", id=f"ok{i}",
                intent=f"意图{i} " + intent_ch * 60,
                args_summary=f"arg={i} " + args_ch * 80,
            ))
            await p.tool_event(event(
                name="skill_read", id=f"ok{i}", state="done",
                result_preview=f"res{i} " + res_ch * 120,
            ))
        for i in range(8):
            await p.tool_event(event(
                name="shell", id=f"err{i}",
                intent=f"失败{i} " + intent_ch * 60,
                args_summary=f"cmd={i} " + args_ch * 80,
            ))
            await p.tool_event(event(
                name="shell", id=f"err{i}", state="error",
                result_preview=f"err{i} " + res_ch * 180,
            ))
        p._plan = [{"desc": f"步骤{i} " + intent_ch * 20, "status": "done" if i < 20 else "pending"} for i in range(30)]
        card = p._card()
        utf8_bytes = len(serialized(card).encode("utf-8"))
        assert utf8_bytes <= 30_720, f"{case_name} exceeded 30KB: {utf8_bytes}"
        steps_panel = next(panel for panel in panels(card) if panel.get("element_id") == "steps")
        last_step_text = "\n".join(e["content"] for e in steps_panel["elements"])
        assert "err7" in last_step_text
        await p.finish()

    run(check())


def test_exact_max_steps_has_no_zero_overflow_in_live_mode(live):
    """恰好等于 _MAX_STEP_ROWS 时不应出现「另有 0 个步骤未逐条展示」。"""
    async def check():
        p = ProgressCard("chat")
        await p.start()
        entity = live[0]
        for i in range(_MAX):
            await p.tool_event(event(id=f"exact{i}"))
        await settled(p)
        rows = [e for batch in entity.appends for e in batch[1]]
        assert len(rows) == _MAX
        assert all(r.get("element_id") != "overflow" for r in rows)
        assert "另有 0 个" not in serialized(p._card())
        await p.finish()

    run(check())


def test_live_large_batch_append_splits_under_byte_budget(live):
    """单批待追加步骤超过字节预算时自动拆批，避免单次 append 触发 30KB 限制。"""
    async def check():
        p = ProgressCard("chat")
        await p.start()
        entity = live[0]
        for i in range(80):
            await p.tool_event(event(
                name="skill_read", id=f"b{i}",
                intent="意图 " + "x" * 60,
                args_summary="arg=" + "y" * 80,
            ))
            await p.tool_event(event(
                name="skill_read", id=f"b{i}", state="done",
                result_preview="结果 " + "z" * 120,
            ))
        await settled(p)
        assert len(entity.appends) >= 2
        for _, batch in entity.appends:
            assert len(json.dumps(batch, ensure_ascii=False).encode("utf-8")) <= progress._BATCH_BYTE_BUDGET
        await p.finish()

    run(check())
