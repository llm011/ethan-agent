"""浏览器截图 HTTP 端点鉴权：Bearer / cookie / ?token= 三通道 + 路径校验。

截图在 Web 端由 <img src> 直接加载，无法带 Authorization header；此前只认
Bearer 导致 Web 端截图渲染 401。现与 /api/assets/images 一致支持三通道。
"""
from __future__ import annotations

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from ethan.browser import http_route, screenshot


@pytest.fixture()
def client_and_shots(tmp_path, monkeypatch):
    import ethan.core.users as users_mod
    from ethan.core.users import UserConfig, UserStore

    store = UserStore([UserConfig(id="u1", web_token="tok-u1")])
    monkeypatch.setattr(users_mod, "get_user_store", lambda: store)

    shots = tmp_path / "browser-shots"
    shots.mkdir(parents=True)
    monkeypatch.setattr(screenshot, "SHOTS_DIR", shots)
    u1_dir = screenshot.shots_dir("u1")
    (u1_dir / "shot-1.webp").write_bytes(b"webp-bytes")
    u2_dir = screenshot.shots_dir("u2")
    (u2_dir / "shot-other.webp").write_bytes(b"other-user-bytes")

    app = FastAPI()
    app.include_router(http_route.router, prefix="/api")
    return TestClient(app), shots


def test_bearer_token_ok(client_and_shots):
    client, _ = client_and_shots
    r = client.get(
        "/api/browser/shot/shot-1.webp",
        headers={"Authorization": "Bearer tok-u1"},
    )
    assert r.status_code == 200
    assert r.content == b"webp-bytes"


def test_cookie_token_ok(client_and_shots):
    client, _ = client_and_shots
    r = client.get(
        "/api/browser/shot/shot-1.webp",
        cookies={"ethan_token": "tok-u1"},
    )
    assert r.status_code == 200
    assert r.content == b"webp-bytes"


def test_query_token_ok(client_and_shots):
    client, _ = client_and_shots
    r = client.get("/api/browser/shot/shot-1.webp?token=tok-u1")
    assert r.status_code == 200
    assert r.content == b"webp-bytes"


def test_no_credentials_401(client_and_shots):
    client, _ = client_and_shots
    assert client.get("/api/browser/shot/shot-1.webp").status_code == 401


def test_bad_token_401(client_and_shots):
    client, _ = client_and_shots
    assert (
        client.get(
            "/api/browser/shot/shot-1.webp",
            headers={"Authorization": "Bearer wrong"},
        ).status_code
        == 401
    )


def test_invalid_name_400_or_404(client_and_shots):
    client, _ = client_and_shots
    # 非 shot- 前缀
    assert client.get(
        "/api/browser/shot/other.webp",
        headers={"Authorization": "Bearer tok-u1"},
    ).status_code == 400
    # 目录穿越（URL 里编码斜杠）
    r = client.get(
        "/api/browser/shot/..%2Fsecret.webp",
        headers={"Authorization": "Bearer tok-u1"},
    )
    assert r.status_code in (400, 404)


def test_missing_shot_404(client_and_shots):
    client, _ = client_and_shots
    assert client.get(
        "/api/browser/shot/shot-missing.webp",
        headers={"Authorization": "Bearer tok-u1"},
    ).status_code == 404


def test_cross_user_shot_404(client_and_shots):
    client, _ = client_and_shots
    r = client.get(
        "/api/browser/shot/shot-other.webp",
        headers={"Authorization": "Bearer tok-u1"},
    )
    assert r.status_code == 404


def test_save_and_read_current_user_shot(tmp_path, monkeypatch):
    import base64

    from ethan.core import context as ctx

    shots = tmp_path / "browser-shots"
    monkeypatch.setattr(screenshot, "SHOTS_DIR", shots)
    monkeypatch.setattr(screenshot, "save_screenshot", screenshot.save_screenshot)
    result = {"screenshot": {"data": base64.b64encode(b"webp-bytes").decode(), "format": "webp"}}
    token = ctx.ETHAN_USER_ID.set("u1")
    try:
        import asyncio, json

        saved = json.loads(asyncio.run(screenshot.save_screenshot(result)))
    finally:
        ctx.ETHAN_USER_ID.reset(token)
    assert saved["path"] == str(shots / "u1" / saved["name"])
    assert (shots / "u1" / saved["name"]).is_file()
    assert not list((shots / "default").glob("shot-*")) if (shots / "default").exists() else True


def test_cleanup_shots_only_current_user(tmp_path, monkeypatch):
    import os, time

    shots = tmp_path / "browser-shots"
    monkeypatch.setattr(screenshot, "SHOTS_DIR", shots)
    old = time.time() - screenshot._MAX_AGE_SECONDS - 10
    a = screenshot.shots_dir("u1") / "shot-old-a.webp"
    b = screenshot.shots_dir("u2") / "shot-old-b.webp"
    for p in (a, b):
        p.write_bytes(b"x")
        os.utime(p, (old, old))
    screenshot.cleanup_shots("u1")
    assert not a.exists()
    assert b.exists()
    screenshot.cleanup_shots()
    assert not b.exists()
