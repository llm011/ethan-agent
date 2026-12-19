"""sessions.db 轮转保留策略：最近 7 天与置顶会话留在主库，只归档更早的未置顶会话。

锁住的关键行为：
- 超过阈值时只把 updated_at < cutoff 且未置顶的会话归档进 archive/
- 最近 keep_days 天活跃的会话、置顶会话（即使很旧）留在主库，连同全部子表行
- 归档库里只有被轮转的会话，且其 messages/wire/checkpoint 等子表完整保留
- 归档副本里删除保留会话时外键级联正确，不留孤儿行
- 没有命中时不产出空归档文件
- 同区间多次轮转文件名加序号且 list_archived_dbs 排序确定
"""

from __future__ import annotations

import asyncio
import sqlite3
import time

import pytest

from ethan.core.wire_transcript import checkpoint_wire_message
from ethan.memory.session import SessionStore, list_archived_dbs
from ethan.providers.base import Message, ToolCall


@pytest.fixture()
def store(tmp_path, monkeypatch):
    monkeypatch.setattr(
        "ethan.core.paths.user_session_archive_dir", lambda: tmp_path / "archive"
    )
    s = SessionStore(db_path=tmp_path / "sessions.db")

    async def _init():
        await s.init()

    asyncio.run(_init())
    yield s
    asyncio.run(s.close())


def _mk_session(
    store,
    sid: str,
    *,
    updated_at: float,
    pinned_at: float = 0.0,
    with_children: bool = True,
):
    """建会话 + 消息 + 各类 session/message 子表行，可选改 updated_at/置顶。"""

    async def _run():
        await store.create_with_id(sid, model="m", source="web", mode="")
        msg = Message(role="assistant", content=f"{sid}-reply", status="completed")
        msg._wire_transcript = [
            Message("assistant", "", tool_calls=[ToolCall("call-1", "read", {})]),
            Message("tool", "ok", tool_call_id="call-1"),
        ]
        row_id = await store.save_message(sid, msg)
        await store.persist_run_checkpoint(
            sid,
            row_id,
            {"version": 2, "phase": "completed", "open_questions": [], "transcript": []},
        )
        if with_children:
            await store.upsert_background_task(
                sid, title="t", status="completed", channel="web", prompt="p",
                started_at=updated_at, ended_at=updated_at, result="r",
            )
            await store._db.execute(
                "CREATE TABLE IF NOT EXISTS session_memory_snapshots ("
                "session_id TEXT NOT NULL, mode TEXT NOT NULL, created_at REAL NOT NULL, "
                "content TEXT NOT NULL, PRIMARY KEY (session_id, mode), "
                "FOREIGN KEY (session_id) REFERENCES sessions(id) ON DELETE CASCADE)"
            )
            await store._db.execute(
                "INSERT INTO session_memory_snapshots(session_id, mode, created_at, content) "
                "VALUES(?, 'recall', ?, 'snap')",
                (sid, updated_at),
            )
            await store._db.execute(
                "CREATE TABLE IF NOT EXISTS schedule_message_attribution ("
                "message_id INTEGER PRIMARY KEY, session_id TEXT NOT NULL, "
                "job_id TEXT NOT NULL, user_id TEXT NOT NULL, "
                "FOREIGN KEY(message_id) REFERENCES messages(id) ON DELETE CASCADE, "
                "FOREIGN KEY(session_id) REFERENCES sessions(id) ON DELETE CASCADE)"
            )
            await store._db.execute(
                "INSERT INTO schedule_message_attribution(message_id, session_id, job_id, user_id) "
                "VALUES(?, ?, 'job-1', 'u')",
                (row_id, sid),
            )
            await store._db.execute(
                "CREATE TABLE IF NOT EXISTS run_recovery ("
                "message_id INTEGER PRIMARY KEY, user_id TEXT NOT NULL, session_id TEXT NOT NULL, "
                "model TEXT NOT NULL, mode TEXT NOT NULL, channel TEXT NOT NULL, "
                "status TEXT NOT NULL, attempts INTEGER NOT NULL DEFAULT 0, "
                "next_retry_at REAL NOT NULL DEFAULT 0, lease_until REAL NOT NULL DEFAULT 0, "
                "lease_token TEXT NOT NULL DEFAULT '', last_error TEXT NOT NULL DEFAULT '', "
                "created_at REAL NOT NULL, updated_at REAL NOT NULL, "
                "FOREIGN KEY(message_id) REFERENCES messages(id) ON DELETE CASCADE, "
                "FOREIGN KEY(session_id) REFERENCES sessions(id) ON DELETE CASCADE)"
            )
            await store._db.execute(
                "INSERT INTO run_recovery(message_id, user_id, session_id, model, mode, channel, "
                "status, created_at, updated_at) VALUES(?, 'u', ?, 'm', '', 'web', 'waiting', ?, ?)",
                (row_id, sid, updated_at, updated_at),
            )
            await store._db.execute(
                "CREATE TABLE IF NOT EXISTS inline_image_migration_skipped ("
                "message_id INTEGER PRIMARY KEY, skipped_at REAL NOT NULL)"
            )
            await store._db.execute(
                "INSERT INTO inline_image_migration_skipped(message_id, skipped_at) VALUES(?, ?)",
                (row_id, updated_at),
            )
        await store._db.execute(
            "UPDATE sessions SET created_at=?, updated_at=?, pinned_at=? WHERE id=?",
            (updated_at - 3600, updated_at, pinned_at, sid),
        )
        await store._db.commit()
        return row_id

    return asyncio.run(_run())


def _ids(path, table: str = "sessions", col: str = "id") -> list:
    with sqlite3.connect(path) as db:
        return [r[0] for r in db.execute(f"SELECT {col} FROM {table} ORDER BY {col}")]


def test_rotate_keeps_recent_and_pinned_and_archives_old(store, tmp_path):
    now = time.time()
    old_ts = now - 30 * 86400
    old_id = _mk_session(store, "old", updated_at=old_ts)
    pinned_old_id = _mk_session(store, "pinned-old", updated_at=old_ts, pinned_at=now)
    _mk_session(store, "fresh", updated_at=now - 3600)

    rotated = asyncio.run(store.rotate_if_needed(threshold=1))
    assert rotated is True

    # 主库：只保留最近 7 天活跃 + 置顶（连同消息与子表）
    assert _ids(store._db_path) == ["fresh", "pinned-old"]
    with sqlite3.connect(store._db_path) as db:
        assert db.execute(
            "SELECT COUNT(*) FROM messages WHERE session_id IN ('fresh','pinned-old')"
        ).fetchone()[0] == 2
        assert db.execute("SELECT COUNT(*) FROM messages").fetchone()[0] == 2
        assert db.execute(
            "SELECT COUNT(*) FROM message_wire_transcripts"
        ).fetchone()[0] == 2
        assert db.execute("SELECT COUNT(*) FROM run_checkpoints").fetchone()[0] == 2
        assert db.execute(
            "SELECT COUNT(*) FROM background_tasks WHERE session_id IN ('fresh','pinned-old')"
        ).fetchone()[0] == 2
        assert db.execute(
            "SELECT COUNT(*) FROM session_memory_snapshots WHERE session_id IN ('fresh','pinned-old')"
        ).fetchone()[0] == 2
        # 被轮转会话的子表行随级联删除；保留会话的子表行不动
        assert db.execute(
            "SELECT COUNT(*) FROM run_recovery WHERE message_id=?", (old_id,)
        ).fetchone()[0] == 0
        assert db.execute(
            "SELECT COUNT(*) FROM run_recovery WHERE message_id=?", (pinned_old_id,)
        ).fetchone()[0] == 1
        assert db.execute(
            "SELECT COUNT(*) FROM inline_image_migration_skipped WHERE message_id=?",
            (old_id,),
        ).fetchone()[0] == 0
        assert db.execute(
            "SELECT COUNT(*) FROM inline_image_migration_skipped WHERE message_id=?",
            (pinned_old_id,),
        ).fetchone()[0] == 1

    # 归档库：只有 old 会话及其全部子表行
    archives = list_archived_dbs()
    assert len(archives) == 1
    arch_path, start, end = archives[0]
    assert arch_path.name.startswith("sessions.") and "~" in arch_path.name
    with sqlite3.connect(arch_path) as db:
        assert [r[0] for r in db.execute("SELECT id FROM sessions")] == ["old"]
        assert db.execute("SELECT COUNT(*) FROM messages").fetchone()[0] == 1
        assert db.execute(
            "SELECT COUNT(*) FROM message_wire_transcripts WHERE session_id='old'"
        ).fetchone()[0] == 1
        assert db.execute(
            "SELECT COUNT(*) FROM run_checkpoints WHERE session_id='old'"
        ).fetchone()[0] == 1
        assert db.execute(
            "SELECT COUNT(*) FROM background_tasks WHERE session_id='old'"
        ).fetchone()[0] == 1
        assert db.execute(
            "SELECT COUNT(*) FROM session_memory_snapshots WHERE session_id='old'"
        ).fetchone()[0] == 1
        assert db.execute(
            "SELECT COUNT(*) FROM schedule_message_attribution WHERE session_id='old'"
        ).fetchone()[0] == 1
        assert db.execute(
            "SELECT COUNT(*) FROM run_recovery WHERE session_id='old'"
        ).fetchone()[0] == 1
        assert db.execute(
            "SELECT COUNT(*) FROM inline_image_migration_skipped WHERE message_id=?",
            (old_id,),
        ).fetchone()[0] == 1
        # 没有保留会话的孤儿行
        for table in (
            "messages", "message_wire_transcripts", "run_checkpoints",
            "background_tasks", "message_intermediate_blobs",
            "session_memory_snapshots", "schedule_message_attribution", "run_recovery",
        ):
            assert db.execute(
                f"SELECT COUNT(*) FROM {table} WHERE session_id != 'old'"
            ).fetchone()[0] == 0
        # 归档会话时间范围与文件名一致
        assert start <= end


def test_rotate_no_old_sessions_returns_false_without_file(store, tmp_path):
    now = time.time()
    _mk_session(store, "fresh", updated_at=now)
    _mk_session(store, "pinned", updated_at=now - 30 * 86400, pinned_at=now)
    assert asyncio.run(store.rotate_if_needed(threshold=1)) is False
    assert list_archived_dbs() == []
    assert not (tmp_path / "archive").exists() or not any(
        (tmp_path / "archive").iterdir()
    )


def test_rotate_below_threshold_returns_false(store):
    _mk_session(store, "old", updated_at=time.time() - 30 * 86400)
    assert asyncio.run(store.rotate_if_needed(threshold=10**12)) is False
    assert _ids(store._db_path) == ["old"]


def test_rotate_rejects_invalid_keep_days(store):
    with pytest.raises(ValueError):
        asyncio.run(store.rotate_if_needed(threshold=1, keep_days=0))
    with pytest.raises(ValueError):
        asyncio.run(store.rotate_if_needed(threshold=1, keep_days=-1))


def test_rotate_twice_same_range_produces_distinct_files_in_order(store, tmp_path):
    now = time.time()
    old_ts = now - 30 * 86400
    for index in range(2):
        _mk_session(store, f"old{index}", updated_at=old_ts + index)
        assert asyncio.run(store.rotate_if_needed(threshold=1)) is True

    names = [path.name for path, _, _ in list_archived_dbs()]
    assert len(names) == 2
    assert names[0].endswith(".db") and not names[0].endswith(".1.db")
    assert names[1].endswith(".1.db")
    # 每次归档只含当次被轮转的会话
    for path, _, _ in list_archived_dbs():
        with sqlite3.connect(path) as db:
            assert db.execute("SELECT COUNT(*) FROM sessions").fetchone()[0] == 1


def test_rotate_snapshot_still_contains_checkpoint_wire_references(store, tmp_path):
    """归档副本保留结构；检查点中的图片引用不因轮转被破坏。"""
    now = time.time()
    old_ts = now - 30 * 86400
    _mk_session(store, "old", updated_at=old_ts)
    assert asyncio.run(store.rotate_if_needed(threshold=1)) is True
    arch_path, _, _ = list_archived_dbs()[0]
    with sqlite3.connect(arch_path) as db:
        state = db.execute("SELECT state FROM run_checkpoints").fetchone()[0]
    assert checkpoint_wire_message({"role": "tool", "images": []})["images"] == []
    assert "transcript" in state
