"""Regression coverage for stable classification and isolated schedule execution."""
import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from ethan.interface.routers import chat, sessions, tasks
from ethan.interface.routers import schedule as schedule_router
from ethan.interface.routers.deps import verify_token
from ethan.memory.session import SessionStore
from ethan.providers.base import Message
from ethan.tools.builtin.schedule_sessions import ensure_schedule_session


@pytest.fixture
def store(tmp_path, monkeypatch):
    store = SessionStore(db_path=tmp_path / "sessions.db")
    asyncio.run(store.init())

    async def get_store():
        return store

    for module in (sessions, chat, tasks):
        monkeypatch.setattr(module, "get_session_store", get_store)
    yield store
    asyncio.run(store.close())


@pytest.fixture
def client(store):
    app = FastAPI()
    app.include_router(sessions.router)
    app.include_router(chat.router)
    app.dependency_overrides[verify_token] = lambda: "test"
    with TestClient(app) as client:
        yield client


def seed(store):
    async def run():
        definitions = [
            ("execution", "简历评估自动处理执行", "schedule", ""),
            ("creation", "迁移定时MR巡检任务", "desktop", ""),
            ("legacy", "[定时] 旧任务", "web", ""),
            ("normal", "普通对话", "web", "legal"),
        ]
        for sid, title, source, mode in definitions:
            await store.create_with_id(sid, "fake", source=source, mode=mode, title=title)
            await store.save_message(sid, Message("user", "关键词迁移说明", images=["img"]))
            await store.save_message(sid, Message("assistant", "已创建独立任务", status="completed"))
            await store.pin_session(sid)
        # Many matching messages must not consume the search LIMIT before deduplication.
        for _ in range(20):
            await store.save_message("normal", Message("user", "关键词"))
        await store.save_message("execution", Message("assistant", "关键词执行中", status="running"))
    asyncio.run(run())


@pytest.mark.parametrize("q", [None, "关键词"])
def test_classification_paging_and_filters(client, store, q):
    seed(store)
    params = {"limit": 1, "hide_scheduled": True}
    if q:
        params["q"] = q
    pages = [client.get("/sessions", params={**params, "offset": i}).json() for i in range(2)]
    assert [p["total"] for p in pages] == [2, 2]
    assert {p["sessions"][0]["id"] for p in pages} == {"creation", "normal"}
    assert all(not p["sessions"][0]["is_scheduled"] for p in pages)
    scheduled_params = {"category": "scheduled", **({"q": q} if q else {})}
    body = client.get("/sessions", params=scheduled_params).json()
    assert body["total"] == 2
    assert {s["id"] for s in body["sessions"]} == {"execution", "legacy"}
    assert all(s["is_scheduled"] for s in body["sessions"])
    assert next(s for s in body["sessions"] if s["id"] == "execution")["source"] == "schedule"
    assert client.get("/sessions", params={**scheduled_params, "source": "schedule"}).json()["total"] == 1
    assert client.get("/sessions", params={**scheduled_params, "mode": "legal"}).json()["total"] == 0
    assert client.get("/sessions", params={**scheduled_params, "has_images": True}).json()["total"] == 2
    assert client.get("/sessions", params={**scheduled_params, "title_prefixes": "[定时]"}).json()["total"] == 1


def test_metadata_poll_and_status(client, store, monkeypatch):
    seed(store)
    monkeypatch.setattr(chat.RunManager, "instance", lambda: SimpleNamespace(
        has_active=lambda sid, user_id: sid == "execution",
        active_session_ids=lambda user_id=None: ["execution", "legacy"],
    ))
    body = client.get("/poll").json()
    assert body["active_sessions"] == ["execution"]
    # 权威全集不受 hide_scheduled / recent 切片影响
    assert body["active_sessions_all"] == ["execution", "legacy"]
    assert {s["id"] for s in body["sessions"] if s["is_scheduled"]} == {"execution", "legacy"}
    hidden = client.get("/poll", params={"hide_scheduled": True}).json()
    assert hidden["active_sessions"] == []
    assert hidden["active_sessions_all"] == ["execution", "legacy"]
    assert {s["id"] for s in hidden["sessions"]} == {"creation", "normal"}
    pinned = client.get("/sessions/pinned").json()["sessions"]
    assert {s["id"] for s in pinned if s["is_scheduled"]} == {"execution", "legacy"}
    detail = client.get("/sessions/execution").json()
    assert detail["is_scheduled"] and detail["source"] == "schedule"
    assert detail["messages"][-1]["status"] == "running"
    assert not client.get("/sessions/creation").json()["is_scheduled"]


def test_rename_and_auto_title_preserve_classification(client, store, monkeypatch):
    seed(store)
    decide = AsyncMock(return_value="模型新标题")
    monkeypatch.setattr("ethan.memory.session.decide_title", decide)
    for sid in ("execution", "legacy"):
        assert client.patch(f"/sessions/{sid}", json={"title": "自定义名称"}).status_code == 200
        assert client.get(f"/sessions/{sid}").json()["is_scheduled"]
        assert asyncio.run(tasks._maybe_regen_title(sid)) is None
        assert client.post(f"/sessions/{sid}/regen-title").json()["ok"] is False
    decide.assert_not_awaited()
    assert client.get("/sessions", params={"hide_scheduled": True}).json()["total"] == 2
    assert not client.get("/sessions/creation").json()["is_scheduled"]


def test_isolation_refiring_and_legacy(store, monkeypatch):
    seed(store)
    kwargs = {"session_id": "creation", "prompt": "执行任务", "job_id": "job"}
    job = SimpleNamespace(kwargs=kwargs)
    updates = []

    def modify(job_id, **new):
        updates.append(new)
        kwargs.update(new)
        return True

    scheduler = SimpleNamespace(_scheduler=SimpleNamespace(get_job=lambda jid: job), modify_kwargs=modify)
    monkeypatch.setattr("ethan.scheduler.cron.get_scheduler", lambda: scheduler)

    async def run():
        before = await store.load("creation")
        execution = await ensure_schedule_session(store, "creation", "fake", "巡检", "job")
        assert execution.id != "creation" and execution.source == "schedule"
        assert execution.title == "[定时] 巡检" and not execution.messages
        await store.save_message(execution.id, Message("user", "执行任务"))
        second = await ensure_schedule_session(store, "creation", "fake", "巡检", "job")
        assert second.id == execution.id  # stale firing resolves current persisted job binding
        after = await store.load("creation")
        assert after.title == before.title and after.source == before.source == "desktop"
        assert [m.content for m in after.messages] == [m.content for m in before.messages]
        assert after.updated_at == before.updated_at
        assert kwargs["session_id"] == execution.id and len(updates) == 1
        # Rotation also resolves to the newest binding on the next firing.
        rotated = await store.create("fake", source="schedule", title="自定义执行标题")
        kwargs["session_id"] = rotated.id
        assert (await ensure_schedule_session(store, execution.id, "fake", "巡检", "job")).id == rotated.id
        legacy = await ensure_schedule_session(store, "legacy", "fake", "旧任务")
        assert legacy.id == "legacy" and legacy.source == "schedule"
        await store.update_title(legacy.id, "无前缀")
        assert (await store.load(legacy.id)).is_scheduled
        empty = await ensure_schedule_session(store, "", "fake", "时间线")
        assert empty.id and empty.is_scheduled and empty.title == "[定时] 时间线"
    asyncio.run(run())


@pytest.mark.parametrize("failure", [False, True])
def test_api_creation_isolated_and_failure_cleanup(store, monkeypatch, failure):
    seed(store)
    registered = []

    def add(*args, **kwargs):
        if failure:
            raise ValueError("invalid cron")
        registered.append(kwargs)

    monkeypatch.setattr(schedule_router, "get_scheduler", lambda: SimpleNamespace(add_cron=add))
    monkeypatch.setattr("ethan.memory.session.get_session_store", AsyncMock(return_value=store))
    request = schedule_router.ScheduleCreateRequest(job_id="test", title="巡检", prompt="执行", cron="* * * * *", session_id="creation")

    async def run():
        if failure:
            from fastapi import HTTPException
            with pytest.raises(HTTPException) as exc:
                await schedule_router.create_schedule(request, "test")
            assert exc.value.status_code == 400
            assert (await store.list_recent()).total == 4
        else:
            result = await schedule_router.create_schedule(request, "test")
            assert result["session_id"] != "creation"
            assert registered[0]["session_id"] == result["session_id"]
            assert (await store.load(result["session_id"])).source == "schedule"
        original = await store.load("creation")
        assert original.source == "desktop" and original.title == "迁移定时MR巡检任务"
        assert len(original.messages) == 2
    asyncio.run(run())


@pytest.mark.parametrize("threshold", [0, 3])
def test_actual_fire_isolation_and_refiring(store, monkeypatch, threshold):
    from concurrent.futures import Future

    import ethan.tools.builtin.schedule as fire_module
    from tests.test_schedule_net_retry import _FakeAgent

    seed(store)
    job = SimpleNamespace(kwargs={"session_id": "creation", "prompt": "执行巡检"})

    def modify(jid, **kwargs):
        job.kwargs.update(kwargs)
        return True

    scheduler = SimpleNamespace(_scheduler=SimpleNamespace(get_job=lambda jid: job), modify_kwargs=modify)
    monkeypatch.setattr("ethan.scheduler.cron.get_scheduler", lambda: scheduler)
    monkeypatch.setattr("ethan.core.agent_factory.create_agent", lambda *a, **kw: _FakeAgent("ok"))
    monkeypatch.setattr(tasks, "_maybe_consolidate", AsyncMock())
    monkeypatch.setattr("ethan.memory.session.get_session_store", AsyncMock(return_value=store))
    cfg = SimpleNamespace(defaults=SimpleNamespace(model="fake", schedule_model="", schedule_session_rotate_threshold=threshold))
    monkeypatch.setattr("ethan.core.config.get_config", lambda: cfg)
    pending = []

    def dispatch(coro, loop):
        pending.append(coro)
        future = Future()
        future.set_result(None)
        return future

    monkeypatch.setattr(fire_module, "_server_loop", SimpleNamespace(is_running=lambda: True))
    monkeypatch.setattr(asyncio, "run_coroutine_threadsafe", dispatch)

    async def run():
        first_id = None
        for _ in range(4):
            fire_module.fire_schedule_job("creation", "执行巡检", title="巡检", job_id="job")
            await pending.pop()
            first_id = first_id or job.kwargs["session_id"]
        sid = job.kwargs["session_id"]
        assert (sid != first_id) == bool(threshold)
        assert sid != "creation"
        execution = await store.load(sid)
        assert execution.source == "schedule"
        assert [m.content for m in execution.messages] == ["执行巡检", "任务完成"] * (2 if threshold else 4)
        original = await store.load("creation")
        assert original.title == "迁移定时MR巡检任务" and original.source == "desktop"
        assert len(original.messages) == 2
    asyncio.run(run())


def test_binding_failure_does_not_mutate_creation(store, monkeypatch):
    seed(store)
    job = SimpleNamespace(kwargs={"session_id": "creation"})
    scheduler = SimpleNamespace(_scheduler=SimpleNamespace(get_job=lambda jid: job), modify_kwargs=lambda *a, **kw: False)
    monkeypatch.setattr("ethan.scheduler.cron.get_scheduler", lambda: scheduler)

    async def run():
        with pytest.raises(RuntimeError):
            await ensure_schedule_session(store, "creation", "fake", "失败", "job")
        assert (await store.list_recent()).total == 4
        original = await store.load("creation")
        assert original.title == "迁移定时MR巡检任务" and original.source == "desktop"
    asyncio.run(run())
