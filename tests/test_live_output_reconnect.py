"""重连路由上的实时输出快照：归属校验仍然生效，快照只给会话所有者。"""
import asyncio
import json

import pytest
from starlette.requests import Request

from ethan.core import live_output as lo
from ethan.core.live_output import LiveOutputRegistry
from ethan.core.run_manager import ChatRun, RunManager
from ethan.interface.routers.chat import reconnect_stream


@pytest.fixture(autouse=True)
def _fresh_registry():
    lo._REGISTRY = LiveOutputRegistry()
    yield
    lo._REGISTRY = None


def _request(last_event_id: str | None = None) -> Request:
    headers = [(b"authorization", b"Bearer t")] if False else []
    if last_event_id is not None:
        headers.append((b"last-event-id", last_event_id.encode()))
    return Request({"type": "http", "method": "GET", "path": "/stream", "headers": headers})


def _events(response, run):
    """收集 SSE 输出。run 仍在进行时生成器会一直等哨兵，所以订阅后立即 finish。"""
    async def collect():
        task = asyncio.ensure_future(_drain(response.body_iterator))
        await asyncio.sleep(0.05)  # 让生成器完成 subscribe（快照在 subscribe 时生成）
        run.finish()
        return await asyncio.wait_for(task, 5)
    body = asyncio.run(collect())
    return [json.loads(p.split("data: ", 1)[1]) for p in body.split("\n\n") if "data: " in p]


async def _drain(iterator):
    return "".join([chunk async for chunk in iterator])


def _manager(monkeypatch, run):
    manager = RunManager()
    monkeypatch.setattr(RunManager, "_instance", manager)
    manager._runs[run.session_id] = run
    return manager


def test_reconnect_replays_events_then_appends_live_snapshot(monkeypatch):
    run = ChatRun("s", user_id="owner")
    run.emit({"tool": "shell", "state": "start", "id": "call-1"})
    item = lo.get_live_output_registry().open(run, "call-1", "shell")
    item.feed("installing...\n")
    lo._emit(item, item.flush(force=True))
    _manager(monkeypatch, run)

    response = asyncio.run(reconnect_stream("s", _request(), user_id="owner", run_id=run.run_id))
    events = _events(response, run)
    # 可回放的工具事件在前，实时快照在后（快照也带 tool 字段，但没有 state/event_id）
    assert [e.get("state") for e in events if e.get("tool") and "event_id" in e] == ["start"]
    assert [e.get("event_id") for e in events if e.get("tool_output_snapshot")] == [None]
    snap = [e for e in events if e.get("tool_output_snapshot")]
    assert len(snap) == 1 and snap[0]["output"] == "installing...\n"
    # 快照事件不带 event_id：不能成为重连游标
    assert "event_id" not in snap[0]


def test_reconnect_with_cursor_still_gets_snapshot(monkeypatch):
    run = ChatRun("s", user_id="owner")
    run.emit({"content": "one"})
    run.emit({"tool": "shell", "state": "start", "id": "call-1"})
    item = lo.get_live_output_registry().open(run, "call-1", "shell")
    item.feed("working\n")
    lo._emit(item, item.flush(force=True))
    _manager(monkeypatch, run)

    response = asyncio.run(reconnect_stream("s", _request("2"), user_id="owner", run_id=run.run_id))
    events = _events(response, run)
    # 游标之后没有可回放事件，但快照仍然补上
    assert [e for e in events if "event_id" in e] == []
    assert [e["output"] for e in events if e.get("tool_output_snapshot")] == ["working\n"]


def test_other_user_cannot_attach_to_live_output(monkeypatch):
    run = ChatRun("private", user_id="owner")
    item = lo.get_live_output_registry().open(run, "call-1", "shell")
    item.feed("owner only\n")
    lo._emit(item, item.flush(force=True))
    _manager(monkeypatch, run)

    response = asyncio.run(reconnect_stream("private", _request(), user_id="intruder"))
    assert response.status_code == 204


def test_cursor_from_replaced_run_is_rejected_even_with_live_output(monkeypatch):
    old = ChatRun("s", user_id="owner")
    old.emit({"tool": "shell", "state": "start", "id": "old-call"})
    lo.get_live_output_registry().open(old, "old-call", "shell")
    new = ChatRun("s", user_id="owner")
    manager = RunManager()
    monkeypatch.setattr(RunManager, "_instance", manager)
    manager._runs["s"] = new

    response = asyncio.run(reconnect_stream("s", _request("1"), user_id="owner", run_id=old.run_id))
    assert response.status_code == 409
