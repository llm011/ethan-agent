# -*- coding: utf-8 -*-
"""POST /models/test 契约测试。

这个接口是设置页「测试」按钮的后端：给单个模型发一句 hi，回 ok / 失败原因。
关键回归点：
- provider 找不到时必须是 error_kind="config"（改设置），不能混成 upstream；
- 上游 4xx/5xx 必须是 error_kind="upstream"（查 key/网络），并带上截断的 detail；
- 无论如何都要 close() 掉 provider，否则连测几十个模型会泄漏连接。
"""
from __future__ import annotations

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from ethan.interface.routers import models as models_router
from ethan.interface.routers.deps import verify_token
from ethan.providers.base import Message


class _FakeProvider:
    def __init__(self, reply="hello", exc=None):
        self.reply = reply
        self.exc = exc
        self.closed = False
        self.seen: list[Message] = []

    async def chat(self, messages, tools=None, system=None, max_tokens=None, disable_thinking=False):
        self.seen = messages
        if self.exc:
            raise self.exc
        return Message(role="assistant", content=self.reply, usage={"input": 3, "output": 2})

    async def close(self):
        self.closed = True


@pytest.fixture()
def make_client(monkeypatch):
    """按需注入假 provider 的 TestClient 工厂。"""
    def _make(provider):
        def _create(model):
            if isinstance(provider, Exception):
                raise provider
            return provider

        monkeypatch.setattr("ethan.providers.manager.create_provider", _create)
        app = FastAPI()
        app.include_router(models_router.router)
        app.dependency_overrides[verify_token] = lambda: ""
        return TestClient(app)

    return _make


def test_ok_returns_reply_and_sends_hi(make_client):
    prov = _FakeProvider("hi there")
    c = make_client(prov)
    r = c.post("/models/test", json={"provider": "p1", "id": "m1"})
    assert r.status_code == 200
    body = r.json()
    assert body["ok"] is True
    assert body["content"] == "hi there"
    assert body["provider"] == "p1" and body["model"] == "m1"
    # 真的发的是 "hi"，不是空 prompt 或系统消息
    assert [m.content for m in prov.seen] == ["hi"]
    assert prov.closed is True


def test_missing_provider_is_config_error(make_client):
    c = make_client(ValueError("Provider 'nope' not found in config"))
    body = c.post("/models/test", json={"provider": "nope", "id": "m1"}).json()
    assert body["ok"] is False
    assert body["error_kind"] == "config"
    assert "nope" in body["error"]


def test_upstream_http_error_is_upstream_kind(make_client):
    req = httpx.Request("POST", "https://api.example.com/v1/messages")
    resp = httpx.Response(401, request=req, text="invalid api key")
    c = make_client(_FakeProvider(exc=httpx.HTTPStatusError("401", request=req, response=resp)))
    body = c.post("/models/test", json={"provider": "p1", "id": "m1"}).json()
    assert body["ok"] is False
    assert body["error_kind"] == "upstream"
    assert "401" in body["error"]
    assert body["detail"] == "invalid api key"


def test_generic_exception_is_truncated_and_closes(make_client):
    c = make_client(_FakeProvider(exc=TimeoutError("x" * 2000)))
    body = c.post("/models/test", json={"provider": "p1", "id": "m1"}).json()
    assert body["ok"] is False
    assert body["error_kind"] == "upstream"
    # 上游异常文本可能很长，必须截断
    assert len(body["error"]) <= 500


def test_provider_closed_even_on_failure(make_client):
    prov = _FakeProvider(exc=RuntimeError("boom"))
    c = make_client(prov)
    c.post("/models/test", json={"provider": "p1", "id": "m1"})
    assert prov.closed is True
