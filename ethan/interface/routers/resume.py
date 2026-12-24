"""Explicit interrupted-run recovery route and progress summary."""
from __future__ import annotations

from fastapi import Body, Depends, HTTPException, Query, Request
from pydantic import BaseModel

from ethan.core.run_recovery import RECOVERY_CONSENT, RecoveryConsentProvider, RunRecoveryQueue
from ethan.memory.session import get_session_store

from .deps import verify_token
from .schemas import ChatRequest


class ResumeConfirmation(BaseModel):
    confirmed: bool = False


def _build_resume_summary(target, process_md: str) -> str:
    """把中断前已执行的步骤压缩成「给用户看的反思摘要」，不超过 ~800 字。

    结构：
      🔄 中断恢复 · 进度回顾
      - 已完成 N 个步骤：
        1. 工具名（意图一句话）：结果一行摘要
        2. ...
      - 下一步建议：基于中间输出的 TODO 标题或最后未完成的步骤
    """
    lines = ["🔄 中断恢复 · 进度回顾"]
    steps = target.tool_steps or []
    if not steps and not process_md:
        return lines[0] + "\n\n（之前没有记录到具体执行步骤，直接继续即可。）"

    completed = sum(step.get("state") == "done" for step in steps)
    lines.append(f"\n记录了 {len(steps)} 个步骤，其中 {completed} 个已完成：")
    for idx, step in enumerate(steps, start=1):
        tool = step.get("tool") or f"step_{idx}"
        intent = step.get("intent") or ""
        preview = step.get("result_preview") or ""
        state = step.get("state") or "unknown"
        state_emoji = {"done": "✅", "error": "❌", "running": "⏳", "start": "⏳", "cancelled": "🚫"}.get(state, "⏸️")
        head = f"{idx}. {state_emoji} {tool}"
        if state not in ("done",):
            head += f"（{state}）"
        parts = [head]
        if intent and len(intent) < 120:
            parts.append(f"   意图：{intent.strip()}")
        elif intent:
            parts.append(f"   意图：{intent.strip()[:117]}…")
        if preview:
            one = preview.strip().splitlines()[0]
            if len(one) > 120:
                one = one[:117] + "…"
            parts.append(f"   结果：{one}")
        lines.append("\n".join(parts))

    # 从过程记录 markdown 里找「下一步 / TODO / 待办」字样，作为建议
    hint = ""
    if process_md:
        import re as _re
        for match in _re.finditer(r"(?im)^.*(下一步|TODO|待办|接着|然后|接下来).*$", process_md):
            s = match.group(0).lstrip("# ")
            if len(s) < 200:
                hint = s
                break
    if hint:
        lines.append(f"\n📝 之前记录的「下一步」提示：{hint}")

    lines.append("\n正在基于上述进度继续处理，以下是后续操作…")
    return "\n".join(lines)


async def resume_from_message(session_id: str, message_id: int, request: Request,
                              model: str | None = Query(None),
                              auto_consent: bool | None = None,
                              user_id: str = Depends(verify_token),
                              body: ResumeConfirmation | None = Body(None)):
    # 聊天消息气泡上的「继续执行」是用户在场手动触发、SSE 直接回到当前页面，
    # 走可交互授权（超级权限/授权卡），不能套用无人值守恢复的只读闸门。
    return await prepare_resume(session_id, message_id, request, user_id,
                                confirmed=isinstance(body, ResumeConfirmation) and body.confirmed,
                                interactive=True, auto_consent=auto_consent)


async def prepare_resume(session_id, message_id, request, user_id, *, confirmed=False, claim=None,
                         interactive: bool = False, auto_consent: bool | None = None):
    """从一条中断的消息继续执行。

    读取该消息的过程记录（intermediate blob 或从 tool_steps 重建），构造续接 prompt，
    保留原消息 interrupted 状态，持久队列 claim 后走正常 chat；实际完成后才 completed。
    """
    from .chat import _is_local as _is_local_request
    from .chat import chat
    store = await get_session_store()
    session = await store.load(session_id)
    if not session:
        raise HTTPException(status_code=404, detail="Session not found")

    target = None
    for m in session.messages:
        if getattr(m, "id", None) == message_id:
            target = m
            break
    if not target:
        raise HTTPException(status_code=404, detail="Message not found in this session")

    queue = RunRecoveryQueue(store._db_path, user_id)
    if claim is None:
        row = await queue.enqueue(message_id)
        if row and row["status"] == "recovering":
            await queue.claim(message_id)
            row = await queue.get(message_id)
        if row and row["status"] in {"completed", "recovering"}:
            return {"run": {k: v for k, v in row.items() if k != "lease_token"}}
        if row and row["status"] == "cancelled":
            # Never answer a manual "继续执行" with a 200 JSON body: the client
            # parses SSE and would report a misleading dropped connection while
            # nothing actually resumed.
            raise HTTPException(status_code=409, detail=row.get("last_error") or "该目标已取消自动恢复，不能自动续跑")
        claim = await queue.claim(message_id, confirmed=confirmed)
    if not claim:
        row = await queue.get(message_id)
        raise HTTPException(status_code=409, detail=(row or {}).get("last_error") or "该消息已被处理或需要明确确认恢复")

    try:
        from ethan.core.run_manager import RunManager
        active = RunManager.instance().get(session_id)
        if active is not None and not active.done:
            await queue.finish(message_id, claim["lease_token"], "needs_confirmation", "该会话已有运行中的任务，恢复不会接管或取消它")
            raise HTTPException(409, "该会话已有运行中的任务，请完成后核查恢复目标")
        # 读取过程记录
        process_md = ""
        blob = await store.load_intermediate_blob(message_id)
        if blob and not blob.get("missing"):
            process_md = blob.get("content", "")
        elif target.tool_steps:
            from ethan.memory.session import _build_intermediate_markdown
            process_md = _build_intermediate_markdown(target)

        # 进度反思总结：面向用户输出（emit 到 SSE 流，占 assistant 消息首段），
        # 先写标题，再把步骤摘要按序号压缩（每个 step 取 tool + intent/result_preview 两行），
        # 避免把 完整 tool_steps markdown 全塞进去——过程记录本身已经在「过程记录」
        # 展开面板里，这里只需要"看起来有反思"的精简版。
        summary = _build_resume_summary(target, process_md)

        # 给模型的 runtime_context 保持短：只说继续，不给大段过程（模型 working 滑窗
        # 本身就能读到前面的 tool_steps assistant 行，重复塞会挤占窗口）。
        resume_context = (
            "这是一次「继续执行」续跑。上一轮任务在生成了若干工具步骤后被中断。"
            "对话历史里已经有完整的已执行步骤和结果，你可以直接读取它们。"
            "要求：\n"
            "1. 不要重述进度——你刚看到 assistant 第一条消息已经把进度摘要总结给了用户，"
            "那是系统提示，不用再重复；\n"
            "2. 基于对话历史里的步骤判断接下来该做什么，必要时复查上一步结果。"
        )
        # 运行检查点（条目 6）：中断时落库的结构化快照，告诉模型精确断点在哪，
        # 避免从零重新推理整条链路。
        ckpt = await store.load_run_checkpoint(message_id)
        if ckpt:
            from ethan.core.run_checkpoint import resume_context as checkpoint_context
            resume_context += checkpoint_context(ckpt)
            ckpt_bits = []
            if ckpt.get("iter"):
                ckpt_bits.append(f"中断于第 {ckpt['iter']} 轮（上限 {ckpt.get('max_iters', '?')}）")
            if ckpt.get("last_tools"):
                ckpt_bits.append("最后调用的工具：" + ", ".join(str(t) for t in ckpt["last_tools"][:5]))
            if ckpt.get("last_had_error"):
                ckpt_bits.append("最后一次工具调用失败了，先判断失败原因再决定是否重试")
            if ckpt_bits:
                resume_context += "\n\n运行检查点（据此判断断点位置，不要从头重做已完成的部分）：\n- " + "\n- ".join(ckpt_bits)

        # 手动「继续执行」（用户在聊天页点按钮，SSE 回到自己屏幕）：沿用普通 chat
        # 的授权策略——本机且显式带 auto_consent 时走超级权限，否则 Web 授权卡，
        # 用户可以当场批准 python3/写文件等操作。无人值守的独立恢复器/面板派发
        # （interactive=False，复用 claim）仍套 RecoveryConsentProvider 的只读
        # fail-closed 闸门，绝不替用户自动执行副作用。
        interactive_auto_consent = bool(interactive and auto_consent and _is_local_request(request))
        req = ChatRequest(
            messages=[{"role": "user", "content": "继续执行"}],
            session_id=session_id,
            stream=True,
            channel=claim["channel"],
            mode=claim["mode"],
            model=claim["model"] or None,
            auto_consent=interactive_auto_consent,
            runtime_context=resume_context,
            resume_summary=summary,
        )
        consent = None
        if interactive:
            consent_token = None
        else:
            consent = RecoveryConsentProvider(session_id)
            consent_token = RECOVERY_CONSENT.set(consent)
        try:
            response = await chat(req, request, user_id)
        finally:
            if consent_token is not None:
                RECOVERY_CONSENT.reset(consent_token)
        if hasattr(response, "body_iterator"):
            response.body_iterator = _track_resume(response.body_iterator, queue, claim, store, consent)
        else:
            await queue.finish(message_id, claim["lease_token"], "needs_confirmation", "派发未返回可跟踪执行流，请核查结果")
        return response
    except BaseException as exc:
        import asyncio
        await asyncio.shield(queue.retry(message_id, claim["lease_token"], str(exc)))
        raise


async def _track_resume(iterator, queue, claim, store, consent=None):
    """Completion follows actual producer outcome, never merely HTTP acceptance."""
    import asyncio
    import json
    message_id, token = claim["message_id"], claim["lease_token"]
    error = ""
    done = False
    stopped = False
    incomplete = False
    try:
        async for chunk in iterator:
            text = chunk.decode() if isinstance(chunk, bytes) else chunk
            for line in text.splitlines():
                if not line.startswith("data: "):
                    continue
                try:
                    event = json.loads(line[6:])
                except (ValueError, TypeError):
                    continue
                if isinstance(event, dict):
                    if event.get("error"):
                        error = str(event["error"])
                    if event.get("done"):
                        done = True
                        if event.get("incomplete"):
                            incomplete = True
                    if event.get("stopped") or event.get("cancelled"):
                        stopped = True
            yield chunk
        if stopped:
            await queue.finish(message_id, token, "cancelled", "用户已停止续跑")
            # 原行可能是 interrupted（崩溃）或 incomplete（提前收尾）：续跑中用户
            # 主动停止时两者都应转 stopped，避免 incomplete 行残留可继续的旧语义。
            for previous in ("interrupted", "incomplete"):
                if await store.update_message_status(message_id, "stopped", expected=previous):
                    break
        elif consent is not None and consent.blocked:
            await queue.finish(message_id, token, "needs_confirmation", "恢复过程中请求非只读操作或授权，已拒绝自动执行，请人工核查")
        elif done and not error and not incomplete:
            # Token-fenced update: a cancel/late consumer cannot complete a different claim.
            # 原行可能是 interrupted（崩溃）或 incomplete（提前收尾），两者都允许转完成。
            if await queue.finish(message_id, token):
                for previous in ("interrupted", "incomplete"):
                    if await store.update_message_status(message_id, "completed", expected=previous):
                        break
        elif done and incomplete:
            # 续跑后模型仍只承诺不执行：保持 incomplete 语义，不记恢复成功。
            await queue.finish(
                message_id, token, "needs_confirmation",
                "续跑后模型仍未执行承诺动作，保持未完成状态，请人工核查",
            )
        elif error:
            await queue.retry(message_id, token, error)
        else:
            await queue.finish(message_id, token, "needs_confirmation", "续跑流结束但缺少完成凭据，请核查后再恢复")
    except BaseException:
        await asyncio.shield(queue.finish(message_id, token, "needs_confirmation", "续跑消费已断开，生产任务可能仍在运行；请核查，不要重复派发"))
        raise
