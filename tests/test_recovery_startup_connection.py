"""Startup must release schema initialization before the queue's write transaction."""
import asyncio
from types import SimpleNamespace

from ethan.memory.session import SessionStore


def test_startup_releases_initialization_write_lock(tmp_path, monkeypatch):
    import ethan.core.paths as paths
    import ethan.core.users as users
    from ethan.memory.session_recovery import recover_sessions_on_startup

    path = tmp_path / 'sessions.db'
    original = SessionStore.init

    async def init_with_pending_write(store):
        await original(store)
        await store._db.execute("INSERT OR REPLACE INTO schema_meta(key,value,updated_at) VALUES('lock-test','1',0)")
        # Simulate an initialization helper retaining an uncommitted write.

    monkeypatch.setattr(SessionStore, 'init', init_with_pending_write)
    monkeypatch.setattr(users, 'get_user_store', lambda: SimpleNamespace(all_user_ids=lambda: ['']))
    monkeypatch.setattr(paths, 'user_sessions_db_path', lambda: path)
    asyncio.run(recover_sessions_on_startup())
    import sqlite3
    with sqlite3.connect(path) as db:
        assert db.execute("SELECT value FROM schema_meta WHERE key='lock-test'").fetchone()[0] == '1'
        assert db.execute("SELECT name FROM sqlite_master WHERE name='run_recovery'").fetchone()
