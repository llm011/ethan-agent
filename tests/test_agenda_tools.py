"""工具参数透传及输出验证；调度与消息全部 mock。"""
from unittest.mock import Mock

import pytest

import ethan.scheduler.agenda as scheduler
from ethan.tools.builtin.agenda import AgendaAddTool, AgendaListTool, AgendaUpdateTool, _fmt


@pytest.fixture
def anyio_backend():
    return "asyncio"


@pytest.fixture
def event():
    return {"id": "agenda:test", "title": "test", "when": "2099-01-01 09:00",
            "repeat": "none", "status": "pending", "tags": ["项目B", "项目A"],
            "notification_channels": ["desktop", "lark"]}


def stub(monkeypatch, name, result=None):
    mock = Mock(return_value=result)
    monkeypatch.setattr(scheduler, name, mock, raising=False)
    return mock


def test_format_ordered_tags_and_channels(event):
    output = _fmt(event)
    assert "agenda:test" in output
    assert "项目B, 项目A" in output
    assert "desktop, lark" in output


@pytest.mark.anyio
async def test_add_single(monkeypatch, event):
    create = stub(monkeypatch, "create_event", event)
    output = await AgendaAddTool().run(title="test", when=event["when"],
                                       tags=event["tags"], notification_channels=["desktop"])
    assert "agenda:test" in output
    assert create.call_args.kwargs["tags"] == event["tags"]
    assert create.call_args.kwargs["notification_channels"] == ["desktop"]
    assert AgendaAddTool.no_compress
    assert AgendaAddTool.name == "agenda_add"


@pytest.mark.anyio
async def test_batch_uses_existing_tool(monkeypatch, event):
    create = stub(monkeypatch, "create_events", [event, {**event, "id": "agenda:second"}])
    single = stub(monkeypatch, "create_event")
    events = [{"title": "x", "when": event["when"], "tags": ["项目B"]},
              {"title": "y", "when": event["when"], "notification_channels": ["desktop"]}]
    output = await AgendaAddTool().run(events=events)
    create.assert_called_once_with(events)
    single.assert_not_called()
    assert "agenda:test" in output and "agenda:second" in output


@pytest.mark.anyio
@pytest.mark.parametrize("kwargs", [
    {}, {"title": "x"}, {"when": "2099-01-01 09:00"},
    {"events": []}, {"events": None}, {"events": [{}] * 101},
    {"events": ["invalid"]}, {"events": [{}], "title": "x"},
    {"events": [{}], "when": "x"}, {"events": [{}], "tags": []},
])
async def test_add_rejects_invalid_mode(monkeypatch, kwargs):
    batch = stub(monkeypatch, "create_events")
    single = stub(monkeypatch, "create_event")
    assert (await AgendaAddTool().run(**kwargs)).startswith("Error:")
    batch.assert_not_called()
    single.assert_not_called()


@pytest.mark.anyio
async def test_batch_atomic_error_report(monkeypatch):
    batch = stub(monkeypatch, "create_events")
    batch.side_effect = scheduler.AgendaError("invalid second event")
    assert await AgendaAddTool().run(events=[{"title": "x"}, {"title": "y"}]) == (
        "Error: invalid second event")


@pytest.mark.anyio
async def test_update_fields_and_empty_lists(monkeypatch, event):
    update = stub(monkeypatch, "update_event", event)
    output = await AgendaUpdateTool().run(event_id=event["id"], tags=[],
                                          notification_channels=[], short_title="test", completion="done")
    update.assert_called_once_with(event["id"], tags=[], notification_channels=[],
                                   short_title="test", completion="done")
    assert "agenda:test" in output
    assert AgendaUpdateTool.no_compress


@pytest.mark.anyio
@pytest.mark.parametrize("with_events", [False, True])
async def test_list_always_shows_channel_availability(monkeypatch, event, with_events):
    store = Mock()
    store.list_events.return_value = [event] if with_events else []
    stub(monkeypatch, "get_agenda_store", store)
    stub(monkeypatch, "get_default_notification_channels", ["desktop"])
    stub(monkeypatch, "get_notification_channels", {
        "desktop": {"available": False, "reason": "desktop offline"},
        "lark": {"available": False, "reason": "not configured"},
    })
    output = await AgendaListTool().run()
    assert "默认提醒渠道：desktop" in output
    assert "desktop: 不可用（desktop offline）" in output
    assert "lark: 不可用（not configured）" in output
    assert ("agenda:test" in output) == with_events
    if not with_events:
        assert "当前没有日程。" in output
