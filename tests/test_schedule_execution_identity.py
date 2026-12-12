"""Ownership and queued-firing regressions, using isolated DBs and a real scheduler."""
import asyncio
from concurrent.futures import Future
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from apscheduler.schedulers.background import BackgroundScheduler

from ethan.core.context import ETHAN_USER_ID, get_user_id
from ethan.interface.routers import schedule as router
from ethan.memory.session import SessionStore
from ethan.scheduler.cron import Scheduler
from ethan.tools.builtin import schedule as tools
from ethan.tools.builtin.schedule_sessions import ensure_schedule_session
from tests.test_schedule_net_retry import _FakeAgent


@pytest.fixture
def scheduler(monkeypatch):
    scheduler = object.__new__(Scheduler)
    scheduler._scheduler = BackgroundScheduler(timezone="UTC")
    scheduler._tz = scheduler._scheduler.timezone
    scheduler._scheduler.start(paused=True)
    monkeypatch.setattr("ethan.scheduler.cron.get_scheduler", lambda: scheduler)
    yield scheduler
    scheduler._scheduler.shutdown(wait=False)


@pytest.mark.parametrize("failure", [False, True])
@pytest.mark.parametrize("source", ["schedule", "web"])
def test_api_uses_task_owner_and_restores_context(tmp_path, monkeypatch, scheduler, failure, source):
    async def run():
        stores = {uid: SessionStore(db_path=tmp_path / f"{uid}.db") for uid in ("admin", "bob")}
        for store in stores.values():
            await store.init()
        token = ETHAN_USER_ID.set("admin")
        async def get_store():
            return stores[get_user_id()]
        monkeypatch.setattr("ethan.memory.session.get_session_store", get_store)
        try:
            await stores["bob"].create_with_id("execution", "fake", source=source, title="私密报告")
            await stores["admin"].create_with_id("execution", "fake", source="web", title="管理员聊天")
            req = router.ScheduleCreateRequest(job_id="private", title="私密报告", prompt="执行",
                                               cron="bad" if failure else "0 0 * * *",
                                               session_id="execution", user_id="bob")
            if failure:
                from fastapi import HTTPException
                with pytest.raises(HTTPException):
                    await router.create_schedule(req, "admin")
            else:
                result = await router.create_schedule(req, "admin")
                assert (result["session_id"] == "execution") == (source == "schedule")
                assert (await stores["bob"].load(result["session_id"])).source == "schedule"
                assert scheduler._scheduler.get_job("private").kwargs["user_id"] == "bob"
            assert get_user_id() == "admin"
            admin_session = await stores["admin"].load("execution")
            assert admin_session.title == "管理员聊天" and admin_session.source == "web"
            assert (await stores["admin"].list_recent()).total == 1
            assert (await stores["bob"].list_recent()).total == (2 if not failure and source == "web" else 1)
        finally:
            ETHAN_USER_ID.reset(token)
            for store in stores.values():
                await store.close()
    asyncio.run(run())


def test_tool_returns_actual_api_session_id(tmp_path, monkeypatch):
    async def run():
        store = SessionStore(db_path=tmp_path / "sessions.db")
        await store.init()
        monkeypatch.setattr("ethan.memory.session.get_session_store", AsyncMock(return_value=store))
        response = SimpleNamespace(raise_for_status=lambda: None, json=lambda: {"session_id": "allocated-by-api"})
        client = AsyncMock()
        client.__aenter__.return_value = client
        client.post.return_value = response
        # 创建前会先查一次已有任务（相关性提示）；没有相关任务时不附加任何内容。
        client.get.return_value = SimpleNamespace(raise_for_status=lambda: None, json=lambda: {"jobs": []})
        monkeypatch.setattr(tools, "_http_client", lambda: client)
        try:
            result = await tools.ScheduleCreateTool().run(job_id="test", prompt="test", cron="0 0 * * *")
            assert "(Session: allocated-by-api)" in result
        finally:
            await store.close()
    asyncio.run(run())


@pytest.mark.parametrize("legacy", [False, True])
@pytest.mark.parametrize("threshold", [0, 1])
def test_queued_old_execution_does_not_follow_replacement(tmp_path, monkeypatch, scheduler, legacy, threshold):
    async def run():
        store = SessionStore(db_path=tmp_path / "sessions.db")
        await store.init()
        monkeypatch.setattr("ethan.memory.session.get_session_store", AsyncMock(return_value=store))
        monkeypatch.setattr("ethan.core.config.get_config", lambda: SimpleNamespace(defaults=SimpleNamespace(
            model="fake", schedule_model="", schedule_session_rotate_threshold=threshold)))
        monkeypatch.setattr("ethan.core.agent_factory.create_agent", lambda *a, **kw: _FakeAgent("ok"))
        monkeypatch.setattr("ethan.interface.routers.tasks._maybe_consolidate", AsyncMock())
        pending = []
        def dispatch(coro, loop):
            pending.append(coro)
            future = Future()
            future.set_result(None)
            return future
        monkeypatch.setattr(tools, "_server_loop", SimpleNamespace(is_running=lambda: True))
        monkeypatch.setattr(asyncio, "run_coroutine_threadsafe", dispatch)
        try:
            old = await store.create("fake", source="schedule", title="OLD")
            new = await store.create("fake", source="schedule", title="NEW")
            def register(sid, prompt):
                scheduler.add_cron("duplicate", tools.fire_schedule_job, "0 0 * * *",
                                   session_id=sid, prompt=prompt, title="task", user_id="bob")
                if legacy:
                    job = scheduler._scheduler.get_job("duplicate")
                    kwargs = dict(job.kwargs)
                    del kwargs["schedule_generation"]
                    scheduler._scheduler.modify_job("duplicate", kwargs=kwargs)
            register(old.id, "OLD PRIVATE PROMPT")
            assert scheduler.run_job_now("duplicate")
            register(new.id, "NEW PROMPT")
            await pending.pop(0)
            assert not (await store.load(new.id)).messages
            assert scheduler._scheduler.get_job("duplicate").kwargs["session_id"] == new.id
            executed = [s for s in await store.list_recent() if (await store.load(s.id)).messages]
            assert len(executed) == 1
            assert (await store.load(executed[0].id)).messages[0].content == "OLD PRIVATE PROMPT"
        finally:
            for coro in pending:
                coro.close()
            await store.close()
    asyncio.run(run())


@pytest.mark.parametrize("legacy", [False, True])
def test_same_generation_refiring_follows_rotation(tmp_path, monkeypatch, scheduler, legacy):
    async def run():
        store = SessionStore(db_path=tmp_path / "sessions.db")
        await store.init()
        try:
            old = await store.create("fake", source="schedule")
            new = await store.create("fake", source="schedule")
            scheduler.add_interval("job", tools.fire_schedule_job, minutes=10,
                                   session_id=old.id, prompt="same", user_id="bob")
            job = scheduler._scheduler.get_job("job")
            firing = dict(job.kwargs)
            if legacy:
                del firing["schedule_generation"]
                scheduler._scheduler.modify_job("job", kwargs=firing)
            scheduler.modify_kwargs("job", session_id=new.id, title="renamed")
            execution = await ensure_schedule_session(store, old.id, "fake", "old", "job", firing)
            assert execution.id == new.id
        finally:
            await store.close()
    asyncio.run(run())


def test_generation_blocks_identical_replacement_and_missing_one_shot(tmp_path, scheduler):
    async def run():
        store = SessionStore(db_path=tmp_path / "sessions.db")
        await store.init()
        try:
            old = await store.create("fake", source="schedule")
            new = await store.create("fake", source="schedule")
            for sid in (old.id, new.id):
                scheduler.add_date("once", tools.fire_schedule_job, "2099-01-01 10:00",
                                   session_id=sid, prompt="same", user_id="bob")
                if sid == old.id:
                    firing = dict(scheduler._scheduler.get_job("once").kwargs)
            assert (await ensure_schedule_session(store, old.id, "fake", "old", "once", firing)).id == old.id
            scheduler.remove("once")
            missing = await ensure_schedule_session(store, "one-shot-id", "fake", "once", "once", firing)
            assert missing.id == "one-shot-id" and missing.source == "schedule"
        finally:
            await store.close()
    asyncio.run(run())
