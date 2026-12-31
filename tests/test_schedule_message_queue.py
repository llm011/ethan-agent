"""Regression tests: messages sent during a running scheduled task queue instead of cancelling it."""
import asyncio
from types import SimpleNamespace

import httpx
from fastapi import FastAPI

from ethan.core.run_manager import RunManager
from ethan.interface.routers import chat, producers, sessions
from ethan.interface.routers.deps import verify_token
from ethan.memory.session import SessionStore
from ethan.tools.builtin import schedule as schedule_mod


class FakeSlowAgent:
    model = "fake-model"
    real_model = "fake-model"
    kernel_kind = "ethan"
    kernel_session_id = ""
    kernel_name = "fake"

    def __init__(self, *, mode="schedule", tracker=None, started_evt=None, release_evt=None, fail=False):
        self.mode = mode
        self.tracker = tracker if tracker is not None else []
        self.started_evt = started_evt
        self.release_evt = release_evt
        self.fail = fail
        self._channel = mode
        self._executor = SimpleNamespace(current_run=None)
        self._provider = SimpleNamespace(model="fake-model")
        self._skills = None
        self._wire_transcript = []
        self.last_matched_skills = []
        self.runtime_context = ""
        self.session_id = ""
        self.usage = SimpleNamespace(input_tokens=1, output_tokens=2, cache_tokens=0)

    async def stream_chat(self, messages):
        last_user = messages[-1].content if messages else ""
        if self.mode == "schedule":
            self.tracker.append(("sched_start", last_user))
            if self.started_evt is not None:
                self.started_evt.set()
            yield "sched part 1 "
            if self.release_evt is not None:
                await self.release_evt.wait()
            if self.fail:
                raise RuntimeError("synthetic schedule failure")
            yield "sched part 2"
            self.tracker.append(("sched_end", last_user))
        else:
            self.tracker.append(("chat_start", last_user))
            yield f"reply to: {last_user}"
            self.tracker.append(("chat_end", last_user))


def _setup_env(tmp_path, monkeypatch, *, fail_schedule=False):
    import ethan.core.paths as paths
    from ethan.kernel import dispatch

    monkeypatch.setenv("ETHAN_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setattr(paths, "user_sessions_db_path", lambda: tmp_path / "sessions.db")
    monkeypatch.setattr(paths, "user_procedures_path", lambda: tmp_path / "procedures.json")

    manager = RunManager()
    monkeypatch.setattr(RunManager, "_instance", manager)
    monkeypatch.setattr(RunManager, "_touch_session_soon", lambda *a, **k: None)
    monkeypatch.setattr(producers, "_RunManager_schedule_removal", lambda *a, **k: None)

    async def noop(*a, **k):
        return None

    for name in ("_maybe_consolidate", "_maybe_generate_skill", "_maybe_regen_title", "_close_browser_sessions"):
        monkeypatch.setattr(producers, name, noop)
    monkeypatch.setattr("ethan.interface.routers.tasks._maybe_regen_title", noop)
    monkeypatch.setattr("ethan.interface.routers.tasks._maybe_consolidate", noop)
    monkeypatch.setattr(dispatch, "build_runner", lambda agent, **kw: agent)

    tracker = []
    started_evt = asyncio.Event()
    release_evt = asyncio.Event()

    def fake_create_agent(model=None, channel="web", user_id="", mode=""):
        if channel == "schedule":
            return FakeSlowAgent(
                mode="schedule",
                tracker=tracker,
                started_evt=started_evt,
                release_evt=release_evt,
                fail=fail_schedule,
            )
        return FakeSlowAgent(mode="chat", tracker=tracker)

    monkeypatch.setattr("ethan.core.agent_factory.create_agent", fake_create_agent)
    monkeypatch.setattr(chat, "create_agent", fake_create_agent)

    return manager, tracker, started_evt, release_evt


def test_user_message_queues_during_running_schedule_task(tmp_path, monkeypatch):
    async def scenario():
        manager, tracker, started_evt, release_evt = _setup_env(tmp_path, monkeypatch)
        store = SessionStore(db_path=tmp_path / "sessions.db")
        await store.init()

        async def get_store():
            return store

        monkeypatch.setattr("ethan.memory.session.get_session_store", get_store)
        monkeypatch.setattr(chat, "get_session_store", get_store)
        monkeypatch.setattr(sessions, "get_session_store", get_store)

        sched_session = await store.create_with_id("sched-s1", "fake-model", source="schedule", title="[定时] 测试任务")
        schedule_mod.set_server_loop(asyncio.get_running_loop())

        app = FastAPI()
        app.include_router(sessions.router)
        app.include_router(chat.router)
        app.dependency_overrides[verify_token] = lambda: "test-user"

        try:
            schedule_mod.fire_schedule_job(
                session_id=sched_session.id,
                prompt="run scheduled check",
                channel="web",
                user_id="test-user",
                title="测试任务",
            )
            await asyncio.wait_for(started_evt.wait(), timeout=5.0)

            transport = httpx.ASGITransport(app=app)
            async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
                # 1. Running scheduled task must be visible as active_run and in /poll
                detail_res = await client.get(f"/sessions/{sched_session.id}")
                assert detail_res.status_code == 200
                assert detail_res.json()["active_run"] is True

                poll_res = await client.get("/poll")
                assert poll_res.status_code == 200
                assert sched_session.id in poll_res.json()["active_sessions_all"]

                # 2. Send two user messages while scheduled task is still running
                async def send_chat(msg: str):
                    return await client.post(
                        "/chat",
                        json={
                            "session_id": sched_session.id,
                            "messages": [{"role": "user", "content": msg}],
                            "stream": True,
                        },
                    )

                req1 = asyncio.create_task(send_chat("follow up 1"))
                await asyncio.sleep(0.05)
                req2 = asyncio.create_task(send_chat("follow up 2"))
                await asyncio.sleep(0.05)

                # Scheduled task must NOT have been cancelled or finished yet
                assert ("sched_end", "run scheduled check") not in tracker
                assert not any(ev[0] == "chat_start" for ev in tracker)

                # Release the scheduled task to finish normally
                release_evt.set()
                res1, res2 = await asyncio.gather(req1, res2 := req2)
                assert res1.status_code == 200
                assert res2.status_code == 200

            # Verify strict FIFO order: scheduled task completes before chat 1, then chat 2
            assert tracker == [
                ("sched_start", "run scheduled check"),
                ("sched_end", "run scheduled check"),
                ("chat_start", "follow up 1"),
                ("chat_end", "follow up 1"),
                ("chat_start", "follow up 2"),
                ("chat_end", "follow up 2"),
            ]

            loaded = await store.load(sched_session.id)
            contents = [(m.role, m.content) for m in loaded.messages]
            assert ("assistant", "sched part 1 sched part 2") in contents
            assert ("assistant", "reply to: follow up 1") in contents
            assert ("assistant", "reply to: follow up 2") in contents
        finally:
            schedule_mod.set_server_loop(None)
            await store.close()

    asyncio.run(scenario())


def test_explicit_stop_still_cancels_running_schedule_task(tmp_path, monkeypatch):
    async def scenario():
        manager, tracker, started_evt, release_evt = _setup_env(tmp_path, monkeypatch)
        store = SessionStore(db_path=tmp_path / "sessions.db")
        await store.init()

        async def get_store():
            return store

        monkeypatch.setattr("ethan.memory.session.get_session_store", get_store)
        monkeypatch.setattr(chat, "get_session_store", get_store)
        monkeypatch.setattr(sessions, "get_session_store", get_store)

        sched_session = await store.create_with_id("sched-stop", "fake-model", source="schedule", title="[定时] 可停止任务")
        schedule_mod.set_server_loop(asyncio.get_running_loop())

        app = FastAPI()
        app.include_router(sessions.router)
        app.include_router(chat.router)
        app.dependency_overrides[verify_token] = lambda: "test-user"

        try:
            schedule_mod.fire_schedule_job(
                session_id=sched_session.id,
                prompt="long scheduled job",
                channel="web",
                user_id="test-user",
                title="可停止任务",
            )
            await asyncio.wait_for(started_evt.wait(), timeout=5.0)
            await asyncio.sleep(0.02)

            transport = httpx.ASGITransport(app=app)
            async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
                stop_res = await client.post(f"/chat/{sched_session.id}/stop")
                assert stop_res.status_code == 200
                assert stop_res.json() == {"ok": True, "stopped": True}

                # Wait briefly for cancellation cleanup
                for _ in range(50):
                    if not manager.has_active(sched_session.id, "test-user"):
                        break
                    await asyncio.sleep(0.02)

                assert not manager.has_active(sched_session.id, "test-user")
                loaded = await store.load(sched_session.id)
                asst_msgs = [m for m in loaded.messages if m.role == "assistant"]
                assert len(asst_msgs) == 1
                assert asst_msgs[0].status == "stopped"
                assert "sched part 1" in asst_msgs[0].content
                assert "_（已停止）_" in asst_msgs[0].content
        finally:
            schedule_mod.set_server_loop(None)
            await store.close()

    asyncio.run(scenario())


def test_failed_schedule_task_does_not_deadlock_queued_message(tmp_path, monkeypatch):
    async def scenario():
        manager, tracker, started_evt, release_evt = _setup_env(tmp_path, monkeypatch, fail_schedule=True)
        store = SessionStore(db_path=tmp_path / "sessions.db")
        await store.init()

        async def get_store():
            return store

        monkeypatch.setattr("ethan.memory.session.get_session_store", get_store)
        monkeypatch.setattr(chat, "get_session_store", get_store)
        monkeypatch.setattr(sessions, "get_session_store", get_store)

        sched_session = await store.create_with_id("sched-fail", "fake-model", source="schedule", title="[定时] 异常任务")
        schedule_mod.set_server_loop(asyncio.get_running_loop())

        app = FastAPI()
        app.include_router(sessions.router)
        app.include_router(chat.router)
        app.dependency_overrides[verify_token] = lambda: "test-user"

        try:
            schedule_mod.fire_schedule_job(
                session_id=sched_session.id,
                prompt="failing scheduled job",
                channel="web",
                user_id="test-user",
                title="异常任务",
            )
            await asyncio.wait_for(started_evt.wait(), timeout=5.0)

            transport = httpx.ASGITransport(app=app)
            async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
                req = asyncio.create_task(client.post(
                    "/chat",
                    json={
                        "session_id": sched_session.id,
                        "messages": [{"role": "user", "content": "after error"}],
                        "stream": True,
                    },
                ))
                await asyncio.sleep(0.05)
                release_evt.set()
                res = await asyncio.wait_for(req, timeout=5.0)
                assert res.status_code == 200
                assert "reply to: after error" in res.text

            assert ("chat_end", "after error") in tracker
            assert not manager.has_active(sched_session.id, "test-user")
        finally:
            schedule_mod.set_server_loop(None)
            await store.close()

    asyncio.run(scenario())


def test_fallback_thread_does_not_register_in_run_manager(tmp_path, monkeypatch):
    import threading

    import ethan.core.paths as paths

    monkeypatch.setenv("ETHAN_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setattr(paths, "user_sessions_db_path", lambda: tmp_path / "sessions.db")
    monkeypatch.setattr(paths, "user_procedures_path", lambda: tmp_path / "procedures.json")

    manager = RunManager()
    monkeypatch.setattr(RunManager, "_instance", manager)
    monkeypatch.setattr(schedule_mod, "_server_loop", None)

    done_evt = threading.Event()
    tracker = []
    created_agents = []

    def fake_create_agent(model=None, channel="web", user_id="", mode=""):
        agent = FakeSlowAgent(mode="schedule", tracker=tracker)
        created_agents.append(agent)
        return agent

    monkeypatch.setattr("ethan.core.agent_factory.create_agent", fake_create_agent)

    # Seed session in isolated DB
    async def seed_db():
        store = SessionStore(db_path=tmp_path / "sessions.db")
        await store.init()
        await store.create_with_id("sched-fallback", "fake-model", source="schedule", title="[定时] 兜底线程")
        await store.close()

    asyncio.run(seed_db())

    # Spy on RunManager.create to prove fallback thread never touches RunManager
    orig_create = manager.create
    create_calls = []

    def spy_create(*args, **kwargs):
        create_calls.append((args, kwargs))
        return orig_create(*args, **kwargs)

    monkeypatch.setattr(manager, "create", spy_create)

    # Run _thread_run via fire_schedule_job and wait for DB persistence
    orig_thread = threading.Thread

    def joined_thread(*args, **kwargs):
        target = kwargs.get("target")

        def wrapped():
            try:
                target()
            finally:
                done_evt.set()

        t = orig_thread(target=wrapped, daemon=True)
        return t

    monkeypatch.setattr(schedule_mod.threading, "Thread", joined_thread)

    schedule_mod.fire_schedule_job(
        session_id="sched-fallback",
        prompt="fallback check",
        channel="web",
        user_id="test-user",
        title="兜底线程",
    )
    assert done_evt.wait(timeout=5.0)
    assert create_calls == []
    assert manager._runs == {}
    assert tracker == [("sched_start", "fallback check"), ("sched_end", "fallback check")]

    async def verify_db():
        store = SessionStore(db_path=tmp_path / "sessions.db")
        await store.init()
        loaded = await store.load("sched-fallback")
        await store.close()
        return [(m.role, m.content) for m in loaded.messages]

    msgs = asyncio.run(verify_db())
    assert ("user", "fallback check") in msgs
    assert ("assistant", "sched part 1 sched part 2") in msgs


def test_session_lock_created_lazily_and_cleaned_up(tmp_path, monkeypatch):
    async def scenario():
        manager, tracker, started_evt, release_evt = _setup_env(tmp_path, monkeypatch)
        store = SessionStore(db_path=tmp_path / "sessions.db")
        await store.init()

        async def get_store():
            return store

        monkeypatch.setattr("ethan.memory.session.get_session_store", get_store)
        monkeypatch.setattr(chat, "get_session_store", get_store)
        monkeypatch.setattr(sessions, "get_session_store", get_store)

        await store.create_with_id("normal-s1", "fake-model", source="web", title="普通会话")

        app = FastAPI()
        app.include_router(sessions.router)
        app.include_router(chat.router)
        app.dependency_overrides[verify_token] = lambda: "test-user"

        try:
            transport = httpx.ASGITransport(app=app)
            async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
                res = await client.post(
                    "/chat",
                    json={
                        "session_id": "normal-s1",
                        "messages": [{"role": "user", "content": "hello"}],
                        "stream": True,
                    },
                )
                assert res.status_code == 200

            # Normal chat without active schedule run must not allocate a session lock
            assert "normal-s1" not in manager._session_locks

            # An idle lock created for queuing is cleaned up by _delayed_remove
            run = manager.create("sched-cleanup", user_id="test-user", run_kind="schedule")
            manager.session_lock("sched-cleanup")
            assert "sched-cleanup" in manager._session_locks
            run.finish()

            monkeypatch.setattr("ethan.core.run_manager._GRACE_SECONDS", 0)
            await manager._delayed_remove("sched-cleanup", expected_run=run)
            assert "sched-cleanup" not in manager._session_locks
        finally:
            await store.close()

    asyncio.run(scenario())

