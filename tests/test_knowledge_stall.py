"""Stall regressions: temporary vault/profile and SQLite only."""
import asyncio
import threading
from pathlib import Path
from unittest.mock import patch

import pytest

from ethan.knowledge.filesystem import FilesystemKnowledgeBase
from ethan.knowledge.index import KnowledgeIndex
from ethan.tools.builtin import knowledge as tools


def test_old_db_gains_fk_indexes_and_cascade_uses_search(tmp_path):
    root = tmp_path / "vault"
    root.mkdir()
    db = tmp_path / "index.db"
    index = KnowledgeIndex(root, db)
    # Simulate PR515's schema, then reopen through the normal migration path.
    with index._db:
        index._db.execute("DROP INDEX chunks_path")
        index._db.execute("DROP INDEX postings_ref")
    index.close()
    index = KnowledgeIndex(root, db)
    try:
        for sql, value, expected in (
            ("DELETE FROM docs WHERE path=?", "missing", "chunks_path"),
            ("DELETE FROM chunks WHERE ref=?", "missing", "postings_ref"),
        ):
            plan = [row[3] for row in index._db.execute("EXPLAIN QUERY PLAN " + sql, (value,))]
            assert any("SEARCH" in step and expected in step for step in plan), plan
            assert not any(step.startswith("SCAN") for step in plan), plan
        (root / "a.md").write_text("# Old\n\nunique evidence")
        index.sync()
        assert index._db.execute("SELECT COUNT(*) FROM postings").fetchone()[0] > 0
        (root / "a.md").unlink()
        index.invalidate()
        index.sync()
        for table in ("docs", "chunks", "postings", "vectors"):
            assert index._db.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0] == 0
        assert not index._db.execute("PRAGMA foreign_key_check").fetchall()
    finally:
        index.close()


def test_writes_defer_sync_and_next_scan_reads_only_changed_files(tmp_path, monkeypatch):
    from ethan.core import paths
    monkeypatch.setattr(paths, "user_data_dir", lambda: tmp_path / "profile")
    kb = FilesystemKnowledgeBase(tmp_path / "vault")
    with patch.object(kb, "_get_index", side_effect=AssertionError("cold index on write")):
        source = kb.add("Target", "old evidence")
    for n in range(100):
        (kb._dir / f"untouched-{n}.md").write_text(f"# Note {n}\n\nunchanged evidence {n}")
    index = kb._get_index()
    index.ttl = 3600
    index.sync()
    untouched = kb._dir / "untouched-0.md"
    old_ref = index.read(str(untouched)).ref
    with patch.object(index, "sync", side_effect=AssertionError("sync on write")):
        kb.update(source, "Target", "new evidence")
    read_paths = []
    original = Path.read_bytes

    def read_bytes(path):
        read_paths.append(path)
        return original(path)

    with patch.object(Path, "read_bytes", read_bytes):
        assert index.sync() == 1
    assert read_paths == [Path(source)]
    assert index.read(str(untouched)).ref == old_ref
    assert "new evidence" in kb.read(source, full=True).content
    kb.delete(source)
    assert kb.read(source) is None
    index.close()


@pytest.mark.parametrize("operation", ["add", "append", "replace", "read"])
def test_tool_sync_chain_keeps_loop_responsive(tmp_path, monkeypatch, operation):
    from ethan.core import paths
    monkeypatch.setattr(paths, "user_data_dir", lambda: tmp_path / "profile")
    kb = FilesystemKnowledgeBase(tmp_path / "vault")
    source = kb.add("Target", "original")
    main_thread = threading.get_ident()
    entered = threading.Event()
    release = threading.Event()

    def backend(*args, **kwargs):
        assert threading.get_ident() != main_thread
        entered.set()
        assert release.wait(2), "event loop could not release worker"
        return kb

    monkeypatch.setattr(tools, "_kb_for", backend)
    method = {"add": "add", "append": "append", "replace": "update", "read": "read"}[operation]
    original = getattr(kb, method)

    def checked(*args, **kwargs):
        assert threading.get_ident() != main_thread
        return original(*args, **kwargs)

    monkeypatch.setattr(kb, method, checked)

    async def run():
        if operation == "add":
            coro = tools.KnowledgeAddTool().run("New", "fresh evidence")
        elif operation == "read":
            coro = tools.KnowledgeReadTool().run(source, full=True)
        else:
            coro = tools.KnowledgeEditTool().run(source, "fresh evidence", mode=operation)
        task = asyncio.create_task(coro)
        try:
            async def wait_entered():
                while not entered.is_set():
                    await asyncio.sleep(0.001)
            await asyncio.wait_for(wait_entered(), timeout=1)
            # This loop tick happens while synchronous backend work is blocked.
            await asyncio.sleep(0)
            assert not task.done()
        finally:
            release.set()
        result = await asyncio.wait_for(task, timeout=5)
        assert result

    asyncio.run(run())
    for index in getattr(kb, "_indexes", {}).values():
        index.close()


def test_hybrid_index_initialization_off_loop(tmp_path, monkeypatch):
    from ethan.core import paths
    monkeypatch.setattr(paths, "user_data_dir", lambda: tmp_path / "profile")
    kb = FilesystemKnowledgeBase(tmp_path / "vault")
    kb.add("Target", "fresh evidence")
    main_thread = threading.get_ident()
    original = kb._get_index

    def checked():
        assert threading.get_ident() != main_thread
        return original()

    monkeypatch.setattr(kb, "_get_index", checked)
    monkeypatch.setattr(kb, "_schedule_vectors", lambda index: None)
    assert asyncio.run(kb.hybrid_search("fresh evidence"))
    for index in kb._indexes.values():
        index.close()
