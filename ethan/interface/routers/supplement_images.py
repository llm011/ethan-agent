"""Bounded, authenticated image supplements for an explicitly selected active run."""
from __future__ import annotations

import asyncio
import hashlib
import json
import re
from uuid import uuid4

from fastapi import APIRouter, Depends, HTTPException, Request, Response

from ethan.core.run_manager import RunManager
from ethan.core.supplement_images import MAX_BODY, MAX_BYTES, MAX_IMAGES, validate_images

from .deps import verify_token

router = APIRouter()


def _active_image_run(session_id: str, run_id: str, user_id: str, *, require_capability=True):
    run = RunManager.instance().get(session_id, user_id=user_id)
    if (run is None or run.run_id != run_id or run.done or run.finalizing
            or run.cancel_reason is not None or (require_capability and not run.supplement_capability)):
        raise HTTPException(409, "当前任务不能接收补充图片，请确认后重新选择")
    return run


async def _read_body(request: Request) -> tuple[dict, bytes]:
    data = bytearray()
    async for chunk in request.stream():
        if len(data) + len(chunk) > MAX_BODY:
            raise HTTPException(413, "补充图片请求过大")
        data.extend(chunk)
    try:
        payload = json.loads(data)
    except (ValueError, RecursionError):
        raise HTTPException(400, "无效的补充图片请求") from None
    if not isinstance(payload, dict) or not isinstance(payload.get("content", ""), str):
        raise HTTPException(400, "无效的补充图片请求")
    return payload, hashlib.sha256(data).digest()


@router.post("/chat/{session_id}/runs/{run_id}/inject-images")
async def inject_images(session_id: str, run_id: str, request: Request, user_id: str = Depends(verify_token)):
    run = _active_image_run(session_id, run_id, user_id, require_capability=False)
    submission = request.headers.get("X-Supplement-Submission", "")
    if not re.fullmatch(r"[A-Za-z0-9:_-]{12,96}", submission):
        raise HTTPException(400, "缺少有效的补充提交标识")
    capability = request.headers.get("X-Supplement-Capability", "")
    if run.validating_supplement_images:
        raise HTTPException(429, "已有补充图片正在处理；先前提交状态可能未知")
    run.validating_supplement_images = True
    try:
        payload, body_digest = await _read_body(request)
        if _active_image_run(session_id, run_id, user_id, require_capability=False) is not run:
            raise HTTPException(409, "当前任务已改变")
        digest = hashlib.sha256(capability.encode() + body_digest).digest()
        receipt = run.supplement_submissions.get(submission)
        if receipt is not None:
            if receipt[0] != digest:
                raise HTTPException(409, "提交标识已用于其他内容")
            return {"ok": True, "queued": True, "id": receipt[1]}
        if not capability or capability != run.supplement_capability:
            raise HTTPException(409, "模型已改变，请重新选择图片")
        if len(run.supplement_submissions) >= 64:
            raise HTTPException(429, "当前任务已达到补充次数上限")
        try:
            assets = await asyncio.to_thread(validate_images, payload.get("images"))
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from None
        # Validation/read awaits may race with stop, replacement, finalization or a user switch.
        if (_active_image_run(session_id, run_id, user_id) is not run
                or run.supplement_capability != capability):
            raise HTTPException(409, "当前任务已改变")
        total = sum(len(asset.raw) for asset in assets)
        if run.supplement_image_count + len(assets) > MAX_IMAGES or run.supplement_image_bytes + total > MAX_BYTES:
            raise HTTPException(400, "当前任务已达到补充图片上限（4 张、10 MiB）")
        inj_id = f"inj_{uuid4().hex}"
        content = payload.get("content", "").strip()
        run.supplement_image_count += len(assets)
        run.supplement_image_bytes += total
        run.supplement_image_assets[inj_id] = assets
        run.inject({"id": inj_id, "content": content, "image_count": len(assets), "image_run_id": run_id})
        run.supplement_submissions[submission] = (digest, inj_id)
        run.emit_transient({"injected_added": {"id": inj_id, "content": "", "image_count": len(assets), "image_run_id": run_id}})
        return {"ok": True, "queued": True, "id": inj_id}
    finally:
        run.validating_supplement_images = False


@router.get("/chat/{session_id}/runs/{run_id}/inject-images/{inj_id}/{index}")
async def get_injected_image(session_id: str, run_id: str, inj_id: str, index: int, user_id: str = Depends(verify_token)):
    assets = _active_image_run(session_id, run_id, user_id).supplement_image_assets.get(inj_id, [])
    if not 0 <= index < len(assets):
        raise HTTPException(404, "图片不存在或已消费")
    asset = assets[index]
    return Response(asset.raw, media_type=asset.media_type, headers={
        "Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff",
    })


@router.delete("/chat/{session_id}/runs/{run_id}/inject-images/{inj_id}")
async def delete_injected_image(session_id: str, run_id: str, inj_id: str, user_id: str = Depends(verify_token)):
    run = _active_image_run(session_id, run_id, user_id)
    if inj_id not in run.supplement_image_assets or not run.remove_injected(inj_id):
        raise HTTPException(404, "图片不存在或已消费")
    run.emit_transient({"injected_removed": inj_id})
    return {"ok": True}
