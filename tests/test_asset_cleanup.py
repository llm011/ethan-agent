"""存量图片资产清理：孤儿/重复识别、引用改写与 CLI dry-run/apply。

覆盖：
- 收集主库 + 归档库 + intermediate 过程记录里的引用（含 cards / messages.images）
- 孤儿文件识别，保护 _profile / no_session 目录
- 同内容重复只保留一份，引用改写到保留路径（含库与过程记录）
- dry-run 不改文件/库；--apply 真正执行
- CLI `ethan session cleanup-assets`（默认 dry-run，不碰真实数据目录）
"""
from __future__ import annotations

import json
import sqlite3

from typer.testing import CliRunner

from ethan.core import asset_cleanup


def _write_png(path, tag: int = 0):
    path.parent.mkdir(parents=True, exist_ok=True)
    # 内容不同即哈希不同；用 tag 区分
    path.write_bytes(b"\x89PNG\r\n\x1a\n" + bytes([tag]) * 32)
    return path


def _make_db(db_path, rows: list[tuple[str, str, str | None, str | None]]):
    """建最小 sessions + messages 表并写入 (sid, role, cards, images) 行。"""
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(db_path)
    conn.execute(
        "CREATE TABLE sessions (id TEXT PRIMARY KEY, title TEXT, model TEXT, "
        "created_at REAL, updated_at REAL, source TEXT, mode TEXT)"
    )
    conn.execute(
        "CREATE TABLE messages (id INTEGER PRIMARY KEY AUTOINCREMENT, session_id TEXT, "
        "role TEXT, content TEXT, cards TEXT, tool_steps TEXT, images TEXT)"
    )
    for sid, role, cards, images in rows:
        conn.execute(
            "INSERT INTO sessions (id, title, created_at, updated_at) VALUES (?, 't', 1, 1)",
            (sid,),
        )
        conn.execute(
            "INSERT INTO messages (session_id, role, content, cards, images) "
            "VALUES (?, ?, '', ?, ?)",
            (sid, role, cards, images),
        )
    conn.commit()
    conn.close()


def _build_env(tmp_path):
    """造一个含主库/归档库/intermediate 与图片资产的 profile 目录。"""
    data = tmp_path / "data"
    images = data / "assets" / "images"
    # 孤儿
    _write_png(images / "s_orphan" / "1.png", 1)
    # 被引用但不存在于引用的会话
    _write_png(images / "s_keep" / "keep.png", 2)
    # 重复组：a 被引用（cards），b 未被引用，c 被引用（messages.images 的 path 字段）
    _write_png(images / "s_dup" / "a_1.png", 3)
    _write_png(images / "s_dup" / "b_2.png", 3)
    _write_png(images / "s_dup2" / "c_3.png", 3)
    # 受保护目录
    _write_png(images / "_profile" / "img_avatar.png", 9)
    _write_png(images / "no_session" / "x.png", 8)

    cards = [
        {"type": "image", "url": "assets/images/s_keep/keep.png"},
        {"type": "image", "url": "assets/images/s_dup/a_1.png"},
        {"type": "image", "url": "assets/images/s_dup/a_1.png"},
    ]
    images_json = json.dumps(
        [{"path": "s_dup2/c_3.png", "media_type": "image/png"}], ensure_ascii=False
    )
    _make_db(
        data / "db" / "sessions.db",
        [("s_live", "assistant", json.dumps(cards), images_json)],
    )
    archive = data / "archive" / "sessions.2026-01-01~2026-02-01.db"
    _make_db(
        archive,
        [("s_arch", "assistant", json.dumps([{"type": "image", "url": "assets/images/s_keep/keep.png"}]), None)],
    )
    inter = data / "intermediate" / "s_live"
    inter.mkdir(parents=True, exist_ok=True)
    (inter / "msg_1.process.md").write_text(
        "path=/Users/x/.ethan/assets/images/s_dup/b_2.png\n", encoding="utf-8"
    )
    return data, images, archive, inter


def test_collect_and_plan(tmp_path):
    data, images, archive, inter = _build_env(tmp_path)
    dbs = asset_cleanup._iter_dbs(data)
    assert [p.name for p in dbs] == ["sessions.db", "sessions.2026-01-01~2026-02-01.db"]

    refs = asset_cleanup.collect_references(dbs, [data / "intermediate"])
    assert "s_keep/keep.png" in refs
    assert "s_dup/a_1.png" in refs
    assert "s_dup2/c_3.png" in refs
    assert "s_orphan/1.png" not in refs

    plan = asset_cleanup.plan_cleanup(images, refs)
    assert "s_orphan/1.png" in plan["orphans"]
    # 重复组保留一个，其余进 duplicates
    dups = set(plan["duplicates"])
    assert len(dups) == 2
    assert "s_dup/a_1.png" not in plan["orphans"]


def test_dry_run_does_not_modify_and_apply_rewrites(tmp_path):
    data, images, archive, inter = _build_env(tmp_path)
    before = {str(p) for p in images.rglob("*") if p.is_file()}
    result = asset_cleanup.cleanup_assets(
        images_dir=images, profile_dirs=[data], dry_run=True
    )
    assert result["orphans"] == 1
    assert result["duplicates"] == 2
    assert result["stats"]["files_deleted"] == 0
    assert {str(p) for p in images.rglob("*") if p.is_file()} == before
    # 库与过程记录未被改写
    conn = sqlite3.connect(data / "db" / "sessions.db")
    content = conn.execute("SELECT cards FROM messages").fetchone()[0]
    conn.close()
    assert "s_dup/a_1.png" in content
    assert "s_dup/b_2.png" in (inter / "msg_1.process.md").read_text()

    result = asset_cleanup.cleanup_assets(
        images_dir=images, profile_dirs=[data], dry_run=False
    )
    assert result["stats"]["files_deleted"] == 3

    # 孤儿与重复中未被保留的删掉；保留了一份
    remaining = {str(p.relative_to(images)) for p in images.rglob("*") if p.is_file()}
    assert "s_orphan/1.png" not in remaining
    assert "s_keep/keep.png" in remaining
    assert "_profile/img_avatar.png" in remaining
    assert "no_session/x.png" in remaining
    dup_left = [r for r in remaining if r.startswith("s_dup") or r.startswith("s_dup2")]
    assert len(dup_left) == 1

    # 所有引用都指向实际存在的文件
    dbs = asset_cleanup._iter_dbs(data)
    refs = asset_cleanup.collect_references(dbs, [data / "intermediate"])
    for rel in refs:
        assert (images / rel).is_file(), f"悬空引用 {rel}"
    # 过程记录的绝对路径也被改写
    text = (inter / "msg_1.process.md").read_text()
    assert "s_dup/b_2.png" not in text
    assert "assets/images/s_dup/a_1.png" in text


def test_protected_dirs_are_never_deleted(tmp_path):
    data = tmp_path / "data"
    images = data / "assets" / "images"
    _write_png(images / "_profile" / "img_avatar.png", 1)
    _write_png(images / "no_session" / "x.png", 1)
    _write_png(images / "s_x" / "orphan.png", 2)
    result = asset_cleanup.cleanup_assets(
        images_dir=images, profile_dirs=[data], dry_run=False
    )
    assert (images / "_profile" / "img_avatar.png").is_file()
    assert (images / "no_session" / "x.png").is_file()
    assert not (images / "s_x" / "orphan.png").exists()
    assert result["orphans"] == 1


def test_cli_dry_run_and_refuses_apply_with_running_server(tmp_path, monkeypatch):
    from ethan.core import assets as assets_mod
    from ethan.interface.commands import session as session_cmd

    data = tmp_path / "ethan"
    data.mkdir()
    monkeypatch.setattr("ethan.core.config.CONFIG_DIR", data)
    monkeypatch.setattr(assets_mod, "IMAGES_DIR", data / "assets" / "images")
    monkeypatch.setattr(assets_mod, "ASSETS_DIR", data / "assets")

    _write_png(data / "assets" / "images" / "s_x" / "orphan.png", 1)

    runner = CliRunner()
    r = runner.invoke(session_cmd.app, ["cleanup-assets"])
    assert r.exit_code == 0, r.output
    assert "dry-run" in r.output
    assert (data / "assets" / "images" / "s_x" / "orphan.png").is_file()

    monkeypatch.setattr(
        "ethan.interface.cli._find_conflicting_servers", lambda *a, **k: [(12345, "db")]
    )
    r = runner.invoke(session_cmd.app, ["cleanup-assets", "--apply"])
    assert r.exit_code == 1
    assert "拒绝执行" in r.output
    assert (data / "assets" / "images" / "s_x" / "orphan.png").is_file()
