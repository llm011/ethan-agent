"""归档库重叠清理：优先级、分段保留、孤儿清理与 dry-run 契约。"""

from __future__ import annotations

import sqlite3

from typer.testing import CliRunner

from ethan.interface.commands import session as session_cmd
from ethan.memory.session_archive_cleanup import cleanup_archive_overlaps

_SCHEMA = """
CREATE TABLE sessions (
    id TEXT PRIMARY KEY, title TEXT NOT NULL, model TEXT NOT NULL,
    created_at REAL NOT NULL, updated_at REAL NOT NULL,
    source TEXT NOT NULL DEFAULT 'web', mode TEXT NOT NULL DEFAULT '',
    pinned_at REAL NOT NULL DEFAULT 0, pending_injected TEXT NOT NULL DEFAULT '[]',
    last_read_at REAL NOT NULL DEFAULT 0, kernel_session_id TEXT NOT NULL DEFAULT '',
    kernel_kind TEXT NOT NULL DEFAULT ''
);
CREATE TABLE messages (
    id INTEGER PRIMARY KEY AUTOINCREMENT, session_id TEXT NOT NULL,
    role TEXT NOT NULL, content TEXT NOT NULL, tool_calls TEXT, tool_call_id TEXT,
    created_at REAL, usage TEXT, tool_steps TEXT, thought TEXT, quote TEXT, a2ui TEXT,
    images TEXT, matched_skills TEXT, ttfb_ms INTEGER, total_ms INTEGER, mcp_apps TEXT,
    cards TEXT, intermediate_blob_id INTEGER NOT NULL DEFAULT 0, model TEXT,
    status TEXT NOT NULL DEFAULT 'completed', reasoning TEXT NOT NULL DEFAULT '',
    error TEXT NOT NULL DEFAULT '', files TEXT, run_checkpoint TEXT NOT NULL DEFAULT '',
    FOREIGN KEY (session_id) REFERENCES sessions(id) ON DELETE CASCADE
);
CREATE TABLE inline_image_migration_skipped (message_id INTEGER PRIMARY KEY, skipped_at REAL NOT NULL);
CREATE TABLE message_wire_transcripts (
    message_id INTEGER PRIMARY KEY, session_id TEXT NOT NULL, state TEXT NOT NULL,
    FOREIGN KEY(message_id) REFERENCES messages(id) ON DELETE CASCADE,
    FOREIGN KEY(session_id) REFERENCES sessions(id) ON DELETE CASCADE
);
CREATE TABLE run_checkpoints (
    message_id INTEGER PRIMARY KEY, session_id TEXT NOT NULL, state TEXT NOT NULL,
    FOREIGN KEY(message_id) REFERENCES messages(id) ON DELETE CASCADE,
    FOREIGN KEY(session_id) REFERENCES sessions(id) ON DELETE CASCADE
);
CREATE TABLE run_recovery (
    message_id INTEGER PRIMARY KEY REFERENCES messages(id) ON DELETE CASCADE,
    user_id TEXT NOT NULL, session_id TEXT NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
    model TEXT NOT NULL, mode TEXT NOT NULL, channel TEXT NOT NULL, status TEXT NOT NULL,
    attempts INTEGER NOT NULL DEFAULT 0, next_retry_at REAL NOT NULL DEFAULT 0,
    lease_until REAL NOT NULL DEFAULT 0, lease_token TEXT NOT NULL DEFAULT '',
    last_error TEXT NOT NULL DEFAULT '', created_at REAL NOT NULL, updated_at REAL NOT NULL,
    dismissed_at REAL NOT NULL DEFAULT 0
);
CREATE TABLE schedule_message_attribution (
    message_id INTEGER PRIMARY KEY, session_id TEXT NOT NULL, job_id TEXT NOT NULL,
    user_id TEXT NOT NULL,
    FOREIGN KEY(message_id) REFERENCES messages(id) ON DELETE CASCADE,
    FOREIGN KEY(session_id) REFERENCES sessions(id) ON DELETE CASCADE
);
CREATE TABLE message_intermediate_blobs (
    id INTEGER PRIMARY KEY AUTOINCREMENT, message_id INTEGER NOT NULL, session_id TEXT NOT NULL,
    kind TEXT NOT NULL DEFAULT 'process', file_path TEXT NOT NULL,
    format TEXT NOT NULL DEFAULT 'markdown', size_bytes INTEGER NOT NULL DEFAULT 0,
    preview_text TEXT NOT NULL DEFAULT '', created_at REAL NOT NULL, updated_at REAL NOT NULL,
    FOREIGN KEY (message_id) REFERENCES messages(id) ON DELETE CASCADE,
    FOREIGN KEY (session_id) REFERENCES sessions(id) ON DELETE CASCADE
);
CREATE TABLE background_tasks (
    session_id TEXT PRIMARY KEY, title TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'running',
    channel TEXT NOT NULL DEFAULT 'web', channel_context TEXT NOT NULL DEFAULT '{}',
    user_id TEXT NOT NULL DEFAULT '', prompt TEXT NOT NULL DEFAULT '',
    result TEXT NOT NULL DEFAULT '', started_at REAL NOT NULL, ended_at REAL,
    FOREIGN KEY (session_id) REFERENCES sessions(id) ON DELETE CASCADE
);
CREATE TABLE session_memory_snapshots (
    session_id TEXT NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
    mode TEXT NOT NULL, created_at REAL NOT NULL, content TEXT NOT NULL,
    PRIMARY KEY (session_id, mode)
);
"""

_BASE = 1000000000.0


def _mk_db(path, sessions, messages, *, skipped=(), wire=(), background=(), snapshots=()):
    """直接构造带完整子表 schema 的库；sessions/messages 为 dict 列表。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path))
    try:
        conn.executescript(_SCHEMA)
        for s in sessions:
            conn.execute(
                "INSERT INTO sessions(id, title, model, created_at, updated_at, source, mode, "
                "pinned_at, last_read_at) VALUES(?,?,?,?,?,?,?,?,?)",
                (
                    s["id"], s.get("title", "t"), s.get("model", "m"),
                    s.get("created_at", _BASE), s.get("updated_at", _BASE),
                    s.get("source", "web"), s.get("mode", ""),
                    s.get("pinned_at", 0.0), s.get("last_read_at", 0.0),
                ),
            )
        for m in messages:
            conn.execute(
                "INSERT INTO messages(id, session_id, role, content, status, error, run_checkpoint) "
                "VALUES(?,?,?,?,?,?,?)",
                (
                    m["id"], m["session_id"], m.get("role", "user"), m["content"],
                    m.get("status", "completed"), m.get("error", ""),
                    m.get("run_checkpoint", ""),
                ),
            )
            conn.execute(
                "INSERT INTO message_wire_transcripts(message_id, session_id, state) VALUES(?,?,?)",
                (m["id"], m["session_id"], m.get("wire", "{}")),
            )
            conn.execute(
                "INSERT INTO run_checkpoints(message_id, session_id, state) VALUES(?,?,?)",
                (m["id"], m["session_id"], m.get("checkpoint", "{}")),
            )
        for mid in skipped:
            conn.execute(
                "INSERT INTO inline_image_migration_skipped(message_id, skipped_at) VALUES(?,?)",
                (mid, _BASE),
            )
        for mid, sid in wire:
            conn.execute(
                "INSERT INTO message_wire_transcripts(message_id, session_id, state) VALUES(?,?,?)",
                (mid, sid, "{}"),
            )
        for sid in background:
            conn.execute(
                "INSERT INTO background_tasks(session_id, title, started_at) VALUES(?,?,?)",
                (sid, "t", _BASE),
            )
        for sid in snapshots:
            conn.execute(
                "INSERT INTO session_memory_snapshots(session_id, mode, created_at, content) "
                "VALUES(?,?,?,?)",
                (sid, "recall", _BASE, "snap"),
            )
        conn.commit()
    finally:
        conn.close()


def _profile(tmp_path):
    """构造 main + old + new 两个归档的重叠场景。"""
    root = tmp_path / "profile"
    old = root / "archive" / "sessions.2026-01-01~2026-02-01.db"
    new = root / "archive" / "sessions.2026-02-01~2026-03-01.db"
    main = root / "db" / "sessions.db"

    old_sessions = [
        {"id": "ident", "updated_at": _BASE + 10},
        {"id": "disjoint", "updated_at": _BASE + 20},
        {"id": "meta", "title": "旧标题", "updated_at": _BASE + 30},
        {"id": "old-only", "updated_at": _BASE + 5},
        {"id": "conflict", "updated_at": _BASE + 15},
    ]
    old_msgs = [
        {"id": 1, "session_id": "ident", "content": "same1"},
        {"id": 2, "session_id": "ident", "content": "same2"},
        {"id": 10, "session_id": "disjoint", "content": "seg-a"},
        {"id": 20, "session_id": "disjoint", "content": "old-only-msg"},
        {"id": 30, "session_id": "meta", "content": "meta-msg"},
        {"id": 40, "session_id": "old-only", "content": "only-old"},
        {"id": 50, "session_id": "conflict", "content": "旧版本内容"},
    ]
    new_sessions = [
        {"id": "ident", "updated_at": _BASE + 100},
        {"id": "disjoint", "updated_at": _BASE + 200},
        {"id": "meta", "title": "新标题", "updated_at": _BASE + 300},
        {"id": "conflict", "updated_at": _BASE + 150},
    ]
    new_msgs = [
        {"id": 1, "session_id": "ident", "content": "same1", "run_checkpoint": "{}"},
        {"id": 2, "session_id": "ident", "content": "same2", "run_checkpoint": "{}"},
        {"id": 10, "session_id": "disjoint", "content": "seg-a"},
        {"id": 21, "session_id": "disjoint", "content": "seg-b"},
        {"id": 30, "session_id": "meta", "content": "meta-msg"},
        {"id": 50, "session_id": "conflict", "content": "新版本内容"},
    ]
    main_sessions = [
        {"id": "ident", "updated_at": _BASE + 1000},
        {"id": "main-only", "updated_at": _BASE + 900},
    ]
    main_msgs = [
        {"id": 1, "session_id": "ident", "content": "same1", "run_checkpoint": ""},
        {"id": 2, "session_id": "ident", "content": "same2", "run_checkpoint": ""},
        {"id": 60, "session_id": "main-only", "content": "main-data"},
    ]

    _mk_db(old, old_sessions, old_msgs, skipped=[1, 99999], wire=[(88888, "ident"), (99999, "ident")])
    _mk_db(new, new_sessions, new_msgs, skipped=[99999])
    _mk_db(main, main_sessions, main_msgs, skipped=[99999])
    return root, old, new, main


def test_dry_run_reports_without_modifying(tmp_path):
    root, old, new, main = _profile(tmp_path)
    before = {p: (p.stat().st_size, p.stat().st_mtime_ns) for p in (old, new, main)}

    res = cleanup_archive_overlaps([root], dry_run=True)

    assert res["dry_run"] is True
    totals = res["totals"]
    assert totals["archives"] == 2
    # old: ident2 + disjoint1 + meta1；new 相对 main 还有 ident 2 条旧消息
    assert totals["duplicate_messages"] == 5  # ident 2 + disjoint 1 + meta 1 + new 的 ident 2
    assert totals["removed_sessions"] == 2  # old ident + new ident
    assert totals["conflict_messages"] == 1  # id 50 内容不同
    assert totals["kept_sessions_meta"] == 1  # meta 元数据冲突
    assert totals["orphan_rows"] > 0
    for p, sig in before.items():
        assert (p.stat().st_size, p.stat().st_mtime_ns) == sig
    old_row = res["profiles"][0]["archives"][0]
    assert old_row["file"] == old.name
    assert old_row["orphan_total"] > 0
    assert res["profiles"][0]["main"]["orphan_total"] > 0


def test_apply_cleans_old_archive_and_preserves_new_and_main(tmp_path):
    root, old, new, main = _profile(tmp_path)
    main_before = (main.stat().st_size, main.stat().st_mtime_ns)

    res = cleanup_archive_overlaps([root], dry_run=False)
    totals = res["totals"]
    assert totals["removed_sessions"] == 2  # old ident + new ident
    assert totals["deleted_messages"] == 5 + res["profiles"][0]["archives"][0]["orphans"].get(
        "messages", 0
    )

    # 主库完全不动（apply 永远不写主库）
    assert (main.stat().st_size, main.stat().st_mtime_ns) == main_before
    # 较新归档只删掉相对主库重复的 ident，冲突会话与 disjoint 独有消息保留
    new_conn = sqlite3.connect(str(new))
    try:
        new_ids = {r[0] for r in new_conn.execute("SELECT id FROM sessions")}
        assert "ident" not in new_ids
        assert {"disjoint", "meta", "conflict"} <= new_ids
        assert new_conn.execute("SELECT id FROM messages WHERE id=50").fetchone()[0] == 50
    finally:
        new_conn.close()

    conn = sqlite3.connect(str(old))
    try:
        sids = {r[0] for r in conn.execute("SELECT id FROM sessions")}
        # ident 整段删；disjoint 保留但只留独有消息；meta 冲突整段保留；old-only 独有保留
        assert "ident" not in sids
        assert {"disjoint", "meta", "old-only", "conflict"} <= sids
        assert conn.execute("SELECT id FROM messages WHERE session_id='disjoint'").fetchall() == [(20,)]
        assert conn.execute("SELECT id FROM messages WHERE session_id='meta'").fetchall() == [(30,)]
        assert conn.execute("SELECT COUNT(*) FROM messages WHERE session_id='ident'").fetchone()[0] == 0
        # id 50 内容冲突两边都保留
        assert conn.execute("SELECT content FROM messages WHERE id=50").fetchone()[0] == "旧版本内容"
        # 子表无孤儿，skipped 孤儿消失但保留会话的 skipped/子表行还在
        assert conn.execute(
            "SELECT COUNT(*) FROM inline_image_migration_skipped WHERE message_id NOT IN "
            "(SELECT id FROM messages)"
        ).fetchone()[0] == 0
        assert conn.execute(
            "SELECT COUNT(*) FROM message_wire_transcripts WHERE message_id=88888"
        ).fetchone()[0] == 0
        assert conn.execute(
            "SELECT COUNT(*) FROM message_wire_transcripts WHERE message_id NOT IN "
            "(SELECT id FROM messages)"
        ).fetchone()[0] == 0
        assert conn.execute(
            "SELECT COUNT(*) FROM messages WHERE session_id NOT IN (SELECT id FROM sessions)"
        ).fetchone()[0] == 0
        for table in (
            "message_wire_transcripts", "run_checkpoints", "run_recovery",
            "schedule_message_attribution", "message_intermediate_blobs",
            "background_tasks", "session_memory_snapshots",
        ):
            assert conn.execute(
                f"SELECT COUNT(*) FROM {table} WHERE session_id NOT IN (SELECT id FROM sessions)"
            ).fetchone()[0] == 0
    finally:
        conn.close()


def test_apply_is_idempotent_and_noop_second_run(tmp_path):
    root, old, new, main = _profile(tmp_path)
    cleanup_archive_overlaps([root], dry_run=False)
    sig = (old.stat().st_size, old.stat().st_mtime_ns)

    second = cleanup_archive_overlaps([root], dry_run=False)
    assert second["totals"]["duplicate_messages"] == 0
    assert second["totals"]["removed_sessions"] == 0
    assert second["totals"]["orphan_rows"] == 0
    assert second["totals"]["changed_files"] == 0
    assert (old.stat().st_size, old.stat().st_mtime_ns) == sig


def test_non_manifest_files_ignored(tmp_path):
    root, old, new, main = _profile(tmp_path)
    archive_dir = old.parent
    junk = archive_dir / ".archive-tmp-123.db"
    other = archive_dir / "notes.db"
    _mk_db(junk, [{"id": "x"}], [{"id": 1, "session_id": "x", "content": "junk"}])
    _mk_db(other, [{"id": "y"}], [{"id": 2, "session_id": "y", "content": "other"}])
    junk_sig = (junk.stat().st_size, junk.stat().st_mtime_ns)

    res = cleanup_archive_overlaps([root], dry_run=False)
    assert [a["file"] for a in res["profiles"][0]["archives"]] == sorted(
        [old.name, new.name], key=lambda n: (n.split("~")[0], n)
    )
    assert "notes.db" not in [a["file"] for a in res["profiles"][0]["archives"]]
    assert (junk.stat().st_size, junk.stat().st_mtime_ns) == junk_sig
    assert other.exists()


def test_same_id_modified_mutable_columns_not_conflict(tmp_path):
    """run_checkpoint/status/error 差异是终态清理结果，不算内容冲突。"""
    root = tmp_path / "p"
    a_old = root / "archive" / "sessions.2026-01-01~2026-02-01.db"
    a_new = root / "archive" / "sessions.2026-02-01~2026-03-01.db"
    _mk_db(
        a_old, [{"id": "s1", "updated_at": _BASE}],
        [{"id": 1, "session_id": "s1", "content": "c", "status": "running",
          "error": "old", "run_checkpoint": '{"big":1}'}],
    )
    _mk_db(
        a_new, [{"id": "s1", "updated_at": _BASE + 10}],
        [{"id": 1, "session_id": "s1", "content": "c", "status": "interrupted",
          "error": "new", "run_checkpoint": ""}],
    )
    res = cleanup_archive_overlaps([root], dry_run=True)
    row = res["profiles"][0]["archives"][0]
    assert row["duplicate_messages"] == 1
    assert row["conflict_messages"] == 0
    assert row["removed_sessions"] == 1


def test_older_session_with_only_duplicate_msgs_but_newer_metadata_kept(tmp_path):
    """低优先级会话若元数据更新时间更晚，不删会话，避免丢置顶/标题/模型更新。"""
    root = tmp_path / "p"
    a_old = root / "archive" / "sessions.2026-01-01~2026-02-01.db"
    a_new = root / "archive" / "sessions.2026-02-01~2026-03-01.db"
    _mk_db(
        a_old, [{"id": "s1", "title": "新标题", "updated_at": _BASE + 500}],
        [{"id": 1, "session_id": "s1", "content": "c"}],
    )
    _mk_db(
        a_new, [{"id": "s1", "title": "旧标题", "updated_at": _BASE + 10}],
        [{"id": 1, "session_id": "s1", "content": "c"}],
    )
    res = cleanup_archive_overlaps([root], dry_run=False)
    row = res["profiles"][0]["archives"][0]
    assert row["removed_sessions"] == 0
    assert row["kept_sessions_meta"] == 1
    conn = sqlite3.connect(str(a_old))
    try:
        # 元数据冲突会话整段保留（消息也不删，避免留下空壳会话）
        assert conn.execute("SELECT COUNT(*) FROM sessions WHERE id='s1'").fetchone()[0] == 1
        assert conn.execute("SELECT COUNT(*) FROM messages WHERE id=1").fetchone()[0] == 1
    finally:
        conn.close()


def test_single_db_cli_dry_run_apply_and_conflict_guard(tmp_path, monkeypatch):
    root, old, new, main = _profile(tmp_path)
    # CONFIG_DIR 指向含 profile 的根；cleanup-archives 扫描 CONFIG_DIR 与 profiles/*
    data = tmp_path / "ethan"
    (data / "db").mkdir(parents=True)
    (data / "archive").mkdir(parents=True)
    for src, dst in [
        (old, data / "archive" / old.name),
        (new, data / "archive" / new.name),
        (main, data / "db" / "sessions.db"),
    ]:
        dst.write_bytes(src.read_bytes())

    monkeypatch.setattr("ethan.core.config.CONFIG_DIR", data)
    runner = CliRunner()

    r = runner.invoke(session_cmd.app, ["cleanup-archives"])
    assert r.exit_code == 0, r.output
    assert "dry-run" in r.output
    assert "未改动任何文件" in r.output
    assert (data / "archive" / old.name).stat().st_size == old.stat().st_size

    monkeypatch.setattr(
        "ethan.interface.cli._find_conflicting_servers", lambda *a, **k: [(12345, "db")]
    )
    r = runner.invoke(session_cmd.app, ["cleanup-archives", "--apply"])
    assert r.exit_code == 1
    assert "拒绝执行" in r.output
    assert (data / "archive" / old.name).stat().st_size == old.stat().st_size

    monkeypatch.setattr(
        "ethan.interface.cli._find_conflicting_servers", lambda *a, **k: []
    )
    r = runner.invoke(session_cmd.app, ["cleanup-archives", "--apply"])
    assert r.exit_code == 0, r.output
    assert "apply" in r.output
    assert "已清理" in r.output
    conn = sqlite3.connect(str(data / "archive" / old.name))
    try:
        assert conn.execute("SELECT COUNT(*) FROM sessions WHERE id='ident'").fetchone()[0] == 0
    finally:
        conn.close()


def test_archive_output_vacuum_reports_size_change(tmp_path):
    root, old, new, main = _profile(tmp_path)
    # 塞点大内容让 VACUUM 有可回收内容
    conn = sqlite3.connect(str(old))
    try:
        conn.execute("UPDATE messages SET content=? WHERE id=20", ("x" * 200000,))
        conn.commit()
    finally:
        conn.close()
    before = old.stat().st_size
    res = cleanup_archive_overlaps([root], dry_run=False, vacuum=True)
    row = res["profiles"][0]["archives"][0]
    assert row["vacuumed"] is True
    assert row["size_after_bytes"] <= before
    assert res["totals"]["changed_files"] == 2  # old（有重复/孤儿）+ new（ident 相对主库重复）


def test_only_session_child_orphans_and_skipped_reported(tmp_path):
    root = tmp_path / "p"
    a = root / "archive" / "sessions.2026-01-01~2026-02-01.db"
    _mk_db(
        a, [{"id": "s1"}],
        [{"id": 1, "session_id": "s1", "content": "c", "run_checkpoint": "{}"}],
        skipped=[777],
        wire=[(888, "s1"), (999, "s1")],
        background=["ghost"],
        snapshots=["ghost"],
    )
    res = cleanup_archive_overlaps([root], dry_run=True)
    orphans = res["profiles"][0]["archives"][0]["orphans"]
    assert orphans["inline_image_migration_skipped"] == 1
    assert orphans["message_wire_transcripts"] == 2
    assert orphans["background_tasks"] == 1
    assert orphans["session_memory_snapshots"] == 1
    cleanup_archive_overlaps([root], dry_run=False)
    conn = sqlite3.connect(str(a))
    try:
        for table in ("inline_image_migration_skipped", "background_tasks", "session_memory_snapshots"):
            assert conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0] == 0
        assert conn.execute("SELECT COUNT(*) FROM message_wire_transcripts").fetchone()[0] == 1
        assert conn.execute("SELECT COUNT(*) FROM messages").fetchone()[0] == 1
    finally:
        conn.close()
