"""会话来源（source）多值筛选与 Orca 来源标记测试。

- store 层：`list_recent` / `search` / `count_search` 的 `source` 支持逗号分隔多值，
  聚合筛选 `acp,orca,pi_bridge,orca-pi` 能同时命中四种来源且不混入 web/cli。
- API 层：`/sessions?source=acp,orca,pi_bridge,orca-pi` 的 `total` 是过滤后的总数。
- pi_bridge：Orca 环境变量 / 扩展参数存在时新会话记 `orca-pi`，普通调用记 `pi_bridge`。
"""
from __future__ import annotations

import asyncio

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from ethan.interface.routers import sessions as sessions_mod
from ethan.interface.routers.deps import verify_token
from ethan.memory.session import SessionStore
from ethan.providers.base import Message

AGG_SOURCE = "acp,orca,pi_bridge,orca-pi"


async def _mk_store(tmp_path):
    store = SessionStore(db_path=tmp_path / "sessions.db")
    await store.init()
    return store


async def _seed(store: SessionStore):
    """建各来源各一条会话，外加 web/cli 作为不应命中的对照。"""
    for src in ["acp", "orca", "pi_bridge", "orca-pi", "web", "cli"]:
        sid = f"s_{src.replace('-', '_')}"
        await store.create_with_id(sid, "m", source=src, mode="", title=f"tit-{src}")
        await store.save_message(sid, Message(role="user", content=f"hello-{src} world"))


def test_store_multi_source_filter(tmp_path):
    async def _run():
        store = await _mk_store(tmp_path)
        await _seed(store)
        rows = await store.list_recent(50, 0, source=AGG_SOURCE)
        got = {s.source for s in rows}
        assert got == {"acp", "orca", "pi_bridge", "orca-pi"}
        assert rows.total == 4

        # 分页：limit=2，total 仍是过滤后的总数
        page = await store.list_recent(2, 0, source=AGG_SOURCE)
        assert len(page) == 2 and page.total == 4

        # 单值语义不变：只命中 acp
        single = await store.list_recent(50, 0, source="acp")
        assert {s.source for s in single} == {"acp"} and single.total == 1

        # 空串 = 不过滤
        all_rows = await store.list_recent(50, 0)
        assert all_rows.total == 6

    asyncio.run(_run())


def test_store_multi_source_filter_search(tmp_path):
    async def _run():
        store = await _mk_store(tmp_path)
        await _seed(store)
        hits = await store.search("hello", 50, source=AGG_SOURCE)
        got = {s.source for s in hits}
        assert got == {"acp", "orca", "pi_bridge", "orca-pi"}
        assert await store.count_search("hello", source=AGG_SOURCE) == 4
        # 单值搜索
        assert await store.count_search("hello", source="orca") == 1
        # 不含聚合外来源
        assert "web" not in {s.source for s in hits}

    asyncio.run(_run())


def test_store_multi_source_filter_blank_parts_ignored(tmp_path):
    """逗号列表里的空白项被忽略，不引入空 source 匹配。"""

    async def _run():
        store = await _mk_store(tmp_path)
        await _seed(store)
        rows = await store.list_recent(50, 0, source=" acp , , orca ")
        assert {s.source for s in rows} == {"acp", "orca"}
        assert rows.total == 2

    asyncio.run(_run())


@pytest.fixture()
def api_client(tmp_path, monkeypatch):
    store = asyncio.run(_mk_store(tmp_path))
    asyncio.run(_seed(store))

    async def _fake_store():
        return store

    monkeypatch.setattr(sessions_mod, "get_session_store", _fake_store)
    app = FastAPI()
    app.include_router(sessions_mod.router)
    app.dependency_overrides[verify_token] = lambda: "u1"
    yield TestClient(app), store
    asyncio.run(store.close())


def test_api_sessions_multi_source_filter_and_total(api_client):
    client, _ = api_client
    r = client.get("/sessions", params={"source": AGG_SOURCE})
    assert r.status_code == 200
    data = r.json()
    assert {s["source"] for s in data["sessions"]} == {"acp", "orca", "pi_bridge", "orca-pi"}
    assert data["total"] == 4

    # 分页 total 是过滤后的总数（不是全库 6 条）
    r2 = client.get("/sessions", params={"source": AGG_SOURCE, "limit": 2, "offset": 0})
    data2 = r2.json()
    assert len(data2["sessions"]) == 2
    assert data2["total"] == 4

    # 单值 source 兼容
    r3 = client.get("/sessions", params={"source": "acp"})
    data3 = r3.json()
    assert [s["source"] for s in data3["sessions"]] == ["acp"]
    assert data3["total"] == 1

    # q 搜索路径同样支持多值
    r4 = client.get("/sessions", params={"q": "hello", "source": AGG_SOURCE})
    data4 = r4.json()
    assert {s["source"] for s in data4["sessions"]} == {"acp", "orca", "pi_bridge", "orca-pi"}
    assert data4["total"] == 4


# ── pi_bridge 来源判定 ────────────────────────────────────────────────


def _clear_orca_env(monkeypatch):
    import ethan.pi_bridge.session as pb

    for key in pb._ORCA_ENV_KEYS:
        monkeypatch.delenv(key, raising=False)
    monkeypatch.delenv("ORCA_PI_PREFILL", raising=False)


def test_pi_bridge_source_default_is_pi_bridge(monkeypatch):
    from ethan.pi_bridge.cli_args import PiCliOptions
    from ethan.pi_bridge.session import detect_bridge_source

    _clear_orca_env(monkeypatch)
    assert detect_bridge_source(PiCliOptions()) == "pi_bridge"
    assert detect_bridge_source(PiCliOptions(extensions=["/usr/lib/pi/ext"]) ) == "pi_bridge"


def test_pi_bridge_source_orca_env(monkeypatch):
    from ethan.pi_bridge.session import detect_bridge_source

    for key in (
        "ORCA_AGENT_SESSION_ID",
        "ORCA_STRUCTURED_SESSION",
        "ORCA_TERMINAL_HANDLE",
        "ORCA_PI_CODING_AGENT_DIR",
        "ORCA_PI_PREFILL",
        "ORCA_WORKSPACE_ID",
    ):
        _clear_orca_env(monkeypatch)
        monkeypatch.setenv(key, "1")
        assert detect_bridge_source() == "orca-pi", key


def test_pi_bridge_source_orca_extension_arg(monkeypatch):
    from ethan.pi_bridge.cli_args import PiCliOptions
    from ethan.pi_bridge.session import detect_bridge_source

    _clear_orca_env(monkeypatch)
    opts = PiCliOptions(extensions=["/Applications/Orca.app/Contents/Resources/ext/orca-pi-extension.js"])
    assert detect_bridge_source(opts) == "orca-pi"


def test_pi_bridge_creates_source_in_store(tmp_path, monkeypatch):
    """真实 SQLite：Orca 环境新建会话写 orca-pi；普通环境写 pi_bridge；resume 不覆盖已有来源。"""
    from ethan.memory import session as session_mod
    from ethan.pi_bridge.cli_args import PiCliOptions
    from ethan.pi_bridge.jsonl import PiSessionFile
    from ethan.pi_bridge.session import PiBridgeSession, detect_bridge_source

    async def _run():
        store = SessionStore(db_path=tmp_path / "sessions.db")
        await store.init()

        # patch get_session_store 返回测试库
        orig = session_mod.get_session_store

        async def _fake():
            return store

        session_mod.get_session_store = _fake
        try:
            # 1) 新会话（普通环境）→ pi_bridge
            _clear_orca_env(monkeypatch)
            pi_file = PiSessionFile(
                tmp_path / "n1.jsonl", str(tmp_path), "pi-1", "ethan_n1", "p", "m", "off",
                create_new=True,
            )
            sess = PiBridgeSession(
                pi_file, model_arg="m", pi_model_ref=("p", "m"), source=detect_bridge_source(PiCliOptions())
            )
            await sess._ensure_ethan_session_in_store(store)
            row = await store.load("ethan_n1")
            assert row.source == "pi_bridge"

            # 2) 新会话（Orca 拉起的 opts）→ orca-pi
            monkeypatch.setenv("ORCA_AGENT_SESSION_ID", "x")
            opts = PiCliOptions()
            pi_file2 = PiSessionFile(
                tmp_path / "n2.jsonl", str(tmp_path), "pi-2", "ethan_n2", "p", "m", "off",
                create_new=True,
            )
            sess2 = PiBridgeSession(
                pi_file2, model_arg="m", pi_model_ref=("p", "m"), source=detect_bridge_source(opts)
            )
            await sess2._ensure_ethan_session_in_store(store)
            row2 = await store.load("ethan_n2")
            assert row2.source == "orca-pi"

            # 3) resume 已有 pi_bridge 会话（即使当前是 Orca 环境）不覆盖原 source
            pi_file3 = PiSessionFile(
                tmp_path / "n1.jsonl", str(tmp_path), "pi-1", "ethan_n1", "p", "m", "off",
            )
            pi_file3.entries = list(pi_file.entries)
            sess3 = PiBridgeSession(
                pi_file3, model_arg="m", pi_model_ref=("p", "m"), source=detect_bridge_source(opts)
            )
            await sess3._ensure_ethan_session_in_store(store)
            row3 = await store.load("ethan_n1")
            assert row3.source == "pi_bridge", "resume 不应覆盖已存在会话的来源"
        finally:
            session_mod.get_session_store = orig
            await store.close()

    monkeypatch.setenv("ETHAN_DATA_DIR", str(tmp_path))
    asyncio.run(_run())


def test_api_search_route_multi_source_filter(tmp_path, monkeypatch):
    """归档搜索路由 `/sessions/search` 走同一套 _session_filter_clauses，同样支持多值。"""
    from ethan.interface.routers import session_archives as archives_mod

    store = asyncio.run(_mk_store(tmp_path))
    asyncio.run(_seed(store))

    async def _fake_store():
        return store

    monkeypatch.setattr(archives_mod, "get_session_store", _fake_store)
    monkeypatch.setattr("ethan.memory.session.list_archived_dbs", lambda: [])
    app = FastAPI()
    app.include_router(archives_mod.router)
    app.dependency_overrides[verify_token] = lambda: "u1"
    client = TestClient(app)
    try:
        r = client.get("/sessions/search", params={"q": "hello", "source": AGG_SOURCE})
        assert r.status_code == 200
        data = r.json()
        assert {s["source"] for s in data["sessions"]} == {"acp", "orca", "pi_bridge", "orca-pi"}
        assert data["total"] == 4

        r2 = client.get("/sessions/search", params={"q": "hello", "source": "acp"})
        assert [s["source"] for s in r2.json()["sessions"]] == ["acp"]
    finally:
        asyncio.run(store.close())


def test_api_archive_list_multi_source_filter(tmp_path, monkeypatch):
    """归档库列表 `/sessions/archives/{file}/sessions` 也用同一套过滤 SQL 生成器。"""
    import sqlite3

    from ethan.interface.routers import session_archives as archives_mod

    archive_path = tmp_path / "sessions.2026-01-01~2026-02-01.db"
    conn = sqlite3.connect(archive_path)
    conn.executescript(
        """
        CREATE TABLE sessions (
            id TEXT PRIMARY KEY, title TEXT, model TEXT,
            created_at REAL, updated_at REAL, source TEXT, mode TEXT
        );
        CREATE TABLE messages (
            id INTEGER PRIMARY KEY AUTOINCREMENT, session_id TEXT, role TEXT,
            content TEXT, created_at REAL
        );
        """
    )
    for i, src in enumerate(["acp", "orca", "pi_bridge", "orca-pi", "web"]):
        conn.execute(
            "INSERT INTO sessions (id, title, model, created_at, updated_at, source, mode) VALUES (?,?,'m',?,?,?, '')",
            (f"a_{i}", f"归档-{src}", 1000.0 + i, 1000.0 + i, src),
        )
    conn.commit()
    conn.close()

    store = asyncio.run(_mk_store(tmp_path / "main"))
    monkeypatch.setattr(archives_mod, "_resolve", lambda name: archive_path)

    async def _fake_store():
        return store

    monkeypatch.setattr(archives_mod, "get_session_store", _fake_store)
    app = FastAPI()
    app.include_router(archives_mod.router)
    app.dependency_overrides[verify_token] = lambda: "u1"
    client = TestClient(app)
    try:
        r = client.get(
            f"/sessions/archives/{archive_path.name}/sessions",
            params={"source": AGG_SOURCE},
        )
        assert r.status_code == 200
        data = r.json()
        assert {s["source"] for s in data["sessions"]} == {"acp", "orca", "pi_bridge", "orca-pi"}
        assert data["total"] == 4
    finally:
        asyncio.run(store.close())
