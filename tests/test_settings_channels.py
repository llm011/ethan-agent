# -*- coding: utf-8 -*-
"""渠道配置 API（GET / PATCH /api/channels）测试。

重点覆盖微信渠道：
- GET 返回登录状态、bot_id 与启用状态；
- PATCH 的 enabled 兼容 bool / 数字 / 字符串，不再把 "false" 误判为 true。
"""
from __future__ import annotations

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from ethan.core.config import Config
from ethan.interface.channels.wechat.ilink import WeChatCredentials
from ethan.interface.routers import settings as settings_router
from ethan.interface.routers.deps import verify_token


@pytest.fixture()
def client(monkeypatch):
    cfg = Config()
    saves = []

    def _save(c):
        saves.append(c.model_dump(exclude_defaults=True, exclude_none=True))

    monkeypatch.setattr(settings_router, "get_config", lambda: cfg)
    monkeypatch.setattr(settings_router, "save_config", _save)
    monkeypatch.setattr(settings_router, "reload_config", lambda: cfg)

    app = FastAPI()
    app.include_router(settings_router.router)
    app.dependency_overrides[verify_token] = lambda: ""
    c = TestClient(app)
    c._saves = saves  # type: ignore[attr-defined]
    c._cfg = cfg  # type: ignore[attr-defined]
    return c


def _patch_wechat_enabled(client, value):
    return client.patch("/channels", json={"channel_id": "wechat", "config": {"enabled": value}})


def _patch_creds(monkeypatch, creds):
    import ethan.interface.channels.wechat.ilink as ilink

    monkeypatch.setattr(ilink, "load_credentials", lambda: creds)


def _get_wechat(client):
    r = client.get("/channels")
    assert r.status_code == 200
    return next(ch for ch in r.json()["channels"] if ch["id"] == "wechat")


def test_get_wechat_logged_in_enabled(client, monkeypatch):
    _patch_creds(monkeypatch, WeChatCredentials(bot_token="tok", base_url="https://ilink.example", ilink_bot_id="bot-1"))
    client._cfg.wechat.enabled = True

    ch = _get_wechat(client)

    assert ch["name"] == "微信 (WeChat iLink)"
    assert ch["enabled"] is True
    assert ch["config"] == {"enabled": True, "logged_in": True, "bot_id": "bot-1"}


def test_get_wechat_not_logged_in_is_not_enabled(client, monkeypatch):
    _patch_creds(monkeypatch, None)
    client._cfg.wechat.enabled = True

    ch = _get_wechat(client)

    # 配置开着但没有凭证，实际连不上，不能显示「已连接」
    assert ch["enabled"] is False
    assert ch["config"] == {"enabled": True, "logged_in": False, "bot_id": ""}


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (True, True),
        (False, False),
        (1, True),
        (0, False),
        ("true", True),
        ("false", False),
        (" TRUE ", True),
        (" False ", False),
        ("1", True),
        ("0", False),
        ("yes", True),
        ("no", False),
        ("on", True),
        ("off", False),
    ],
)
def test_patch_wechat_enabled_parsing(client, value, expected):
    client._cfg.wechat.enabled = not expected

    r = _patch_wechat_enabled(client, value)

    assert r.status_code == 200
    assert r.json() == {"ok": True}
    assert client._cfg.wechat.enabled is expected
    assert len(client._saves) == 1


def test_patch_wechat_enabled_string_false_is_persisted_as_false(client):
    """核心回归：字符串 "false" 曾被 bool() 当成 True 写进配置。"""
    client._cfg.wechat.enabled = True

    _patch_wechat_enabled(client, "false")

    assert client._cfg.wechat.enabled is False
    # enabled=False 是默认值，不写进 config.yaml；重新加载后仍是关闭状态
    saved = client._saves[-1].get("wechat", {})
    assert saved.get("enabled", False) is False


def test_patch_wechat_enabled_keeps_current_on_unknown_value(client):
    client._cfg.wechat.enabled = True

    _patch_wechat_enabled(client, "not-a-bool")

    assert client._cfg.wechat.enabled is True


def test_patch_wechat_without_enabled_keeps_existing(client):
    client._cfg.wechat.enabled = True

    r = client.patch("/channels", json={"channel_id": "wechat", "config": {}})

    assert r.status_code == 200
    assert client._cfg.wechat.enabled is True


def test_patch_unknown_channel_returns_400(client):
    r = client.patch("/channels", json={"channel_id": "telegram", "config": {}})

    assert r.status_code == 400
