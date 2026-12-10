"""Labels survive schedule CRUD, legacy jobs and SQLite restarts."""
import asyncio
from types import SimpleNamespace

import pytest
from apscheduler.jobstores.sqlalchemy import SQLAlchemyJobStore
from apscheduler.schedulers.background import BackgroundScheduler
from fastapi import FastAPI
from fastapi.testclient import TestClient

from ethan.interface.routers import schedule
from ethan.interface.routers.deps import verify_token
from ethan.scheduler.cron import Scheduler
from ethan.scheduler.tags import normalize_tags
from ethan.tools.builtin.schedule import ScheduleCreateTool, ScheduleListTool, fire_schedule_job


def test_normalization():
    assert normalize_tags(None) == []
    assert normalize_tags([" a ", "a", "", "工作", " b "]) == ["a", "工作", "b"]
    for invalid in [["x" * 33], [str(i) for i in range(11)], ["a\nb"], [3], "a"]:
        with pytest.raises(ValueError):
            normalize_tags(invalid)
    assert schedule.ScheduleCreateRequest(job_id="x", prompt="p", session_id="").tags == []
    assert schedule.SchedulePatchRequest().tags is None
    assert schedule.SchedulePatchRequest(tags=[]).tags == []


@pytest.fixture
def api(tmp_path, monkeypatch):
    db = tmp_path / "jobs.db"
    core = BackgroundScheduler(jobstores={"default": SQLAlchemyJobStore(url=f"sqlite:///{db}")}, timezone="UTC")
    core.start(paused=True)
    scheduler = Scheduler.__new__(Scheduler)
    scheduler._scheduler = core
    from zoneinfo import ZoneInfo
    scheduler._tz = ZoneInfo("UTC")
    monkeypatch.setattr(schedule, "get_scheduler", lambda: scheduler)
    from ethan.scheduler import cost
    async def get_costs(*args):
        return {}
    monkeypatch.setattr(cost, "get_costs", get_costs)
    class Store:
        async def load(self, sid):
            return None
        async def create(self, *args, **kwargs):
            return SimpleNamespace(id="execution", source="schedule", title="title", messages=[], is_scheduled=True)
        async def delete(self, sid):
            pass
    async def get_store():
        return Store()
    monkeypatch.setattr("ethan.memory.session.get_session_store", get_store)
    async def ensure(*args):
        return SimpleNamespace(id="execution")
    monkeypatch.setattr("ethan.tools.builtin.schedule_sessions.ensure_schedule_session", ensure)
    app = FastAPI()
    app.include_router(schedule.router)
    app.dependency_overrides[verify_token] = lambda: "test"
    with TestClient(app) as client:
        yield client, scheduler, db
    if core.running:
        core.shutdown()


def test_crud_persistence_and_legacy(api):
    client, scheduler, db = api
    body = {"job_id": "tagged", "title": "任务", "prompt": "p", "cron": "0 9 * * *", "session_id": "", "tags": [" b ", "a", "a", ""]}
    assert client.post("/schedule", json=body).status_code == 200
    assert scheduler._scheduler.get_job("tagged").kwargs["tags"] == ["b", "a"]
    assert client.patch("/schedule/tagged", json={"tags": [" c ", "c"], "state": "paused"}).status_code == 200
    scheduler.add_interval("legacy", fire_schedule_job, minutes=60, session_id="old", prompt="p", user_id="test")
    scheduler._scheduler.shutdown()
    core = BackgroundScheduler(jobstores={"default": SQLAlchemyJobStore(url=f"sqlite:///{db}")}, timezone="UTC")
    core.start(paused=True)
    scheduler._scheduler = core
    try:
        jobs = {job["id"]: job for job in client.get("/schedule").json()["jobs"]}
        assert jobs["tagged"]["tags"] == ["c"] and jobs["tagged"]["status"] == "paused"
        assert jobs["legacy"]["tags"] == []
        assert client.patch("/schedule/tagged", json={"title": "新名称"}).status_code == 200
        assert scheduler._scheduler.get_job("tagged").kwargs["tags"] == ["c"]
        assert client.patch("/schedule/tagged", json={"tags": []}).status_code == 200
        assert scheduler._scheduler.get_job("tagged").kwargs["tags"] == []
        assert client.patch("/schedule/missing", json={"tags": ["a"]}).status_code == 404
        for tags in [["x" * 33], [str(i) for i in range(11)], [5]]:
            assert client.post("/schedule", json={**body, "tags": tags}).status_code == 422
            assert client.patch("/schedule/tagged", json={"tags": tags}).status_code == 422
    finally:
        core.shutdown()


def test_tool_rejects_tags_before_creating_session():
    assert "Error:" in asyncio.run(ScheduleCreateTool().run("x", "p", cron="0 9 * * *", tags=["x" * 33]))
    assert "tags" in ScheduleCreateTool.parameters["properties"]


def test_tool_list_displays_all_tags(monkeypatch):
    from ethan.tools.builtin import schedule as tools
    class Response:
        def raise_for_status(self):
            pass
        def json(self):
            return {"jobs": [{"id": "x", "trigger": "daily", "tags": ["a", "b"]}]}
    class Client:
        async def __aenter__(self):
            return self
        async def __aexit__(self, *args):
            pass
        async def get(self, *args, **kwargs):
            return Response()
    monkeypatch.setattr(tools, "_http_client", Client)
    assert "tags: a, b" in asyncio.run(ScheduleListTool().run())


def test_timeline_regeneration_keeps_edited_tags(monkeypatch):
    from datetime import date

    from ethan.scheduler.timeline import service
    task = SimpleNamespace(job_id="timeline:x", message="new", source_timeline="x", source_phase="phase", scene="work", kind="recurring")
    old = SimpleNamespace(id=task.job_id, kwargs={"category": "timeline", "prompt": "old", "tags": ["edited", "second"]})
    scheduler = SimpleNamespace(_scheduler=SimpleNamespace(get_jobs=lambda: [old]))
    monkeypatch.setattr(service, "_discover_scenes", lambda: ["work"])
    monkeypatch.setattr(service, "get_timelines", lambda scene: [{"id": "x"}])
    monkeypatch.setattr(service, "load_state", lambda scene: {})
    monkeypatch.setattr(service, "save_state", lambda *args: None)
    monkeypatch.setattr(service, "resolve_anchors", lambda *args: SimpleNamespace(anchor_date=date.today()))
    monkeypatch.setattr(service, "expand_actions", lambda *args: [task])
    recorded = []
    monkeypatch.setattr(service, "_register_task", lambda scheduler, task, func, kwargs: recorded.append(kwargs))
    assert service.sync_scheduler(scheduler)["updated"] == 1
    assert recorded[0]["tags"] == ["edited", "second"]
