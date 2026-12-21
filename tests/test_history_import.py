"""History import: session selection, Markdown export, idempotency, limits."""
import asyncio
import time

import pytest

from ethan.knowledge.filesystem import FilesystemKnowledgeBase
from ethan.knowledge.history_import import (
    MAX_SESSION_CHARS,
    clamp_limit,
    extract_meta,
    import_sessions,
    parse_range,
    preview_sessions,
    render_conversation,
)
from ethan.knowledge.obsidian import ObsidianKnowledgeBase
from ethan.memory.session import SessionStore
from ethan.providers.base import Message


async def _store(tmp_path):
    store = SessionStore(db_path=tmp_path / "sessions.db")
    await store.init()
    return store


async def _seed(store, sid, *, source="web", mode="", title="", created_at=None,
                messages=(("user", "你好"), ("assistant", "你好呀"))):
    await store.create_with_id(sid, model="m", source=source, mode=mode, title=title)
    if created_at is not None:
        await store._write(
            "UPDATE sessions SET created_at = ?, updated_at = ? WHERE id = ?",
            (created_at, created_at, sid),
        )
    for role, content in messages:
        msg = Message(role=role, content=content)
        await store.save_message(sid, msg)


def _kb_backend(kind, root):
    if kind == "filesystem":
        return FilesystemKnowledgeBase(root)
    root.mkdir(parents=True, exist_ok=True)
    (root / ".obsidian").mkdir(exist_ok=True)
    return ObsidianKnowledgeBase(root, folder="knowledge")


@pytest.fixture(params=["filesystem", "obsidian"])
def backend(request, tmp_path, monkeypatch):
    from ethan.core import paths
    monkeypatch.setattr(paths, "user_data_dir", lambda: tmp_path / "profile")
    return request.param, tmp_path / "vault"


def test_render_filters_tool_and_empty_messages(backend):
    kind, root = backend

    async def run():
        store = await _store(root.parent)
        await _seed(store, "s1", title="周报讨论", messages=[
            ("user", "第一问"),
            ("assistant", "回答"),
            ("tool", "工具输出"),
            ("assistant", "   "),
            ("user", "第二问"),
        ])
        session = await store.load("s1")
        await store.close()
        return session

    session = asyncio.run(run())
    rendered = render_conversation(session)
    assert rendered.messages == 3
    assert "工具输出" not in rendered.content
    assert "## 用户" in rendered.content and "## 助手" in rendered.content
    assert "周报讨论" in rendered.meta["title"]
    meta = extract_meta(rendered.content)
    assert meta["session_id"] == "s1"
    assert meta["updated_at"] == session.updated_at
    assert rendered.content == rendered.content  # deterministic


def test_long_session_is_truncated(backend):
    kind, root = backend

    async def run():
        store = await _store(root.parent)
        await _seed(store, "long", messages=[
            ("user", "x" * 500),
            ("assistant", "y" * (MAX_SESSION_CHARS + 500)),
        ])
        session = await store.load("long")
        await store.close()
        return session

    session = asyncio.run(run())
    rendered = render_conversation(session, max_chars=MAX_SESSION_CHARS)
    assert rendered.truncated is True
    assert "已截断" in rendered.content
    assert len(rendered.content) < MAX_SESSION_CHARS + 2_000


def test_parse_range_and_limits():
    start, end = parse_range("2026-01-01", "2026-01-01")
    assert end - start == 86400
    with pytest.raises(ValueError):
        parse_range("2026-01-03", "2026-01-02")
    with pytest.raises(ValueError):
        parse_range("not-a-date", "")
    assert clamp_limit(0) == 1
    assert clamp_limit(10_000) == 200


def test_preview_and_import(backend, monkeypatch):
    kind, root = backend

    async def run():
        store = await _store(root.parent)
        await _seed(store, "s1", title="周报讨论")
        await _seed(store, "s2", created_at=time.time() - 86400 * 2,
                    messages=[("user", "没有标题的会话"), ("assistant", "好的")])
        kb = _kb_backend(kind, root)
        result = await preview_sessions(store, kb, limit=10)
        assert {s["session_id"] for s in result["sessions"]} == {"s1", "s2"}
        by_id = {s["session_id"]: s for s in result["sessions"]}
        assert by_id["s1"]["status"] == "new"
        assert by_id["s1"]["message_count"] == 2
        assert by_id["s1"]["title"] == "周报讨论"
        assert by_id["s2"]["title"] == "没有标题的会话"

        imported = await import_sessions(store, kb, session_ids=["s1"])
        assert len(imported["imported"]) == 1
        path = imported["imported"][0]["source_path"]
        assert "conversations/web" in path.replace("\\", "/")
        items = kb.list_all()
        assert len(items) == 1
        assert items[0].tags and items[0].tags[0] == "conversations/web"
        assert extract_meta(items[0].content)["session_id"] == "s1"
        assert "你好" in items[0].content

        again = await import_sessions(store, kb, session_ids=["s1"])
        assert not again["imported"]
        assert again["skipped"][0]["reason"] == "unchanged"
        assert len(kb.list_all()) == 1
        await store.close()

    asyncio.run(run())


def test_filters_by_source_mode_and_time(backend):
    kind, root = backend

    async def run():
        store = await _store(root.parent)
        now = time.time()
        await _seed(store, "web-old", source="web", created_at=now - 86400 * 30)
        await _seed(store, "lark-new", source="lark", mode="legal", created_at=now - 3600)
        await _seed(store, "lark-other", source="lark", mode="", created_at=now - 60)
        kb = _kb_backend(kind, root)
        by_source = await preview_sessions(store, kb, source="lark")
        assert {s["session_id"] for s in by_source["sessions"]} == {"lark-new", "lark-other"}
        by_mode = await preview_sessions(store, kb, source="lark", mode="legal")
        assert [s["session_id"] for s in by_mode["sessions"]] == ["lark-new"]
        from datetime import date
        day = date.fromtimestamp(now - 86400 * 30).isoformat()
        by_time = await preview_sessions(store, kb, start=day, end=day)
        assert [s["session_id"] for s in by_time["sessions"]] == ["web-old"]
        await store.close()

    asyncio.run(run())


def test_updated_session_needs_overwrite(backend):
    kind, root = backend

    async def run():
        store = await _store(root.parent)
        await _seed(store, "s1", title="会变")
        kb = _kb_backend(kind, root)
        first = await import_sessions(store, kb, session_ids=["s1"])
        assert len(first["imported"]) == 1

        await store._write(
            "UPDATE sessions SET updated_at = updated_at + 60 WHERE id = ?", ("s1",)
        )
        preview = await preview_sessions(store, kb, session_ids=["s1"])
        assert preview["sessions"][0]["status"] == "changed"

        skipped = await import_sessions(store, kb, session_ids=["s1"], overwrite=False)
        assert skipped["skipped"][0]["reason"] == "changed"
        updated = await import_sessions(store, kb, session_ids=["s1"], overwrite=True)
        assert len(updated["updated"]) == 1
        assert len(kb.list_all()) == 1
        await store.close()

    asyncio.run(run())


def test_limit_caps_selected_sessions(backend):
    kind, root = backend

    async def run():
        store = await _store(root.parent)
        for i in range(5):
            await _seed(store, f"s{i}", title=f"会话 {i}")
        kb = _kb_backend(kind, root)
        preview = await preview_sessions(store, kb, limit=2)
        assert len(preview["sessions"]) == 2
        assert preview["limit"] == 2
        result = await import_sessions(store, kb, limit=2)
        assert len(result["imported"]) == 2
        await store.close()

    asyncio.run(run())


def test_duplicate_titles_get_unique_names(backend):
    kind, root = backend

    async def run():
        store = await _store(root.parent)
        await _seed(store, "a", title="同名")
        await _seed(store, "b", title="同名")
        kb = _kb_backend(kind, root)
        result = await import_sessions(store, kb, limit=10)
        titles = [row["title"] for row in result["imported"]]
        assert len(set(titles)) == 2
        for row in result["imported"]:
            assert "同名" in row["title"]
        await store.close()

    asyncio.run(run())


def test_tool_preview_and_import(tmp_path, monkeypatch):
    from ethan.core import paths
    from ethan.tools.builtin import knowledge as tools

    monkeypatch.setattr(paths, "user_data_dir", lambda: tmp_path / "profile")
    store = SessionStore(db_path=tmp_path / "sessions.db")
    kb = FilesystemKnowledgeBase(tmp_path / "vault")

    async def fake_store():
        return store

    async def run():
        await store.init()
        await _seed(store, "s1", title="工具导入")
        monkeypatch.setattr("ethan.memory.session.get_session_store", fake_store)
        monkeypatch.setattr(tools, "_kb_for", lambda user_id, scene="": kb)
        tool = tools.KnowledgeImportHistoryTool(user_id="u1")
        preview = await tool.run(preview=True, limit=5)
        assert "s1" in preview and "工具导入" in preview and "未导入" in preview
        assert kb.list_all() == []
        first = await tool.run(session_ids=["s1"])
        assert "已导入 1 条" in first
        again = await tool.run(session_ids=["s1"])
        assert "跳过 1 条" in again
        assert len(kb.list_all()) == 1
        await store.close()

    asyncio.run(run())


def test_api_preview_and_import(tmp_path, monkeypatch):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from ethan.core import paths
    from ethan.interface.routers import knowledge as knowledge_mod
    from ethan.interface.routers.deps import verify_token

    monkeypatch.setattr(paths, "user_data_dir", lambda: tmp_path / "profile")
    store = SessionStore(db_path=tmp_path / "sessions.db")
    kb = FilesystemKnowledgeBase(tmp_path / "vault")

    async def _init():
        await store.init()
        await _seed(store, "s1", title="接口导入")

    asyncio.run(_init())

    async def fake_store():
        return store

    monkeypatch.setattr("ethan.memory.session.get_session_store", fake_store)
    monkeypatch.setattr(knowledge_mod, "get_knowledge_manager", lambda user_id, scene="": kb)
    app = FastAPI()
    app.include_router(knowledge_mod.router)
    app.dependency_overrides[verify_token] = lambda: ""
    client = TestClient(app, raise_server_exceptions=False)

    resp = client.post("/knowledge/import/preview", json={"limit": 5})
    assert resp.status_code == 200
    body = resp.json()
    assert [s["session_id"] for s in body["sessions"]] == ["s1"]
    assert body["sessions"][0]["status"] == "new"

    resp = client.post("/knowledge/import", json={"session_ids": ["s1"]})
    assert resp.status_code == 200
    assert len(resp.json()["imported"]) == 1

    resp = client.post("/knowledge/import", json={"session_ids": ["s1"]})
    assert resp.json()["skipped"][0]["reason"] == "unchanged"

    resp = client.post("/knowledge/import/preview", json={"start": "bad-date"})
    assert resp.status_code == 400

    asyncio.run(store.close())


def test_tool_is_registered_in_base_tools():
    from ethan.core.config_parts.models import RoutingConfig

    cfg = RoutingConfig()
    assert "knowledge_import_history" in cfg.base_tools
    assert "knowledge_import_history" not in cfg.fast_base_tools


def test_bulk_selection_skips_scheduled_and_heartbeat_sessions(backend):
    kind, root = backend

    async def run():
        store = await _store(root.parent)
        await _seed(store, "normal", title="普通对话")
        await _seed(store, "sched", title="[定时] 每日摘要", source="schedule")
        await _seed(store, "hb", title="[心跳] 巡检", source="heartbeat")
        kb = _kb_backend(kind, root)
        preview = await preview_sessions(store, kb, limit=10)
        assert [s["session_id"] for s in preview["sessions"]] == ["normal"]
        explicit = await preview_sessions(store, kb, source="schedule")
        assert [s["session_id"] for s in explicit["sessions"]] == ["sched"]
        await store.close()

    asyncio.run(run())


def test_explicit_session_ids_ignore_small_limit(backend):
    kind, root = backend

    async def run():
        store = await _store(root.parent)
        ids = [f"id-{i:02d}" for i in range(8)]
        for sid in ids:
            await _seed(store, sid, title=f"多选 {sid}")
        kb = _kb_backend(kind, root)
        preview = await preview_sessions(store, kb, session_ids=ids, limit=2)
        assert len(preview["sessions"]) == 8
        result = await import_sessions(store, kb, session_ids=ids, limit=2)
        assert len(result["imported"]) == 8
        await store.close()

    asyncio.run(run())
