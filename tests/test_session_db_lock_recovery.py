"""sessions.db 锁事故回归：共享连接写失败必须回滚，避免热 journal 锁死全库。

真实事故（2026-12-17）：共享单例连接上的 UPDATE 在 commit() 时撞上另一连接的
写锁，commit 失败后未 rollback，未提交事务一直持有 RESERVED 锁并保留 -journal；
此后所有连接的读写都返回 database is locked，直到进程重启。
"""
import asyncio
import sqlite3
import threading

import pytest

from ethan.memory.session import SessionStore
from ethan.providers.base import Message


def _hold_read_lock(path, ready, release):
    """独立线程持有读锁（SHARED），让写连接的 commit 无法升级为 EXCLUSIVE。"""
    conn = sqlite3.connect(str(path), timeout=30)
    conn.execute("BEGIN")
    conn.execute("SELECT COUNT(*) FROM sessions").fetchone()
    ready.set()
    release.wait(30)
    conn.rollback()
    conn.close()


def _running(path, db_path):
    with sqlite3.connect(str(path), timeout=1) as conn:
        return conn.execute("SELECT status FROM messages WHERE id=?", (db_path,)).fetchone()


def test_shared_write_commit_failure_rolls_back_and_releases_lock(tmp_path):
    path = tmp_path / "sessions.db"
    ready, release = threading.Event(), threading.Event()

    async def run():
        store = SessionStore(path)
        await store.init()
        try:
            session = await store.create("title")
            await store.save_message(session.id, Message("assistant", "done"))
            # 让共享连接等锁时间变短，测试不必等 30s
            await store._db.execute("PRAGMA busy_timeout=100")
            lock = threading.Thread(target=_hold_read_lock, args=(path, ready, release))
            lock.start()
            assert await asyncio.to_thread(ready.wait, 5)
            with pytest.raises(sqlite3.OperationalError, match="locked"):
                await store.update_title(session.id, "new title")
            assert not store._db.in_transaction
            assert not (tmp_path / "sessions.db-journal").exists()
            release.set()
            lock.join(5)
            # 锁释放后其他连接可立刻读写，旧标题没被半提交
            with sqlite3.connect(str(path), timeout=1) as other:
                assert other.execute("SELECT title FROM sessions WHERE id=?", (session.id,)).fetchone()[0] == session.title
                other.execute("UPDATE sessions SET title='other' WHERE id=?", (session.id,))
                other.commit()
            await store.update_title(session.id, "after")
            async with store._db.execute("SELECT title FROM sessions WHERE id=?", (session.id,)) as cursor:
                assert (await cursor.fetchone())[0] == "after"
        finally:
            release.set()
            await store.close()

    asyncio.run(run())


def test_shared_update_commit_failure_leaves_row_and_lock_clean(tmp_path):
    path = tmp_path / "sessions.db"
    ready, release = threading.Event(), threading.Event()

    async def run():
        store = SessionStore(path)
        await store.init()
        try:
            session = await store.create("title")
            mid = await store.save_message(session.id, Message("assistant", "partial", status="running"))
            await store._db.execute("PRAGMA busy_timeout=100")
            lock = threading.Thread(target=_hold_read_lock, args=(path, ready, release))
            lock.start()
            assert await asyncio.to_thread(ready.wait, 5)
            with pytest.raises(sqlite3.OperationalError, match="locked"):
                await store.update_message_status(mid, "completed", expected="running")
            assert not store._db.in_transaction
            release.set()
            lock.join(5)
            with sqlite3.connect(str(path), timeout=1) as other:
                assert other.execute("SELECT status FROM messages WHERE id=?", (mid,)).fetchone()[0] == "running"
                other.execute("UPDATE messages SET content='other' WHERE id=?", (mid,))
                other.commit()
            assert await store.update_message_status(mid, "completed", expected="running") is True
        finally:
            release.set()
            await store.close()

    asyncio.run(run())


def test_save_message_persists_intermediate_blob_with_outer_transaction(tmp_path, monkeypatch):
    import ethan.core.paths as paths

    monkeypatch.setattr(paths, "user_intermediate_dir", lambda: tmp_path / "intermediate")

    async def run():
        store = SessionStore(tmp_path / "sessions.db")
        await store.init()
        try:
            session = await store.create("title")
            msg = Message(
                "assistant",
                "done",
                tool_steps=[{"tool_name": "bash", "state": "done", "result_preview": "x"}],
            )
            mid = await store.save_message(session.id, msg)
            assert msg.intermediate_blob_id > 0
            # 独立连接（外层事务提交后）应看到 blob 索引，不能只活在未提交事务里
            with sqlite3.connect(str(tmp_path / "sessions.db"), timeout=1) as other:
                row = other.execute(
                    "SELECT intermediate_blob_id FROM messages WHERE id=?", (mid,)
                ).fetchone()
                blob = other.execute(
                    "SELECT COUNT(*) FROM message_intermediate_blobs WHERE message_id=?", (mid,)
                ).fetchone()
            assert row[0] == msg.intermediate_blob_id
            assert blob[0] == 1

            # update_message 走同一外层事务，blob 更新与行更新一起落盘
            msg2 = Message(
                "assistant",
                "done2",
                tool_steps=[{"tool_name": "bash", "state": "done", "result_preview": "longer"}],
            )
            await store.update_message(mid, session.id, msg2)
            assert msg2.intermediate_blob_id == msg.intermediate_blob_id
            with sqlite3.connect(str(tmp_path / "sessions.db"), timeout=1) as other:
                content = other.execute("SELECT content FROM messages WHERE id=?", (mid,)).fetchone()[0]
            assert content == "done2"
        finally:
            await store.close()

    asyncio.run(run())


def test_init_failure_closes_connection_and_can_retry(tmp_path, monkeypatch):
    async def run():
        store = SessionStore(tmp_path / "sessions.db")
        original = SessionStore._init_schema

        async def fail_schema(self):
            await self._db.execute("PRAGMA journal_mode=DELETE")
            raise RuntimeError("schema boom")

        monkeypatch.setattr(SessionStore, "_init_schema", fail_schema)
        with pytest.raises(RuntimeError, match="schema boom"):
            await store.init()
        assert store._db is None
        monkeypatch.setattr(SessionStore, "_init_schema", original)
        await store.init()
        assert store._db is not None
        await store.close()

    asyncio.run(run())


def test_rotate_failure_rolls_back_and_removes_tmp_archive(tmp_path, monkeypatch):
    import ethan.core.paths as paths

    monkeypatch.setattr(paths, "user_session_archive_dir", lambda: tmp_path / "archive")

    async def run():
        store = SessionStore(tmp_path / "sessions.db")
        await store.init()
        try:
            session = await store.create("title")
            await store.save_message(session.id, Message("user", "hello"))
            # 轮转只归档 keep_days 前的未置顶会话：把刚建的会话做旧，才会走到删除提交
            await store._db.execute(
                "UPDATE sessions SET updated_at = ? WHERE id = ?",
                (0.0, session.id),
            )
            await store._db.commit()

            real_db = store._db

            class FailingCommit:
                def __getattr__(self, name):
                    return getattr(real_db, name)

                async def commit(self):
                    raise sqlite3.OperationalError("database is locked")

            store._db = FailingCommit()
            with pytest.raises(sqlite3.OperationalError):
                await store.rotate_if_needed(threshold=1)
            store._db = real_db
            assert not real_db.in_transaction
            assert not real_db.in_transaction
            async with real_db.execute("SELECT COUNT(*) FROM messages") as cursor:
                assert (await cursor.fetchone())[0] == 1
            assert list((tmp_path / "archive").glob("*.db")) == []
        finally:
            await store.close()

    asyncio.run(run())


def test_heartbeat_rotation_skips_init_below_threshold(tmp_path, monkeypatch):
    from types import SimpleNamespace

    import ethan.memory.session as session_module
    from ethan.core.services import heartbeat

    db_path = tmp_path / "sessions.db"
    with sqlite3.connect(db_path) as conn:
        conn.execute("CREATE TABLE sessions (id TEXT PRIMARY KEY, updated_at REAL NOT NULL)")
    monkeypatch.setattr("ethan.core.paths.user_sessions_db_path", lambda: db_path)
    monkeypatch.setattr("ethan.core.users.get_user_store", lambda: SimpleNamespace(all_user_ids=lambda: [""]))
    calls = []

    class BoomStore:
        def __init__(self, *args, **kwargs):
            calls.append((args, kwargs))
            raise AssertionError("未达阈值不应实例化 SessionStore")

    monkeypatch.setattr(session_module, "SessionStore", BoomStore)
    asyncio.run(heartbeat._rotate_session_dbs())
    assert calls == []


def test_heartbeat_rotation_runs_store_at_threshold(tmp_path, monkeypatch):
    from types import SimpleNamespace

    from ethan.core.services import heartbeat

    db_path = tmp_path / "sessions.db"
    with sqlite3.connect(db_path) as conn:
        conn.execute("CREATE TABLE sessions (id TEXT PRIMARY KEY, updated_at REAL NOT NULL)")
    monkeypatch.setattr("ethan.core.paths.user_sessions_db_path", lambda: db_path)
    monkeypatch.setattr("ethan.core.users.get_user_store", lambda: SimpleNamespace(all_user_ids=lambda: [""]))
    seen = {}

    async def fake_rotate(self, threshold=None):
        seen["threshold"] = threshold
        return False

    monkeypatch.setattr(SessionStore, "rotate_if_needed", fake_rotate)
    monkeypatch.setattr(SessionStore, "SESSION_DB_SIZE_THRESHOLD", 1)
    asyncio.run(heartbeat._rotate_session_dbs())
    assert seen["threshold"] == 1


def test_message_transaction_rolls_back_on_failure(tmp_path, monkeypatch):
    async def run():
        store = SessionStore(tmp_path / "sessions.db")
        await store.init()
        try:
            session = await store.create("title")

            async def boom(*args):
                raise RuntimeError("wire boom")

            monkeypatch.setattr(SessionStore, "_persist_message_wire", boom)
            with pytest.raises(RuntimeError, match="wire boom"):
                await store.save_message(session.id, Message("assistant", "x"))
            with sqlite3.connect(str(tmp_path / "sessions.db"), timeout=1) as other:
                assert other.execute("SELECT COUNT(*) FROM messages").fetchone()[0] == 0
                other.execute("UPDATE sessions SET title='still-writable' WHERE id=?", (session.id,))
                other.commit()
            assert not (tmp_path / "sessions.db-journal").exists()
        finally:
            await store.close()

    asyncio.run(run())


def test_restart_guard_retries_short_lock(monkeypatch, tmp_path):
    from ethan.interface.commands import restart_guard as guard

    path = tmp_path / "sessions.db"
    with sqlite3.connect(path) as conn:
        conn.execute("CREATE TABLE messages (status TEXT)")
        conn.execute("INSERT INTO messages VALUES ('running')")
    attempts = []
    real_read = guard._read_counts

    def flaky(p):
        attempts.append(p)
        if len(attempts) < 2:
            raise sqlite3.OperationalError("database is locked")
        return real_read(p)

    monkeypatch.setattr(guard, "_read_counts", flaky)
    assert guard._running_counts(tmp_path) == (1, 0)
    assert len(attempts) == 2


def _hold_write_lock(path, ready, release):
    """独立线程持有写锁（BEGIN IMMEDIATE），让共享连接的写语句直接撞锁。"""
    conn = sqlite3.connect(str(path), timeout=30)
    conn.execute("BEGIN IMMEDIATE")
    conn.execute("UPDATE sessions SET title=title WHERE 1=0")
    ready.set()
    release.wait(30)
    conn.rollback()
    conn.close()


def _seed_legacy_inline_card(path):
    with sqlite3.connect(str(path)) as conn:
        conn.execute(
            "INSERT INTO sessions (id, title, model, created_at, updated_at, source, mode) "
            "VALUES ('s_legacy', 'legacy', 'm', 0, 0, 'web', '')"
        )
        conn.execute(
            "INSERT INTO messages (session_id, role, content, cards) VALUES (?, ?, ?, ?)",
            (
                "s_legacy",
                "assistant",
                "hi",
                '[{"type": "image", "url": "data:image/png;base64,' + "A" * 3000 + '"}]',
            ),
        )
        conn.execute(
            "CREATE TABLE IF NOT EXISTS inline_image_migration_skipped "
            "(message_id INTEGER PRIMARY KEY, skipped_at REAL NOT NULL)"
        )


def test_inline_migration_lock_leaves_no_open_transaction(tmp_path):
    """迁移单行 UPDATE 撞锁必须回滚，不能在共享连接上留隐式事务。"""
    path = tmp_path / "sessions.db"
    ready, release = threading.Event(), threading.Event()

    async def run():
        store = SessionStore(path)
        await store.init()
        try:
            _seed_legacy_inline_card(path)
            await store._db.execute("PRAGMA busy_timeout=100")
            lock = threading.Thread(target=_hold_write_lock, args=(path, ready, release))
            lock.start()
            assert await asyncio.to_thread(ready.wait, 5)
            await store._migrate_inline_image_cards()
            assert not store._db.in_transaction
            release.set()
            lock.join(5)
            # 未迁移的行保持原样；锁释放后的普通写入不会把半迁移状态带进库
            await store.update_title("s_legacy", "next")
            with sqlite3.connect(str(path), timeout=1) as other:
                cards = other.execute(
                    "SELECT cards FROM messages WHERE session_id='s_legacy'"
                ).fetchone()[0]
            assert "data:image/png;base64," in cards
        finally:
            release.set()
            await store.close()

    asyncio.run(run())


def test_delete_message_lock_keeps_blob_and_closes_transaction(tmp_path, monkeypatch):
    """删消息路径里删 blob 的改写撞锁也必须回滚、不留未提交事务。"""
    import ethan.core.paths as paths

    monkeypatch.setattr(paths, "user_intermediate_dir", lambda: tmp_path / "intermediate")
    path = tmp_path / "sessions.db"
    ready, release = threading.Event(), threading.Event()

    async def run():
        store = SessionStore(path)
        await store.init()
        try:
            session = await store.create("title")
            msg = Message(
                "assistant",
                "done",
                tool_steps=[{"tool_name": "bash", "state": "done", "result_preview": "x"}],
            )
            mid = await store.save_message(session.id, msg)
            await store._db.execute("PRAGMA busy_timeout=100")
            lock = threading.Thread(target=_hold_write_lock, args=(path, ready, release))
            lock.start()
            assert await asyncio.to_thread(ready.wait, 5)
            with pytest.raises(sqlite3.OperationalError, match="locked"):
                await store.delete_message_by_id(mid)
            assert not store._db.in_transaction
            release.set()
            lock.join(5)
            with sqlite3.connect(str(path), timeout=1) as other:
                assert other.execute(
                    "SELECT COUNT(*) FROM message_intermediate_blobs WHERE message_id=?", (mid,)
                ).fetchone()[0] == 1
            await store.delete_message_by_id(mid)
            with sqlite3.connect(str(path), timeout=1) as other:
                assert other.execute("SELECT COUNT(*) FROM messages WHERE id=?", (mid,)).fetchone()[0] == 0
                assert other.execute(
                    "SELECT COUNT(*) FROM message_intermediate_blobs WHERE message_id=?", (mid,)
                ).fetchone()[0] == 0
        finally:
            release.set()
            await store.close()

    asyncio.run(run())
