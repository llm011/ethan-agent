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
    def __init__(self, reply="hello", exc=None, model="m1"):
        self.model = model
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
    """按需注入假 provider 的 TestClient 工厂。

    create_provider 的真实签名是 (model, *, with_fallback=True)；假实现连同
    kwargs 一起收下，测试才能断言「调用时确实传了 with_fallback=False」。
    """
    def _make(provider, calls=None):
        def _create(model, **kwargs):
            if calls is not None:
                calls.append((model, kwargs))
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


def test_does_not_use_fallback_chain(make_client):
    """测试按钮的语义是「这一个模型通不通」。

    create_provider 默认会拼 entry.fallback_providers + defaults.fallback_model
    成 FallbackProvider；那样主模型挂了、兜底回话，这里仍会 ok=True，按钮就
    永远绿。所以必须传 with_fallback=False。
    """
    calls = []
    c = make_client(_FakeProvider("hi"), calls=calls)
    c.post("/models/test", json={"provider": "p1", "id": "m1"})
    assert calls == [("p1/m1", {"with_fallback": False})]


def test_returns_actual_model_name(make_client):
    """回包里给出真正被调用的模型名，前端才能显示「谁回的」。"""
    c = make_client(_FakeProvider("hi", model="m1-actual"))
    body = c.post("/models/test", json={"provider": "p1", "id": "m1"}).json()
    assert body["model"] == "m1-actual"
