"""「立即重试」按钮链路：RunManager 信号 + /chat/{id}/retry-now 端点。

倒计时本身的可打断性在 test_openai_compat_retry.py 覆盖；这里锁三件事：
- retry_now 只对活跃 run 发信号，且校验 user_id（防跨用户）；
- 端点把信号接到 RunManager，返回 skipped；
- 没有活跃 run 时 skipped=False（前端可静默）。
"""
from __future__ import annotations

import asyncio

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from ethan.core.run_manager import ChatRun, RunManager
from ethan.interface.routers import chat as chat_mod
from ethan.interface.routers.deps import verify_token


def _make_run(session_id: str, user_id: str = "u1") -> ChatRun:
    run = ChatRun(session_id=session_id, user_id=user_id)
    run.retry_skip_event = asyncio.Event()
    return run


def test_run_manager_retry_now_sets_event_for_owner():
    async def scenario():
        mgr = RunManager()  # 独立实例，避免碰全局单例
        run = _make_run("s1")
        mgr._runs["s1"] = run
        assert mgr.retry_now("s1", user_id="u1") is True
        assert run.retry_skip_event.is_set()

    asyncio.run(scenario())


def test_run_manager_retry_now_rejects_other_user_and_missing():
    async def scenario():
        mgr = RunManager()
        run = _make_run("s1", user_id="owner")
        mgr._runs["s1"] = run
        # 跨用户拿不到 run
        assert mgr.retry_now("s1", user_id="intruder") is False
        assert not run.retry_skip_event.is_set()
        # 不存在的会话
        assert mgr.retry_now("nope", user_id="owner") is False

    asyncio.run(scenario())


def test_run_manager_retry_now_false_when_done_or_without_event():
    async def scenario():
        mgr = RunManager()
        done_run = _make_run("done")
        done_run.done = True
        mgr._runs["done"] = done_run
        assert mgr.retry_now("done") is False

        no_event = ChatRun(session_id="noev")
        mgr._runs["noev"] = no_event
        assert mgr.retry_now("noev") is False

    asyncio.run(scenario())


@pytest.fixture()
def client():
    app = FastAPI()
    app.include_router(chat_mod.router)
    app.dependency_overrides[verify_token] = lambda: "u1"
    return TestClient(app, raise_server_exceptions=False)


def test_endpoint_retry_now_reaches_active_run(client):
    mgr = RunManager.instance()
    run = _make_run("retry-session-1", user_id="u1")
    mgr._runs["retry-session-1"] = run
    try:
        resp = client.post("/chat/retry-session-1/retry-now")
        assert resp.status_code == 200
        body = resp.json()
        assert body == {"ok": True, "skipped": True}
        assert run.retry_skip_event.is_set()
    finally:
        mgr._runs.pop("retry-session-1", None)


def test_endpoint_retry_now_without_run_returns_false(client):
    resp = client.post("/chat/no-such-session/retry-now")
    assert resp.status_code == 200
    assert resp.json() == {"ok": True, "skipped": False}
