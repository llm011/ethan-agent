"""本机修复前的合成端到端：走真实 /api/chat SSE 路由 + 真实 agent loop + 真实 SQLite。

用脚本化 fake provider 复现线上「承诺即时动作却无工具调用」badcase 的形态
（补偿一次仍如此），断言完整 HTTP 契约：
  - SSE 出现 incomplete 事件与 done.incomplete=true；
  - 库里助手消息终态为 incomplete（不是 completed）；
  - 没有 stopped/error 语义；
  - 随后 resume CAS 能把 incomplete 行转 completed（续跑成功路径）。

全部数据落在 tmp_path，ETHAN_DATA_DIR 指向临时目录；不启动真实服务、不访问正式数据。
"""

from __future__ import annotations

import asyncio
import json
from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from ethan.core import agent as agent_mod
from ethan.core.agent import Agent
from ethan.interface.routers import chat as chat_mod
from ethan.interface.routers.deps import verify_token
from ethan.memory.session import SessionStore
from ethan.providers.base import Message, StreamChunk
from ethan.tools.registry import ToolRegistry


class _ScriptedProvider:
    model = "fake-e2e-model"
    real_model = "fake-e2e-model"

    def __init__(self, script):
        self.script = list(script)
        self.calls = 0

    async def chat(self, messages, tools=None, system=None, **kw):
        self.calls += 1
        return self.script.pop(0)

    async def stream_chat(self, messages, tools=None, system=None, **kw):
        self.calls += 1
        msg = self.script.pop(0)
        if msg.content:
            yield StreamChunk(content=msg.content)
        yield StreamChunk(
            content="", is_final=True,
            tool_calls=list(msg.tool_calls or []),
            usage={"input": 1, "output": 1},
            finish_reason="stop",
        )


def _make_agent(provider, monkeypatch):
    agent = Agent(tool_registry=ToolRegistry())
    agent._provider = provider
    agent._provider_for_route = lambda route: provider
    agent.is_owner = True
    monkeypatch.setattr(agent_mod, "effective_input_budget", lambda: 10_000_000)
    executor = MagicMock()
    executor.reset_cache = MagicMock()
    executor.execute = AsyncMock(return_value=[])
    agent._executor = executor
    return agent


@pytest.fixture()
def isolated_http(tmp_path, monkeypatch):
    data_dir = tmp_path / "ethan-data"
    db_path = data_dir / "db" / "sessions.db"
    db_path.parent.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("ETHAN_DATA_DIR", str(data_dir))

    import ethan.core.config as cfg_mod
    import ethan.core.paths as paths_mod
    from ethan.memory import session as session_mod

    monkeypatch.setattr(cfg_mod, "CONFIG_DIR", data_dir, raising=False)
    monkeypatch.setattr(cfg_mod, "CONFIG_FILE", data_dir / "config.yaml", raising=False)
    monkeypatch.setattr(paths_mod, "CONFIG_DIR", data_dir, raising=False)
    monkeypatch.setattr(cfg_mod, "_config", None, raising=False)
    monkeypatch.setattr(paths_mod, "user_sessions_db_path", lambda: db_path)
    monkeypatch.setattr(
        paths_mod, "user_procedures_path", lambda: data_dir / "procedures.json"
    )
    session_mod._session_stores.clear()

    # 后台收尾任务全部 noop，避免任何外部 IO / 模型调用
    from ethan.interface.routers import producer_native, producers, tasks

    async def _noop(*a, **k):
        return None

    async def _noop_title(*a, **k):
        return True, None

    for mod in (producers, producer_native):
        for name in ("_maybe_consolidate", "_maybe_generate_skill", "_maybe_regen_title",
                     "_close_browser_sessions"):
            if hasattr(mod, name):
                monkeypatch.setattr(mod, name, _noop)
        if hasattr(mod, "_eager_title"):
            monkeypatch.setattr(mod, "_eager_title", _noop_title)
    for name in ("_maybe_regen_title", "_maybe_consolidate", "_maybe_generate_skill"):
        monkeypatch.setattr(tasks, name, _noop, raising=False)

    yield SimpleNamespace(db_path=db_path)
    session_mod._session_stores.clear()


from types import SimpleNamespace  # noqa: E402


def _parse_sse(text: str):
    events = []
    for block in text.split("\n\n"):
        for line in block.splitlines():
            if line.startswith("data: "):
                try:
                    events.append(json.loads(line[6:]))
                except ValueError:
                    pass
    return events


def _read_session(db_path, session_id):
    async def _run():
        store = SessionStore(db_path)
        await store.init()
        try:
            return await store.load(session_id)
        finally:
            await store.close()

    return asyncio.run(_run())


def _make_client(monkeypatch, agent):
    monkeypatch.setattr(chat_mod, "create_agent", lambda *a, **k: agent)
    app = FastAPI()
    app.include_router(chat_mod.router)
    app.dependency_overrides[verify_token] = lambda: "tester"
    return TestClient(app)


def test_http_chat_premature_finish_persists_incomplete(isolated_http, monkeypatch):
    """复现 17:38 badcase：两次承诺不执行 → SSE incomplete + DB incomplete。"""
    env = isolated_http
    sid = "s-e2e-ca2e"

    async def _precreate():
        store = SessionStore(env.db_path)
        await store.init()
        try:
            await store.create_with_id(sid, "fake-e2e-model", source="desktop", mode="")
        finally:
            await store.close()

    asyncio.run(_precreate())

    provider = _ScriptedProvider([
        Message(role="assistant", content="我先读一下这个档案，然后给你结论。"),
        Message(role="assistant", content="马上就去查，稍等。"),
    ])
    agent = _make_agent(provider, monkeypatch)
    client = _make_client(monkeypatch, agent)

    resp = client.post(
        "/chat",
        json={
            "session_id": sid,
            "messages": [{"role": "user", "content": "查一下这个问题"}],
            "stream": True,
        },
    )
    assert resp.status_code == 200, resp.text[:800]
    events = _parse_sse(resp.text)

    assert any(e.get("incomplete") and e.get("reason_code") for e in events), events
    done = [e for e in events if e.get("done")]
    assert done and done[-1].get("incomplete") is True
    assert not any(e.get("stopped") or e.get("cancelled") for e in events)
    assert not any(e.get("error") for e in events)
    assert provider.calls == 2, provider.calls

    session = _read_session(env.db_path, sid)
    assistants = [m for m in session.messages if m.role == "assistant"]
    assert len(assistants) == 1
    assert assistants[0].status == "incomplete", assistants[0].status
    assert assistants[0].error


def test_http_resume_completes_incomplete_row(isolated_http, monkeypatch):
    """incomplete 行点继续执行、模型这次直接给结论 → CAS 转 completed。"""
    env = isolated_http
    sid = "s-e2e-resume"

    async def _precreate():
        store = SessionStore(env.db_path)
        await store.init()
        try:
            await store.create_with_id(sid, "fake-e2e-model", source="desktop", mode="")
            mid = await store.save_message(
                sid, Message("assistant", "我这就去读档案。", status="incomplete", error="未完成"),
            )
            await store.save_run_checkpoint(mid, {"version": 2, "inflight": []})
            return mid
        finally:
            await store.close()

    mid = asyncio.run(_precreate())

    provider = _ScriptedProvider([
        Message(role="assistant", content="结论：口径已经核对完毕，可以按此执行。"),
    ])
    agent = _make_agent(provider, monkeypatch)
    client = _make_client(monkeypatch, agent)

    resp = client.post(f"/chat/{sid}/resume/{mid}", json={"confirmed": True})
    assert resp.status_code == 200, resp.text[:800]
    events = _parse_sse(resp.text)
    assert any(e.get("done") for e in events)
    assert not any(e.get("incomplete") for e in events)

    session = _read_session(env.db_path, sid)
    target = next(m for m in session.messages if m.id == mid)
    assert target.status == "completed", target.status
