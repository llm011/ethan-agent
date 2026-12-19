"""归档库只读浏览、详情与跨库搜索的契约。

锁住的行为：
- GET /sessions/archives/{file}/sessions 列出指定归档库（q/筛选/分页均生效，total 正确）
- GET /sessions/archives/{file}/sessions/{sid} 返回与主库详情一致的消息字段，
  缺列的老归档库也能读，未知文件 / 未知会话返回 404
- 归档库只读打开：请求前后 archive 文件 mtime/大小不变，不产生 -wal/-shm
- GET /sessions/search 跨主库+全部归档合并，按 id 去重（主库优先）、updated_at DESC
- 跨库搜索支持 offset 分页与 source/category/has_images 等过滤
- 归档消息的 intermediate / tool-raw 只读接口可用
- 非法文件名（../）被拒绝，不会越权读其它文件
"""

from __future__ import annotations

import asyncio
import sqlite3
import time

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from ethan.interface.routers import session_archives as archives_mod
from ethan.interface.routers import sessions as sessions_mod
from ethan.interface.routers.deps import verify_token
from ethan.memory.session import SessionStore
from ethan.providers.base import Message


@pytest.fixture()
def store(tmp_path, monkeypatch):
    s = SessionStore(db_path=tmp_path / "sessions.db")

    async def _init():
        await s.init()

    asyncio.run(_init())

    async def _fake_store():
        return s

    monkeypatch.setattr(sessions_mod, "get_session_store", _fake_store)
    monkeypatch.setattr(archives_mod, "get_session_store", _fake_store)
    monkeypatch.setattr(
        "ethan.core.paths.user_session_archive_dir", lambda: tmp_path / "archive"
    )
    yield s
    asyncio.run(s.close())


@pytest.fixture()
def client(store):
    app = FastAPI()
    # 与 api.py 相同顺序：归档路由必须在前，否则 /sessions/search 会被 {session_id} 吞掉
    app.include_router(archives_mod.router)
    app.include_router(sessions_mod.router)
    app.dependency_overrides[verify_token] = lambda: ""
    return TestClient(app, raise_server_exceptions=False)


def _mk(
    store,
    sid: str,
    *,
    title: str,
    content: str,
    updated_at: float,
    source: str = "web",
    mode: str = "",
    with_image: bool = False,
    with_tool: bool = False,
):
    async def _run():
        await store.create_with_id(sid, model="m", source=source, mode=mode)
        await store.update_title(sid, title)
        if with_tool:
            msg = Message(role="assistant", content="")
            msg.tool_calls = [__import__("ethan.providers.base", fromlist=["ToolCall"]).ToolCall(
                id="call-1", name="read", arguments={"path": "a.txt"}
            )]
            await store.save_message(sid, msg)
            await store.save_message(
                sid, Message(role="tool", content="tool-result", tool_call_id="call-1")
            )
        await store.save_message(
            sid,
            Message(
                role="user", content=content,
                images=[{"data": "aGVsbG8=", "media_type": "image/png"}] if with_image else None,
            ),
        )
        await store._db.execute(
            "UPDATE sessions SET created_at=?, updated_at=?, source=?, mode=? WHERE id=?",
            (updated_at - 100, updated_at, source, mode, sid),
        )
        await store._db.commit()

    asyncio.run(_run())


def _archive(store, days: int = 30):
    """调用现有归档逻辑产出一个归档库，返回文件名。"""
    from ethan.memory.session_archive import archive_old_sessions

    result = asyncio.run(archive_old_sessions(store, days))
    assert result["archive_file"]
    return result["archive_file"]


def test_archive_browse_list_and_filters(client, store):
    old_ts = time.time() - 60 * 86400
    _mk(store, "a1", title="归档苹果", content="旧苹果", updated_at=old_ts)
    _mk(store, "a2", title="归档定时", content="旧定时", updated_at=old_ts,
        source="schedule")
    _mk(store, "a3", title="归档图片", content="旧图", updated_at=old_ts, with_image=True)
    file = _archive(store)

    res = client.get(f"/sessions/archives/{file}/sessions")
    assert res.status_code == 200
    body = res.json()
    assert body["file"] == file
    assert body["total"] == 3
    assert {s["id"] for s in body["sessions"]} == {"a1", "a2", "a3"}

    # q 搜索 + snippet 命中消息内容
    res = client.get(f"/sessions/archives/{file}/sessions", params={"q": "苹果"})
    hits = res.json()["sessions"]
    assert [s["id"] for s in hits] == ["a1"]
    assert hits[0]["snippet"] == "旧苹果"

    # 过滤语义与主库一致：source / scheduled / has_images
    res = client.get(f"/sessions/archives/{file}/sessions", params={"source": "schedule"})
    assert [s["id"] for s in res.json()["sessions"]] == ["a2"]
    res = client.get(
        f"/sessions/archives/{file}/sessions", params={"category": "scheduled"}
    )
    assert [s["id"] for s in res.json()["sessions"]] == ["a2"]
    res = client.get(f"/sessions/archives/{file}/sessions", params={"has_images": "true"})
    assert [s["id"] for s in res.json()["sessions"]] == ["a3"]

    # 分页
    res = client.get(
        f"/sessions/archives/{file}/sessions", params={"limit": 1, "offset": 1}
    )
    body = res.json()
    assert body["total"] == 3 and len(body["sessions"]) == 1


def test_archive_browse_is_read_only(client, store):
    _mk(store, "old", title="旧", content="旧", updated_at=time.time() - 60 * 86400)
    file = _archive(store)
    path = store._db_path.parent / "archive" / file
    before = (path.stat().st_size, path.stat().st_mtime)
    for _ in range(3):
        assert client.get(f"/sessions/archives/{file}/sessions").status_code == 200
    after = (path.stat().st_size, path.stat().st_mtime)
    assert after == before
    assert not (path.parent / (file + "-wal")).exists()
    assert not (path.parent / (file + "-shm")).exists()


def test_archive_session_detail_matches_fields(client, store):
    _mk(store, "old", title="归档详情", content="内容", updated_at=time.time() - 60 * 86400,
        with_image=True, with_tool=True)
    file = _archive(store)
    res = client.get(f"/sessions/archives/{file}/sessions/old")
    assert res.status_code == 200
    body = res.json()
    assert body["id"] == "old" and body["title"] == "归档详情"
    assert body["is_archived"] is True and body["archive_file"] == file
    assert body["active_run"] is False and body["has_more"] is False
    roles = [m["role"] for m in body["messages"]]
    assert "user" in roles and "assistant" in roles
    user_msg = next(m for m in body["messages"] if m["role"] == "user")
    assert user_msg["images"] and "data" in user_msg["images"][0]
    assistant_msg = next(m for m in body["messages"] if m["role"] == "assistant")
    assert assistant_msg["tool_steps"] == []
    assert {"id", "content", "created_at", "images", "files", "status"} <= set(user_msg)


def test_archive_detail_404_for_unknown_file_or_session(client, store):
    _mk(store, "old", title="旧", content="旧", updated_at=time.time() - 60 * 86400)
    file = _archive(store)
    assert client.get(f"/sessions/archives/{file}/sessions/nope").status_code == 404
    assert client.get("/sessions/archives/nope.db/sessions").status_code == 404
    # 目录穿越：不能解析到 archive 之外
    sep = "%2F"
    traversal = f"..{sep}..{sep}sessions.db"
    assert client.get(f"/sessions/archives/{traversal}/sessions").status_code == 404


def test_cross_db_search_merges_and_dedupes(client, store):
    old_ts = time.time() - 60 * 86400
    _mk(store, "archived", title="归档苹果", content="归档苹果内容", updated_at=old_ts)
    _mk(store, "both", title="两端苹果", content="两端苹果内容", updated_at=old_ts)
    _mk(store, "main", title="主库苹果", content="主库苹果内容", updated_at=time.time())
    file = _archive(store)
    # 模拟「归档后又恢复到主库」：主库与归档都有 both（主库更新）
    _mk(store, "both", title="两端苹果新版", content="两端苹果新版", updated_at=time.time())

    res = client.get("/sessions/search", params={"q": "苹果"})
    assert res.status_code == 200
    body = res.json()
    ids = [s["id"] for s in body["sessions"]]
    assert set(ids) == {"archived", "both", "main"}
    assert len(ids) == len(set(ids)) == 3
    # 主库优先：both 取主库的新标题，不带归档标识
    both = next(s for s in body["sessions"] if s["id"] == "both")
    assert both["title"] == "两端苹果新版"
    assert both["is_archived"] is False and both["archive_file"] is None
    # 归档会话带 archive_file
    archived = next(s for s in body["sessions"] if s["id"] == "archived")
    assert archived["is_archived"] is True and archived["archive_file"] == file
    # updated_at DESC
    times = [s["updated_at"] for s in body["sessions"]]
    assert times == sorted(times, reverse=True)
    assert body["total"] == 3

    # 同搜索走 session 路由仍能精确命中，不会被 /sessions/search 抢走
    res2 = client.get("/sessions/search", params={"q": "主库苹果"})
    assert [s["id"] for s in res2.json()["sessions"]] == ["main"]


def test_cross_db_search_paginates_across_dbs(client, store):
    old_ts = time.time() - 60 * 86400
    for i in range(3):
        _mk(store, f"old{i}", title=f"苹果旧{i}", content=f"苹果旧{i}", updated_at=old_ts + i)
    _archive(store)
    for i in range(3):
        _mk(store, f"new{i}", title=f"苹果新{i}", content=f"苹果新{i}",
            updated_at=time.time() - 300 + i)

    first = client.get("/sessions/search", params={"q": "苹果", "limit": 2, "offset": 0}).json()
    second = client.get("/sessions/search", params={"q": "苹果", "limit": 2, "offset": 2}).json()
    third = client.get("/sessions/search", params={"q": "苹果", "limit": 2, "offset": 4}).json()
    assert first["total"] == second["total"] == third["total"] == 6
    seen = [s["id"] for s in first["sessions"] + second["sessions"] + third["sessions"]]
    assert len(seen) == 6 and len(set(seen)) == 6
    # 新会话在前
    assert [s["id"] for s in first["sessions"]] == ["new2", "new1"]


def test_cross_db_search_rejects_empty_query(client):
    res = client.get("/sessions/search", params={"q": "   "})
    assert res.status_code == 200
    assert res.json() == {"sessions": [], "total": 0}


def test_archive_message_tool_raw_and_intermediate(client, store):
    _mk(store, "old", title="工具", content="内容", updated_at=time.time() - 60 * 86400,
        with_tool=True)
    file = _archive(store)
    detail = client.get(f"/sessions/archives/{file}/sessions/old").json()
    assistant_msg = next(m for m in detail["messages"] if m["role"] == "assistant")

    res = client.get(
        f"/sessions/archives/{file}/sessions/old/messages/{assistant_msg['id']}/tool-raw",
        params={"field": "both"},
    )
    assert res.status_code == 200
    body = res.json()
    assert '"a.txt"' in body["args"]
    assert body["result"] == "tool-result"

    # 没有 intermediate blob 时返回 404（不是 500）
    res = client.get(
        f"/sessions/archives/{file}/sessions/old/messages/{assistant_msg['id']}/intermediate"
    )
    assert res.status_code == 404


def test_archive_older_schema_missing_columns(client, store, tmp_path):
    """老归档库缺 source/mode 等列时仍能浏览（兜底默认值，不因缺列 500）。"""
    _mk(store, "old", title="老库", content="老库内容", updated_at=time.time() - 60 * 86400)
    file = _archive(store)
    path = store._db_path.parent / "archive" / file
    with sqlite3.connect(path) as conn:
        # 删列受 SQLite 版本限制；改用改名后的新表验证兜底分支
        conn.execute("ALTER TABLE sessions RENAME TO sessions_full")
        conn.execute(
            "CREATE TABLE sessions (id TEXT PRIMARY KEY, title TEXT, model TEXT, "
            "created_at REAL, updated_at REAL)"
        )
        conn.execute(
            "INSERT INTO sessions SELECT id, title, model, created_at, updated_at FROM sessions_full"
        )
        conn.commit()
    res = client.get(f"/sessions/archives/{file}/sessions")
    assert res.status_code == 200
    sessions = res.json()["sessions"]
    assert [s["id"] for s in sessions] == ["old"]
    assert sessions[0]["source"] == "web" and sessions[0]["mode"] == ""

    detail = client.get(f"/sessions/archives/{file}/sessions/old")
    assert detail.status_code == 200
    assert detail.json()["id"] == "old"
