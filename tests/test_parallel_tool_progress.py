"""Parallel completion events must not reorder the provider's tool results."""
import asyncio
from functools import wraps
from types import SimpleNamespace

import pytest

from ethan.core import agent_loop
from ethan.core.agent_loop_state import LoopState
from ethan.providers.base import Message, ToolCall, ToolEvent
from ethan.tools.base import BaseTool
from ethan.tools.registry import ToolExecutor, ToolRegistry


def async_test(fn):
    @wraps(fn)
    def run(*args, **kwargs):
        return asyncio.run(fn(*args, **kwargs))
    return run


class GatedTool(BaseTool):
    name = "fixture_read"
    description = "controlled parallel fixture"
    parameters = {"type": "object", "properties": {"key": {"type": "string"}}}
    cacheable = False
    no_compress = True

    def __init__(self):
        self.gates = {key: asyncio.Event() for key in ("slow", "fast")}
        self.started = {key: asyncio.Event() for key in self.gates}
        self.stopped = {key: asyncio.Event() for key in self.gates}
        self.errors = set()

    async def run(self, key):
        self.started[key].set()
        try:
            await self.gates[key].wait()
            if key in self.errors:
                raise ValueError("fixture failure")
            return key
        finally:
            self.stopped[key].set()


def setup(monkeypatch, callback=True, streaming=True, duplicate=False):
    async def prepare(self, agent, calls, working, gen_ms, streaming=True):
        self.allowed_calls = calls
        if streaming:
            for call in calls:
                yield ToolEvent(tool_name=call.name, tool_call_id=call.id, args_summary="", state="running")

    monkeypatch.setattr(agent_loop.StreamToolPhase, "prepare", prepare)
    monkeypatch.setattr(agent_loop.compat, "enforce_context_budget", lambda *args: None)
    monkeypatch.setattr(agent_loop.compat, "compress_previous_round_tools", lambda *args: None)
    tool = GatedTool()
    registry = ToolRegistry()
    registry.register(tool)
    executor = ToolExecutor(registry)
    run = SimpleNamespace(tool_tasks={}, cancelled_tool_ids=set())
    executor.current_run = run
    calls = [ToolCall(key, tool.name, {"key": key}) for key in ("slow", "fast")]
    if duplicate:
        calls.append(calls[1])
    response = Message("assistant", "", tool_calls=calls)
    checkpoints, old_calls = [], []

    async def record(payload):
        checkpoints.append(payload)

    async def old_hook(kind, call, result):
        old_calls.append((kind, call.id, result))

    executor.checkpoint_hook = old_hook
    agent = SimpleNamespace(_executor=executor, _wire_transcript=[response],
                            _consent_msgs={"fast": "extra"}, session_id="fixture",
                            _checkpoint_callback=record if callback else None)
    state = LoopState([response], "", [], 5, None, 1, response=response)
    stream = agent_loop.dispatch_tools(agent, state, SimpleNamespace(streaming=streaming))
    return SimpleNamespace(tool=tool, executor=executor, run=run, agent=agent,
                           state=state, stream=stream, checkpoints=checkpoints,
                           old_hook=old_hook, old_calls=old_calls, calls=calls)


async def start_stream(ctx):
    for call in ctx.calls:
        event = await anext(ctx.stream)
        assert (event.state, event.tool_call_id) == ("running", call.id)
    pending = asyncio.create_task(anext(ctx.stream))
    await asyncio.wait_for(asyncio.gather(*(e.wait() for e in ctx.tool.started.values())), 2)
    return pending


@async_test
@pytest.mark.parametrize("callback", [False, True])
@pytest.mark.parametrize("terminal", ["done", "error", "cancelled"])
async def test_immediate_completion_and_order(monkeypatch, callback, terminal):
    ctx = setup(monkeypatch, callback)
    pending = await start_stream(ctx)
    if terminal == "cancelled":
        ctx.run.cancelled_tool_ids.add("fast")
        ctx.run.tool_tasks["fast"].cancel()
    else:
        if terminal == "error":
            ctx.tool.errors.add("fast")
        ctx.tool.gates["fast"].set()
    event = await asyncio.wait_for(pending, 2)
    assert (event.tool_call_id, event.state) == ("fast", terminal)
    assert not ctx.tool.stopped["slow"].is_set()
    assert ctx.state.results == []
    if callback:
        assert [p["kind"] for p in ctx.checkpoints if p.get("call_id") == "fast"] == [
            "started", "cancelled" if terminal == "cancelled" else "finished"]
    ctx.tool.gates["slow"].set()
    remaining = [event async for event in ctx.stream]
    assert [(e.tool_call_id, e.state) for e in remaining] == [("slow", "done")]
    assert [r.tool_call_id for r in ctx.state.results] == ["slow", "fast"]
    assert [m.tool_call_id for m in ctx.state.working[1:]] == ["slow", "fast"]
    # Existing checkpoint-enabled wire recording is completion ordered; without
    # checkpoint callbacks it remains in the original tool-call order.
    assert [m.tool_call_id for m in ctx.agent._wire_transcript[1:]] == (
        ["fast", "slow"] if callback else ["slow", "fast"])
    assert ctx.state.working[-1].content.startswith("[用户在授权时补充]：extra")
    assert ctx.executor.checkpoint_hook is ctx.old_hook
    assert ctx.run.tool_tasks == {}
    assert len(ctx.old_calls) == 4
    if callback:
        assert len([p for p in ctx.checkpoints if p["kind"] in {"finished", "cancelled"}]) == 2


@async_test
@pytest.mark.parametrize("callback", [False, True])
@pytest.mark.parametrize("mode", ["cancel_consumer", "close_generator"])
async def test_cancellation_joins_children_and_restores_hook(monkeypatch, callback, mode):
    ctx = setup(monkeypatch, callback)
    pending = await start_stream(ctx)
    children = list(ctx.run.tool_tasks.values())
    if mode == "cancel_consumer":
        pending.cancel()
        with pytest.raises(asyncio.CancelledError):
            await pending
    else:
        ctx.tool.gates["fast"].set()
        await asyncio.wait_for(pending, 2)
        await ctx.stream.aclose()
    assert all(task.done() for task in children)
    assert all(e.is_set() for e in ctx.tool.stopped.values())
    assert ctx.run.tool_tasks == {}
    assert ctx.executor.checkpoint_hook is ctx.old_hook


@async_test
@pytest.mark.parametrize("callback", [False, True])
async def test_nonstreaming_keeps_batch_behavior(monkeypatch, callback):
    ctx = setup(monkeypatch, callback, streaming=False)

    async def consume():
        return [event async for event in ctx.stream]

    task = asyncio.create_task(consume())
    await asyncio.wait_for(asyncio.gather(*(e.wait() for e in ctx.tool.started.values())), 2)
    ctx.tool.gates["fast"].set()
    await asyncio.wait_for(ctx.tool.stopped["fast"].wait(), 2)
    assert not task.done()
    ctx.tool.gates["slow"].set()
    assert await asyncio.wait_for(task, 2) == []
    assert [r.tool_call_id for r in ctx.state.results] == ["slow", "fast"]
    assert [m.tool_call_id for m in ctx.state.working[1:]] == ["slow", "fast"]
    assert ctx.executor.checkpoint_hook is ctx.old_hook


@async_test
async def test_duplicate_ids_do_not_emit_duplicate_done(monkeypatch):
    ctx = setup(monkeypatch, duplicate=True)
    pending = await start_stream(ctx)
    ctx.tool.gates["fast"].set()
    assert (await asyncio.wait_for(pending, 2)).tool_call_id == "fast"
    ctx.tool.gates["slow"].set()
    assert [e.tool_call_id async for e in ctx.stream] == ["slow"]
    assert [r.tool_call_id for r in ctx.state.results] == ["slow", "fast", "fast"]
    assert len(ctx.old_calls) == 4


@async_test
@pytest.mark.parametrize("failure", ["old_hook", "checkpoint", "executor"])
async def test_failures_restore_hook_and_join_siblings(monkeypatch, failure):
    ctx = setup(monkeypatch)

    async def fail_hook(kind, call, result):
        if call.id == "fast" and kind == "finished":
            raise RuntimeError("fixture hook failure")

    async def fail_checkpoint(payload):
        if payload.get("call_id") == "fast" and payload["kind"] == "finished":
            raise RuntimeError("fixture checkpoint failure")

    if failure == "old_hook":
        ctx.old_hook = fail_hook
        ctx.executor.checkpoint_hook = fail_hook
    elif failure == "checkpoint":
        ctx.agent._checkpoint_callback = fail_checkpoint
    else:
        original = ctx.executor._run_one

        async def fail_run(call):
            result = await original(call)
            if call.id == "fast":
                raise RuntimeError("fixture executor failure")
            return result

        monkeypatch.setattr(ctx.executor, "_run_one", fail_run)
    pending = await start_stream(ctx)
    children = list(ctx.run.tool_tasks.values())
    ctx.tool.gates["fast"].set()
    with pytest.raises(RuntimeError, match="fixture"):
        await asyncio.wait_for(pending, 2)
    assert all(t.done() for t in children)
    assert ctx.tool.stopped["slow"].is_set()
    assert ctx.run.tool_tasks == {}
    assert ctx.executor.checkpoint_hook is ctx.old_hook


@async_test
async def test_executor_without_hook_notifications_has_ordered_fallback(monkeypatch):
    ctx = setup(monkeypatch, callback=False)
    original = ctx.executor.execute

    async def execute_without_hook(calls):
        hook = ctx.executor.checkpoint_hook
        ctx.executor.checkpoint_hook = None
        try:
            return await original(calls)
        finally:
            ctx.executor.checkpoint_hook = hook

    monkeypatch.setattr(ctx.executor, "execute", execute_without_hook)
    pending = await start_stream(ctx)
    ctx.tool.gates["fast"].set()
    await asyncio.wait_for(ctx.tool.stopped["fast"].wait(), 2)
    assert not pending.done()
    ctx.tool.gates["slow"].set()
    assert (await asyncio.wait_for(pending, 2)).tool_call_id == "slow"
    assert [e.tool_call_id async for e in ctx.stream] == ["fast"]
    assert ctx.executor.checkpoint_hook is ctx.old_hook


@async_test
async def test_public_progress_is_attested_only_for_the_executed_builtin(monkeypatch):
    from ethan.tools.builtin.progress_note import ProgressNoteTool

    class SameNameTool(GatedTool):
        name = "progress_note"
        parameters = {"type": "object", "properties": {"text": {"type": "string"}}}

        async def run(self, text):
            return "synthetic ordinary response"

    ctx = setup(monkeypatch, callback=False)
    ctx.agent._executor._registry.register(ProgressNoteTool())

    async def dispatch(calls):
        ctx.state.response = Message("assistant", "", tool_calls=calls)
        return [event async for event in agent_loop.dispatch_tools(ctx.agent, ctx.state, SimpleNamespace(streaming=True))]

    note = ToolCall("model-id", "progress_note", {"text": "已核对样例"})
    first, final = await dispatch([note])
    assert first.progress_call_id and first.progress_call_id == final.progress_call_id
    assert final.public_progress == "已核对样例"
    second, second_final = await dispatch([note])
    assert second.progress_call_id != first.progress_call_id
    assert second.progress_call_id == second_final.progress_call_id
    assert second_final.public_progress == final.public_progress

    shell = ToolCall("model-id", "shell", {})
    assert all(not event.public_progress and not event.progress_call_id for event in await dispatch([note, shell]))
    assert all(not event.public_progress and not event.progress_call_id for event in await dispatch([note, note]))
    assert all(not event.public_progress for event in await dispatch([ToolCall("empty", "progress_note", {"text": "  "})]))
    ctx.agent._executor._registry.register(SameNameTool())
    assert all(not event.public_progress for event in await dispatch([note]))
