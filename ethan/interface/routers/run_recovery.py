"""Authenticated durable recovery controls; dispatch is independent of HTTP clients."""
from __future__ import annotations

import asyncio
import logging

from fastapi import APIRouter, Body, Depends, HTTPException, Request

from ethan.core.run_recovery import get_recovery_queue, is_confirmable_reason

from .deps import verify_token
from .resume import ResumeConfirmation, prepare_resume

router = APIRouter()
logger = logging.getLogger(__name__)
_tasks: dict[tuple[str, int], asyncio.Task] = {}


def public_run(row):
    data = {k: v for k, v in row.items() if k != "lease_token"}
    # Only unknown inflight side effects may be cleared by an explicit
    # confirmation; new goals, stops, missing checkpoints and unsupported
    # channels stay non-confirmable and need the user to reconcile/cancel.
    data["confirmable"] = (row.get("status") == "needs_confirmation"
                           and is_confirmable_reason(row.get("last_error")))
    return data


async def execute_recovery(row, request, user_id):
    """Worker reuse: row MUST be an owner-scoped, successful queue claim."""
    from ethan.core.context import ETHAN_USER_ID
    token = ETHAN_USER_ID.set(user_id)
    queue = await get_recovery_queue(user_id)
    try:
        current = await queue.get(row["message_id"])
        if not current or current["status"] != "recovering" or current["lease_token"] != row["lease_token"]:
            return
        response = await prepare_resume(row["session_id"], row["message_id"], request,
                                        user_id, claim=row)
        if hasattr(response, "body_iterator"):
            async for _ in response.body_iterator:
                pass
    except asyncio.CancelledError:
        await asyncio.shield(queue.finish(row["message_id"], row["lease_token"], "needs_confirmation", "恢复任务被中断，执行结果未知，请核查"))
        raise
    except Exception as exc:
        logger.exception("Recovery dispatch failed for message %s", row["message_id"])
        await queue.retry(row["message_id"], row["lease_token"], str(exc))
    finally:
        ETHAN_USER_ID.reset(token)


@router.get("/runs/recovery")
async def list_recovery(session_id: str | None = None, ui: bool = False, user_id: str = Depends(verify_token)):
    queue = await get_recovery_queue(user_id)
    # ui=1（前端横幅）：过滤用户已持久关闭、以及超过反馈窗口的陈旧终态行。
    # 默认 ui=false：独立恢复器走同一个接口取全部 waiting/failed 行，不能被过滤。
    return {"runs": [public_run(row) for row in await queue.list(session_id, ui_only=ui)]}


@router.post("/runs/recovery/{message_id}/dismiss")
async def dismiss_recovery(message_id: int, user_id: str = Depends(verify_token)):
    """持久关闭横幅提示（不取消后台恢复）。刷新/切会话/轮询都不再出现。"""
    queue = await get_recovery_queue(user_id)
    row = await queue.dismiss(message_id)
    if row is None:
        raise HTTPException(404, "Recovery run not found")
    return {"run": public_run(row)}


@router.post("/runs/recovery/{message_id}/resume", status_code=202)
async def resume_recovery(message_id: int, request: Request,
                          body: ResumeConfirmation | None = Body(None),
                          user_id: str = Depends(verify_token)):
    queue = await get_recovery_queue(user_id)
    row = await queue.get(message_id)
    if row is None:
        raise HTTPException(404, "Recovery run not found")
    if row["status"] == "recovering":
        # POST must reconcile expired leases just like GET, not return stale 202 forever.
        await queue.claim(message_id)
        row = await queue.get(message_id)
    if row["status"] in {"completed", "cancelled", "recovering"}:
        return {"run": public_run(row)}
    row = await queue.claim(message_id, confirmed=bool(body and body.confirmed))
    if row is None:
        current = await queue.get(message_id)
        if current and current["status"] in {"recovering", "completed", "cancelled"}:
            return {"run": public_run(current)}
        raise HTTPException(409, (current or {}).get("last_error") or "恢复需要确认或尚未到重试时间")
    key = (user_id, message_id)
    task = asyncio.create_task(execute_recovery(row, request, user_id))
    _tasks[key] = task
    task.add_done_callback(lambda finished: _tasks.pop(key, None) if _tasks.get(key) is finished else None)
    return {"run": public_run(row)}


@router.post("/runs/recovery/{message_id}/cancel")
async def cancel_recovery(message_id: int, user_id: str = Depends(verify_token)):
    queue = await get_recovery_queue(user_id)
    previous = await queue.get(message_id)
    row = await queue.cancel(message_id)
    if row is None:
        raise HTTPException(404, "Recovery run not found")
    # Cancel ONLY this owner's run; global RunManager session collisions cannot cross users.
    task = _tasks.get((user_id, message_id))
    from ethan.core.run_manager import RunManager
    run = RunManager.instance().get(row["session_id"])
    if previous and previous["status"] == "recovering" and run and run.user_id == user_id and not run.done:
        RunManager.instance().stop(row["session_id"], user_id=user_id)
    if task:
        task.cancel()
    return {"run": public_run(row)}


async def stop_recovery_tasks():
    tasks = list(_tasks.values())
    for task in tasks:
        task.cancel()
    if tasks:
        await asyncio.gather(*tasks, return_exceptions=True)
