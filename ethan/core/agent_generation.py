"""Provider transports and bounded generation retries (loop step two).

Chat retains the provider Message; stream emits every round, including retries.
Fallback rounds intentionally use the primary stream provider, not the route.
"""
import logging
import time
from contextlib import aclosing, nullcontext
from dataclasses import replace
from datetime import datetime

from ethan.core import agent as compat
from ethan.core.context import SUPPLEMENT_RUN
from ethan.core.supplement_images import PRIVATE_IMAGE_ERROR, SupplementCompletion
from ethan.providers.base import InjectEvent, Message, ThinkingEvent

logger = logging.getLogger(__name__)


def _log_image_strip(error, agent, image_count: int, *, streaming: bool) -> None:
    """剥图重试前留一条可检索的日志。

    此前这条路径完全静默：既不打日志也不提示用户，线上只能看到「模型说看
    不到图」，无法判断是图片被上游拒绝、被尺寸卡住，还是 `_is_image_error`
    误匹配了别的 400。日志保留上游原文（截断），便于按原因归类。
    """
    logger.warning(
        "图片被上游拒绝，已移除 %d 张内联图片并重试（%s session=%s）：%s",
        image_count,
        "流式" if streaming else "非流式",
        getattr(agent, "session_id", "") or "",
        str(error)[:400],
    )


def _signature(call):
    """识别「同一个工具调用」的身份键：优先 id；无 id 时按 name+arguments。

    只用于去重，不替代 index 合并。两条不同名、不同参数的调用不会被当成同一条。
    """
    if getattr(call, "id", None):
        return ("id", call.id)
    args = getattr(call, "arguments", None)
    if isinstance(args, dict):
        return ("name", getattr(call, "name", ""), tuple(sorted(args.items())))
    return ("name", getattr(call, "name", ""))


def _merge_arguments(base, extra):
    """把同一调用的两段参数并成一份：并集，后到的非空值覆盖前面的占位。

    openai_compat 在 provider 层就已经把 arguments 分片拼成完整 dict 再发出
    （`args_raw +=` 之后 json.loads），所以正常帧是完整快照；这里额外兼容
    「id 相同但每帧只带片段」的极端网关：首帧可能带占位空值（如
    `{"city": ""}`），后帧才补上真值（`{"city": "北京"}`），后值非空时应当
    覆盖前者，而不是被先到的空值占住。
    """
    if not isinstance(base, dict):
        return extra
    if not isinstance(extra, dict):
        return base
    merged = dict(base)
    for key, value in extra.items():
        if key in merged and (value in (None, "") and merged[key] not in (None, "")):
            continue
        merged[key] = value
    return merged


def _reconcile_snapshot(acc: list, snapshot):
    """把「整条流到此刻为止的累计快照」与已累积列表对齐（幂等）。

    同一 id 的重复出现视为同一条调用：不重复计入，并用后到帧里补全的参数补齐
    缺失键（name 只在首段出现时保留，不被空 name 覆盖）；无 id 时按
    name+arguments 区分。返回是否真的新增或补全过。
    """
    changed = False
    by_id = {getattr(c, "id", None): c for c in acc if getattr(c, "id", None)}
    seen = {_signature(c) for c in acc}
    for call in snapshot or []:
        call_id = getattr(call, "id", None)
        existing = by_id.get(call_id) if call_id else None
        if existing is not None:
            merged = _merge_arguments(existing.arguments, call.arguments)
            if merged != existing.arguments:
                existing.arguments = merged
                changed = True
            if not existing.name and getattr(call, "name", ""):
                existing.name = call.name
                changed = True
            continue
        sig = _signature(call)
        if sig in seen:
            continue
        seen.add(sig)
        acc.append(call)
        if call_id:
            by_id[call_id] = call
        changed = True
    return changed


class ChatTransport:
    streaming = False
    stop_finalize_tools = False

    async def generate(self, agent, state, tools, system, purpose="main"):
        provider = state.provider
        notice = ""
        try:
            response = await provider.chat(state.working, tools=tools, system=system)
        except Exception as error:
            if purpose != "main":
                raise
            if compat._is_image_error(error) and not state.image_stripped:
                state.image_stripped = True
                image_count = compat._inline_image_count(state.working)
                if not compat._strip_images_from_messages(state.working, agent.session_id):
                    raise
                _log_image_strip(error, agent, image_count, streaming=False)
                notice = compat._image_strip_notice(error, image_count)
            elif compat.is_input_length_error(error) and not state.length_trimmed:
                state.length_trimmed = True
                trim_retry(state, system, error)
            else:
                raise
            response = await provider.chat(state.working, tools=tools, system=system)
        agent.usage.add(response.usage)
        # 非流式没有可推送的正文流，把提示拼进回复本身，这样落库后刷新仍在。
        if notice:
            response = replace(response, content=notice + (response.content or ""))
        state.response = response
        state.generated_wire = response
        state.final_chunk = None
        if False:
            yield None

    async def ensure_nonempty(self, agent, state, reason):
        previous = state.response
        recorded = len(state.wire_transcript)
        state.response = await agent._ensure_non_empty(previous, state.working, state.monitor, reason)
        if state.response is not previous:
            retry_rounds = state.wire_transcript[recorded:]
            if not any((message.content or "").strip() for message in retry_rounds):
                state.wire_transcript.append(state.response)
        if False:
            yield None

    async def instant(self, agent, working):
        if False:
            yield None


class StreamTransport:
    streaming = True
    stop_finalize_tools = True

    async def instant(self, agent, working):
        text = agent._get_last_user_text(working)
        instant = compat.classify_instant(text) if text else None
        self.instant_handled = bool(instant)
        if not instant:
            return
        if instant.kind == "math":
            yield f"{instant.answer}"
        elif instant.kind == "time":
            yield f"现在是 {instant.answer}"
        elif instant.kind == "greeting":
            from ethan.core.timezone import get_local_timezone
            now = datetime.now(get_local_timezone()).strftime("%Y-%m-%d %H:%M:%S %A")
            system = (f"{agent._system_files.get('identity', 'You are a helpful assistant.')}\n"
                      f"Current time: {now}\n简洁直接地回答，不需要调用任何工具。")
            persona = agent._persona_block()
            if persona:
                system += f"\n{persona}"
            agent._trim_input_if_needed(working, system)
            async for chunk in agent._provider.stream_chat(working, tools=None, system=system):
                if chunk.reasoning:
                    yield ThinkingEvent(delta=chunk.reasoning)
                if chunk.content:
                    yield chunk.content
                if chunk.is_final:
                    agent.usage.add(chunk.usage)

    async def generate(self, agent, state, tools, system, purpose="main"):
        started = time.monotonic()
        content, reasoning, final = "", "", None
        tool_calls_acc: list = []
        provider = state.provider if purpose == "main" else agent._provider
        run = SUPPLEMENT_RUN.get()
        batch, state.private_injections = state.private_injections, []
        private_call = bool(batch)
        if run and not batch and run.supplement_recipient is not provider:
            run.set_supplement_recipient(None)

        completion = SupplementCompletion()
        provider_failed = False

        async def pump(source, prepared=None):
            from ethan.providers.openai_compat import OpenAICompatProvider

            nonlocal content, reasoning, final
            if prepared is not None:
                stream = source.stream_private_supplement(prepared, tools=tools, system=system, completion=completion)
            elif (run and purpose == "main" and type(source) is OpenAICompatProvider
                  and source.can_accept_private_supplement()):
                stream = source.stream_chat_with_supplement_evidence(state.working, tools=tools, system=system, completion=completion)
            else:
                stream = source.stream_chat(state.working, tools=tools, system=system)
            async with (aclosing(stream) if prepared is not None else nullcontext(stream)) as chunks:
                async for chunk in chunks:
                    if chunk.reasoning:
                        reasoning += chunk.reasoning
                        # Legacy varied/stuck do not emit ThinkingEvent.
                        if purpose not in {"varied", "stuck"}:
                            yield ThinkingEvent(delta=chunk.reasoning)
                    if chunk.content:
                        content += chunk.content
                        yield chunk.content
                    # 工具调用按整条流累积，而不是只认最后那个 is_final chunk：
                    # 部分网关（codex 通道）finish/usage 帧的 delta 为空，不会重发
                    # tool_calls，只取 final 会把前面累积的工具调用整段丢掉。
                    # 这里拿到的 chunk.tool_calls 是**当前整条流的快照**（provider 在
                    # 结束帧/usage 帧重发同一批对象），所以按签名对齐去重，幂等追加。
                    if chunk.tool_calls:
                        _reconcile_snapshot(tool_calls_acc, chunk.tool_calls)
                    if chunk.is_final:
                        final = chunk
                        agent.usage.add(chunk.usage)

        try:
            if batch:
                # Fail closed if a fallback, nudge, or cancellation has changed the verified recipient.
                if (not run or purpose != "main" or provider is not run.supplement_recipient
                        or run.done or run.finalizing or run.cancel_reason is not None
                        or any(item["capability"] != run.supplement_capability for item in batch)):
                    raise RuntimeError(PRIVATE_IMAGE_ERROR)
                prepared = [*state.working, *[Message(
                    "user", "[用户运行中补充]：" + (item["content"] or "（图片）"),
                    images=[asset.model_payload() for asset in item["assets"]],
                ) for item in batch]]
                try:
                    async with aclosing(pump(provider, prepared)) as events:
                        async for event in events:
                            yield event
                finally:
                    prepared.clear()
                    batch.clear()
                if not completion.verified or final is None or final.truncated or (not content.strip() and not tool_calls_acc):
                    raise RuntimeError(PRIVATE_IMAGE_ERROR)
            else:
                async for event in pump(provider):
                    yield event
        except Exception as error:
            if private_call:
                batch.clear()
                if run:
                    run.set_supplement_recipient(None)
                raise RuntimeError(PRIVATE_IMAGE_ERROR) from None
            provider_failed = True
            if run:
                run.set_supplement_recipient(None)
            if purpose != "main":
                raise
            if compat._is_image_error(error) and not state.image_stripped and not content:
                state.image_stripped = True
                image_count = compat._inline_image_count(state.working)
                if not compat._strip_images_from_messages(state.working, agent.session_id):
                    raise
                _log_image_strip(error, agent, image_count, streaming=True)
                # 直接当正文推给前端：StreamCollector 会把它并入 collector.full，
                # 于是实时可见、落库后刷新也还在（与 `_emit_resume_summary` 同手法）。
                yield compat._image_strip_notice(error, image_count)
            elif compat.is_input_length_error(error) and not state.length_trimmed and not content:
                state.length_trimmed = True
                omitted = trim_retry(state, system, error)
                yield InjectEvent(messages=[f"会话过长，已自动截断较早的历史消息（约省略 {omitted} 字），正在继续处理…"])
            elif provider is not agent._provider and not content:
                provider = state.provider = agent._provider
                agent._lite_provider = agent._provider
                # 回退到主 provider：本轮实际生效的模型变了，同步给 model 标签。
                agent._effective_provider = provider
            elif (isinstance(error, TimeoutError) or compat._is_retriable_connect_error(error)) and not content:
                fallback = agent._get_timeout_fallback(provider)
                if fallback is not None:
                    provider = fallback  # Only this round uses timeout fallback.
                    # timeout fallback 实际生效：model 标签跟随这次真正用的 provider。
                    agent._effective_provider = provider
                elif not state.same_model_retried:
                    state.same_model_retried = True
                else:
                    raise
            else:
                raise
            content, reasoning, final = "", "", None
            completion = SupplementCompletion()
            tool_calls_acc = []
            async for event in pump(provider):
                yield event
        if run:
            from ethan.providers.openai_compat import OpenAICompatProvider
            # Advertise only a concrete, proven provider. Wrappers, fallbacks and
            # auxiliary rounds cannot attest the exact recipient of a later call.
            verified = (not provider_failed and purpose == "main" and provider is state.provider and type(provider) is OpenAICompatProvider
                        and provider.can_accept_private_supplement() and completion.verified and final is not None and not final.truncated
                        and bool(content.strip() or tool_calls_acc) and not run.done
                        and not run.finalizing and run.cancel_reason is None)
            run.set_supplement_recipient(provider if verified else None)
        state.gen_ms = int((time.monotonic() - started) * 1000)
        # 本轮实际用到的 provider（可能因回退/超时 fallback 而不是 state.provider）。
        # purpose=main 的那几次 generate 才代表主回复，写入「实际生效模型」供
        # producer 落库 / emit model 事件；nudge/finalize 等次要轮不覆盖标签。
        if purpose == "main":
            agent._effective_provider = provider
        calls = list(tool_calls_acc)
        if purpose == "main" and not calls and content:
            calls = agent._parse_stream_text_tool_calls(content)
            if calls:
                content = strip_text_calls(content)
        # Existing nudge/finalize paths discarded reasoning in working. Keep that
        # legacy prompt policy, but recorder receives the full generated wire.
        prompt_reasoning = reasoning if purpose == "main" else ""
        state.response = Message("assistant", content, tool_calls=calls, reasoning=prompt_reasoning or None)
        state.generated_wire = Message("assistant", content, tool_calls=calls, reasoning=reasoning or None,
                                       usage=final.usage if final else None)
        state.final_chunk = final
        # 去内容化 finish_reason 供提前收尾判定/可观测性；上游没给就是 None。
        state.finish_reason = getattr(final, "finish_reason", None) if final else None

    async def ensure_nonempty(self, agent, state, reason):
        # 纯空白不算「有回复」：否则 "\n\n" 会被当成非空内容跳过兜底，
        # 最终落库成 content 只有换行、status=completed 的空回复（flomo 现场）。
        if (state.response.content or "").strip():
            return
        text = None
        recorded = len(state.wire_transcript)
        if not state.empty_retried:
            state.empty_retried = True
            text = await agent._minimal_retry(state.working)
        retry_succeeded = bool(text)
        if not text:
            calls = [m for m in state.working if m.role == "assistant" and m.tool_calls]
            text = compat._empty_reply_fallback_text(reason, len(calls))
        state.response = Message("assistant", text)
        # _minimal_retry records the real provider Message. Only synthesize a
        # wire round for fallback text or compatibility helpers that return text.
        if not retry_succeeded or len(state.wire_transcript) == recorded:
            state.wire_transcript.append(state.response)
        yield text


def trim_retry(state, system, error):
    budget = compat.effective_input_budget()
    trimmed, omitted = compat.trim_for_retry(state.working, system, budget)
    if not omitted or compat.total_input_chars(trimmed, system) > budget // 2:
        raise RuntimeError("会话内容过长，已超过当前模型的输入上限，自动截断后仍放不下。"
                           "请新开会话，或在设置页切换上下文更大的模型。") from error
    state.working[:] = trimmed
    return omitted


def strip_text_calls(content):
    import re

    from ethan.providers._text_toolcalls import parse_invoke_tool_calls, strip_invoke_tool_blocks
    from ethan.providers.openai_compat import OpenAICompatProvider
    if OpenAICompatProvider._contains_dsml(content):
        match = re.search(r"<[｜|][｜|]DSML[｜|][｜|]", content)
        if match:
            content = content[:match.start()].rstrip()
    if parse_invoke_tool_calls(content):
        content = strip_invoke_tool_blocks(content).strip()
    return content if content.strip() else ""
