"""Integration tests for Pi bridge session core and RPC protocol (mock model provider).

Project convention: no pytest-asyncio; wrap async tests with `asyncio.run(...)` (see test_acp_server.py).
"""
from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest

from ethan.pi_bridge.cli_args import parse_pi_argv
from ethan.pi_bridge.rpc import PiRpcServer
from ethan.pi_bridge.session import create_or_resume_session
from ethan.providers.base import Message, StreamChunk


class FakeProvider:
    """Fake ethan provider that answers deterministically from `messages` history.

    Verifies real context restoration across `--session` resumes: remembers the
    number mentioned in the conversation without making any network calls.
    """

    def __init__(self, model: str = "fake-model"):
        self._model = model
        self.seen_contexts: list[list[Message]] = []

    @property
    def model(self) -> str:
        return self._model

    async def chat(self, messages, tools=None, system=None, max_tokens=None, disable_thinking=False) -> Message:
        return Message(role="assistant", content="summary")

    async def stream_chat(self, messages, tools=None, system=None):
        self.seen_contexts.append(list(messages))
        # Record user turn in memory for tests inspecting contexts.
        user_text = ""
        for m in reversed(messages):
            if m.role == "user":
                user_text = m.content
                break
        if "1+1" in user_text and len(messages) <= 2:
            reply = "1+1 等于 2。"
        elif "记住" in user_text and "42" in user_text:
            reply = "我已经记住了这个数字：42。"
        elif "那个数字" in user_text or "记住的数字" in user_text:
            all_text = "\n".join(m.content for m in messages if m.role == "user")
            reply = "你刚才让我记住的数字是 42。" if "42" in all_text else "我不知道那个数字。"
        else:
            reply = f"Echo: {user_text}"
        mid = max(1, len(reply) // 2)
        yield StreamChunk(content=reply[:mid], reasoning="简短思考")
        yield StreamChunk(content=reply[mid:], finish_reason="stop", usage={"input": 12, "output": 6, "cache": 0})

    async def close(self) -> None:
        return None


@pytest.fixture
def isolated_env(tmp_path, monkeypatch):
    data_dir = tmp_path / "ethan_data"
    pi_dir = tmp_path / "pi_agent"
    data_dir.mkdir()
    pi_dir.mkdir()
    monkeypatch.setenv("ETHAN_DATA_DIR", str(data_dir))
    monkeypatch.setenv("PI_CODING_AGENT_DIR", str(pi_dir))
    monkeypatch.chdir(tmp_path)

    import ethan.memory.session as sess_mod
    from ethan.core import config as cfg_mod

    monkeypatch.setattr(cfg_mod, "CONFIG_DIR", data_dir)
    monkeypatch.setattr(cfg_mod, "CONFIG_FILE", data_dir / "config.yaml")
    cfg_mod._config = None

    # Use a per-test DB path without touching singleton cache leaks across loops.
    stores = {}

    async def _fake_get_store(db_path=None):
        from ethan.memory.session import SessionStore

        key = str(db_path or data_dir / "db" / "sessions.db")
        if key not in stores:
            st = SessionStore(Path(key))
            await st.init()
            stores[key] = st
        return stores[key]

    monkeypatch.setattr(sess_mod, "get_session_store", _fake_get_store)
    # Also patch the symbol imported inside ethan.memory.session_metadata / functions referencing get_session_store
    import ethan.memory.session_metadata as sm_meta
    monkeypatch.setattr(sm_meta, "get_session_store", _fake_get_store, raising=False)

    fake_provider = FakeProvider()

    def _fake_create_agent(*args, **kw):
        from ethan.core.agent import Agent
        from ethan.tools.registry import ToolRegistry

        # Build a lightweight Agent without hitting external APIs.
        agent = Agent.__new__(Agent)
        agent._user_id = ""
        agent._model = kw.get("model")
        agent._provider = fake_provider
        agent._lite_provider = None
        agent._effective_provider = None
        agent._registry = ToolRegistry()
        agent._skills = None
        agent._procedures = None
        agent._max_iterations = 5
        from ethan.core.agent import UsageStats
        agent.usage = UsageStats()
        agent.last_matched_skills = []
        agent._channel = "repl"
        agent._mode = ""
        agent._system_files = {}
        agent.runtime_context = ""
        agent.is_owner = False
        agent.session_id = ""
        agent._run_checkpoint = {}
        agent._checkpoint_callback = None
        from ethan.tools.registry import ToolExecutor
        agent._executor = ToolExecutor(agent._registry)

        async def _fake_stream(msgs):
            async for ch in fake_provider.stream_chat(msgs):
                yield ch
        agent.stream_chat = _fake_stream
        return agent

    import ethan.core.agent_factory as af
    monkeypatch.setattr(af, "create_agent", _fake_create_agent)

    yield tmp_path, fake_provider, stores


def test_resume_restores_context_and_appends_jsonl(isolated_env):
    tmp_path, provider, _ = isolated_env

    async def run():
        opts1 = parse_pi_argv(["--model", "example-provider/example-model"])
        s1 = await create_or_resume_session(opts1, cwd=str(tmp_path))
        events1 = []
        out1 = await s1.run_turn("请记住数字 42", emit=lambda ev: events1.append(ev) or asyncio.sleep(0))
        assert "42" in out1
        jpath = s1.pi_file.path
        assert jpath.exists()
        assert s1.pi_file.path.parent.name.startswith("--")

        # Resume in a *new* session object (simulating a fresh process --session <path>)
        opts2 = parse_pi_argv(["--session", str(jpath)])
        s2 = await create_or_resume_session(opts2, cwd=str(tmp_path))
        assert s2.pi_file.path == jpath
        assert s2.ethan_session_id == s1.ethan_session_id
        out2 = await s2.run_turn("我刚才让你记住的那个数字是多少？")
        assert "42" in out2

        # Verify it answered from restored history, and JSONL now has 2 user + 2 assistant messages.
        last_user_idx = [i for i, m in enumerate(provider.seen_contexts[-1]) if m.role == "user"][-1]
        prior_context = "\n".join(m.content for m in provider.seen_contexts[-1][:last_user_idx])
        assert "42" in prior_context

        lines = [json.loads(x) for x in jpath.read_text().splitlines()]
        roles = [e["message"]["role"] for e in lines if e.get("type") == "message"]
        assert roles == ["user", "assistant", "user", "assistant"]
        # Every non-header entry has Pi tree fields
        for e in lines[1:]:
            assert "id" in e and "parentId" in e and "timestamp" in e

        # Also resume by session ID (Orca's resumeCommand path)
        opts3 = parse_pi_argv(["--session", s2.pi_file.session_id])
        s3 = await create_or_resume_session(opts3, cwd=str(tmp_path))
        assert s3.pi_file.path == jpath

    asyncio.run(run())


def test_resume_from_foreign_pi_jsonl_without_ethan_mapping(isolated_env):
    """Resume from a .jsonl that has no ethanSessionId mapping (e.g. written by real Pi)."""
    tmp_path, provider, _ = isolated_env

    async def run():
        from ethan.pi_bridge.jsonl import PiSessionFile

        f = tmp_path / "foreign.jsonl"
        pf = PiSessionFile(f, str(tmp_path), "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee", "unused", "example-provider", "deepseek-v4.1-flash", create_new=True)
        # Remove custom mapping entries so it looks purely Pi-native
        pf.entries = [pf.entries[0]] + [e for e in pf.entries[1:] if e.get("type") != "custom"]
        pf._reindex()
        pf._flush_all()
        pf.append_user_message("秘密口令是香蕉77")
        pf.append_assistant_message("收到。")

        s = await create_or_resume_session(parse_pi_argv(["--session", str(f)]), cwd=str(tmp_path))
        out2 = await s.run_turn("秘密口令是什么？")
        assert out2 is not None
        assert s.pi_file.path == f
        # Context injected into model contained the foreign Pi history
        ctx_text = "\n".join(m.content for m in provider.seen_contexts[-1])
        assert "香蕉77" in ctx_text

    asyncio.run(run())


class _InMemoryStream:
    def __init__(self):
        self.data = ""

    def write(self, s: str) -> int:
        self.data += s
        return len(s)

    def flush(self) -> None:
        pass


def test_rpc_frames_and_event_sequence(isolated_env, monkeypatch):
    tmp_path, _, _ = isolated_env

    r_fd, w_fd = __import__("os").pipe()
    stdin_file = open(r_fd, "r", encoding="utf-8", closefd=True)
    w_file = open(w_fd, "w", encoding="utf-8", closefd=True)
    out = _InMemoryStream()

    async def client():
        server = PiRpcServer(parse_pi_argv(["--mode", "rpc"]))
        task = asyncio.create_task(server.serve(stdin=stdin_file, stdout=out))
        try:
            w_file.write(json.dumps({"id": "req-1", "type": "get_state"}) + "\n")
            w_file.flush()
            # first-time ETHAN_DATA_DIR seeds default skills (~10s on slow disks); allow startup budget
            await _wait_for_lines(out, lambda lines: any(ln.get("id") == "req-1" for ln in lines), timeout=30)
            lines = [json.loads(x) for x in out.data.strip().splitlines()]
            st_resp = next(ln for ln in lines if ln.get("id") == "req-1")
            assert st_resp["type"] == "response" and st_resp["command"] == "get_state" and st_resp["success"] is True
            assert st_resp["data"]["sessionFile"].startswith("/")
            assert st_resp["data"]["model"]["provider"] and st_resp["data"]["model"]["id"]
            assert st_resp["data"]["isStreaming"] is False

            w_file.write(json.dumps({"id": "req-2", "type": "prompt", "message": "记住数字 42"}) + "\n")
            w_file.flush()
            await _wait_for_lines(out, lambda ls: any(ln.get("type") == "agent_settled" for ln in ls), timeout=10)
            w_file.write(json.dumps({"id": "req-3", "type": "get_state"}) + "\n")
            w_file.flush()
            await _wait_for_lines(out, lambda ls: any(ln.get("id") == "req-3" for ln in ls), timeout=10)

            all_lines = [json.loads(x) for x in out.data.strip().splitlines()]
            assert all(isinstance(ln, dict) and "type" in ln for ln in all_lines)

            prompt_resp = next(ln for ln in all_lines if ln.get("id") == "req-2")
            assert prompt_resp["success"] is True and prompt_resp["command"] == "prompt"

            types = [ln["type"] for ln in all_lines if ln.get("type") != "response"]
            assert "agent_start" in types
            assert "message_update" in types
            assert "agent_end" in types and "agent_settled" in types
            deltas = [
                ln["assistantMessageEvent"]["delta"]
                for ln in all_lines
                if ln.get("type") == "message_update" and (ln.get("assistantMessageEvent") or {}).get("type") == "text_delta"
            ]
            assert "42" in "".join(deltas)

            st_after = next(ln for ln in all_lines if ln.get("id") == "req-3")
            assert st_after["data"]["isStreaming"] is False
            assert st_after["data"]["pendingMessageCount"] == 0

            w_file.write(json.dumps({"id": "req-4", "type": "get_available_models"}) + "\n")
            w_file.write(json.dumps({"id": "req-5", "type": "get_entries"}) + "\n")
            w_file.write(json.dumps({"id": "req-6", "type": "get_commands"}) + "\n")
            w_file.flush()
            await _wait_for_lines(out, lambda ls: all(any(ln.get("id") == k for ln in ls) for k in ("req-4", "req-5", "req-6")), timeout=10)
            all_lines = [json.loads(x) for x in out.data.strip().splitlines()]
            models = next(ln for ln in all_lines if ln.get("id") == "req-4")["data"]["models"]
            assert len(models) > 0 and "provider" in models[0] and "id" in models[0]
            ents = next(ln for ln in all_lines if ln.get("id") == "req-5")["data"]
            assert "entries" in ents and "leafId" in ents and len(ents["entries"]) > 0
            cmds = next(ln for ln in all_lines if ln.get("id") == "req-6")["data"]["commands"]
            assert isinstance(cmds, list)

            w_file.write(json.dumps({"id": "req-abort", "type": "abort"}) + "\n")
            w_file.flush()
            await _wait_for_lines(out, lambda ls: any(ln.get("id") == "req-abort" for ln in ls), timeout=5)
        finally:
            w_file.close()
            await asyncio.wait_for(task, timeout=5)
            stdin_file.close()

    asyncio.run(client())


async def _wait_for_lines(buf: _InMemoryStream, pred, timeout: float = 5.0) -> None:
    import time
    start = time.time()
    while time.time() - start < timeout:
        raw = buf.data
        try:
            lines = [json.loads(x) for x in raw.splitlines() if x.strip()]
        except json.JSONDecodeError:
            await asyncio.sleep(0.02)
            continue
        if pred(lines):
            return
        await asyncio.sleep(0.02)
    raise AssertionError(f"Timed out waiting for RPC lines; got {len(buf.data.splitlines())} lines: {buf.data[-1000:]}")
