"""会话结论时清理浏览器截图引用。

背景：browser_page 截图落在 user_data_dir()/browser-shots/shot-*（30min/200 张
自动清理）；file_read 读截图时不再把它复制进长期资产 assets/images，只给卡片
`browser/shot/shot-*.webp`。会话收尾时把这类卡片标记 `expired=True` 并删除对应
临时文件，避免历史过程记录长期指向已不存在的截图。

覆盖：
- cleanup_session_shot_assets 把 cards/tool_steps 里的 shot 卡片标 expired 并删文件
- 已 expired 的卡片幂等跳过
- 非 shot 资产图片不受影响
- 会话结论入口 _maybe_consolidate 会调用清理
"""
from __future__ import annotations

import asyncio
import json
import sqlite3

from ethan.memory.session import SessionStore
from ethan.providers.base import Message


def _shot_card(name: str) -> dict:
    return {
        "type": "image",
        "title": "shot",
        "url": f"browser/shot/{name}",
        "local_path": "",
        "source": "file_read",
        "page_url": "",
        "width": None,
        "height": None,
        "size_kb": None,
    }


def _make_env(tmp_path, monkeypatch):
    shots = tmp_path / "browser-shots"
    shots.mkdir(parents=True)
    (shots / "shot-a.webp").write_bytes(b"A")
    (shots / "shot-b.webp").write_bytes(b"B")
    monkeypatch.setattr("ethan.core.paths.CONFIG_DIR", tmp_path)
    return shots


def _messages_with_shots():
    msg = Message(
        "assistant",
        "done",
        cards=[
            _shot_card("shot-a.webp"),
            {"type": "image", "url": "assets/images/s_1/keep.png"},
        ],
        tool_steps=[
            {
                "tool": "file_read",
                "cards": [
                    _shot_card("shot-b.webp"),
                    {"type": "image", "url": "assets/images/s_1/keep.png"},
                ],
            }
        ],
    )
    return msg


def test_cleanup_marks_shot_cards_expired_and_deletes_files(tmp_path, monkeypatch):
    shots = _make_env(tmp_path, monkeypatch)
    db = tmp_path / "sessions.db"

    async def run():
        store = SessionStore(db)
        await store.init()
        await store.create_with_id("s_shot", model="m", source="web")
        await store.save_message("s_shot", _messages_with_shots())
        # 另一会话不引用 shot
        await store.create_with_id("s_other", model="m", source="web")
        await store.save_message("s_other", Message("assistant", "ok"))
        stats = await store.cleanup_session_shot_assets("s_shot")
        await store.close()
        return stats

    stats = asyncio.run(run())
    assert stats == {"cards": 2, "files": 2}
    assert not (shots / "shot-a.webp").exists()
    assert not (shots / "shot-b.webp").exists()

    conn = sqlite3.connect(db)
    row = conn.execute(
        "SELECT cards, tool_steps FROM messages WHERE session_id='s_shot'"
    ).fetchone()
    conn.close()
    cards = json.loads(row[0])
    assert cards[0]["expired"] is True
    assert cards[0]["url"] == "browser/shot/shot-a.webp"
    # 普通资产图片不动
    assert cards[1] == {"type": "image", "url": "assets/images/s_1/keep.png"}
    steps = json.loads(row[1])
    assert steps[0]["cards"][0]["expired"] is True
    assert steps[0]["cards"][1].get("expired") is None


def test_cleanup_is_idempotent(tmp_path, monkeypatch):
    _make_env(tmp_path, monkeypatch)
    db = tmp_path / "sessions.db"

    async def run():
        store = SessionStore(db)
        await store.init()
        await store.create_with_id("s_shot", model="m", source="web")
        await store.save_message("s_shot", _messages_with_shots())
        first = await store.cleanup_session_shot_assets("s_shot")
        second = await store.cleanup_session_shot_assets("s_shot")
        await store.close()
        return first, second

    first, second = asyncio.run(run())
    assert first == {"cards": 2, "files": 2}
    assert second == {"cards": 0, "files": 0}


def test_shared_shot_file_kept_when_other_session_references_it(tmp_path, monkeypatch):
    """另一个会话仍引用同一张临时截图时，只标记失效不删文件。"""
    shots = _make_env(tmp_path, monkeypatch)
    db = tmp_path / "sessions.db"

    async def run():
        store = SessionStore(db)
        await store.init()
        await store.create_with_id("s_a", model="m", source="web")
        await store.save_message("s_a", Message("assistant", "a", cards=[_shot_card("shot-a.webp")]))
        await store.create_with_id("s_b", model="m", source="web")
        await store.save_message("s_b", Message("assistant", "b", cards=[_shot_card("shot-a.webp")]))
        stats = await store.cleanup_session_shot_assets("s_a")
        await store.close()
        return stats

    stats = asyncio.run(run())
    assert stats == {"cards": 1, "files": 0}
    assert (shots / "shot-a.webp").is_file()


def test_maybe_consolidate_triggers_shot_cleanup(tmp_path, monkeypatch):
    """会话结论入口 _maybe_consolidate 应在 minimal 提前返回前清理截图引用。"""
    from ethan.interface.routers import tasks

    called = []

    class FakeStore:
        async def cleanup_session_shot_assets(self, session_id):
            called.append(session_id)
            return {"cards": 0, "files": 0}

    async def fake_get_store():
        return FakeStore()

    monkeypatch.setattr(tasks, "get_session_store", fake_get_store)
    monkeypatch.setattr(
        "ethan.memory.session_backup.schedule_backup", lambda *a, **k: None
    )
    asyncio.run(tasks._maybe_consolidate("s_x", "m", "", mode="minimal"))
    assert called == ["s_x"]
