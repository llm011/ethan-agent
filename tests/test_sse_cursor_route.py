"""Reconnect endpoint obeys Last-Event-ID without weakening ownership checks."""
import asyncio
import json

import pytest
from fastapi import HTTPException
from starlette.requests import Request

from ethan.core.run_manager import ChatRun, RunManager
from ethan.interface.routers.chat import reconnect_stream


def _request(last_event_id: str | None = None) -> Request:
    headers = []
    if last_event_id is not None:
        headers.append((b"last-event-id", last_event_id.encode()))
    return Request({"type": "http", "method": "GET", "path": "/stream", "headers": headers})


def _body_text(body) -> str:
    async def collect():
        return "".join([chunk async for chunk in body])
    import asyncio
    return asyncio.run(collect())


@pytest.mark.parametrize(
    ("header", "expected"),
    [(None, ["one", "two"]), ("1", ["two"]), ("2", []), ("99", []), ("bad", ["one", "two"]), ("-1", ["one", "two"])],
)
def test_reconnect_stream_applies_cursor(monkeypatch, header, expected):
    manager = RunManager()
    monkeypatch.setattr(RunManager, "_instance", manager)
    run = ChatRun("cursor", user_id="owner")
    run.emit({"content": "one"})
    run.emit({"content": "two"})
    run.finish()
    manager._runs["cursor"] = run

    response = asyncio.run(reconnect_stream("cursor", _request(header), user_id="owner", run_id=run.run_id))
    events = [json.loads(part.split("data: ", 1)[1]) for part in _body_text(response.body_iterator).split("\n\n") if "data: " in part]
    assert [event["content"] for event in events] == expected


def test_reconnect_stream_hides_other_users_active_run(monkeypatch):
    manager = RunManager()
    monkeypatch.setattr(RunManager, "_instance", manager)
    run = ChatRun("private", user_id="owner")
    run.emit({"content": "secret"})
    run.finish()
    manager._runs["private"] = run
    import asyncio
    response = asyncio.run(reconnect_stream("private", _request(), user_id="other"))
    assert response.status_code == 204


def test_reconnect_stream_rejects_cursor_from_replaced_run(monkeypatch):
    manager = RunManager()
    monkeypatch.setattr(RunManager, "_instance", manager)
    old_run = ChatRun("cursor", user_id="owner")
    old_run.emit({"content": "old"})
    old_run.finish()
    manager._runs["cursor"] = old_run
    new_run = ChatRun("cursor", user_id="owner")
    new_run.emit({"content": "new"})
    new_run.finish()
    manager._runs["cursor"] = new_run

    import asyncio
    response = asyncio.run(reconnect_stream(
        "cursor", _request("1"), user_id="owner", run_id=old_run.run_id,
    ))
    assert response.status_code == 409
    response = asyncio.run(reconnect_stream(
        "cursor", _request(), user_id="owner", run_id=new_run.run_id,
    ))
    assert response.status_code == 200
    events = [json.loads(part.split("data: ", 1)[1]) for part in _body_text(response.body_iterator).split("\n\n") if "data: " in part]
    assert [event["content"] for event in events] == ["new"]


def test_reconnect_stream_rejects_cursor_without_run_identity(monkeypatch):
    manager = RunManager()
    monkeypatch.setattr(RunManager, "_instance", manager)
    run = ChatRun("cursor", user_id="owner")
    run.emit({"content": "old"})
    manager._runs["cursor"] = run

    with pytest.raises(HTTPException) as exc:
        asyncio.run(reconnect_stream("cursor", _request("1"), user_id="owner"))
    assert exc.value.status_code == 400
    assert "run_id" in str(exc.value.detail)
