"""Run watchdog regressions: long tools are alive, system cancellation is recoverable."""
import asyncio
import sqlite3

import pytest

from ethan.core import run_manager as rm


def _fast_watchdog(monkeypatch, *, interval=0.01, stall=0.02):
    monkeypatch.setattr(rm, "_WATCHDOG_INTERVAL", interval)
    monkeypatch.setattr(rm, "_WATCHDOG_STALL_SECS", stall)


def test_watchdog_does_not_cancel_healthy_long_tool(monkeypatch):
    async def run():
        _fast_watchdog(monkeypatch)
        chat_run = rm.ChatRun("long-tool")
        release = asyncio.Event()

        async def producer():
            await release.wait()

        async def tool():
            await release.wait()

        chat_run.task = asyncio.create_task(producer())
        tool_task = asyncio.create_task(tool())
        chat_run.tool_tasks["call-1"] = tool_task
        manager = rm.RunManager()
        manager._runs[chat_run.session_id] = chat_run
        started = chat_run.last_event_time
        watchdog = asyncio.create_task(rm._run_watchdog(chat_run, manager))
        try:
            await asyncio.sleep(0.09)
            assert not chat_run.task.done(), "a silent but running tool must not be killed"
            assert chat_run.cancel_reason is None
            assert chat_run.last_event_time == started, "watchdog heartbeat is not real progress"
            assert any(event.get("heartbeat") for event in chat_run.events)
        finally:
            release.set()
            chat_run.finish()
            await asyncio.gather(chat_run.task, tool_task, watchdog, return_exceptions=True)

    asyncio.run(run())


@pytest.mark.parametrize("protected_state", ["interaction", "finalizing"])
def test_watchdog_does_not_cancel_expected_wait_or_finalization(monkeypatch, protected_state):
    async def run():
        _fast_watchdog(monkeypatch)
        chat_run = rm.ChatRun(protected_state)
        release = asyncio.Event()

        async def producer():
            await release.wait()

        chat_run.task = asyncio.create_task(producer())
        if protected_state == "interaction":
            chat_run.interaction_ids.add("consent-1")
        else:
            chat_run.finalizing = True
        manager = rm.RunManager()
        manager._runs[chat_run.session_id] = chat_run
        watchdog = asyncio.create_task(rm._run_watchdog(chat_run, manager))
        try:
            await asyncio.sleep(0.08)
            assert not chat_run.task.done()
            assert chat_run.cancel_reason is None
        finally:
            release.set()
            chat_run.finish()
            await asyncio.gather(chat_run.task, watchdog, return_exceptions=True)

    asyncio.run(run())


def test_watchdog_never_cancels_silent_running_producer(monkeypatch):
    async def run():
        _fast_watchdog(monkeypatch)
        chat_run = rm.ChatRun("silent")
        release = asyncio.Event()

        async def producer():
            await release.wait()

        chat_run.task = asyncio.create_task(producer())
        manager = rm.RunManager()
        manager._runs[chat_run.session_id] = chat_run
        started = chat_run.last_event_time
        watchdog = asyncio.create_task(rm._run_watchdog(chat_run, manager))
        try:
            await asyncio.sleep(0.09)
            assert not chat_run.task.done(), "SSE silence is not evidence that the producer is dead"
            assert chat_run.cancel_reason is None
            assert chat_run.last_event_time == started
            assert any(event.get("heartbeat") for event in chat_run.events)
        finally:
            release.set()
            chat_run.finish()
            await asyncio.gather(chat_run.task, watchdog, return_exceptions=True)

    asyncio.run(run())


def test_heartbeat_does_not_refresh_real_progress_clock():
    run = rm.ChatRun("heartbeat")
    started = run.last_event_time
    run.emit({"heartbeat": True, "elapsed": 180})
    assert run.last_event_time == started
    run.emit({"content": "real progress"})
    assert run.last_event_time >= started


def test_stop_and_replacement_record_distinct_cancel_sources(monkeypatch):
    async def run():
        monkeypatch.setattr(rm.RunManager, "_touch_session_soon", lambda *args, **kwargs: None)
        manager = rm.RunManager()
        user_run = manager.create("user-stop")
        user_run.task = asyncio.create_task(asyncio.Event().wait())
        assert manager.stop("user-stop") is True
        assert user_run.cancel_reason == "user"
        assert user_run.stop_requested is True
        await asyncio.gather(user_run.task, return_exceptions=True)
        if user_run.watchdog_task:
            user_run.watchdog_task.cancel()
            await asyncio.gather(user_run.watchdog_task, return_exceptions=True)

        old_run = manager.create("replace")
        old_run.task = asyncio.create_task(asyncio.Event().wait())
        new_run = manager.create("replace")
        assert old_run.cancel_reason == "replaced"
        assert not old_run.stop_requested
        assert new_run.cancel_reason is None
        await asyncio.gather(old_run.task, return_exceptions=True)
        new_run.finish()
        if new_run.watchdog_task:
            await asyncio.gather(new_run.watchdog_task, return_exceptions=True)

    asyncio.run(run())


def test_first_cancel_source_wins_and_repeated_emit_keeps_cursor():
    run = rm.ChatRun("race")
    event = {"content": "one"}
    run.emit(event)
    run.emit(event)
    assert "event_id" not in event, "emit must not mutate the caller's dict"
    assert [item["event_id"] for item in run.events] == [1, 2]
    assert run.request_cancel("user", stop_requested=True) is True
    assert run.request_cancel("replaced") is False
    assert run.cancel_reason == "user"
    assert run.stop_requested is True


def test_cancel_before_task_attach_is_replayed(monkeypatch):
    async def run():
        monkeypatch.setattr(rm.RunManager, "_touch_session_soon", lambda *args, **kwargs: None)
        manager = rm.RunManager()
        chat_run = manager.create("early-stop")
        assert manager.stop("early-stop") is True
        started = []

        async def producer():
            started.append(True)

        chat_run.attach_task(asyncio.create_task(producer()))
        await asyncio.gather(chat_run.task, return_exceptions=True)
        assert chat_run.task.cancelled()
        assert started == []
        assert chat_run.cancel_reason == "user"
        chat_run.finish()
        if chat_run.watchdog_task:
            await asyncio.gather(chat_run.watchdog_task, return_exceptions=True)

    asyncio.run(run())


def test_run_identity_is_unique_and_stop_checks_ownership(monkeypatch):
    first = rm.ChatRun("same")
    second = rm.ChatRun("same")
    assert first.run_id != second.run_id
    manager = rm.RunManager()
    manager._runs["same"] = first
    assert manager.stop("same", user_id="other") is False
    assert first.cancel_reason is None
    assert manager.stop("same", user_id=first.user_id) is True
    assert first.cancel_reason == "user"


@pytest.mark.parametrize("crashed", [False, True])
def test_watchdog_finishes_producer_that_exited_without_finalizing(monkeypatch, crashed):
    from ethan.memory import session as session_module

    async def run():
        _fast_watchdog(monkeypatch)
        chat_run = rm.ChatRun("crash")
        chat_run.progress_msg_id = 42
        calls = []

        async def producer():
            if crashed:
                raise RuntimeError("fixture producer crash")

        class Store:
            async def update_message_status(self, row_id, status, **kwargs):
                calls.append((row_id, status, kwargs.get("expected")))
                return True

        async def get_store():
            return Store()

        async def retry(fn, *args, **kwargs):
            return await fn(*args, **kwargs)

        monkeypatch.setattr(session_module, "get_session_store", get_store)
        monkeypatch.setattr(session_module, "retry_on_db_locked", retry)
        chat_run.task = asyncio.create_task(producer())
        await asyncio.gather(chat_run.task, return_exceptions=True)
        manager = rm.RunManager()
        manager._runs["crash"] = chat_run
        await rm._run_watchdog(chat_run, manager)

        assert chat_run.done
        assert chat_run.events[-1].get("error")
        assert calls == [(42, "interrupted", "running")]
        assert "crash" in manager._runs
        assert manager._runs["crash"].done

    asyncio.run(run())


def test_watchdog_schedules_retry_when_marking_stays_locked(monkeypatch):
    from ethan.memory import session as session_module

    async def run():
        _fast_watchdog(monkeypatch)
        chat_run = rm.ChatRun("locked-crash")
        chat_run.progress_msg_id = 42
        attempts = []

        async def producer():
            raise RuntimeError("fixture producer crash")

        class Store:
            async def update_message_status(self, row_id, status, **kwargs):
                attempts.append(row_id)
                raise sqlite3.OperationalError("database is locked")

        store = Store()

        async def get_store():
            return store

        async def retry(fn, *args, **kwargs):
            return await fn(*args, **kwargs)

        scheduled = []
        monkeypatch.setattr(session_module, "get_session_store", get_store)
        monkeypatch.setattr(session_module, "retry_on_db_locked", retry)
        monkeypatch.setattr(
            session_module, "schedule_interrupted_retry",
            lambda s, row_id: scheduled.append((s, row_id)),
        )
        chat_run.task = asyncio.create_task(producer())
        await asyncio.gather(chat_run.task, return_exceptions=True)
        manager = rm.RunManager()
        manager._runs["locked-crash"] = chat_run
        await rm._run_watchdog(chat_run, manager)

        assert chat_run.done
        assert attempts == [42]
        assert scheduled == [(store, 42)], "写锁未释放时必须交给后台重试，别让占位行永远 running"

    asyncio.run(run())


def test_watchdog_does_not_touch_new_run_after_replacement(monkeypatch):
    from ethan.memory import session as session_module

    async def run():
        _fast_watchdog(monkeypatch)
        manager = rm.RunManager()
        old = rm.ChatRun("replace-race", user_id="owner")
        old.progress_msg_id = 41
        new = rm.ChatRun("replace-race", user_id="owner")
        manager._runs["replace-race"] = old
        entered, release, rows = asyncio.Event(), asyncio.Event(), []

        async def producer():
            raise RuntimeError("fixture producer crash")

        class Store:
            async def update_message_status(self, row_id, status, **kwargs):
                rows.append(row_id)
                entered.set()
                await release.wait()
                return True

        async def get_store():
            return Store()

        async def retry(fn, *args, **kwargs):
            return await fn(*args, **kwargs)

        monkeypatch.setattr(session_module, "get_session_store", get_store)
        monkeypatch.setattr(session_module, "retry_on_db_locked", retry)
        old.task = asyncio.create_task(producer())
        await asyncio.gather(old.task, return_exceptions=True)
        watchdog = asyncio.create_task(rm._run_watchdog(old, manager))
        await asyncio.wait_for(entered.wait(), 1)
        manager._runs["replace-race"] = new
        release.set()
        await asyncio.gather(watchdog, return_exceptions=True)

        assert rows == [41], "watchdog must only patch the old run's own row"
        assert old.done
        assert manager._runs["replace-race"] is new
        assert not new.done

    asyncio.run(run())


def test_delayed_removal_is_bound_to_the_expected_run(monkeypatch):
    async def run():
        monkeypatch.setattr(rm, "_GRACE_SECONDS", 0)
        manager = rm.RunManager()
        old = rm.ChatRun("old")
        new = rm.ChatRun("new")
        manager._runs["same"] = new
        new.done = True
        await manager._delayed_remove("same", old)
        assert manager._runs["same"] is new

        new.done = True
        await manager._delayed_remove("same", new)
        assert "same" not in manager._runs

    asyncio.run(run())


def test_create_rejects_cross_user_session_collision(monkeypatch):
    monkeypatch.setattr(rm.RunManager, "_touch_session_soon", lambda *args, **kwargs: None)
    manager = rm.RunManager()
    old = rm.ChatRun("shared", user_id="owner-a")
    manager._runs["shared"] = old
    with pytest.raises(PermissionError):
        manager.create("shared", user_id="owner-b")
    assert old.cancel_reason is None
    assert manager.get("shared", user_id="owner-a") is old
