"""多时间段 cron：多段表达式取并集触发，单段保持原行为。"""
import asyncio
from datetime import datetime
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest
from apscheduler.jobstores.sqlalchemy import SQLAlchemyJobStore
from apscheduler.schedulers.background import BackgroundScheduler
from apscheduler.triggers.combining import OrTrigger
from apscheduler.triggers.cron import CronTrigger
from fastapi import FastAPI
from fastapi.testclient import TestClient

from ethan.interface.routers import schedule
from ethan.interface.routers.deps import verify_token
from ethan.scheduler.cron import Scheduler, split_cron_exprs
from ethan.tools.builtin.schedule import ScheduleCreateTool


def _scheduler():
    sched = object.__new__(Scheduler)
    sched._scheduler = BackgroundScheduler(timezone="UTC")
    sched._tz = ZoneInfo("UTC")
    sched._scheduler.start(paused=True)
    return sched


def _dummy_job(**kw):
    pass


def _next_fires(trigger, start, count=6):
    """从 start 之后连续取 count 个触发时间。"""
    fire = trigger.get_next_fire_time(None, start)
    result = []
    while fire and len(result) < count:
        result.append(fire.strftime("%H:%M"))
        fire = trigger.get_next_fire_time(fire, fire)
    return result


def test_split_cron_exprs():
    assert split_cron_exprs("0 9 * * *") == ["0 9 * * *"]
    assert split_cron_exprs("0 9 * * *\n*/5 * * * *") == ["0 9 * * *", "*/5 * * * *"]
    assert split_cron_exprs([" 0 9 * * * ", ""]) == ["0 9 * * *"]
    assert split_cron_exprs(None) == []
    assert split_cron_exprs("  \n ; ") == []


def test_add_cron_union_fires_in_each_window():
    sched = _scheduler()
    try:
        sched.add_cron("multi", lambda **kw: None, ["*/5 9-17 * * *", "0 19-23 * * *"])
        job = sched._scheduler.get_job("multi")
        assert isinstance(job.trigger, OrTrigger)
        assert job.kwargs["cron"] == "*/5 9-17 * * *\n0 19-23 * * *"
        assert job.kwargs["crons"] == ["*/5 9-17 * * *", "0 19-23 * * *"]
        # 09:00、09:05、09:10 按 5 分钟；18:00 不触发；19:00 起按整点
        start = datetime(2026, 3, 2, 8, 0, tzinfo=ZoneInfo("UTC"))
        fires = _next_fires(job.trigger, start, count=3)
        assert fires[:3] == ["09:00", "09:05", "09:10"]
        evening = _next_fires(job.trigger, datetime(2026, 3, 2, 17, 30, tzinfo=ZoneInfo("UTC")), count=8)
        assert evening == ["17:30", "17:35", "17:40", "17:45", "17:50", "17:55", "19:00", "20:00"]
    finally:
        sched._scheduler.shutdown(wait=False)


def test_add_cron_single_stays_cron_trigger():
    sched = _scheduler()
    try:
        sched.add_cron("single", lambda **kw: None, "0 9 * * *")
        job = sched._scheduler.get_job("single")
        assert isinstance(job.trigger, CronTrigger)
        assert job.kwargs["cron"] == "0 9 * * *"
        assert job.kwargs["crons"] == ["0 9 * * *"]
    finally:
        sched._scheduler.shutdown(wait=False)


def test_add_cron_rejects_invalid_and_empty():
    sched = _scheduler()
    try:
        with pytest.raises(ValueError):
            sched.add_cron("bad", lambda **kw: None, ["0 9 * * *", "not a cron"])
        assert sched._scheduler.get_job("bad") is None
        with pytest.raises(ValueError):
            sched.add_cron("empty", lambda **kw: None, [])
    finally:
        sched._scheduler.shutdown(wait=False)


def test_modify_cron_multi_and_keeps_end_date():
    sched = _scheduler()
    try:
        sched.add_cron("multi", lambda **kw: None, "0 9 * * *", end_date="2027-01-01")
        job = sched._scheduler.get_job("multi")
        old_end = job.trigger.end_date
        assert old_end is not None
        assert sched.modify_cron("multi", ["*/5 9-18 * * *", "0 19-23 * * *"])
        job = sched._scheduler.get_job("multi")
        assert isinstance(job.trigger, OrTrigger)
        assert job.kwargs["cron"] == "*/5 9-18 * * *\n0 19-23 * * *"
        assert job.kwargs["crons"] == ["*/5 9-18 * * *", "0 19-23 * * *"]
        assert all(child.end_date == old_end for child in job.trigger.triggers)
        # 改回单段
        assert sched.modify_cron("multi", "0 9 * * *")
        job = sched._scheduler.get_job("multi")
        assert isinstance(job.trigger, CronTrigger)
        assert job.trigger.end_date == old_end
        assert job.kwargs["cron"] == "0 9 * * *"
    finally:
        sched._scheduler.shutdown(wait=False)


def test_modify_cron_invalid_keeps_old_trigger():
    sched = _scheduler()
    try:
        sched.add_cron("keep", lambda **kw: None, "0 9 * * *")
        with pytest.raises(ValueError):
            sched.modify_cron("keep", ["*/5 9-18 * * *", "bad cron"])
        job = sched._scheduler.get_job("keep")
        assert isinstance(job.trigger, CronTrigger)
        assert job.kwargs["cron"] == "0 9 * * *"
    finally:
        sched._scheduler.shutdown(wait=False)


def test_add_cron_rejects_overlapping_segments():
    sched = _scheduler()
    try:
        with pytest.raises(ValueError, match="时间段 1.*时间段 2.*重叠"):
            sched.add_cron("overlap", lambda **kw: None, ["*/5 9-18 * * *", "0 9-18 * * *"])
        assert sched._scheduler.get_job("overlap") is None
        # 星期语义边界：0 与 mon 相同；1-5 是周二~周六，与 mon-fri 有交集；不存在的日期不算重叠
        sched.add_cron("ok-weekday", lambda **kw: None, ["0 9 * * mon", "0 9 * * tue"])
        sched.add_cron("ok-last", lambda **kw: None, ["0 9 last 2 *", "0 9 1 3 *"])
        sched.add_cron("ok-empty-day", lambda **kw: None, ["0 0 31 2 *", "0 0 1 1 *"])
        with pytest.raises(ValueError):
            sched.add_cron("overlap-last", lambda **kw: None, ["0 9 last 2 *", "0 9 29 2 *"])
        with pytest.raises(ValueError):
            sched.add_cron("overlap-dow", lambda **kw: None, ["0 9 * * 0", "0 9 * * mon"])
        with pytest.raises(ValueError):
            sched.add_cron("overlap-15", lambda **kw: None, ["0 9 * * 1-5", "0 9 * * mon-fri"])
        assert sched._scheduler.get_job("overlap-15") is None
    finally:
        sched._scheduler.shutdown(wait=False)


def test_modify_cron_rejects_overlap_keeps_old_trigger():
    sched = _scheduler()
    try:
        sched.add_cron("keep", lambda **kw: None, "0 9 * * *")
        with pytest.raises(ValueError, match="重叠"):
            sched.modify_cron("keep", ["0 9-18 * * *", "0 12 * * *"])
        job = sched._scheduler.get_job("keep")
        assert isinstance(job.trigger, CronTrigger)
        assert job.kwargs["cron"] == "0 9 * * *"
        assert job.kwargs["crons"] == ["0 9 * * *"]
    finally:
        sched._scheduler.shutdown(wait=False)


def test_migrate_or_trigger_timezone():
    sched = _scheduler()
    try:
        sched._tz = ZoneInfo("Asia/Shanghai")
        sched.add_cron("multi", lambda **kw: None, ["*/5 9-18 * * *", "0 19-23 * * *"])
        # add_cron 用当前 _tz 创建；手动改成 UTC 模拟旧任务
        utc = ZoneInfo("UTC")
        children = [
            CronTrigger.from_crontab("*/5 9-18 * * *", timezone=utc),
            CronTrigger.from_crontab("0 19-23 * * *", timezone=utc),
        ]
        sched._scheduler.reschedule_job("multi", trigger=OrTrigger(children))
        sched._migrate_job_timezones()
        job = sched._scheduler.get_job("multi")
        assert isinstance(job.trigger, OrTrigger)
        assert all(child.timezone.key == "Asia/Shanghai" for child in job.trigger.triggers)
    finally:
        sched._scheduler.shutdown(wait=False)


def test_or_trigger_persists_across_restart(tmp_path):
    """SQLAlchemyJobStore 持久化后重启：OrTrigger 与 crons kwargs 完整恢复。"""
    url = f"sqlite:///{tmp_path / 'jobs.db'}"

    sched = Scheduler.__new__(Scheduler)
    sched._scheduler = BackgroundScheduler(jobstores={"default": SQLAlchemyJobStore(url=url)}, timezone="Asia/Shanghai")
    sched._scheduler.start(paused=True)
    sched._tz = ZoneInfo("Asia/Shanghai")
    try:
        sched.add_cron("multi", _dummy_job, ["*/5 9-18 * * *", "0 19-23 * * *"])
    finally:
        sched._scheduler.shutdown(wait=False)

    restored = Scheduler.__new__(Scheduler)
    restored._scheduler = BackgroundScheduler(jobstores={"default": SQLAlchemyJobStore(url=url)}, timezone="Asia/Shanghai")
    restored._scheduler.start(paused=True)
    restored._tz = ZoneInfo("Asia/Shanghai")
    try:
        job = restored._scheduler.get_job("multi")
        assert isinstance(job.trigger, OrTrigger)
        assert len(job.trigger.triggers) == 2
        assert job.kwargs["crons"] == ["*/5 9-18 * * *", "0 19-23 * * *"]
        assert job.kwargs["cron"] == "*/5 9-18 * * *\n0 19-23 * * *"
    finally:
        restored._scheduler.shutdown(wait=False)


@pytest.fixture
def api(tmp_path, monkeypatch):
    db = tmp_path / "jobs.db"
    core = BackgroundScheduler(jobstores={"default": SQLAlchemyJobStore(url=f"sqlite:///{db}")}, timezone="UTC")
    core.start(paused=True)
    sched = Scheduler.__new__(Scheduler)
    sched._scheduler = core
    sched._tz = ZoneInfo("UTC")
    monkeypatch.setattr(schedule, "get_scheduler", lambda: sched)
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
        yield client, sched
    if core.running:
        core.shutdown()


def test_api_multi_cron_create_list_patch(api):
    client, sched = api
    body = {
        "job_id": "multi", "title": "多时段", "prompt": "p",
        "cron": "", "crons": ["*/5 9-18 * * *", "0 19-23 * * *"], "session_id": "",
    }
    assert client.post("/schedule", json=body).status_code == 200
    job = sched._scheduler.get_job("multi")
    assert isinstance(job.trigger, OrTrigger)
    listed = {j["id"]: j for j in client.get("/schedule").json()["jobs"]}["multi"]
    assert listed["crons"] == ["*/5 9-18 * * *", "0 19-23 * * *"]
    assert listed["cron"] == "*/5 9-18 * * *\n0 19-23 * * *"
    assert listed["trigger"].startswith("or[")

    # 旧的 cron 字段也能传换行多段
    body2 = {**body, "job_id": "multi-old", "crons": None, "cron": "*/5 9-18 * * *\n0 19-23 * * *"}
    assert client.post("/schedule", json=body2).status_code == 200
    assert isinstance(sched._scheduler.get_job("multi-old").trigger, OrTrigger)

    # PATCH crons 更新为另一组多段
    assert client.patch("/schedule/multi", json={"crons": ["0 8 * * 1-5"]}).status_code == 200
    job = sched._scheduler.get_job("multi")
    assert isinstance(job.trigger, CronTrigger)
    assert job.kwargs["crons"] == ["0 8 * * 1-5"]

    # 非法 cron 返回 400，旧 trigger 保持不变
    assert client.patch("/schedule/multi", json={"crons": ["0 8 * * *", "bad"]}).status_code == 400
    assert isinstance(sched._scheduler.get_job("multi").trigger, CronTrigger)
    assert client.post("/schedule", json={**body, "job_id": "bad", "crons": ["bad"]}).status_code == 400
    assert client.patch("/schedule/multi", json={"crons": []}).status_code == 400

    # 重叠时间段：POST 返回 400 且不创建 job；PATCH 返回 400 且保留原 trigger
    overlap_body = {**body, "job_id": "overlap", "crons": ["*/5 9-18 * * *", "0 10 * * *"]}
    res = client.post("/schedule", json=overlap_body)
    assert res.status_code == 400
    assert "重叠" in res.json()["detail"]
    assert sched._scheduler.get_job("overlap") is None
    res = client.patch("/schedule/multi", json={"crons": ["0 8 * * *", "0 8 * * mon"]})
    assert res.status_code == 400
    assert "重叠" in res.json()["detail"]
    job = sched._scheduler.get_job("multi")
    assert isinstance(job.trigger, CronTrigger)
    assert job.kwargs["crons"] == ["0 8 * * 1-5"]


def test_tool_exposes_crons_and_sends_it(monkeypatch):
    assert "crons" in ScheduleCreateTool.parameters["properties"]
    sent = {}
    response = SimpleNamespace(raise_for_status=lambda: None, json=lambda: {"session_id": "allocated"})

    class Client:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            pass

        async def get(self, *args, **kwargs):
            return SimpleNamespace(raise_for_status=lambda: None, json=lambda: {"jobs": []})

        async def post(self, url, json=None, **kwargs):
            sent.update(json)
            return response

    class Store:
        async def create(self, *args, **kwargs):
            return SimpleNamespace(id="s1")

    monkeypatch.setattr("ethan.tools.builtin.schedule._http_client", lambda **kw: Client())
    monkeypatch.setattr("ethan.memory.session.get_session_store", lambda: _await(Store()))
    result = asyncio.run(ScheduleCreateTool().run(
        job_id="x", prompt="p", crons=["*/5 9-18 * * *", "0 19-23 * * *"],
    ))
    assert "Scheduled 'x' successfully" in result
    assert sent["crons"] == ["*/5 9-18 * * *", "0 19-23 * * *"]
    assert sent["cron"] == ""


def test_tool_failure_includes_api_detail(monkeypatch):
    import httpx

    def fail():
        response = httpx.Response(400, json={"detail": "时间段 1 与时间段 2 存在重叠的触发时间"})
        raise httpx.HTTPStatusError(
            "Client error '400 Bad Request'", request=httpx.Request("POST", "http://test/api/schedule"), response=response
        )

    class Client:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            pass

        async def get(self, *args, **kwargs):
            return SimpleNamespace(raise_for_status=lambda: None, json=lambda: {"jobs": []})

        async def post(self, *args, **kwargs):
            return SimpleNamespace(raise_for_status=fail)

    deleted = []

    class Store:
        async def create(self, *args, **kwargs):
            return SimpleNamespace(id="s1")

        async def load(self, session_id):
            return SimpleNamespace(messages=[])

        async def delete(self, session_id):
            deleted.append(session_id)

    monkeypatch.setattr("ethan.tools.builtin.schedule._http_client", lambda **kw: Client())
    monkeypatch.setattr("ethan.memory.session.get_session_store", lambda: _await(Store()))
    result = asyncio.run(ScheduleCreateTool().run(job_id="bad", prompt="p", crons=["0 9 * * *", "0 9 * * mon"]))
    assert "Failed to create job 'bad' via API" in result
    assert "存在重叠的触发时间" in result
    assert deleted == ["s1"]


async def _await(value):
    return value
