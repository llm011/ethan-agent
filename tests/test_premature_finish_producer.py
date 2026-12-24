"""Producer 层：IncompleteEvent → DB status=incomplete + SSE 契约。

只用离线 fake，不触达真实 Ethan 数据目录（tmp_path + monkeypatch）。
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from ethan.core.run_manager import ChatRun
from ethan.interface.routers import producers
from ethan.memory.session import SessionStore
from ethan.providers.base import IncompleteEvent, Message


class FakeRunner:
    model = "fake-model"
    real_model = "fake-model"
    kernel_kind = "ethan"
    kernel_session_id = ""
    kernel_name = "fake"
    usage = SimpleNamespace(input_tokens=3, output_tokens=5, cache_tokens=0)

    def __init__(self):
        self._wire_transcript = []
        self.finalizing = None

    async def stream_chat(self, messages):
        self._wire_transcript.append(Message("assistant", "我这就去读档案。"))
        yield "我这就去读档案。"
        yield IncompleteEvent(
            reason_code="premature_action_promise_without_tool_call",
            message="模型两次只说明将要执行的动作，却没有实际发出工具调用，本轮未完成。",
        )


@pytest.fixture
def env(tmp_path, monkeypatch):
    import ethan.core.paths as paths
    from ethan.kernel import dispatch

    monkeypatch.setenv("ETHAN_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setattr(paths, "user_procedures_path", lambda: tmp_path / "procedures.json")

    async def noop(*args, **kwargs):
        return None

    for name in ("_maybe_consolidate", "_maybe_generate_skill", "_maybe_regen_title", "_close_browser_sessions"):
        monkeypatch.setattr(producers, name, noop)
    monkeypatch.setattr("ethan.interface.routers.tasks._maybe_regen_title", noop)
    removed = []
    monkeypatch.setattr(producers, "_RunManager_schedule_removal", lambda sid, run=None: removed.append(sid))

    runner = FakeRunner()
    monkeypatch.setattr(dispatch, "build_runner", lambda *a, **k: runner)
    agent = SimpleNamespace(
        _executor=SimpleNamespace(),
        _skills=None,
        last_matched_skills=[],
        _wire_transcript=runner._wire_transcript,
        session_id="s1",
    )
    store = SessionStore(tmp_path / "sessions.db")
    return SimpleNamespace(runner=runner, agent=agent, store=store, removed=removed)


def test_incomplete_event_persists_status_and_emits_contract(env):
    async def scenario():
        try:
            await env.store.init()
            session = await env.store.create("fake")
            run = ChatRun(session.id)
            env.agent.stream_chat = env.runner.stream_chat
            task = producers._run_generation(
                run,
                env.agent,
                [Message("user", "更新进展")],
                env.store,
                session.id,
            )
            await task
            rows = (await env.store.load(session.id)).messages
            assert len(rows) == 1
            bubble = rows[0]
            assert bubble.status == "incomplete"
            assert "我这就去读档案" in bubble.content
            assert bubble.error, "incomplete 需要可展示的中性说明"
            # SSE 契约：专用事件 + done 带 incomplete 标志
            assert any(e.get("incomplete") and e.get("reason_code") for e in run.events)
            done = [e for e in run.events if e.get("done")]
            assert done and done[-1].get("incomplete") is True
            assert done[-1].get("message")
            # 绝不能出现 stopped / error 语义
            assert not any(e.get("stopped") for e in run.events)
            assert not any(e.get("error") for e in run.events)
            assert run.done
        finally:
            await env.store.close()

    asyncio.run(scenario())


def test_incomplete_row_can_be_completed_by_resume_cas(env):
    """续跑成功后，incomplete 行应能 CAS 转 completed。"""

    async def scenario():
        try:
            await env.store.init()
            session = await env.store.create("fake")
            mid = await env.store.save_message(
                session.id,
                Message("assistant", "承诺未执行", status="incomplete", error="x"),
            )
            assert await env.store.update_message_status(mid, "completed", expected="incomplete")
            rows = (await env.store.load(session.id)).messages
            assert rows[0].status == "completed"
        finally:
            await env.store.close()

    asyncio.run(scenario())


def test_incomplete_resume_then_user_stop_transitions_to_stopped(tmp_path):
    """incomplete 行续跑中用户停止：CAS 必须从 incomplete 转 stopped（不只认 interrupted）。"""
    import json

    from ethan.core.run_recovery import RunRecoveryQueue
    from ethan.interface.routers import resume

    async def scenario():
        store = SessionStore(tmp_path / "sessions.db")
        await store.init()
        await store.create_with_id("s-stop", "model", mode="")
        mid = await store.save_message(
            "s-stop", Message("assistant", "承诺未执行", status="incomplete", error="未完成"),
        )
        await store.save_run_checkpoint(mid, {"version": 2, "inflight": []})
        queue = RunRecoveryQueue(tmp_path / "sessions.db", "alice")
        await queue.enqueue(mid)
        claim = await queue.claim(mid)
        assert claim is not None

        async def stream():
            yield "data: " + json.dumps({"stopped": True}) + "\n\n"

        async for _ in resume._track_resume(stream(), queue, claim, store):
            pass
        row = await queue.get(mid)
        assert row["status"] == "cancelled"
        assert (await store.load("s-stop")).messages[-1].status == "stopped"
        await store.close()

    asyncio.run(scenario())


def test_incomplete_cancel_endpoint_transitions_to_stopped(tmp_path):
    """恢复面板取消 incomplete 目标：消息行落 stopped，而不是残留在 incomplete。"""
    from ethan.core.run_recovery import RunRecoveryQueue

    async def scenario():
        store = SessionStore(tmp_path / "sessions.db")
        await store.init()
        await store.create_with_id("s-cancel", "model", mode="")
        mid = await store.save_message(
            "s-cancel", Message("assistant", "承诺未执行", status="incomplete"),
        )
        await store.save_run_checkpoint(mid, {"version": 2, "inflight": []})
        queue = RunRecoveryQueue(tmp_path / "sessions.db", "alice")
        await queue.enqueue(mid)
        assert (await queue.cancel(mid))["status"] == "cancelled"
        assert (await store.load("s-cancel")).messages[-1].status == "stopped"
        await store.close()

    asyncio.run(scenario())


def test_incomplete_recovery_safety_uses_checkpoint_inflight(tmp_path):
    """incomplete 入恢复队列沿用在途工具安全判定；空 inflight 可手动 claim。"""
    from ethan.core.run_recovery import RunRecoveryQueue

    async def scenario():
        store = SessionStore(tmp_path / "sessions.db")
        await store.init()
        # 两个独立会话，避免「已有后续消息」把旧目标判 cancelled。
        await store.create_with_id("s-safe", "model", mode="")
        await store.create_with_id("s-unsafe", "model", mode="")
        await store.save_message("s-safe", Message("user", "goal"))
        await store.save_message("s-unsafe", Message("user", "goal"))
        safe_mid = await store.save_message(
            "s-safe", Message("assistant", "我这就去读", status="incomplete", error="未完成"),
        )
        await store.save_run_checkpoint(safe_mid, {"version": 2, "inflight": []})
        unsafe_mid = await store.save_message(
            "s-unsafe", Message("assistant", "承诺但工具在途", status="incomplete"),
        )
        await store.save_run_checkpoint(
            unsafe_mid, {"version": 2, "inflight": [{"name": "shell", "id": "c1"}]},
        )
        queue = RunRecoveryQueue(tmp_path / "sessions.db", "alice")
        safe_row = await queue.enqueue(safe_mid)
        assert safe_row["status"] == "waiting"
        assert await queue.claim(safe_mid) is not None
        unsafe_row = await queue.enqueue(unsafe_mid)
        assert unsafe_row["status"] == "needs_confirmation"
        assert await queue.claim(unsafe_mid) is None
        await store.close()

    asyncio.run(scenario())
