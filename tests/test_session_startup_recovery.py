"""Real SQLite regression: opening a connection is not a process restart."""
import asyncio
import sqlite3

from ethan.memory.session import SessionStore
from ethan.providers.base import Message


async def seed(store, status="running"):
    session = await store.create("test")
    mid = await store.save_message(
        session.id, Message(role="assistant", content="partial", status=status),
    )
    await store.upsert_background_task(
        session.id, title="task", status=status, channel="web", prompt="p", started_at=123.0,
        result="partial result", ended_at=None if status == "running" else 456.0,
    )
    return mid, session.id


def records(path, mid, sid):
    with sqlite3.connect(path) as db:
        message = db.execute("SELECT status, content FROM messages WHERE id=?", (mid,)).fetchone()
        task = db.execute(
            "SELECT status, ended_at, result FROM background_tasks WHERE session_id=?", (sid,),
        ).fetchone()
    return message, task


def test_independent_maintenance_connection_preserves_running(tmp_path):
    async def run():
        path = tmp_path / "sessions.db"
        active = SessionStore(path)
        maintenance = SessionStore(path)
        try:
            await active.init()
            mid, sid = await seed(active)
            await maintenance.init()
            assert await maintenance.rotate_if_needed() is False
            assert records(path, mid, sid) == (("running", "partial"), ("running", None, "partial result"))
        finally:
            await active.close()
            await maintenance.close()
    asyncio.run(run())


def test_explicit_startup_recovers_both_types_once(tmp_path):
    async def run():
        path = tmp_path / "sessions.db"
        store = SessionStore(path)
        try:
            await store.init()
            running = await seed(store)
            existing_error = await seed(store)
            await store._db.execute("UPDATE messages SET error=? WHERE id=?", ("已有具体错误", existing_error[0]))
            await store._db.commit()
            terminal = {status: await seed(store, status) for status in ("completed", "stopped", "interrupted", "error")}
            before = {status: records(path, *ids) for status, ids in terminal.items()}
            await store.close()
            await store.init()
            assert records(path, *running)[0][0] == "running"
            await store.recover_interrupted_runs()
            message, task = records(path, *running)
            assert message == ("interrupted", "partial")
            with sqlite3.connect(path) as db:
                error = db.execute("SELECT error FROM messages WHERE id=?", (running[0],)).fetchone()[0]
            assert "服务进程重新启动" in error
            assert "不是网络重试失败" in error
            with sqlite3.connect(path) as db:
                assert db.execute("SELECT error FROM messages WHERE id=?", (existing_error[0],)).fetchone()[0] == "已有具体错误"
            assert task[0] == "interrupted" and task[1] is not None
            assert task[2] == "partial result"
            assert {status: records(path, *ids) for status, ids in terminal.items()} == before
            recovered = records(path, *running)
            fresh = await seed(store)
            connection = store._db
            await store.init()
            assert store._db is connection
            await store.recover_interrupted_runs()
            assert records(path, *fresh)[0][0] == "running"
            assert records(path, *fresh)[1][0] == "running"
            assert records(path, *running) == recovered
        finally:
            await store.close()
    asyncio.run(run())


def test_singleton_reconnect_does_not_recover(tmp_path, monkeypatch):
    import ethan.memory.session as session_module

    async def run():
        monkeypatch.setattr(session_module, "_session_stores", {})
        monkeypatch.setattr(session_module, "_session_store_lock", asyncio.Lock())
        path = tmp_path / "sessions.db"
        first = await session_module.get_session_store(path)
        second = None
        try:
            ids = await seed(first)
            assert await session_module.get_session_store(path) is first
            await first._db.close()  # simulate lost singleton connection
            second = await session_module.get_session_store(path)
            assert second is not first
            assert records(path, *ids)[0][0] == "running"
            assert records(path, *ids)[1][:2] == ("running", None)
        finally:
            if second is not None:
                await second._db.close()
    asyncio.run(run())


def test_startup_user_isolation_and_real_second_restart(tmp_path, monkeypatch):
    from types import SimpleNamespace

    from ethan.core.context import ETHAN_USER_ID
    from ethan.memory.session_recovery import recover_sessions_on_startup

    paths = {uid: tmp_path / (uid or "default") / "sessions.db" for uid in ("", "alice", "bob")}
    monkeypatch.setattr("ethan.core.paths.user_sessions_db_path", lambda: paths[ETHAN_USER_ID.get()])
    monkeypatch.setattr("ethan.core.users.get_user_store", lambda: SimpleNamespace(all_user_ids=lambda: ["", "alice", "alice"]))

    async def run():
        ids = {}
        for uid, path in paths.items():
            store = SessionStore(path)
            try:
                await store.init()
                ids[uid] = await seed(store)
            finally:
                await store.close()
        token = ETHAN_USER_ID.set("bob")
        try:
            await recover_sessions_on_startup()
            assert ETHAN_USER_ID.get() == "bob"
            for uid in ("", "alice"):
                assert records(paths[uid], *ids[uid])[0][0] == "interrupted"
                assert records(paths[uid], *ids[uid])[1][0] == "interrupted"
            assert records(paths["bob"], *ids["bob"])[0][0] == "running"
            assert records(paths["bob"], *ids["bob"])[1][:2] == ("running", None)
            # A genuinely new lifespan must recover runs left by the previous one.
            store = SessionStore(paths["alice"])
            try:
                await store.init()
                fresh = await seed(store)
            finally:
                await store.close()
            await recover_sessions_on_startup()
            assert records(paths["alice"], *fresh)[0][0] == "interrupted"
            assert records(paths["alice"], *fresh)[1][0] == "interrupted"
        finally:
            ETHAN_USER_ID.reset(token)
    asyncio.run(run())


def test_actual_heartbeat_maintenance_preserves_running(tmp_path, monkeypatch):
    from types import SimpleNamespace

    from ethan.core.context import ETHAN_USER_ID
    from ethan.core.services.heartbeat import _rotate_session_dbs

    monkeypatch.setattr("ethan.core.paths.user_sessions_db_path", lambda: tmp_path / "sessions.db")
    monkeypatch.setattr("ethan.core.users.get_user_store", lambda: SimpleNamespace(all_user_ids=lambda: [""]))

    async def run():
        store = SessionStore(tmp_path / "sessions.db")
        try:
            await store.init()
            ids = await seed(store)
            original_user = ETHAN_USER_ID.get()
            await _rotate_session_dbs()
            assert ETHAN_USER_ID.get() == original_user
            assert records(store._db_path, *ids)[0][0] == "running"
            assert records(store._db_path, *ids)[1][:2] == ("running", None)
        finally:
            await store.close()
    asyncio.run(run())


def test_lifespan_awaits_recovery_before_any_producers():
    # Check the actual entrypoint without importing API or starting live services.
    import ast
    from pathlib import Path

    source = Path(__file__).resolve().parents[1] / "ethan/interface/api.py"
    tree = ast.parse(source.read_text())
    lifespan = next(node for node in tree.body if isinstance(node, ast.AsyncFunctionDef) and node.name == "lifespan")
    recovery = [node for node in ast.walk(lifespan) if isinstance(node, ast.Await)
                and isinstance(node.value, ast.Call) and isinstance(node.value.func, ast.Name)
                and node.value.func.id == "recover_sessions_on_startup"]
    assert len(recovery) == 1
    producers = {"start_lark_listener", "start_wechat_listener", "start_heartbeat", "get_scheduler"}
    calls = [node for node in ast.walk(lifespan) if isinstance(node, ast.Call)
             and isinstance(node.func, ast.Name) and node.func.id in producers]
    assert {node.func.id for node in calls} == producers
    assert all(recovery[0].lineno < node.lineno for node in calls)


def test_recovery_failure_rolls_back_and_can_retry(tmp_path):
    import pytest

    async def run():
        path = tmp_path / "sessions.db"
        store = SessionStore(path)
        try:
            await store.init()
            mid, sid = await seed(store)
            await store._db.execute("ALTER TABLE background_tasks RENAME TO saved_tasks")
            await store._db.commit()
            with pytest.raises(sqlite3.OperationalError):
                await store.recover_interrupted_runs()
            with sqlite3.connect(path) as db:
                assert db.execute("SELECT status FROM messages WHERE id=?", (mid,)).fetchone()[0] == "running"
            await store._db.execute("ALTER TABLE saved_tasks RENAME TO background_tasks")
            await store._db.commit()
            await store.recover_interrupted_runs()
            assert records(path, mid, sid)[0][0] == "interrupted"
            assert records(path, mid, sid)[1][0] == "interrupted"
        finally:
            await store.close()
    asyncio.run(run())
