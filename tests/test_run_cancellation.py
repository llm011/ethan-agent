"""Producer cancellation and post-save finalization, with only offline fakes."""
import asyncio
from types import SimpleNamespace

import pytest

from ethan.core.run_manager import ChatRun
from ethan.interface.routers import producers
from ethan.memory.session import SessionStore
from ethan.providers.base import Message

WATCHDOG_ERROR = (
    "任务长时间无真实进展，已自动中止。可继续执行；"
    "未完成工具可能已产生副作用，请先核实。"
)


class FakeRunner:
    model = "fake-model"
    real_model = "fake-model"
    kernel_kind = "ethan"
    kernel_session_id = ""
    kernel_name = "fake"
    usage = SimpleNamespace(input_tokens=3, output_tokens=5, cache_tokens=0)

    def __init__(self, *, cancel=False, empty=False):
        self.cancel = cancel
        self.empty = empty
        self._wire_transcript = []
        self.finalizing = None

    async def stream_chat(self, messages):
        self._wire_transcript.append(Message("assistant", "partial answer", reasoning="wire-reason"))
        yield "partial answer"
        assert self.finalizing is False
        if self.cancel:
            raise asyncio.CancelledError()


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

    def capture_removal(session_id, run=None):
        removed.append(session_id)

    monkeypatch.setattr(producers, "_RunManager_schedule_removal", capture_removal)
    runner = FakeRunner()
    monkeypatch.setattr(dispatch, "build_runner", lambda *args, **kwargs: runner)

    agent = FakeRunner()
    agent._executor = SimpleNamespace()
    agent._skills = None
    agent.last_matched_skills = []
    agent._wire_transcript = runner._wire_transcript
    store = SessionStore(tmp_path / "sessions.db")
    return SimpleNamespace(
        runner=runner, agent=agent, store=store, removed=removed, noop=noop,
        path=tmp_path / "sessions.db",
    )


async def start(env, **run_kwargs):
    await env.store.init()
    session = await env.store.create("fake")
    run = ChatRun(session.id, **run_kwargs)
    env.runner.finalizing = run.finalizing
    return session, run


async def invoke(env, session, run, task):
    run.task = task
    try:
        return await task
    finally:
        env.runner.finalizing = run.finalizing


async def loaded(env, session):
    return (await env.store.load(session.id)).messages


def assert_finished(env, run):
    assert run.done
    assert run.finalizing is False
    assert env.removed == [run.session_id]


def test_watchdog_cancel_persists_interrupted_error_and_is_resume_claimable(env):
    async def scenario():
        try:
            session, run = await start(env, cancel_reason="watchdog")
            env.runner.cancel = True
            env.agent.stream_chat = env.runner.stream_chat
            task = producers._run_generation(run, env.agent, [Message("user", "goal")], env.store, session.id)
            with pytest.raises(asyncio.CancelledError):
                await invoke(env, session, run, task)
            rows = await loaded(env, session)
            assert len(rows) == 1
            bubble = rows[0]
            assert bubble.status == "interrupted"
            assert bubble.content == "partial answer"
            assert "已停止" not in bubble.content
            assert bubble.error == WATCHDOG_ERROR
            assert (await env.store.load_run_checkpoint(bubble.id))["phase"] == "interrupted"
            assert not any(event.get("stopped") for event in run.events)
            assert any(event.get("error") == WATCHDOG_ERROR for event in run.events)
            assert any(event.get("done") for event in run.events)
            assert_finished(env, run)
            # This is the exact CAS used by /chat/resume.
            assert await env.store.update_message_status(bubble.id, "completed", expected="interrupted")
        finally:
            await env.store.close()
    asyncio.run(scenario())


@pytest.mark.parametrize("reason", ["user", None])
def test_user_cancel_keeps_stopped_content_and_sse(env, reason):
    async def scenario():
        try:
            session, run = await start(
                env, cancel_reason=reason, stop_requested=True,
            )
            env.runner.cancel = True
            env.agent.stream_chat = env.runner.stream_chat
            task = producers._run_generation(run, env.agent, [Message("user", "goal")], env.store, session.id)
            with pytest.raises(asyncio.CancelledError):
                await invoke(env, session, run, task)
            bubble = (await loaded(env, session))[0]
            assert bubble.status == "stopped"
            assert bubble.content == "partial answer\n\n_（已停止）_"
            assert not bubble.error
            assert any(event.get("stopped") for event in run.events)
            assert not any(event.get("error") for event in run.events)
            assert (await env.store.load_run_checkpoint(bubble.id))["phase"] == "stopped"
            assert_finished(env, run)
        finally:
            await env.store.close()
    asyncio.run(scenario())


def test_replaced_cancel_never_writes_or_emits_stopped_and_preserves_new_row(env):
    async def scenario():
        try:
            session, old_run = await start(env, cancel_reason="replaced")
            env.runner.cancel = True
            env.agent.cancel = True
            env.agent.finalizing = old_run.finalizing
            env.agent.stream_chat = env.runner.stream_chat
            old_task = producers._run_generation(old_run, env.agent, [Message("user", "old")], env.store, session.id)
            with pytest.raises(asyncio.CancelledError):
                await invoke(env, session, old_run, old_task)
            assert_finished(env, old_run)
            assert not any(event.get("stopped") for event in old_run.events)

            # A replacement owns a different row and remains untouched by old cleanup.
            new_row = await env.store.save_message(session.id, Message("assistant", "new draft", status="running"))
            env.runner.cancel = False
            new_run = ChatRun(session.id)
            env.agent.cancel = False
            new_task = producers._run_generation(new_run, env.agent, [Message("user", "new")], env.store, session.id)
            await invoke(env, session, new_run, new_task)
            rows = await loaded(env, session)
            old_row = next(row for row in rows if row.id not in (new_row, new_row + 1))
            replacement = next(row for row in rows if row.id == new_row + 1)
            assert old_row.status == "interrupted"
            assert old_row.content == ""
            assert replacement.content == "partial answer"
            assert replacement.status == "completed"
            assert len([row for row in rows if row.status == "completed"]) == 1
            assert not new_run.stop_requested
            assert not any(event.get("stopped") for event in new_run.events)
        finally:
            await env.store.close()
    asyncio.run(scenario())


@pytest.mark.parametrize("failure", ["title", "browser", "checkpoint", "polling"])
def test_post_save_cleanup_failure_keeps_completed_and_finishes(env, monkeypatch, failure):
    async def scenario():
        try:
            import ethan.core.services.background_polling as polling
            session, run = await start(env)

            async def explode(*args, **kwargs):
                raise RuntimeError(f"{failure} boom")

            if failure == "title":
                monkeypatch.setattr(producers, "_maybe_regen_title", explode)
                monkeypatch.setattr("ethan.interface.routers.tasks._maybe_regen_title", explode)
            elif failure == "browser":
                monkeypatch.setattr(producers, "_close_browser_sessions", explode)
            elif failure == "polling":
                monkeypatch.setattr(polling, "extract_task_id", lambda text: "a" * 24)
                monkeypatch.setattr(polling, "poll_getnote_task", explode)
            else:
                from ethan.core.run_checkpoint import RunCheckpointRecorder
                original = RunCheckpointRecorder.__call__

                async def fail_completed(self, payload):
                    if payload.get("kind") == "completed":
                        raise RuntimeError("checkpoint boom")
                    await original(self, payload)

                monkeypatch.setattr(RunCheckpointRecorder, "__call__", fail_completed)

            env.agent.stream_chat = env.runner.stream_chat
            task = producers._run_generation(run, env.agent, [Message("user", "goal")], env.store, session.id)
            await invoke(env, session, run, task)
            rows = await loaded(env, session)
            assert len(rows) == 1
            assert rows[0].status == "completed"
            assert rows[0].content == "partial answer"
            assert not rows[0].error
            done = [event for event in run.events if event.get("done")]
            assert len(done) == 1
            assert done[0].get("warning")
            assert_finished(env, run)
        finally:
            await env.store.close()
    asyncio.run(scenario())


@pytest.mark.parametrize("failure", ["save", "early", "save_cancel"])
def test_final_save_or_early_finalization_failure_never_leaves_running(env, monkeypatch, failure):
    async def scenario():
        try:
            session, run = await start(env)
            entered = asyncio.Event()
            release = asyncio.Event()
            if failure == "save":
                original = env.store.update_message

                async def fail_update(row, sid, message):
                    if message.status == "completed":
                        raise OSError("disk unavailable")
                    await original(row, sid, message)

                monkeypatch.setattr(env.store, "update_message", fail_update)
            elif failure == "save_cancel":
                original = SessionStore._persist_message_wire

                async def cancel_wire(store, sid, row, message):
                    if message.status == "completed":
                        entered.set()
                        await release.wait()
                        raise asyncio.CancelledError()
                    return await original(store, sid, row, message)

                monkeypatch.setattr(SessionStore, "_persist_message_wire", cancel_wire)
            else:
                import ethan.core.stream_collector as collector_module

                def fail_flush(self):
                    raise RuntimeError("early finalization boom")

                monkeypatch.setattr(collector_module.StreamCollector, "flush_pending_injected", fail_flush)

            env.agent.stream_chat = env.runner.stream_chat
            task = producers._run_generation(run, env.agent, [Message("user", "goal")], env.store, session.id)
            wrapped = asyncio.create_task(invoke(env, session, run, task))
            if failure == "save_cancel":
                await asyncio.wait_for(entered.wait(), 2)
                assert run.finalizing is True
                wrapped.cancel()
                release.set()
                with pytest.raises(asyncio.CancelledError):
                    await wrapped
            else:
                await wrapped
            rows = await loaded(env, session)
            assert len(rows) == 1
            assert rows[0].status == "interrupted"
            assert rows[0].error
            assert "已停止" not in rows[0].content
            assert any(event.get("error") for event in run.events)
            assert any(event.get("done") for event in run.events)
            assert_finished(env, run)
        finally:
            release.set()
            await env.store.close()
    asyncio.run(scenario())


def test_interaction_ids_only_track_current_pending_event(env):
    from ethan.core.ask_user import AskUserEvent
    from ethan.core.wait_for_user import WaitForUserEvent

    async def scenario():
        try:
            session, run = await start(env)

            async def stream(messages):
                yield AskUserEvent("ask-1", "choose?")
                assert run.interaction_ids == {"ask-1"}
                yield WaitForUserEvent("wait-1", "continue?")
                assert run.interaction_ids == {"wait-1"}
                yield "partial answer"
                assert run.interaction_ids == set()

            env.runner.stream_chat = stream
            env.agent.stream_chat = stream
            task = producers._run_generation(run, env.agent, [Message("user", "goal")], env.store, session.id)
            await invoke(env, session, run, task)
            assert run.interaction_ids == set()
            assert_finished(env, run)
        finally:
            await env.store.close()
    asyncio.run(scenario())


def test_save_cancel_waits_for_commit_then_keeps_completed(env, monkeypatch):
    async def scenario():
        try:
            session, run = await start(env)
            entered = asyncio.Event()
            release = asyncio.Event()
            original = SessionStore._persist_message_wire

            async def paused_wire(store, sid, row, message):
                if message.status == "completed":
                    entered.set()
                    await release.wait()
                return await original(store, sid, row, message)

            monkeypatch.setattr(SessionStore, "_persist_message_wire", paused_wire)
            env.agent.stream_chat = env.runner.stream_chat
            wrapped = asyncio.create_task(producers._run_generation(
                run, env.agent, [Message("user", "goal")], env.store, session.id,
            ))
            await asyncio.wait_for(entered.wait(), 2)
            wrapped.cancel()
            release.set()
            with pytest.raises(asyncio.CancelledError):
                await asyncio.wait_for(wrapped, 2)
            rows = await loaded(env, session)
            assert len(rows) == 1
            assert rows[0].status == "completed"
            done = [event for event in run.events if event.get("done")]
            assert len(done) == 1
            assert done[0]["message_id"] == rows[0].id
            assert_finished(env, run)
        finally:
            release.set()
            await env.store.close()
    asyncio.run(scenario())


def test_replaced_cleanup_preserves_new_pending_injected(env):
    async def scenario():
        try:
            session, old_run = await start(env, cancel_reason="replaced")
            env.runner.cancel = True
            env.agent.cancel = True
            env.agent.stream_chat = env.runner.stream_chat
            wrapped = asyncio.create_task(producers._run_generation(
                old_run, env.agent, [Message("user", "old")], env.store, session.id,
            ))
            with pytest.raises(asyncio.CancelledError):
                await wrapped
            pending = [{"id": "new-1", "content": "belongs to replacement"}]
            await env.store.save_pending_injected(session.id, pending)
            assert await env.store.load_pending_injected(session.id) == pending
            assert_finished(env, old_run)
        finally:
            await env.store.close()
    asyncio.run(scenario())


def test_cancel_before_stream_still_finishes(env, monkeypatch):
    async def scenario():
        try:
            session, run = await start(env)
            entered = asyncio.Event()

            async def blocked(*args, **kwargs):
                entered.set()
                await asyncio.Event().wait()

            monkeypatch.setattr(env.store, "load_pending_injected", blocked)
            wrapped = asyncio.create_task(producers._run_generation(
                run, env.agent, [Message("user", "goal")], env.store, session.id,
            ))
            await asyncio.wait_for(entered.wait(), 2)
            wrapped.cancel()
            with pytest.raises(asyncio.CancelledError):
                await wrapped
            assert_finished(env, run)
        finally:
            await env.store.close()
    asyncio.run(scenario())


def test_cancel_after_progress_commit_marks_exact_row_interrupted(env, monkeypatch):
    async def scenario():
        try:
            session, run = await start(env)
            original = env.store.save_message
            entered = asyncio.Event()
            gate = asyncio.Event()

            async def committed_then_wait(*args, **kwargs):
                row_id = await original(*args, **kwargs)
                entered.set()
                await gate.wait()
                return row_id

            monkeypatch.setattr(env.store, "save_message", committed_then_wait)
            wrapped = asyncio.create_task(producers._run_generation(
                run, env.agent, [Message("user", "goal")], env.store, session.id,
            ))
            await asyncio.wait_for(entered.wait(), 2)
            wrapped.cancel()
            gate.set()
            with pytest.raises(asyncio.CancelledError):
                await asyncio.wait_for(wrapped, 2)
            rows = await loaded(env, session)
            assert len(rows) == 1
            assert rows[0].status == "interrupted"
            assert run.progress_msg_id == rows[0].id
            assert_finished(env, run)
        finally:
            await env.store.close()
    asyncio.run(scenario())


def test_cancel_during_pending_cleanup_finalizes_reply(env, monkeypatch):
    async def scenario():
        try:
            session, run = await start(env)
            entered = asyncio.Event()
            gate = asyncio.Event()

            async def blocked(*args, **kwargs):
                entered.set()
                await gate.wait()

            monkeypatch.setattr(env.store, "save_pending_injected", blocked)
            env.agent.stream_chat = env.runner.stream_chat
            wrapped = asyncio.create_task(producers._run_generation(
                run, env.agent, [Message("user", "goal")], env.store, session.id,
            ))
            await asyncio.wait_for(entered.wait(), 2)
            assert run.finalizing is True
            wrapped.cancel()
            gate.set()
            with pytest.raises(asyncio.CancelledError):
                await asyncio.wait_for(wrapped, 2)
            rows = await loaded(env, session)
            assert len(rows) == 1
            assert rows[0].status == "interrupted"
            assert rows[0].error
            assert any(event.get("error") for event in run.events)
            assert len([event for event in run.events if event.get("done")]) == 1
            assert_finished(env, run)
        finally:
            await env.store.close()
    asyncio.run(scenario())


def test_cancel_after_save_emits_done_without_downgrading(env, monkeypatch):
    async def scenario():
        try:
            session, run = await start(env)
            entered = asyncio.Event()

            async def block_title(*args, **kwargs):
                entered.set()
                await asyncio.Event().wait()

            monkeypatch.setattr("ethan.interface.routers.tasks._maybe_regen_title", block_title)
            env.agent.stream_chat = env.runner.stream_chat
            wrapped = asyncio.create_task(producers._run_generation(
                run, env.agent, [Message("user", "goal")], env.store, session.id,
            ))
            await asyncio.wait_for(entered.wait(), 2)
            for _ in range(100):
                rows = await loaded(env, session)
                if rows and rows[0].status == "completed":
                    break
                await asyncio.sleep(0.01)
            assert (await loaded(env, session))[0].status == "completed"
            wrapped.cancel()
            with pytest.raises(asyncio.CancelledError):
                await asyncio.wait_for(wrapped, 2)
            rows = await loaded(env, session)
            assert rows[0].status == "completed"
            done = [event for event in run.events if event.get("done")]
            assert len(done) == 1
            assert done[0].get("warning") == "回复已保存，收尾被中止"
            assert_finished(env, run)
        finally:
            await env.store.close()
    asyncio.run(scenario())


def test_empty_reply_completed_before_saved_state(env):
    async def scenario():
        try:
            session, run = await start(env)

            async def empty_stream(messages):
                if False:
                    yield ""

            env.runner.stream_chat = empty_stream
            env.agent.stream_chat = empty_stream
            await producers._run_generation(
                run, env.agent, [Message("user", "goal")], env.store, session.id,
            )
            rows = await loaded(env, session)
            assert len(rows) == 1
            assert rows[0].status == "completed"
            assert (await env.store.load_run_checkpoint(rows[0].id))["phase"] == "completed"
            assert_finished(env, run)
        finally:
            await env.store.close()
    asyncio.run(scenario())
