"""只挂 agenda router，所有 scheduler 操作 mock，不启动服务或发送消息。"""
from unittest.mock import Mock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import ethan.scheduler.agenda as scheduler
from ethan.interface.routers import agenda
from ethan.interface.routers.deps import verify_token


@pytest.fixture
def client():
    app = FastAPI()
    app.include_router(agenda.router)
    app.dependency_overrides[verify_token] = lambda: "test"
    with TestClient(app) as client:
        yield client


def stub(monkeypatch, name, result=None):
    mock = Mock(return_value=result)
    monkeypatch.setattr(scheduler, name, mock, raising=False)
    return mock


@pytest.fixture
def event():
    return {"id": "agenda:test", "title": "test", "when": "2099-01-01 09:00",
            "repeat": "none", "status": "pending", "tags": ["项目B", "项目A"],
            "notification_channels": ["desktop"]}


def test_list_includes_availability_and_defaults(client, monkeypatch, event):
    monkeypatch.setattr(agenda, "_agenda_enabled", lambda: True)
    store = Mock()
    store.list_events.return_value = [event]
    stub(monkeypatch, "get_agenda_store", store)
    stub(monkeypatch, "next_run_of", "2099-01-01T09:00:00")
    channels = {"desktop": {"available": False, "reason": "offline"},
                "lark": {"available": False, "reason": "not configured"}}
    stub(monkeypatch, "get_notification_channels", channels)
    stub(monkeypatch, "get_default_notification_channels", ["desktop"])
    data = client.get("/agenda").json()
    assert data["notification_availability"] == channels
    assert data["default_notification_channels"] == ["desktop"]
    assert data["events"][0]["tags"] == ["项目B", "项目A"]
    assert client.get("/agenda/notification-channels").json() == {"channels": channels}


def test_single_create_patch_fields(client, monkeypatch, event):
    create = stub(monkeypatch, "create_event", event)
    payload = {"title": "test", "when": event["when"], "short_title": "test",
               "tags": ["项目B", "项目A"], "notification_channels": ["desktop"]}
    assert client.post("/agenda", json=payload).json()["event"] == event
    assert create.call_args.kwargs["tags"] == payload["tags"]
    assert create.call_args.kwargs["short_title"] == "test"
    update = stub(monkeypatch, "update_event", event)
    changes = {"tags": [], "notification_channels": [], "completion": "done"}
    assert client.patch("/agenda/agenda:test", json=changes).status_code == 200
    update.assert_called_once_with("agenda:test", **changes)


def test_batch_routes_not_shadowed(client, monkeypatch, event):
    create = stub(monkeypatch, "create_events", [event])
    add = stub(monkeypatch, "add_tags", [event])
    update = stub(monkeypatch, "update_event")
    payload = {"title": "test", "when": event["when"], "tags": ["项目B"]}
    assert client.post("/agenda/batch", json={"events": [payload]}).json() == {
        "ok": True, "events": [event]}
    assert create.call_args.args[0][0]["tags"] == ["项目B"]
    assert client.patch("/agenda/batch", json={"event_ids": [event["id"]],
                                               "tags": ["项目A"]}).status_code == 200
    add.assert_called_once_with([event["id"]], ["项目A"])
    update.assert_not_called()


@pytest.mark.parametrize("events", [[], [{}], [{"title": "x", "when": "2099-01-01 09:00"}] * 101])
def test_batch_request_validation(client, monkeypatch, events):
    create = stub(monkeypatch, "create_events")
    assert client.post("/agenda/batch", json={"events": events}).status_code == 422
    create.assert_not_called()


@pytest.mark.parametrize("old_field", ["tag", "old_tag"])
def test_tag_routes(client, monkeypatch, event, old_field):
    stub(monkeypatch, "list_tags", ["项目B", "项目A"])
    rename = stub(monkeypatch, "rename_tag", [event])
    delete = stub(monkeypatch, "delete_tag", [event])
    remove = stub(monkeypatch, "remove_event")
    assert client.get("/agenda/tags").json() == {"tags": ["项目B", "项目A"]}
    assert client.patch("/agenda/tags", json={old_field: "项目B", "new_tag": "项目C"}).json()["ok"]
    rename.assert_called_once_with("项目B", "项目C")
    assert client.delete("/agenda/tags/项目B").json() == {"ok": True, "events": [event]}
    delete.assert_called_once_with("项目B")
    remove.assert_not_called()


def test_delete_tag_with_slash(client, monkeypatch, event):
    delete = stub(monkeypatch, "delete_tag", [event])
    response = client.delete("/agenda/tags/PC%2FWeb")
    assert response.status_code == 200
    delete.assert_called_once_with("PC/Web")


def test_preferences(client, monkeypatch):
    setter = stub(monkeypatch, "set_default_notification_channels", ["desktop"])
    assert client.put("/agenda/preferences", json={"notification_channels": ["desktop"]}).json() == {
        "ok": True, "default_notification_channels": ["desktop"]}
    setter.assert_called_once_with(["desktop"])


@pytest.mark.parametrize("method,path,name,payload", [
    ("post", "/agenda", "create_event", {"title": "x", "when": "bad"}),
    ("post", "/agenda/batch", "create_events", {"events": [{"title": "x", "when": "bad"}]}),
    ("patch", "/agenda/batch", "add_tags", {"event_ids": ["missing"], "tags": ["x"]}),
    ("patch", "/agenda/tags", "rename_tag", {"tag": "x", "new_tag": ""}),
    ("delete", "/agenda/tags/x", "delete_tag", None),
    ("put", "/agenda/preferences", "set_default_notification_channels", {"notification_channels": ["lark"]}),
    ("patch", "/agenda/agenda:test", "update_event", {"notification_channels": ["lark"]}),
])
def test_scheduler_errors_become_400(client, monkeypatch, method, path, name, payload):
    mock = stub(monkeypatch, name)
    mock.side_effect = scheduler.AgendaError("invalid")
    response = client.request(method, path, json=payload)
    assert response.status_code == 400
    assert response.json()["detail"] == "invalid"


def test_routes_require_auth():
    app = FastAPI()
    app.include_router(agenda.router)
    with TestClient(app) as client:
        assert client.get("/agenda/tags").status_code == 401
        assert client.post("/agenda/batch", json={"events": []}).status_code == 401
