"""Bounded-batch sync guarantees: atomic docs, safe removals, resumability.

All fixtures live under tmp_path; no real vault or data dir is touched.
"""
import os
import sqlite3
import sys
import time
from pathlib import Path

import pytest

from ethan.knowledge import index as index_module
from ethan.knowledge.index import KnowledgeIndex, _SyncLockBusy


@pytest.fixture
def vault(tmp_path):
    root = tmp_path / "vault"
    root.mkdir()
    db = tmp_path / "index.db"
    return root, db


def _write(root: Path, name: str, text: str) -> Path:
    path = root / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def _counts(db: Path) -> dict[str, int]:
    con = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    try:
        return {table: con.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
                for table in ("docs", "chunks", "postings")}
    finally:
        con.close()


def test_documents_commit_in_bounded_batches_and_resume_after_failure(
        vault, monkeypatch):
    root, db = vault
    for i in range(25):
        _write(root, f"n{i:02d}.md", f"# 笔记 {i}\n\n浏览器 导航 关键词{i} " + "正文 " * 30)

    # Make the batch boundary small so a failure lands after only some commits.
    monkeypatch.setattr(index_module, "_SYNC_DOC_BATCH", 5)
    idx = KnowledgeIndex(root, db, ttl=0, count_tokens=len)

    # sqlite3.Connection methods are immutable; wrap the connection so the
    # third commit fails after earlier batches are already durable.
    real_db = idx._db
    calls = {"n": 0}

    class FlakyConnection:
        def __getattr__(self, name):
            attr = getattr(real_db, name)
            if name == "commit":
                def commit():
                    calls["n"] += 1
                    if calls["n"] == 3:
                        raise RuntimeError("simulated commit failure")
                    return attr()
                return commit
            return attr

    idx._db = FlakyConnection()
    with pytest.raises(RuntimeError, match="simulated commit"):
        idx.sync()
    idx._db = real_db

    partial = _counts(db)["docs"]
    assert 0 < partial < 25, partial

    # Rollback must not leave a partially written document: every committed
    # doc has chunks and postings, and no child row points at a missing doc.
    con = sqlite3.connect(db)
    try:
        broken = con.execute(
            "SELECT COUNT(*) FROM docs d WHERE NOT EXISTS "
            "(SELECT 1 FROM chunks c WHERE c.path=d.path)").fetchone()[0]
        orphan = con.execute(
            "SELECT COUNT(*) FROM chunks c LEFT JOIN docs d ON c.path=d.path "
            "WHERE d.path IS NULL").fetchone()[0]
        assert broken == 0
        assert orphan == 0
        assert con.execute("PRAGMA foreign_key_check").fetchall() == []
    finally:
        con.close()

    # A fresh sync (new connection, as the maintenance process would do)
    # converges and is idempotent.
    idx.close()
    idx = KnowledgeIndex(root, db, ttl=0, count_tokens=len)
    assert idx.sync() == 25 - partial
    assert _counts(db)["docs"] == 25
    assert idx.sync() == 0
    hits = idx.search("浏览器", mode="keyword", limit=10)
    assert len(hits) == 10
    idx.close()


def test_incomplete_scan_never_deletes_existing_docs(vault):
    root, db = vault
    _write(root, "a.md", "# A\n\n浏览器 alpha")
    _write(root, "b.md", "# B\n\n浏览器 beta")
    idx = KnowledgeIndex(root, db, ttl=0, count_tokens=len)
    idx.sync()
    before = _counts(db)

    # Missing root: raise and keep the whole committed index.
    moved = root.parent / "vault-gone"
    root.rename(moved)
    try:
        with pytest.raises(FileNotFoundError):
            idx.sync(force=True)
    finally:
        moved.rename(root)
    assert _counts(db) == before

    # A parser returning None for an existing file is a read/parse failure,
    # not a deletion: its previous document must survive a full rescan.
    real_parser = idx.parse_file
    target = root / "b.md"

    def parser(path):
        if Path(path) == target:
            return None
        return real_parser(path)

    idx.parse_file = parser
    idx.sync(force=True)
    assert _counts(db)["docs"] == 2
    assert idx.search("beta", mode="keyword")
    idx.close()


def test_deletion_cascades_children_and_keeps_other_docs(vault):
    root, db = vault
    for i in range(10):
        _write(root, f"n{i}.md", f"# N{i}\n\n唯一词 alpha{i} 浏览器")
    idx = KnowledgeIndex(root, db, ttl=0, count_tokens=len)
    idx.sync()
    (root / "n3.md").unlink()
    (root / "n7.md").unlink()
    assert idx.sync() == 2

    con = sqlite3.connect(db)
    try:
        assert con.execute("SELECT COUNT(*) FROM docs").fetchone()[0] == 8
        assert con.execute(
            "SELECT COUNT(*) FROM chunks c LEFT JOIN docs d ON c.path=d.path "
            "WHERE d.path IS NULL").fetchone()[0] == 0
        assert con.execute(
            "SELECT COUNT(*) FROM postings p LEFT JOIN chunks c ON p.ref=c.ref "
            "WHERE c.ref IS NULL").fetchone()[0] == 0
        assert con.execute("PRAGMA foreign_key_check").fetchall() == []
    finally:
        con.close()
    assert not idx.search("alpha3", mode="keyword")
    assert idx.search("alpha0", mode="keyword")
    idx.close()


def test_move_without_identity_keeps_copy_id_and_changes_path(vault):
    root, db = vault
    path = _write(root, "a.md", "# 移动\n\n浏览器页面导航")
    idx = KnowledgeIndex(root, db, ttl=0, count_tokens=len)
    hit = idx.search("页面导航", mode="keyword")[0]
    doc_id = hit.doc_id
    path.rename(root / "nested.md")
    idx.sync()
    moved = idx.read(f"kb:{idx.scope}:{doc_id}")
    assert moved is not None
    assert moved.source == str(root / "nested.md")
    idx.close()


def test_cross_process_sync_is_serialized_and_does_not_corrupt(vault, tmp_path):
    root, db = vault
    for i in range(60):
        _write(root, f"f{i:03d}.md", f"# F{i}\n\n浏览器 同步 关键词 " + "x " * 40)

    script = tmp_path / "sync_worker.py"
    script.write_text(
        "import sys\n"
        "sys.path.insert(0, sys.argv[1])\n"
        "from ethan.knowledge.index import KnowledgeIndex\n"
        "idx = KnowledgeIndex(sys.argv[2], sys.argv[3], ttl=0, count_tokens=len)\n"
        "idx.sync()\n"
        "idx.close()\n", encoding="utf-8")
    repo = str(Path(__file__).resolve().parents[1])

    import subprocess
    env = dict(os.environ, ETHAN_DATA_DIR=str(tmp_path / "data"))
    env.pop("ETHAN_TEST_REQUIRE_ISOLATION", None)
    cmds = [
        [sys.executable, str(script), repo, str(root), str(db)] for _ in range(2)
    ]
    runs = [subprocess.Popen(cmd, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
            for cmd in cmds]
    for proc in runs:
        _, err = proc.communicate(timeout=120)
        assert proc.returncode == 0, err.decode("utf-8", "replace")
    assert _counts(db)["docs"] == 60
    con = sqlite3.connect(db)
    try:
        assert con.execute("PRAGMA foreign_key_check").fetchall() == []
        assert con.execute("SELECT COUNT(DISTINCT path) FROM docs").fetchone()[0] == 60
    finally:
        con.close()


def test_sync_lock_busy_when_holder_unavailable(vault, monkeypatch):
    root, db = vault
    _write(root, "a.md", "浏览器")
    # Simulate a held flock by actually acquiring it in-process through the
    # same sidecar; timeout 0 makes the second acquisition fail immediately.
    import fcntl
    lock_path = db.with_name(db.name + ".sync-lock")
    fd = os.open(lock_path, os.O_RDWR | os.O_CREAT)
    fcntl.flock(fd, fcntl.LOCK_EX)
    try:
        idx = KnowledgeIndex(root, db, ttl=0, count_tokens=len)
        monkeypatch.setattr(index_module, "_SYNC_LOCK_TIMEOUT", 0.0)
        with pytest.raises(_SyncLockBusy):
            idx.sync()
        idx.close()
    finally:
        fcntl.flock(fd, fcntl.LOCK_UN)
        os.close(fd)


def test_bootstrap_lock_busy_degrades_to_building_snapshot(vault, monkeypatch):
    from ethan.knowledge import background_sync

    root, db = vault
    _write(root, "a.md", "# A\n\n浏览器 alpha")
    # ttl>0: otherwise the shared state machine reschedules a refresh on
    # every call and reports "refreshing" even after the worker has finished.
    idx = KnowledgeIndex(root, db, ttl=60, count_tokens=len)
    # The DB is empty: bootstrap calls sync(), which must not surface 500 when
    # another process holds the cross-process lock.
    import fcntl
    lock_path = db.with_name(db.name + ".sync-lock")
    fd = os.open(lock_path, os.O_RDWR | os.O_CREAT)
    fcntl.flock(fd, fcntl.LOCK_EX)
    monkeypatch.setattr(index_module, "_SYNC_LOCK_TIMEOUT", 0.0)
    try:
        hits, status = background_sync.search_snapshot(idx, "浏览器", mode="keyword")
        assert hits == []
        assert status["state"] in {"building", "refreshing"}
        assert status["may_be_stale"] is True
        # The bootstrap attempt must not have recorded a real failure.
        assert status["error"] == ""
    finally:
        fcntl.flock(fd, fcntl.LOCK_UN)
        os.close(fd)
        # Worker passes use the normal timeout again once the holder is gone.
        monkeypatch.undo()

    # Poll through search_snapshot: the scheduled worker acquires the
    # released flock and builds the committed snapshot.
    deadline = time.monotonic() + 15
    status = {}
    hits = []
    while time.monotonic() < deadline:
        hits, status = background_sync.search_snapshot(idx, "浏览器", mode="keyword")
        if hits and status["state"] == "ready":
            break
        time.sleep(0.1)
    assert hits
    assert status["state"] == "ready"
    idx.close()


def test_wal_checkpoint_keeps_wal_bounded_after_sync(vault):
    root, db = vault
    for i in range(300):
        _write(root, f"n{i}.md", "# N\n\n浏览器 " + "内容 " * 200)
    idx = KnowledgeIndex(root, db, ttl=0, count_tokens=len)
    idx.sync()
    # Closing the last connection checkpoints and releases/truncates the WAL;
    # a completed sync must not leave a multi-GB sidecar behind.
    idx.close()
    wal = Path(str(db) + "-wal")
    if wal.exists():
        assert wal.stat().st_size < 10 * 1024 * 1024
