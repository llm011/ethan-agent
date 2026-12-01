"""SSE replay cursors: only new events, and tool-call ids stay intact."""
import asyncio
import json

import pytest

from ethan.core.run_manager import ChatRun
from ethan.interface.routers import sse as sse_module
from ethan.interface.routers.sse import _format_sse_event, _sse_from_run


def test_event_cursor_does_not_overwrite_tool_call_id():
    run = ChatRun("cursor")
    run.emit({"tool": "shell", "state": "start", "id": "call-1"})
    run.emit({"content": "hello"})
    assert run.events[0]["id"] == "call-1"
    assert [event["event_id"] for event in run.events] == [1, 2]
    assert _format_sse_event(run.events[0]).startswith("id: 1\n")
    assert json.loads(_format_sse_event(run.events[0]).split("data: ", 1)[1])["id"] == "call-1"


def test_subscribe_after_cursor_returns_only_incremental_events():
    run = ChatRun("cursor")
    for text in ("one", "two", "three"):
        run.emit({"content": text})
    queue, backlog = run.subscribe(after_event_id=1)
    try:
        assert [event["content"] for event in backlog] == ["two", "three"]
        assert queue.empty()
    finally:
        run.unsubscribe(queue)


@pytest.mark.parametrize("after", [0, 2, 99])
def test_sse_replay_formats_only_events_after_cursor(after):
    async def run_test():
        run = ChatRun("replay")
        run.emit({"content": "one"})
        run.emit({"content": "two"})
        run.finish()
        chunks = [chunk async for chunk in _sse_from_run(run, after_event_id=after)]
        events = [json.loads(chunk.split("data: ", 1)[1]) for chunk in chunks]
        assert [event["content"] for event in events] == ["one", "two"][after:]
        assert [event["event_id"] for event in events] == [1, 2][after:]
        assert run.subscribers == set()

    asyncio.run(run_test())


def test_finish_during_backlog_replay_does_not_drop_queued_events(monkeypatch):
    async def run_test():
        run = ChatRun("replay-race")
        run.emit({"content": "old"})

        original_format = sse_module._format_sse_event
        finished = False

        def format_then_finish(event):
            nonlocal finished
            if not finished:
                finished = True
                run.emit({"content": "new"})
                run.finish()
            return original_format(event)

        monkeypatch.setattr(
            "ethan.interface.routers.sse._format_sse_event", format_then_finish,
        )
        chunks = [chunk async for chunk in _sse_from_run(run)]
        events = [json.loads(chunk.split("data: ", 1)[1]) for chunk in chunks]
        assert [event["content"] for event in events] == ["old", "new"]
        assert run.subscribers == set()

    asyncio.run(run_test())
