# -*- coding: utf-8 -*-
"""首条 query 发出后立即生成智能标题（不等整轮生成结束）的回归覆盖。"""
from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from ethan.core.run_manager import ChatRun
from ethan.interface.routers import producers
from ethan.memory.session import SessionStore
from ethan.providers.base import Message


class FakeRunner:
    model = "fake-model"
    real_model = "fake-model"
    kernel_kind = "ethan"
    kernel_session_id = ""
    kernel_name = "fake"
    usage = SimpleNamespace(input_tokens=1, output_tokens=1, cache_tokens=0)

    def __init__(self):
        self._wire_transcript = []
        self.gate = None
        self.entered = None

    async def stream_chat(self, messages):
        self._wire_transcript.append(Message("assistant", "答案"))
        if self.gate is not None:
            if self.entered is not None:
                self.entered.set()
            await self.gate.wait()
        yield "答案"


@pytest.fixture
def env(tmp_path, monkeypatch):
    import ethan.core.paths as paths
    from ethan.interface.routers import tasks as tasks_mod
    from ethan.kernel import dispatch

    monkeypatch.setenv("ETHAN_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setattr(paths, "user_procedures_path", lambda: tmp_path / "procedures.json")

    async def noop(*args, **kwargs):
        return None

    for name in ("_maybe_consolidate", "_maybe_generate_skill", "_close_browser_sessions"):
        monkeypatch.setattr(producers, name, noop)
    monkeypatch.setattr(producers, "_maybe_regen_title", noop)
    monkeypatch.setattr(tasks_mod, "_maybe_regen_title", noop)
    removed = []
    monkeypatch.setattr(producers, "_RunManager_schedule_removal", lambda sid, run=None: removed.append(sid))
    runner = FakeRunner()
    monkeypatch.setattr(dispatch, "build_runner", lambda *a, **k: runner)

    agent = FakeRunner()
    agent._executor = SimpleNamespace()
    agent._skills = None
    agent.last_matched_skills = []
    agent._wire_transcript = runner._wire_transcript
    store = SessionStore(tmp_path / "sessions.db")
    return SimpleNamespace(
        runner=runner, agent=agent, store=store, removed=removed,
        tasks=tasks_mod, noop=noop,
    )


async def _start(env):
    await env.store.init()
    session = await env.store.create("fake")
    run = ChatRun(session.id)
    return session, run


def test_early_title_emits_before_generation_completes(env, monkeypatch):
    """流仍在生成时标题已写入 DB 并 emit，不等 done。"""

    async def scenario():
        try:
            session, run = await _start(env)
            title_ready = asyncio.Event()
            env.runner.gate = asyncio.Event()
            env.runner.entered = asyncio.Event()

            async def eager(sid):
                await env.store.update_title(sid, "早标题")
                title_ready.set()
                return "早标题"

            monkeypatch.setattr(env.tasks, "_maybe_regen_title", eager)
            env.agent.stream_chat = env.runner.stream_chat
            task = asyncio.create_task(
                producers._run_generation(run, env.agent, [Message("user", "帮我分析一下这个复杂问题")], env.store, session.id)
            )
            # 主生成被 gate 阻塞期间，早标题必须已经完成并 emit
            await asyncio.wait_for(title_ready.wait(), 2)
            for _ in range(50):
                if any(e.get("title") == "早标题" for e in run.events):
                    break
                await asyncio.sleep(0.01)
            assert any(e.get("title") == "早标题" for e in run.events)
            assert not any(e.get("done") for e in run.events)
            assert (await env.store.load(session.id)).title == "早标题"
            run.task = task
            env.runner.gate.set()
            await task
            assert run.done
        finally:
            await env.store.close()

    asyncio.run(scenario())


def test_early_title_failure_is_silent_and_falls_back_to_finalize(env, monkeypatch):
    """早标题抛异常不打断生成；收尾仍可回退到原 _maybe_regen_title。"""

    async def scenario():
        try:
            session, run = await _start(env)

            async def boom(sid):
                raise RuntimeError("title boom")

            async def fallback(sid):
                return "收尾标题"

            monkeypatch.setattr(env.tasks, "_maybe_regen_title", boom)
            monkeypatch.setattr(producers, "_maybe_regen_title", fallback)
            env.agent.stream_chat = env.runner.stream_chat
            await producers._run_generation(
                run, env.agent, [Message("user", "帮我分析一下这个复杂问题")], env.store, session.id
            )
            assert run.done
            done = [e for e in run.events if e.get("done")]
            assert done and done[0].get("title") == "收尾标题"
            assert any(e.get("content") == "答案" for e in run.events)
        finally:
            await env.store.close()

    asyncio.run(scenario())


def test_early_title_success_not_reemitted_in_done_after_user_rename(env, monkeypatch):
    """早标题已 emit 后用户改名：done 不带旧标题，DB 保持用户改名。"""

    async def scenario():
        try:
            session, run = await _start(env)
            title_sent = asyncio.Event()
            env.runner.gate = asyncio.Event()

            async def eager(sid):
                await env.store.update_title(sid, "早标题")
                title_sent.set()
                return "早标题"

            monkeypatch.setattr(env.tasks, "_maybe_regen_title", eager)
            env.agent.stream_chat = env.runner.stream_chat
            task = asyncio.create_task(
                producers._run_generation(
                    run, env.agent, [Message("user", "帮我分析一下这个复杂问题")], env.store, session.id,
                )
            )
            await asyncio.wait_for(title_sent.wait(), 2)
            for _ in range(50):
                if any(e.get("title") == "早标题" for e in run.events):
                    break
                await asyncio.sleep(0.01)
            await env.store.update_title(session.id, "用户改名")
            env.runner.gate.set()
            await asyncio.wait_for(task, 2)
            done = [e for e in run.events if e.get("done")]
            assert done and "title" not in done[0]
            assert (await env.store.load(session.id)).title == "用户改名"
        finally:
            await env.store.close()

    asyncio.run(scenario())


def test_early_title_none_is_not_retried_in_finalize(env, monkeypatch):
    """早任务正常返回 None（如并发改名保护）时，收尾不再重算覆盖用户改名。"""

    async def scenario():
        try:
            session, run = await _start(env)
            calls = {"finalize": 0}

            async def eager_none(sid):
                return None

            async def finalize_title(sid):
                calls["finalize"] += 1
                return "收尾标题"

            monkeypatch.setattr(env.tasks, "_maybe_regen_title", eager_none)
            monkeypatch.setattr(producers, "_maybe_regen_title", finalize_title)
            env.agent.stream_chat = env.runner.stream_chat
            await producers._run_generation(
                run, env.agent, [Message("user", "帮我分析一下这个复杂问题")], env.store, session.id
            )
            assert calls["finalize"] == 0
            done = [e for e in run.events if e.get("done")]
            assert done and "title" not in done[0]
        finally:
            await env.store.close()

    asyncio.run(scenario())


def test_finish_cancels_pending_title_task():
    async def scenario():
        run = ChatRun("s")
        started = asyncio.Event()

        async def block():
            started.set()
            await asyncio.Event().wait()

        run.title_task = asyncio.create_task(block())
        await started.wait()
        run.finish()
        await asyncio.sleep(0)
        await asyncio.sleep(0)
        assert run.title_task.cancelled()
        assert run.done

    asyncio.run(scenario())


def test_regen_title_does_not_overwrite_concurrent_rename(tmp_path, monkeypatch):
    """decide_title 耗时期间用户改名，未被覆盖且返回 None。"""
    import ethan.memory.session as session_module
    from ethan.interface.routers import tasks as tasks_mod

    async def scenario():
        store = SessionStore(tmp_path / "sessions.db")
        await store.init()
        try:
            session = await store.create("fake")
            await store.save_message(session.id, Message("user", "帮我分析一下这个复杂问题"))
            await store.update_title(session.id, "旧标题")

            entered = asyncio.Event()
            release = asyncio.Event()

            async def slow_decide(messages, current_title):
                entered.set()
                await release.wait()
                return "模型新标题"

            async def get_store():
                return store

            monkeypatch.setattr(tasks_mod, "get_session_store", get_store)
            monkeypatch.setattr(session_module, "decide_title", slow_decide)
            task = asyncio.create_task(tasks_mod._maybe_regen_title(session.id))
            await entered.wait()
            await store.update_title(session.id, "用户改名")
            release.set()
            assert await task is None
            assert (await store.load(session.id)).title == "用户改名"
        finally:
            await store.close()

    asyncio.run(scenario())
