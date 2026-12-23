"""`POST /v1/task-review` —— 只读、无工具、无状态的 task review 推理入口（V1）。

鉴权与隔离（这是这个模块最重要的部分）：

- 专用 key 放在 ``network.task_review_keys``，每把绑定 ``scope=work|life``，
  只存 SHA-256 摘要（或一个 ``secret_ref`` 引用），不存明文。
- 这些 key **不**注册进 ``network.api_keys``，也不进 UserStore：它们访问
  /v1/chat/completions、会话、配置和其它 API 一律 401（通用鉴权不认识它们）；
  反过来，通用 key（api_keys / web token）也不能进这个入口（这里只认
  task_review_keys）。
- 吊销 = 从配置里删掉那一条（或 ``enabled: false``），立即生效。

请求上限（bytes / 条数 / 并发 / 超时）一律「超限明确报错」，不静默截断。
"""
from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import logging
import os
import uuid
from typing import Any

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from ethan.core import task_review as tr
from ethan.core.config import get_config

logger = logging.getLogger(__name__)

router = APIRouter()

# scope 对应「授权标签」：任务必须带这个标签，证据 scope 必须等于它。
_SCOPE_TAG = {"work": "work", "life": "life"}


def _resolve_secret_ref(ref: str) -> str:
    """解析 ``secret_ref``：环境变量优先，其次 ~/.ethan/.secrets（load_secret_env）。"""
    name = (ref or "").strip()
    if not name:
        return ""
    value = os.environ.get(name, "")
    if value:
        return value
    try:
        from ethan.core.services.secrets_store import load_secret_env

        return load_secret_env().get(name, "") or ""
    except Exception:
        return ""


def _key_matches(key: str, entry: Any) -> bool:
    """常量时间比较：摘要直接比；secret_ref 解析出明文后比摘要。"""
    digest = (getattr(entry, "sha256", "") or "").strip().lower()
    if digest:
        actual = hashlib.sha256(key.encode("utf-8")).hexdigest()
        return hmac.compare_digest(actual, digest)
    ref = (getattr(entry, "secret_ref", "") or "").strip()
    if ref:
        expected = _resolve_secret_ref(ref)
        if expected:
            return hmac.compare_digest(key, expected)
    return False


def resolve_task_review_key(key: str) -> tuple[str, str] | None:
    """把 Bearer key 解析成 ``(key_id, scope)``；不匹配返回 None。

    只看 ``network.task_review_keys`` —— 通用 api_keys / auth_token 不参与。
    单遍扫描做常量时间比较（不因命中位置提前 return 泄漏时序）。
    """
    if not key:
        return None
    try:
        entries = get_config().network.task_review_keys
    except Exception:
        return None
    matched: tuple[str, str] | None = None
    for idx, entry in enumerate(entries or []):
        if not getattr(entry, "enabled", True):
            continue
        if _key_matches(key, entry):
            scope = getattr(entry, "scope", "")
            key_id = getattr(entry, "id", "") or f"key#{idx}"
            if scope in tr.SCOPES and matched is None:
                matched = (key_id, scope)
    return matched


def _json_error(status: int, kind: str, message: str) -> JSONResponse:
    return JSONResponse(status_code=status, content={"error": kind, "detail": message})


async def _read_limited_body(request: Request) -> bytes:
    """读 body，超过 MAX_REQUEST_BYTES 直接 413（不截断、不读完）。"""
    limit = tr.MAX_REQUEST_BYTES
    content_length = request.headers.get("content-length")
    if content_length:
        try:
            if int(content_length) > limit:
                raise tr.ReviewError(
                    "payload_too_large", f"请求体超过 {limit} 字节上限", status=413
                )
        except ValueError:
            pass
    chunks: list[bytes] = []
    size = 0
    async for chunk in request.stream():
        size += len(chunk)
        if size > limit:
            raise tr.ReviewError("payload_too_large", f"请求体超过 {limit} 字节上限", status=413)
        chunks.append(chunk)
    return b"".join(chunks)


def _auth(request: Request) -> tuple[str, str] | None:
    auth = request.headers.get("Authorization", "")
    if not auth.startswith("Bearer "):
        return None
    return resolve_task_review_key(auth.removeprefix("Bearer ").strip())


@router.post("/v1/task-review")
async def task_review(request: Request):
    """只读推理：返回建议，不执行、不写任何东西。"""
    request_id = uuid.uuid4().hex[:12]
    started = asyncio.get_running_loop().time()

    identity = _auth(request)
    if identity is None:
        return _json_error(401, "unauthorized", "无效的 task-review key")

    key_id, scope = identity

    try:
        raw_bytes = await _read_limited_body(request)
        try:
            data = json.loads(raw_bytes or b"null")
        except json.JSONDecodeError:
            raise tr.ReviewError("bad_json", "请求体不是合法 JSON", status=400)

        req = tr.validate_payload(data, authorized_scope=scope)
    except tr.ReviewError as exc:
        logger.info(
            "task-review request_id=%s key=%s scope=%s outcome=%s status=%d",
            request_id, key_id, scope, exc.kind, exc.status,
        )
        return _json_error(exc.status, exc.kind, exc.message)

    try:
        outcome = await tr.run_review(
            req, authorized_scope=scope, request_id=request_id, timeout_sec=tr.DEFAULT_TIMEOUT_SEC
        )
    except tr.ReviewError as exc:
        logger.info(
            "task-review request_id=%s key=%s scope=%s outcome=%s status=%d",
            request_id, key_id, scope, exc.kind, exc.status,
        )
        return _json_error(exc.status, exc.kind, exc.message)

    elapsed_ms = int((asyncio.get_running_loop().time() - started) * 1000)
    logger.info(
        "task-review request_id=%s key=%s scope=%s outcome=ok tasks=%d evidence=%d decisions=%d ms=%d total_ms=%d",
        request_id,
        key_id,
        scope,
        len(req.tasks),
        len(req.evidence),
        len(outcome.decisions),
        outcome.duration_ms,
        elapsed_ms,
    )
    return tr.build_response(outcome, scope=scope)
