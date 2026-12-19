"""Local write serialization and exclusive creation, using temporary vaults."""
import asyncio
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

import pytest

from ethan.knowledge.filesystem import FilesystemKnowledgeBase
from ethan.knowledge.obsidian import ObsidianKnowledgeBase
from ethan.knowledge.write_lock import create_note
from ethan.tools.builtin import knowledge as tools


@pytest.fixture(params=[FilesystemKnowledgeBase, ObsidianKnowledgeBase])
def backends(request, tmp_path, monkeypatch):
    from ethan.core import paths
    monkeypatch.setattr(paths, "user_data_dir", lambda: tmp_path / "profile")
    root = tmp_path / "vault"
    # Distinct instances with equivalent canonical roots must share a lock.
    return request.param(root), request.param(root / ".")


@pytest.mark.parametrize("operation", ["add", "append"])
def test_threaded_tools_preserve_all_writes(backends, monkeypatch, operation):
    first, second = backends
    source = first.add("Original", "BASE")
    main = threading.get_ident()
    choice = threading.local()

    def backend(*args, **kwargs):
        assert threading.get_ident() != main
        choice.count = getattr(choice, "count", 0) + 1
        return first if choice.count % 2 else second

    monkeypatch.setattr(tools, "_kb_for", backend)
    # Widen the former append snapshot race without blocking a correctly
    # serialized writer waiting outside the critical section.
    for instance in backends:
        original = instance.get

        def get(ref, original=original):
            item = original(ref)
            time.sleep(0.01)
            return item

        monkeypatch.setattr(instance, "get", get)

    async def run():
        if operation == "add":
            return await asyncio.gather(*(
                tools.KnowledgeAddTool().run("Same", f"TOKEN_{n:02d}")
                for n in range(8)
            ))
        return await asyncio.gather(*(
            tools.KnowledgeEditTool().run(source, f"TOKEN_{n:02d}")
            for n in range(8)
        ))

    results = asyncio.run(run())
    text = "\n".join(p.read_text() for p in first._dir.glob("*.md"))
    for n in range(8):
        assert text.count(f"TOKEN_{n:02d}") == 1
    if operation == "add":
        # Same title merges into one note; every write must still survive.
        assert len(set(results)) == 1
        assert sorted(p.name for p in first._dir.glob("*.md")) == ["original.md", "same.md"]


@pytest.mark.parametrize("operation", ["add", "update", "delete", "append"])
def test_complete_backend_write_holds_cross_instance_lock(backends, monkeypatch, operation):
    first, second = backends
    source = first.add("Original", "BASE")
    entered = threading.Event()
    release = threading.Event()
    contender_started = threading.Event()
    contender_entered = threading.Event()
    calls = 0

    def invalidate():
        entered.set()
        assert release.wait(5)

    # append's first source read must already hold the lock. For other writes,
    # pause inside invalidation, which must remain inside the write boundary.
    if operation == "append":
        original = first.get

        def get(ref):
            nonlocal calls
            item = original(ref)
            calls += 1
            if calls == 1:
                entered.set()
                assert release.wait(5)
            return item

        monkeypatch.setattr(first, "get", get)
    else:
        monkeypatch.setattr(first, "_invalidate_index", invalidate)
    monkeypatch.setattr(second, "_invalidate_index", contender_entered.set)

    def write():
        if operation == "add":
            return first.add("New", "NEW")
        if operation == "update":
            return first.update(source, "Original", "NEW")
        if operation == "delete":
            return first.delete(source)
        return first.append(source, "NEW")

    def contender():
        contender_started.set()
        return second.add("Contender", "OTHER")

    with ThreadPoolExecutor(max_workers=2) as pool:
        first_job = pool.submit(write)
        try:
            assert entered.wait(5)
            second_job = pool.submit(contender)
            assert contender_started.wait(5)
            assert not contender_entered.wait(0.1)
        finally:
            release.set()
        first_job.result(timeout=5)
        second_job.result(timeout=5)
    assert contender_entered.is_set()


def test_exclusive_creation_retries_collision_without_overwriting(tmp_path):
    original = tmp_path / "same.md"
    original.write_text("EXISTING")
    # No preflight exists() check is required; failed exclusive opens retry.
    with patch.object(Path, "exists", side_effect=AssertionError("preflight")):
        with ThreadPoolExecutor(max_workers=8) as pool:
            notes = list(pool.map(lambda n: create_note(tmp_path, "same", f"TOKEN_{n}"), range(16)))
    assert original.read_text() == "EXISTING"
    assert len(set(notes)) == 16
    assert {p.read_text() for p in notes} == {f"TOKEN_{n}" for n in range(16)}


def test_http_add_and_tool_add_share_backend_protection(backends, monkeypatch):
    from ethan.interface.routers import knowledge as routes
    first, second = backends
    monkeypatch.setattr(routes, "get_knowledge_manager", lambda *a: first)
    monkeypatch.setattr(tools, "_kb_for", lambda *a, **kw: second)

    async def run():
        return await asyncio.gather(*(
            routes.add_knowledge(routes.KnowledgeAddRequest(title="Same", content=f"HTTP_{n}"), "")
            if n % 2 else tools.KnowledgeAddTool().run("Same", f"TOOL_{n}")
            for n in range(12)
        ))

    results = asyncio.run(run())
    sources = [r["source"] if isinstance(r, dict) else r.removeprefix("Saved to knowledge base: ")
               for r in results]
    # Same title merges into one note instead of scattering numbered copies.
    assert len(set(sources)) == 1
    text = "\n".join(Path(p).read_text() for p in set(sources))
    for n in range(12):
        assert (f"HTTP_{n}" if n % 2 else f"TOOL_{n}") in text


def test_write_error_releases_lock(backends, monkeypatch):
    first, second = backends
    with patch.object(first, "_invalidate_index", side_effect=RuntimeError("sentinel")):
        with pytest.raises(RuntimeError, match="sentinel"):
            first.add("First", "ONE")
    with ThreadPoolExecutor(max_workers=1) as pool:
        source = pool.submit(second.add, "Second", "TWO").result(timeout=5)
    assert Path(source).read_text().endswith("TWO")


def test_repeated_add_merges_instead_of_numbered_copies(backends):
    """A daily sync reusing one title must grow the same note, not scatter copies."""
    first, _ = backends
    paths = [first.add("群同步", f"第{n}天内容", tags=["life"]) for n in range(3)]
    assert len(set(paths)) == 1
    assert list(first._dir.rglob("*.md")) == [Path(paths[0])]
    text = Path(paths[0]).read_text(encoding="utf-8")
    for n in range(3):
        assert text.count(f"第{n}天内容") == 1
    assert text.count("# 群同步") == 1
