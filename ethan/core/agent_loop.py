"""Shared seven-step agent orchestration, with explicit transport policies."""
import asyncio
import logging
import time
from collections import Counter
from dataclasses import asdict, replace
from uuid import uuid4

from ethan.core import agent as compat
from ethan.core import loop_control as control
from ethan.core.agent_loop_state import (
    MAX_INJECT_EXTRA_ROUNDS,
    LoopState,
    inject_decision_context,
    intercept_decision,
)
from ethan.core.agent_tool_phase import StreamToolPhase
from ethan.core.context import get_injected_messages, reset_active_tools
from ethan.core.premature_finish import (
    INCOMPLETE_REASON_CODE,
    INCOMPLETE_USER_MESSAGE,
    PREMATURE_NUDGE_MESSAGE,
    looks_like_action_promise,
    should_nudge_premature_finish,
)
from ethan.providers.base import (
    IncompleteEvent,
    InjectEvent,
    Message,
    SkillsMatchedEvent,
    ToolEvent,
)

logger = logging.getLogger(__name__)


def _premature_terminal_event(agent, content, state, *, streaming):
    """nudge 后的响应仍只承诺时，构造 incomplete 终态事件。

    消费 ``premature_awaiting`` 标记。返回 None 表示不拦截：要么本轮不在
    补偿复核窗口，要么模型已经给出结论/澄清（交由调用方正常定稿）。
    空响应走 empty-retry 旁路时也必须经过这里，否则会绕过唯一一次补偿的
    终态保证，把「重试后仍承诺」误落成 completed。
    """
    if not state.premature_awaiting:
        return None
    state.premature_awaiting = False
    if not looks_like_action_promise(content or ""):
        return None
    logger.info(
        "premature finish persists after one nudge session=%s finish_reason=%s",
        getattr(agent, "session_id", "") or "", state.finish_reason,
    )
    if streaming:
        return IncompleteEvent(
            reason_code=INCOMPLETE_REASON_CODE,
            message=INCOMPLETE_USER_MESSAGE,
            finish_reason=state.finish_reason,
        )
    return Message(
        role="assistant",
        content=content or "",
        status="incomplete",
        error=INCOMPLETE_USER_MESSAGE,
    )


async def run_loop(agent, messages, transport):
    """The single orchestration shared by chat and streaming, not public delegation."""
    agent._executor.reset_cache()
    reset_active_tools()
    working = expand_wire_history(messages)
    agent._wire_transcript = []
    async for event in transport.instant(agent, working):
        yield event
    if getattr(transport, "instant_handled", False):
        return
    from ethan.core.artifacts import inject_artifacts_prompt
    inject_artifacts_prompt(working)
    compat.enforce_context_budget(working, agent.session_id)
    compat.compress_previous_round_tools(working, agent.session_id)
    route, system, tools_list, max_iters = agent._select_route(working)
    from ethan.core.session_memory import prepare_session_memory
    await prepare_session_memory(agent, working, route)
    provider = agent._provider_for_route(route)
    # 记录本轮实际生效的 provider：fast 档可能切给 lite 模型，落库的 model /
    # 前端气泡要如实显示实际用的模型（不是主 provider）。generation 里回退或
    # timeout fallback 切换 provider 时也会同步更新。
    agent._effective_provider = provider
    agent._trim_input_if_needed(working, system)
    state = LoopState(working, system, tools_list, max_iters, provider, len(working),
                      wire_transcript=agent._wire_transcript)
    if transport.streaming and agent.last_matched_skills:
        yield SkillsMatchedEvent(skills=[{
            "name": name, "is_default": getattr(agent._skills.get(name) if agent._skills else None, "is_default", False),
            "category": getattr(agent._skills.get(name) if agent._skills else None, "category", "default"),
        } for name in agent.last_matched_skills])

    for iteration in range(max_iters + MAX_INJECT_EXTRA_ROUNDS):
        # 1. Drain inbound context and choose bounded tool availability.
        state.iteration = iteration
        await state.checkpoint(agent, "iteration")
        injected = state.begin_round()
        if injected and transport.streaming:
            yield _injection_event(injected)
        finalize = state.finalize
        tools = None if finalize else agent._broadcast_tools(tools_list)
        system_round = system + (control.finalize_system_suffix("max_iters") if finalize else state.pending_suffix)
        state.pending_suffix = ""

        # 2. Generate via transport, retaining chat Message identity and stream events.
        async for event in transport.generate(agent, state, tools, system_round):
            yield event
        response = state.response
        working.append(response)
        await record_generation(agent, state)

        # 3. Response controls: stream truncation, nudge, natural finish, decide.
        final = state.final_chunk
        if (transport.streaming and final and final.truncated and not response.is_tool_call
                and response.content and not state.ssl_continue_used and not finalize):
            state.ssl_continue_used = True
            working.append(Message("user", "[网络中断，请从断点继续你的回复，不要重复已说内容。]"))
            continue
        empty = not (response.content or "").strip()
        if not finalize and not response.is_tool_call and (empty or compat._is_degenerate_reply(response.content, tools)):
            working.pop()
            working.append(Message("user", "[继续。请根据已有信息回答问题，或继续使用工具完成任务。]"))
            async for event in transport.generate(agent, state, tools, system, purpose="nudge"):
                yield event
            working.pop()
            response = state.response
            await record_generation(agent, state)
            retry_success = bool((response.content or "").strip())
            if retry_success or response.is_tool_call:
                # premature nudge 后的空响应重试成功：先过承诺复核，不能让
                # 这条早返回旁路把「仍只承诺」直接定稿成 completed。
                if not response.is_tool_call:
                    terminal = _premature_terminal_event(
                        agent, response.content or "", state, streaming=transport.streaming)
                    if terminal is not None:
                        yield terminal
                        return
                working.append(response)
                if not response.is_tool_call:
                    injected = state.late_injection()
                    if injected:
                        if transport.streaming:
                            yield _injection_event(injected)
                        continue
                    if not transport.streaming:
                        yield response
                    return
            else:
                async for event in transport.generate(agent, state, None,
                        system + control.finalize_system_suffix("max_iters"), purpose="nudge_exhausted"):
                    yield event
                await record_generation(agent, state)
                async for event in transport.ensure_nonempty(agent, state, "nudge_exhausted" if transport.streaming else "finalize"):
                    yield event
                # 耗尽兜底文本同样要过 premature 复核（nudge 窗口内）。
                terminal = _premature_terminal_event(
                    agent, state.response.content or "", state, streaming=transport.streaming)
                if terminal is not None:
                    if transport.streaming:
                        yield terminal
                    else:
                        yield terminal
                    return
                injected = state.late_injection(state.response, append_response=True)
                if injected:
                    if transport.streaming:
                        yield _injection_event(injected)
                    continue
                if not transport.streaming:
                    yield state.response
                return

        response = state.response
        if response.is_tool_call:
            # 补偿提醒已生效：模型真的发出了动作调用，清除等待复核标记，
            # 后续工具轮后的正常文本收尾不再被当成第二次承诺。
            state.premature_awaiting = False
        if not response.is_tool_call:
            has_content = bool((response.content or "").strip())
            if state.monitor.awaiting_decision_response and has_content and not finalize:
                working.pop()
                state.monitor.silent_decision_count += 1
                state.monitor.awaiting_decision_response = False
                working.append(Message("user", "[继续执行任务。请直接调用工具完成下一步，不要用文字描述你的决策。]"))
                continue
            # 提前收尾复核：上一轮已注入唯一一次定向提醒，这一轮仍是纯文本。
            if state.premature_awaiting:
                # 第二次仍只承诺、不执行：明确落 incomplete，不再给第三次机会，
                # 也绝不伪装成 stopped / 网络断流 / 正常 completed。
                terminal = _premature_terminal_event(
                    agent, response.content or "", state, streaming=transport.streaming)
                if terminal is not None:
                    yield terminal
                    return
                # 补偿后给的是结论/澄清/拒绝：按正常文本答案定稿。
                if not transport.streaming:
                    yield response
                return
            # 首次识别「即时动作承诺但无工具调用」：给整场 run 唯一一次定向机会。
            # 与 decision nudge 同构：撤下本轮 assistant 响应（wire 已留存），
            # 注入提醒后 continue，下一轮仍走完整权限/预算/consent 管线。
            if (not finalize and not state.premature_nudge_used
                    and should_nudge_premature_finish(
                        content=response.content,
                        tool_calls=response.tool_calls,
                        already_nudged=state.premature_nudge_used,
                        finalize=finalize,
                    )):
                state.premature_nudge_used = True
                state.premature_awaiting = True
                working.pop()
                working.append(Message("user", PREMATURE_NUDGE_MESSAGE))
                continue
            if transport.streaming and finalize and not response.content:
                async for event in transport.ensure_nonempty(agent, state, "finalize"):
                    yield event
            injected = state.late_injection()
            if injected:
                if transport.streaming:
                    yield _injection_event(injected)
                continue
            if not transport.streaming:
                async for event in transport.ensure_nonempty(agent, state, "finalize"):
                    yield event
                yield state.response
            return
        if finalize and transport.stop_finalize_tools:
            async for event in transport.ensure_nonempty(agent, state, "finalize"):
                yield event
            injected = state.late_injection()
            if injected:
                yield _injection_event(injected)
                continue
            return

        intercept_decision(state)
        calls = state.response.tool_calls
        if not calls:
            state.monitor.record([], False)
            await inject_decision_context(agent, state)
            # Stream's decide-only branch does not run reflection detection.
            if transport.streaming:
                continue
        else:
            # 4/5. Transport-specific authorization, then common dispatch/results.
            async for event in dispatch_tools(agent, state, transport):
                yield event

        # 6. Update progress, hints and adaptive decision context once.
        if calls:
            await inject_decision_context(agent, state)
        monitor = state.monitor
        if monitor.awaiting_reflection_followup:
            monitor.awaiting_reflection_followup = False
            if monitor.repeated_after_reflection():
                state.pending_suffix = "\n\n[System: " + control.reflection_followup_message() + "]"
                continue

        # 7. Reflect or finalize with the transport's compatible provider policy.
        if monitor.is_stuck():
            reason = "varied" if monitor._freq_limit_varied else "stuck" if monitor.exhausted() else None
            if reason:
                async for event in transport.generate(agent, state, None,
                        system + control.finalize_system_suffix(reason), purpose=reason):
                    yield event
                await record_generation(agent, state)
                async for event in transport.ensure_nonempty(agent, state, reason):
                    yield event
                injected = state.late_injection(state.response, append_response=True)
                if injected:
                    if transport.streaming:
                        yield _injection_event(injected)
                    continue
                if not transport.streaming:
                    yield state.response
                return
            result = state.results[-1].content if state.results else ""
            state.pending_suffix = "\n\n[System: " + control.reflection_message(monitor, result) + "]"
            monitor.mark_reflected()
    if get_injected_messages():
        logger.warning("Agent reached the iteration limit with unprocessed injected messages")
    if not transport.streaming:
        yield Message("assistant", "[max tool iterations reached]")


def _injection_event(items):
    return InjectEvent(
        messages=[item for item in items if isinstance(item, str)],
        ids=[item["id"] for item in items if isinstance(item, dict)],
    )


async def record_generation(agent, state):
    wire = state.generated_wire or state.response
    # decide is an internal control signal, not an executable wire tool.
    if any(call.name == "decide" for call in wire.tool_calls):
        wire = replace(wire, tool_calls=[call for call in wire.tool_calls if call.name != "decide"])
        if not wire.tool_calls and not wire.content:
            await state.checkpoint(agent, "generation")
            return
    agent._wire_transcript.append(wire)
    await state.checkpoint(agent, "generation")


async def dispatch_tools(agent, state, transport):
    calls = state.response.tool_calls
    allowed = calls
    # Model call IDs may repeat across rounds. The executor also coalesces IDs
    # within a batch, so no report in a batch with a shared ID can be promoted.
    progress_ids = {}
    if transport.streaming and any(call.name == "progress_note" for call in calls):
        counts = Counter(call.id for call in calls)
        progress_ids = {
            call.id: uuid4().hex for call in calls
            if call.name == "progress_note" and call.id and counts[call.id] == 1
        }
    await state.checkpoint(agent, "prepared", tool_calls=[asdict(c) for c in calls])
    if transport.streaming:
        phase = StreamToolPhase()
        async for event in phase.prepare(agent, calls, state.working, state.gen_ms):
            if isinstance(event, ToolEvent) and event.tool_name == "progress_note":
                event = replace(event, progress_call_id=progress_ids.get(event.tool_call_id, ""))
            yield event
        allowed = phase.allowed_calls
    else:
        # 非流式同样执行授权与渠道硬策略，只是不产出 ToolEvent（chat() 只消费 Message）。
        phase = StreamToolPhase()
        async for _event in phase.prepare(agent, calls, state.working, state.gen_ms, streaming=False):
            pass
        allowed = phase.allowed_calls
    # Persist synthetic interaction results as well as executor results.
    known = {m.tool_call_id for m in agent._wire_transcript if m.role == "tool"}
    for message in state.working:
        if message.role == "tool" and message.tool_call_id in {c.id for c in calls} and message.tool_call_id not in known:
            agent._wire_transcript.append(message)
            call = next(call for call in calls if call.id == message.tool_call_id)
            await state.checkpoint(agent, "finished", result=message, tool_call=asdict(call), call_id=call.id)
    await state.checkpoint(agent, "prepared", tool_calls=[asdict(c) for c in allowed])
    finished = {}
    callback = getattr(agent, "_checkpoint_callback", None)
    executor = agent._executor
    old_hook = getattr(executor, "checkpoint_hook", None)

    progress = asyncio.Queue()
    emitted = set()

    async def hook(kind, call, result):
        if old_hook:
            await old_hook(kind, call, result)
        if callback:
            extra = {"tool_call": asdict(call), "call_id": call.id}
            if result is not None:
                message = tool_message(agent, call, result)
                finished[call.id] = message
                agent._wire_transcript.append(message)
                extra.update(result=message, had_error=result.is_error, receipt=getattr(result, "receipt", None))
            await state.checkpoint(agent, kind, **extra)
        # Registry also calls this hook for started (with no result), and for
        # individually cancelled tools. Only terminal results reach the UI.
        if transport.streaming and result is not None and kind in {"finished", "cancelled"}:
            progress.put_nowait((result, call))

    async def execute_streaming():
        try:
            return await executor.execute(allowed) if allowed else []
        finally:
            progress.put_nowait(None)

    task = None
    if callback or transport.streaming:
        executor.checkpoint_hook = hook
    try:
        if transport.streaming:
            task = asyncio.create_task(execute_streaming())
            while True:
                item = await progress.get()
                if item is None:
                    break
                result, call = item
                if call.id not in emitted:
                    emitted.add(call.id)
                    yield result_event(result, call, progress_ids.get(call.id, ""))
            results = await task
        else:
            results = await executor.execute(allowed)
    finally:
        # Closing the generator or cancelling its consumer must also stop and
        # join the executor, which in turn cancels/joins its parallel children.
        try:
            if task is not None:
                if not task.done():
                    task.cancel()
                await asyncio.gather(task, return_exceptions=True)
        finally:
            if callback or transport.streaming:
                executor.checkpoint_hook = old_hook
    state.results = results
    for result, call in zip(results, allowed):
        if transport.streaming and call.id not in emitted:
            emitted.add(call.id)
            yield result_event(result, call, progress_ids.get(call.id, ""))
        message = finished.get(call.id) or tool_message(agent, call, result)
        state.working.append(message)
        if call.id not in finished:
            agent._wire_transcript.append(message)
            await state.checkpoint(agent, "finished", result=message, tool_call=asdict(call),
                                   call_id=call.id, had_error=result.is_error, receipt=getattr(result, "receipt", None))
    compat.enforce_context_budget(state.working, agent.session_id)
    compat.compress_previous_round_tools(state.working, agent.session_id)
    had_error = any(getattr(r, "is_error", False) for r in results)
    state.monitor.record(calls, had_error)
    agent._run_checkpoint = {
        "iter": state.iteration + 1, "max_iters": state.max_iters,
        "last_tools": [c.name for c in calls], "last_had_error": had_error,
        "tool_names": list(state.monitor._tool_names[-8:]), "signatures": list(state.monitor._signatures[-4:]),
        "reflections_used": state.monitor.reflections_used, "updated_at": time.time(),
    }
    if had_error:
        state.pending_suffix = "\n\n[System: " + control.tool_error_hint(
            results[-1].content if results else "", calls[0].name if calls else "") + "]"
    await state.checkpoint(agent, "transcript", had_error=had_error)


def tool_message(agent, call, result):
    content = result.content or ""
    extra = getattr(agent, "_consent_msgs", {}).pop(call.id, None)
    if extra:
        content = f"[用户在授权时补充]：{extra}\n\n{content}"
    return Message("tool", content, tool_call_id=result.tool_call_id, images=result.images or [])


def result_event(result, call, progress_call_id=""):
    from ethan.core.services.secrets_store import mask_text
    state = "cancelled" if getattr(result, "is_cancelled", False) else "error" if result.is_error else "done"
    preview = mask_text(compat._preview(result.content)) if result.content else ""
    is_public = (
        bool(progress_call_id) and call.name == "progress_note" and state == "done"
        and result.tool_call_id == call.id and getattr(result, "public_progress_report", False)
    )
    return ToolEvent(
        tool_name=call.name, tool_call_id=call.id, args_summary="",
        state=state, result_preview=preview,
        progress_call_id=progress_call_id,
        public_progress=preview if is_public else "",
        result_detail=mask_text(compat._detail(result.content)) if result.content else "",
        sub_steps=getattr(result, "sub_steps", []) or [], ui=getattr(result, "ui", None),
        mcp_app=getattr(result, "mcp_app", None), cards=getattr(result, "cards", None),
        cards_meta=getattr(result, "cards_meta", None), entity_type=compat.classify_tool(call.name),
        entity_id=compat.extract_entity_id(call.name, call.arguments),
        skill_category=compat.resolve_skill_category(call.name, call.arguments),
    )


def expand_wire_history(messages):
    working = []
    for message in messages:
        wire = getattr(message, "_wire_transcript", None)
        if message.role == "assistant" and wire:
            working.extend(wire)
        else:
            working.append(message)
    return working
