"""producer native responsibilities; imported via producers facade."""
from __future__ import annotations

import asyncio
import logging
import time

from ethan.memory.session import (
    SessionStore,
    get_session_store,
    retry_on_db_locked,
    schedule_interrupted_retry,
)
from ethan.providers.base import Message

from .helpers import _friendly_error
from .producer_browser import _close_browser_sessions
from .producer_helpers import _infer_task_kind, _kernel_working_dir, _RunManager_schedule_removal, _save_progress
from .tasks import _maybe_consolidate, _maybe_generate_skill, _maybe_regen_title

logger = logging.getLogger(__name__)

_WATCHDOG_CANCEL_ERROR = (
    "任务长时间无真实进展，已自动中止。可继续执行；"
    "未完成工具可能已产生副作用，请先核实。"
)

_INCOMPLETE_DEFAULT_MESSAGE = (
    "模型两次只说明将要执行的动作，却没有实际发出工具调用，本轮未完成。"
    "可点「继续执行」重试，或补充更明确的指令。"
)


def _finish_run(run) -> None:
    """Close SSE and schedule eviction exactly once for every terminal path."""
    try:
        run.finish()
    finally:
        _RunManager_schedule_removal(run.session_id, run)


def _cancel_kind(run) -> str:
    """Classify cancellation without letting system cancels look like /stop."""
    reason = getattr(run, "cancel_reason", None)
    if reason == "watchdog":
        return "watchdog"
    if reason == "replaced":
        return "replaced"
    if reason == "user" or getattr(run, "stop_requested", False):
        return "user"
    # Legacy callers cancelled replacement runs without setting either field.
    return "replaced"


def _collector_message(collector, runner, *, content, status, error=None, cards=None) -> Message:
    msg = Message(
        role="assistant",
        content=content,
        thought=collector.thought,
        reasoning=collector.reasoning,
        usage=collector.usage_dict,
        tool_steps=collector.tool_steps or [],
        a2ui=collector.a2ui or None,
        mcp_apps=collector.mcp_apps or None,
        cards=cards if cards is not None else (collector.cards or None),
        matched_skills=collector.matched_skills or None,
        ttfb_ms=collector.ttfb_ms,
        total_ms=collector.total_ms,
        status=status,
        model=runner.model,
        error=error,
    )
    msg._wire_transcript = collector.wire_transcript
    return msg


async def _persist_collector_message(store, session_id, progress_msg_id, msg):
    if progress_msg_id:
        await retry_on_db_locked(store.update_message, progress_msg_id, session_id, msg)
        return progress_msg_id
    return await retry_on_db_locked(store.save_message, session_id, msg)


async def _finish_checkpoint(checkpoint, status: str) -> None:
    if checkpoint is None:
        return
    try:
        await asyncio.shield(checkpoint.finish(status))
    except Exception:
        logger.exception("保存 %s 检查点失败", status)


async def _mark_row_interrupted(store, progress_msg_id) -> None:
    """Last-resort CAS: never leave this run's placeholder running."""
    if not progress_msg_id:
        return
    try:
        await asyncio.shield(
            store.update_message_status(progress_msg_id, "interrupted", expected="running")
        )
    except Exception:
        logger.exception("标记进度行 interrupted 失败 row=%s", progress_msg_id)
        # 锁住终态写入的那把锁通常几分钟后才释放；producer 已结束，
        # 交给后台重试把行移出 running，否则前端会一直转圈、新消息只能排队。
        schedule_interrupted_retry(store, progress_msg_id)


async def _handle_cancelled_generation(
    run, collector, runner, store, session_id, progress_msg_id, checkpoint,
) -> None:
    kind = _cancel_kind(run)
    for step in collector.tool_steps or []:
        if step.get("state") == "running":
            step["state"] = "cancelled"

    if kind == "replaced":
        # Do not clear the session-wide injected mirror here: a replacement run
        # may already have written new pending input for this same session.
        # Only touch the old run's row id. A session-wide cleanup could erase the
        # replacement run's newly-created placeholder.
        await _finish_checkpoint(checkpoint, "interrupted")
        if progress_msg_id and session_id:
            try:
                if checkpoint is not None:
                    # Keep crash/resume facts, but never present this as stopped.
                    await asyncio.shield(store.update_message_status(progress_msg_id, "interrupted"))
                else:
                    await asyncio.shield(store.delete_message_by_id(progress_msg_id))
            except Exception:
                logger.exception("清理被替换运行的进度行失败 row=%s", progress_msg_id)
                await _mark_row_interrupted(store, progress_msg_id)
        return

    if kind == "watchdog":
        await _clear_pending_injected(store, session_id)
        msg_id = progress_msg_id
        if session_id:
            err_msg = _collector_message(
                collector, runner, content=collector.full, status="interrupted",
                error=_WATCHDOG_CANCEL_ERROR,
            )
            try:
                msg_id = await asyncio.shield(
                    _persist_collector_message(store, session_id, progress_msg_id, err_msg)
                )
                await asyncio.shield(store.touch(session_id, mark_read=bool(run.subscribers)))
            except Exception:
                logger.exception("保存 watchdog 中断消息失败 session=%s", session_id)
                await _mark_row_interrupted(store, progress_msg_id)
        await _finish_checkpoint(checkpoint, "interrupted")
        err_evt = {"error": _WATCHDOG_CANCEL_ERROR, "usage": collector.usage_dict}
        if msg_id:
            err_evt["message_id"] = msg_id
        run.emit(err_evt)
        run.emit({"done": True, "usage": collector.usage_dict, "message_id": msg_id})
        return

    # User stop (including legacy stop_requested=True without cancel_reason).
    await _clear_pending_injected(store, session_id)
    stopped_content = (collector.full or "") + "\n\n_（已停止）_"
    msg_id = progress_msg_id
    if session_id and (progress_msg_id or collector.full or collector.thought):
        stopped_msg = _collector_message(
            collector, runner, content=stopped_content, status="stopped",
        )
        try:
            msg_id = await asyncio.shield(
                _persist_collector_message(store, session_id, progress_msg_id, stopped_msg)
            )
            await asyncio.shield(store.touch(session_id, mark_read=bool(run.subscribers)))
        except Exception:
            logger.exception("保存已停止生成的部分内容失败 session=%s", session_id)
            await _mark_row_interrupted(store, progress_msg_id)
    await _finish_checkpoint(checkpoint, "stopped")
    stopped_evt = {"stopped": True, "usage": collector.usage_dict, "message_id": msg_id}
    if session_id:
        stopped_title = None
        # 早标题已成功产出时标题已实时推给前端，停止时不再重算也不重复携带，
        # 避免把用户在生成期间的手动改名回退成早标题。
        if not _early_title_succeeded(run):
            _cancel_early_title(run)
            try:
                stopped_title = await _maybe_regen_title(session_id)
            except Exception:
                logger.debug("停止后生成标题失败 session=%s", session_id, exc_info=True)
        if stopped_title:
            stopped_evt["title"] = stopped_title
    run.emit(stopped_evt)


def _early_title_succeeded(run) -> bool:
    """早标题任务是否已正常完成（含「判定无需改标题」）；未完成/被取消/失败返回 False。"""
    task = getattr(run, "title_task", None)
    if task is None or not task.done() or task.cancelled():
        return False
    try:
        ok, _title = task.result()
        return bool(ok)
    except Exception:
        return False


def _cancel_early_title(run) -> None:
    """取消尚未完成的早标题任务，避免与收尾阶段的标题写入并发。"""
    task = getattr(run, "title_task", None)
    if task is not None and not task.done():
        task.cancel()


async def _await_early_title(run) -> tuple[bool, str | None]:
    """等待早标题任务完成，返回 (ok, title)。

    ok=False 表示未启动/失败/被取消，收尾需要回退重试；ok=True 且 title=None
    表示已正常判定不改标题（例如 decide 期间检测到用户改名），收尾不应再重算，
    否则第 1 轮 decide_title 不看 current_title 会把用户改名覆盖掉。
    """
    task = getattr(run, "title_task", None)
    if task is None:
        return False, None
    try:
        # shield：外层收尾被取消时不连带取消早任务，便于区分「早任务被取消」。
        return await asyncio.shield(task)
    except asyncio.CancelledError:
        if task.cancelled():
            return False, None
        raise
    except Exception:
        logger.debug("早标题任务失败 session=%s", getattr(run, "session_id", ""), exc_info=True)
        return False, None


async def _eager_title(run, session_id: str) -> tuple[bool, str | None]:
    """首条 query 发出后立即生成智能标题，不等整轮生成结束。

    直接调用 tasks 模块的函数（而非 producer_native 顶层导入名）：producers 门面会
    把导入名重绑定到 producers 命名空间，测试通过 patch producers._maybe_regen_title
    控制收尾行为；早标题走 tasks 本体，避免被收尾 patch 意外拦住/重复。

    返回 (ok, title)：ok=False 表示失败，收尾可回退重试；ok=True 表示已正常判定。
    """
    from . import tasks as _tasks

    try:
        title = await _tasks._maybe_regen_title(session_id)
    except asyncio.CancelledError:
        raise
    except Exception:
        logger.debug("早标题生成失败 session=%s", session_id, exc_info=True)
        return False, None
    if title and not getattr(run, "done", False):
        try:
            run.emit({"title": title})
        except Exception:
            logger.debug("早标题 emit 失败 session=%s", session_id, exc_info=True)
    return True, title


def _consume_task_error(task: asyncio.Task) -> None:
    """done callback：消费异常，避免未检索异常告警。"""
    if not task.cancelled():
        task.exception()


async def _clear_pending_injected(store, session_id) -> None:
    if not session_id:
        return
    try:
        await retry_on_db_locked(store.save_pending_injected, session_id, [])
    except Exception:
        logger.debug("清空补充信息镜像失败 session=%s", session_id, exc_info=True)


async def _handle_generation_error(
    run, collector, runner, agent, store, session_id, progress_msg_id, checkpoint, exc,
) -> None:
    await _clear_pending_injected(store, session_id)
    await _finish_checkpoint(checkpoint, "interrupted")
    logger.error(
        "Generation failed session=%s", session_id,
        exc_info=(type(exc), exc, exc.__traceback__),
    )
    try:
        err_text = _friendly_error(exc, agent)
    except Exception:
        err_text = str(exc)[:300]
    if isinstance(exc, asyncio.CancelledError) and not err_text:
        err_text = "回复收尾被取消，尚未保存成功。请重发这条消息重试。"
    msg_id = progress_msg_id
    if session_id:
        err_msg = _collector_message(
            collector, runner, content=collector.full, status="interrupted", error=err_text or None,
        )
        try:
            msg_id = await asyncio.shield(
                _persist_collector_message(store, session_id, progress_msg_id, err_msg)
            )
            await asyncio.shield(store.touch(session_id, mark_read=bool(run.subscribers)))
        except Exception:
            logger.exception("保存错误消息失败 session=%s", session_id)
            await _mark_row_interrupted(store, progress_msg_id)
    if err_text:
        err_evt = {"error": err_text, "message_id": msg_id}
        run.emit(err_evt)
    run.emit({"done": True, "usage": collector.usage_dict, "message_id": msg_id})


async def _finalize_generation(
    run, agent, collector, runner, store, session_id, progress_msg_id, checkpoint,
    user_id, mode, state, incomplete: dict | None = None,
) -> None:
    """Persist the final reply, then run fallible cleanup without downgrading it.

    ``incomplete`` 非空表示「承诺动作却未执行、补偿一次仍如此」：正文照常保存，
    消息状态落 ``incomplete``（区别于 completed/stopped/interrupted），done 事件
    带 ``incomplete=True``，前端显示「未完成 + 继续执行」。
    """
    usage_dict = collector.usage_dict
    warnings: list[str] = []
    await _clear_pending_injected(store, session_id)
    incomplete_error = (incomplete or {}).get("message") or ""

    def warn(stage: str, exc: Exception) -> None:
        logger.warning("最终回复已保存，%s失败 session=%s", stage, session_id, exc_info=True)
        warnings.append(f"{stage}失败")

    collector.flush_pending_injected()
    final_cards = list(collector.cards or [])
    try:
        from ethan.core.services.file_jail import scan_file_cards_in_text

        existing_paths = {c.get("path") for c in final_cards if c.get("type") == "file"}
        fallback_cards = scan_file_cards_in_text(collector.full or "", existing_paths)
        if fallback_cards:
            final_cards.extend(fallback_cards)
            logger.info("正文兜底补文件卡片 %d 张 session=%s", len(fallback_cards), session_id)
            try:
                run.emit({"cards": fallback_cards})
            except Exception:
                logger.debug("兜底文件卡片 emit 失败 session=%s", session_id, exc_info=True)
    except Exception:
        logger.exception("正文兜底扫描文件卡片失败 session=%s", session_id)

    msg_id = progress_msg_id
    # 纯空白（如 "\n\n"）不是有效最终回复：它曾经被当成正文落成 status=completed，
    # 前端看到的就是「空回复」。只有可见字符（或 thinking 占位）才算有内容落库。
    visible_content = bool((collector.full or "").strip())
    if session_id and (visible_content or collector.thought):
        final_status = "incomplete" if incomplete else "completed"
        asst_msg = _collector_message(
            collector, runner, content=collector.full, status=final_status,
            error=incomplete_error or None, cards=final_cards or None,
        )
        save = asyncio.ensure_future(_persist_collector_message(
            store, session_id, progress_msg_id, asst_msg,
        ))
        try:
            msg_id = await asyncio.shield(save)
        except asyncio.CancelledError:
            # A cancellation can arrive after SQLite committed but before the
            # await returned. Let the shielded write finish, then report the
            # durable outcome instead of overwriting a completed reply.
            try:
                msg_id = await save
            except Exception as exc:
                logger.exception("最终回复落库失败 session=%s row=%s", session_id, progress_msg_id)
                raise RuntimeError("回复已生成，但写数据库时保存失败。请重发这条消息重试。") from exc
            state.update(saved=True, msg_id=msg_id, row_terminal=True)
            raise
        except Exception as exc:
            logger.exception("最终回复落库失败（重试耗尽）session=%s row=%s", session_id, progress_msg_id)
            detail = "一直被锁，" if "locked" in str(exc).lower() or "busy" in str(exc).lower() else ""
            raise RuntimeError(f"回复已生成，但写数据库时{detail}保存失败。请重发这条消息重试。") from exc
        state.update(saved=True, msg_id=msg_id, row_terminal=True)
        try:
            if agent._skills and agent.last_matched_skills:
                for name in agent.last_matched_skills:
                    asyncio.create_task(asyncio.to_thread(agent._skills.record_hit, name))
            real_model = getattr(runner, "real_model", runner.model)
            asyncio.create_task(_maybe_consolidate(session_id, real_model, user_id, mode=mode))
            asyncio.create_task(_maybe_generate_skill(session_id, real_model, user_id))
        except Exception as exc:
            warn("后台任务调度", exc)
        try:
            await retry_on_db_locked(store.touch, session_id, mark_read=bool(run.subscribers))
        except Exception as exc:
            warn("会话时间戳更新", exc)
    else:
        # No final content means the placeholder itself is the completed result.
        # Mark it durable BEFORE declaring saved, otherwise cancellation between
        # these awaits would leave the empty placeholder permanently running.
        if progress_msg_id:
            complete = asyncio.ensure_future(
                store.update_message_status(progress_msg_id, "completed", expected="running")
            )
            try:
                await asyncio.shield(complete)
            except asyncio.CancelledError:
                await complete
                state.update(saved=True, msg_id=progress_msg_id, row_terminal=True)
                raise
        state.update(saved=True, msg_id=progress_msg_id, row_terminal=True)

    if checkpoint is not None:
        try:
            terminal_status = "incomplete" if incomplete else "completed"
            if not state["row_terminal"]:
                await asyncio.shield(
                    store.update_message_status(progress_msg_id, terminal_status, expected="running")
                )
                state["row_terminal"] = True
            await asyncio.shield(checkpoint({
                "kind": terminal_status, "phase": terminal_status,
                "messages": collector.wire_transcript,
            }))
        except Exception as exc:
            warn("检查点写入", exc)

    # Get笔记 polling is post-save work: failures must never downgrade the reply.
    try:
        from ethan.core.services.background_polling import extract_task_id, poll_getnote_task

        task_id = extract_task_id(collector.full or "")
        if task_id:
            bg_store = await get_session_store()
            run.emit({"background_polling": True, "polling_message": "\U0001f4e1 Get笔记正在提取视频内容，请稍候..."})

            async def _on_progress(status, note_id):
                if status in ("processing", "pending"):
                    run.emit({"background_polling": True, "polling_message": "\u23f3 仍在提取中..."})

            result = await poll_getnote_task(task_id, on_progress=_on_progress)
            if result and result.get("content"):
                note_content = result["content"]
                note_title = result.get("title", "")
                header = "\U0001f4dd Get笔记提取完成" + (f"：{note_title}" if note_title else "")
                bg_msg = f"{header}\n\n{note_content}"
                run.emit({"new_message": True, "content": bg_msg})
                await bg_store.save_message(session_id, Message(role="assistant", content=bg_msg))
                await bg_store.touch(session_id, mark_read=bool(run.subscribers))
            elif result and result.get("detail_failed"):
                detail_msg = (
                    f"✅ Get笔记任务已完成（note_id: {result.get('note_id', '?')}, "
                    f"task_id: {result.get('task_id', '?')}），但内容拉取失败，请用「查一下笔记」重试。"
                )
                run.emit({"new_message": True, "content": detail_msg})
                await bg_store.save_message(session_id, Message(role="assistant", content=detail_msg))
                await bg_store.touch(session_id, mark_read=bool(run.subscribers))
            else:
                timeout_msg = "\u23f3 Get笔记提取超时，请稍后用「查一下笔记」重试。"
                run.emit({"new_message": True, "content": timeout_msg})
                await bg_store.save_message(session_id, Message(role="assistant", content=timeout_msg))
                await bg_store.touch(session_id, mark_read=bool(run.subscribers))
    except Exception as exc:
        warn("后台轮询", exc)

    # 早标题任务已正常完成（含判定无需改标题）时不再重算也不把早标题塞进 done：
    # 标题已实时推过，且用户在生成期间可能已手动改名，再带旧标题会让 UI 回退。
    # 仅早任务未启动/失败/被取消时，才回退到原收尾生成并把新标题带进 done。
    early_ok, _early_title = await _await_early_title(run)
    new_title = None
    if not early_ok:
        try:
            new_title = await _maybe_regen_title(session_id)
        except Exception as exc:
            warn("标题生成", exc)
    try:
        await _close_browser_sessions(session_id, run=run)
    except Exception as exc:
        warn("浏览器清理", exc)

    done_evt = {
        "done": True,
        "usage": usage_dict,
        "ttfb_ms": collector.ttfb_ms,
        "total_ms": collector.total_ms,
        "message_id": msg_id,
        "model": runner.model,
    }
    if incomplete:
        # 终态语义随 done 一起到达：前端定稿气泡时据此渲染「未完成」。
        done_evt["incomplete"] = True
        done_evt["reason_code"] = incomplete.get("reason_code") or "premature_action_promise_without_tool_call"
        done_evt["message"] = incomplete_error or _INCOMPLETE_DEFAULT_MESSAGE
    if new_title:
        done_evt["title"] = new_title
    if warnings:
        done_evt["warning"] = "；".join(warnings)
    ksid = getattr(runner, "kernel_session_id", "") or ""
    if ksid and getattr(runner, "kernel_kind", "ethan") != "ethan":
        done_evt["kernel_session_id"] = ksid
        done_evt["kernel_kind"] = runner.kernel_kind
        if session_id:
            try:
                await store.save_kernel_session(session_id, ksid, runner.kernel_kind)
            except Exception as exc:
                warn("内核会话信息保存", exc)
                done_evt["warning"] = "；".join(warnings)
    run.emit(done_evt)


async def _run_generation(
    run,
    agent,
    messages: list[Message],
    store: SessionStore,
    session_id: str | None,
    user_id: str = "",
    consent=None,
    mode: str = "",
    requested_model: str = "",
) -> None:
    """Producer：后台任务跑 Agent 生成，把事件 emit 进 run 缓冲并扇出给订阅者。

    与 HTTP 连接解耦——订阅者（SSE 响应）断开不会取消本任务，生成照常跑完并入库。
    所有原先 `yield` 的地方改为 `run.emit(...)`。
    """
    from ethan.core.ask_user import AskUserEvent
    from ethan.core.consent import ConsentEvent, set_consent_provider
    from ethan.core.stream_collector import StreamCollector
    from ethan.core.wait_for_user import WaitForUserEvent
    from ethan.providers.base import (
        IncompleteEvent,
        InjectEvent,
        SkillsMatchedEvent,
        ThinkingEvent,
        ToolEvent,
    )

    if session_id:
        agent.session_id = session_id
        from ethan.core.context import set_session_id
        set_session_id(session_id)
    # 关联 ChatRun 到 ToolExecutor：使外部可通过 run.cancel_tool(tool_call_id) 取消单个工具。
    agent._executor.current_run = run

    # 内核选择：默认 ethan（原生），行为与引入多内核前完全一致；配置了外部内核
    # （claude_code / codex / opencode）时本轮执行权交给对应 runtime。
    # runner 对 agent 是鸭子类型兼容的（有 stream_chat/.usage/.model），所以下面
    # 的消费逻辑一行都不用改。
    runner = agent
    try:
        from ethan.kernel.dispatch import build_runner

        runner = build_runner(
            agent,
            task_kind=_infer_task_kind(messages),
            working_dir=_kernel_working_dir(agent),
            channel=getattr(agent, "_channel", ""),
            user_id=user_id,
            mode=mode,
            requested_model=requested_model,
        )
        if runner.kernel_kind != "ethan":
            # 让前端知道本轮换了内核（真实模型由外部 CLI 决定，model 事件据实报内核名）
            run.emit({"kernel": runner.kernel_kind, "kernel_name": runner.kernel_name})
    except Exception:
        logger.debug("kernel 选择失败，回退原生内核", exc_info=True)
        runner = agent

    # consent provider 经 ContextVar 注入；本任务有独立 context，需在任务内设置。
    set_consent_provider(consent)
    # 「运行中补充信息」drainer 也经 ContextVar 注入：agent loop 每轮开头调它取走 inbox 内容。
    from ethan.core.context import SUPPLEMENT_RUN, set_inject_drainer

    set_inject_drainer(run.drain_injected)
    SUPPLEMENT_RUN.set(run if (getattr(runner, "kernel_kind", "ethan") == "ethan"
                               and getattr(agent, "_channel", "") in {"web", "desktop"}) else None)

    # 模型在回复一开始就已确定（agent 创建时即绑定 provider.model），尽早 emit 给前端，
    # 让气泡底部「开始时间」旁立即显示所用模型，而不是等到 done 事件才出现。
    # 前端会在收到该事件时把 model 写进当前 assistant 气泡并即时重渲染。
    try:
        run.emit({"model": runner.model})
    except Exception:
        logger.debug("emit model event failed session=%s", session_id, exc_info=True)

    # 恢复 DB 中遗留的未消费「补充信息」：正常结束/停止会在 finally 清空镜像，
    # 这里只会在进程崩溃/重启残留时读到非空，交给本轮 agent loop 消费，避免用户补充静默丢失。
    if session_id:
        try:
            leftover = await retry_on_db_locked(store.load_pending_injected, session_id)
            leftover = [item for item in leftover if isinstance(item, dict) and not (item.get("images") or item.get("image_run_id"))]
            if leftover:
                run.injected_messages.extend(leftover)
                logger.info("恢复 %d 条遗留补充信息进新 run session=%s", len(leftover), session_id)
        except asyncio.CancelledError:
            _finish_run(run)
            raise
        except Exception:
            logger.debug("恢复遗留补充信息失败 session=%s", session_id, exc_info=True)

    collector = StreamCollector().bind(runner)
    # 首条 query 发出后第一时间生成智能标题，不等整轮生成结束（前端收到 title 即更新侧栏）。
    if session_id:
        run.title_task = asyncio.create_task(_eager_title(run, session_id))
        run.title_task.add_done_callback(_consume_task_error)
    # 工具过程实时持久化：每条工具事件 emit 给前端的同时，也把步骤快照落库。
    # 这样即便后续 finalize 失败 / 进程崩溃 / 用户关页面，工具调用过程也留存，不会白干。
    # 落的是一条 role=assistant、content 为占位、tool_steps 为当前全部步骤的「进度消息」，
    # id 记在 progress_msg_id；每完成一个工具就 UPDATE 这条（覆盖式更新 tool_steps），
    # 流结束后把同一条更新为最终内容（content/usage/a2ui），避免「占位行 + 最终行」重复两条。
    progress_msg_id: int | None = None
    checkpoint = None
    previous_checkpoint_callback = getattr(agent, "_checkpoint_callback", None)
    if session_id and hasattr(store, "persist_run_checkpoint"):
        from ethan.core.run_checkpoint import RunCheckpointRecorder
        try:
            # The SQLite commit may succeed just before the producer is cancelled.
            # Keep the row-id task alive long enough to claim that exact row; the
            # outer BaseException handler then CASes it out of running instead of
            # leaving an orphaned placeholder that the watchdog cannot identify.
            save_progress = asyncio.ensure_future(store.save_message(
                session_id, Message(role="assistant", content="", status="running"),
            ))
            try:
                progress_msg_id = await asyncio.shield(save_progress)
            except asyncio.CancelledError:
                progress_msg_id = await save_progress
                run.progress_msg_id = progress_msg_id
                raise
            run.progress_msg_id = progress_msg_id
            checkpoint = RunCheckpointRecorder(store, session_id, progress_msg_id, messages)
            await checkpoint({"kind": "created"})
            agent._checkpoint_callback = checkpoint
        except BaseException:
            if progress_msg_id is not None:
                await _mark_row_interrupted(store, progress_msg_id)
            run.emit({"error": "无法保存运行检查点，已停止执行以避免丢失副作用状态。"})
            _finish_run(run)
            raise
    from ethan.providers.openai_compat import (
        set_retry_skip_event,
        set_retry_status_hook,
    )
    def _on_retry_status(msg: str | None) -> None:
        if msg:
            run.emit({"bg_polling": True, "polling_message": msg})
        else:
            run.emit({"bg_polling": False})
    _retry_hook_token = set_retry_status_hook(_on_retry_status)
    # 把本 run 的「立即重试」事件交给 provider 倒计时；端点 retry-now set 同一个对象。
    _retry_skip_token = set_retry_skip_event(getattr(run, "retry_skip_event", None))
    finalizing_state = {"saved": False, "row_terminal": False, "msg_id": progress_msg_id}
    # 提前收尾（承诺动作却不执行、补偿一次仍如此）：流正常结束，但终态落
    # incomplete 并下发专用事件，不能走 completed 的正常定稿。
    incomplete_outcome: dict | None = None
    emitted_model = runner.model
    try:
        async for item in runner.stream_chat(messages):
            # The stream is serial: once the next item arrives the previous
            # interaction has resolved/timed out, so only the current wait
            # should protect this run from watchdog diagnosis.
            run.interaction_ids.clear()
            # 路由选定后实际生效的模型可能不是开头的那个（fast 档切 lite、回退、超时
            # fallback）。首次发现变化时补发一次 model 事件，让气泡尽早显示真模型；
            # done 事件也会带最新值，前端 done 分支同样会更新。
            if runner.model != emitted_model:
                emitted_model = runner.model
                run.emit({"model": emitted_model})
            if isinstance(item, ConsentEvent):
                run.interaction_ids.add(item.request_id)
                evt = {
                    "consent_request": True,
                    "request_id": item.request_id,
                    "tool": item.tool,
                    "description": item.description,
                    "detail": item.detail,
                    "always": item.always,
                }
                run.emit(evt)
                # 同步广播给所有连接的浏览器扩展，让扩展发系统通知兜底，
                # 避免用户只开着浏览器没看聊天页面时错过授权。
                try:
                    from ethan.browser.hub import get_hub

                    hub = get_hub()
                    if hub.connected:
                        await hub.broadcast_notification(
                            "notify:consent_request",
                            {
                                "request_id": item.request_id,
                                "session_id": session_id or "",
                                "tool": item.tool,
                                "description": item.description,
                                "detail": item.detail,
                                "always": bool(item.always),
                                "server_url": "",  # 扩展侧自己从 storage 取 serverUrl 再转 http
                            },
                        )
                except Exception:
                    logger.exception("向浏览器扩展广播 consent 通知失败")
            elif isinstance(item, AskUserEvent):
                run.interaction_ids.add(item.request_id)
                run.emit(
                    {
                        "ask_user_request": True,
                        "request_id": item.request_id,
                        "question": item.question,
                        "options": item.options,
                        "default": item.default,
                        "timeout": item.timeout,
                    }
                )
            elif isinstance(item, WaitForUserEvent):
                run.interaction_ids.add(item.request_id)
                run.emit(
                    {
                        "wait_for_user_request": True,
                        "request_id": item.request_id,
                        "prompt": item.prompt,
                        "input_type": item.input_type,
                        "placeholder": item.placeholder,
                        "confirm_label": item.confirm_label,
                        "cancel_label": item.cancel_label,
                        "timeout": item.timeout,
                    }
                )
            elif isinstance(item, IncompleteEvent):
                # 去内容化的未完成标记：不进 collector 正文，只记录终态意图。
                incomplete_outcome = {
                    "reason_code": item.reason_code,
                    "message": item.message,
                    "finish_reason": item.finish_reason,
                }
                run.emit({
                    "incomplete": True,
                    "reason_code": item.reason_code,
                    "message": item.message,
                    "finish_reason": item.finish_reason,
                })
            elif isinstance(item, SkillsMatchedEvent):
                collector.feed(item)
                run.emit({"skills_matched": item.skills})
            elif isinstance(item, ThinkingEvent):
                collector.feed(item)
                run.emit({"thinking": True})
            elif isinstance(item, InjectEvent):
                collector.feed(item)
                if item.ids:
                    run.emit_transient({"injected": [], "injected_ids": item.ids})
                if item.messages or not item.ids:
                    run.emit({"injected": item.messages})
                # 已被模型消费：同步 DB 镜像（run.injected_messages 此刻为消费后剩余，
                # 通常是空；消费期间新注入的会保留）。
                if session_id:
                    try:
                        await retry_on_db_locked(
                            store.save_pending_injected, session_id, run.durable_pending_injected()
                        )
                    except Exception:
                        logger.debug("同步补充信息消费失败 session=%s", session_id, exc_info=True)
            elif isinstance(item, ToolEvent):
                recorded = collector.record_tool_event(item)
                if item.tool_name == "progress_note" and not recorded:
                    continue  # Replayed, unpaired, or ambiguous progress event.
                if item.state == "start":
                    step = recorded or {}
                    run.emit(
                        {
                            "tool": item.tool_name,
                            "args": item.args_summary,
                            "state": "start",
                            "id": item.tool_call_id,
                            **({"progress_call_id": step["progress_call_id"]} if "progress_call_id" in step else {}),
                            "intent": item.intent or "",
                            "entity_type": item.entity_type or "",
                            "entity_id": item.entity_id or "",
                            "injected": step.get("injected", []),
                            "gen_ms": item.gen_ms,
                        }
                    )
                else:
                    # 按 tool_call_id 找对应 step 取时长：tool_steps[-1] 在同名工具
                    # 并发乱序完成时会把别人的 duration 带给错误的工具。
                    step = recorded or next(
                        (s for s in reversed(collector.tool_steps) if s.get("id") == item.tool_call_id),
                        collector.tool_steps[-1] if collector.tool_steps else {},
                    )
                    evt = {
                        "tool": item.tool_name,
                        "args": item.args_summary,
                        "state": item.state,
                        "id": item.tool_call_id,
                        "duration_ms": step.get("duration_ms"),
                        "gen_ms": step.get("gen_ms"),
                        # 完成时刻（epoch 秒）：前端在耗时后面显示「完成于 hh:mm」。
                        # 老事件没带 ended_at，用「当前时间 - 耗时」兜底，保证实时流也能显示。
                        "ended_at": step.get("ended_at")
                        or (time.time() - (step.get("duration_ms") or 0) / 1000),
                        "result_preview": item.result_preview or "",
                        "result_detail": item.result_detail or "",
                        "sub_steps": item.sub_steps or [],
                        "entity_type": item.entity_type or "",
                        "entity_id": item.entity_id or "",
                    }
                    if item.tool_name == "progress_note" and recorded:
                        for field in ("progress_call_id", "public_progress"):
                            if field in recorded:
                                evt[field] = recorded[field]
                    if item.ui:
                        evt["ui"] = item.ui
                    if item.mcp_app:
                        evt["mcp_app"] = item.mcp_app
                    if item.cards:
                        evt["cards"] = item.cards
                    if item.cards_meta:
                        evt["cards_meta"] = item.cards_meta
                    run.emit(evt)
                # 工具事件（start/done/error）后实时落库进度：把当前全部 tool_steps
                # 写到这条进度消息上。首次创建，后续 UPDATE 同一条（progress_msg_id 复用）。
                if session_id:
                    try:
                        progress_msg_id = await _save_progress(
                            store,
                            session_id,
                            progress_msg_id,
                            collector.tool_steps or [],
                            collector.a2ui or None,
                            collector.mcp_apps or None,
                            collector.cards or None,
                        )
                        run.progress_msg_id = progress_msg_id
                    except Exception:
                        logger.exception("实时保存工具进度失败 session=%s", session_id)
            else:
                collector.feed(item)
                run.emit({"content": item})
    except asyncio.CancelledError:
        try:
            if consent is not None:
                consent.cancel_all()
            await asyncio.shield(_handle_cancelled_generation(
                run, collector, runner, store, session_id, progress_msg_id, checkpoint,
            ))
        finally:
            _finish_run(run)
        raise
    except Exception as exc:
        try:
            await asyncio.shield(_handle_generation_error(
                run, collector, runner, agent, store, session_id, progress_msg_id, checkpoint, exc,
            ))
        finally:
            _finish_run(run)
        return
    finally:
        agent._checkpoint_callback = previous_checkpoint_callback
        from ethan.providers.openai_compat import (
            reset_retry_skip_event,
            reset_retry_status_hook,
        )
        reset_retry_status_hook(_retry_hook_token)
        reset_retry_skip_event(_retry_skip_token)
        # 流结束（正常/异常）时取消未决授权 Future，避免泄漏
        if consent is not None:
            consent.cancel_all()
        # ask_user / wait_for_user 的 Provider 在 agent loop 内局部创建，
        # producer 结束（stop/替换/异常）时按本 run 记录的 request_id 精确清理，
        # 避免未决 Future 泄漏到超时；不做全量清理，防止误杀其他并发 run 的等待。
        from ethan.core.ask_user import _REGISTRY as _ASK_REGISTRY
        from ethan.core.wait_for_user import _REGISTRY as _WFU_REGISTRY

        for req_id in run.interaction_ids:
            for registry in (_ASK_REGISTRY, _WFU_REGISTRY):
                provider = registry.get(req_id)
                if provider is not None:
                    provider.cancel(req_id)
        run.interaction_ids.clear()
    # No await may separate stream exhaustion from finalizing=True: a stop or
    # replacement arriving here must still persist an interrupted final reply.
    # Pending-injected cleanup runs inside the protected handlers below.

    # Everything after stream exhaustion is finalization: protect the saved
    # reply from title/browser/polling failures and from late watchdog cancels.
    finalizing_state = {"saved": False, "row_terminal": False, "msg_id": progress_msg_id}
    run.finalizing = True
    run.set_supplement_recipient(None)
    try:
        await _finalize_generation(
            run, agent, collector, runner, store, session_id, progress_msg_id,
            checkpoint, user_id, mode, finalizing_state, incomplete=incomplete_outcome,
        )
    except asyncio.CancelledError:
        if finalizing_state["saved"]:
            # The final reply is durable. A late cancellation can only skip
            # optional cleanup/done, never rewrite that completed row.
            logger.warning("已保存回复的收尾被取消 session=%s", session_id)
            run.emit({
                "done": True, "message_id": finalizing_state["msg_id"],
                "usage": collector.usage_dict, "model": runner.model,
                "warning": "回复已保存，收尾被中止",
            })
        else:
            await asyncio.shield(_handle_generation_error(
                run, collector, runner, agent, store, session_id, progress_msg_id,
                checkpoint, asyncio.CancelledError(),
            ))
        raise
    except Exception as exc:
        if finalizing_state["saved"]:
            logger.warning("已保存回复的可选收尾失败 session=%s", session_id, exc_info=True)
            if not finalizing_state["row_terminal"] and progress_msg_id:
                await _mark_row_interrupted(store, progress_msg_id)
            run.emit({
                "done": True, "usage": collector.usage_dict,
                "message_id": finalizing_state["msg_id"],
                "warning": f"收尾失败：{str(exc)[:200]}",
            })
        else:
            await asyncio.shield(_handle_generation_error(
                run, collector, runner, agent, store, session_id, progress_msg_id,
                checkpoint, exc,
            ))
    finally:
        run.finalizing = False
        _finish_run(run)
