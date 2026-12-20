"""LarkAgentX 插件 REST API 与内部桥接端点。"""
from __future__ import annotations

import hmac
import ipaddress
import logging
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field

from ethan.interface.routers.deps import verify_token
from ethan.plugins.larkagentx import bridge, service
from ethan.plugins.larkagentx.constants import (
    BRIDGE_TOKEN_HEADER,
    read_state,
    sanitize_error,
)
from ethan.plugins.larkagentx.runtime import RuntimeError_, UpstreamError

logger = logging.getLogger(__name__)

router = APIRouter()


class SaveSettingsIn(BaseModel):
    region: Literal["feishu", "lark"] = "feishu"
    web_port: int = Field(8765, ge=1024, le=65535)
    backend: Literal["ethan", "none"] = "ethan"
    model: str = Field("", max_length=100)
    workdir: str = Field("", max_length=500)
    timeout_seconds: int = Field(7200, ge=0, le=86400)
    system_prompt: str = Field("", max_length=8000)
    context_scope: Literal["anchor", "chat", "global"] = "anchor"
    mark_read: bool = True
    reply_in_topic: bool = True
    reply_mode: Literal["direct", "quote", "thread"] = "direct"
    reply_signature: str = Field("", max_length=100)
    ack_reaction: bool = False
    deny_reply: str = Field("", max_length=500)
    memory_enabled: bool = False
    memory_review_at: str = Field("00:00", max_length=5)
    trigger_prefix: str = Field("", max_length=64)
    trigger_chat_types: list[Literal["p2p", "group", "topic_group"]] = Field(default_factory=list, max_length=200)
    include_chats: list[str] = Field(default_factory=list, max_length=200)
    exclude_chats: list[str] = Field(default_factory=list, max_length=200)
    include_senders: list[str] = Field(default_factory=list, max_length=200)
    exclude_senders: list[str] = Field(default_factory=list, max_length=200)
    keywords: list[str] = Field(default_factory=list, max_length=200)
    group_at_only: bool = False
    dm_enabled: bool = True
    self_chat_enabled: bool = False


class RegionIn(BaseModel):
    region: Literal["feishu", "lark"] = "feishu"


class MemoryIn(BaseModel):
    text: str = Field(..., min_length=1, max_length=2000)


class BridgeRunIn(BaseModel):
    account_id: str = Field("default", max_length=64)
    session_key: str = Field(..., min_length=1, max_length=200)
    prompt: str = Field(..., min_length=1)
    chat_id: str = Field("", max_length=128)
    anchor: str = Field("", max_length=128)


class BridgeResetIn(BaseModel):
    account_id: str = Field("default", max_length=64)
    session_key: str = Field(..., min_length=1, max_length=200)


def _handle_error(exc: Exception) -> HTTPException:
    if isinstance(exc, (service.PluginError, RuntimeError_, UpstreamError)):
        return HTTPException(status_code=int(exc.status_code), detail=sanitize_error(exc.detail, 400))
    if isinstance(exc, bridge.BridgeError):
        return HTTPException(status_code=int(exc.status_code), detail=sanitize_error(exc.detail, 400))
    return HTTPException(status_code=500, detail="LarkAgentX 内部错误")


@router.get("/larkagentx/status")
async def get_status(user_id: str = Depends(verify_token)):
    try:
        return await service.get_status()
    except Exception as exc:  # noqa: BLE001
        raise _handle_error(exc) from exc


@router.get("/larkagentx/install-status")
async def get_install_status(user_id: str = Depends(verify_token)):
    from ethan.core import install_status

    return install_status.snapshot(service._INSTALL_KEY)


@router.get("/larkagentx/settings")
async def get_settings(user_id: str = Depends(verify_token)):
    try:
        service._require_owner()
        return service.get_plugin_settings()
    except Exception as exc:  # noqa: BLE001
        raise _handle_error(exc) from exc


@router.put("/larkagentx/settings")
async def save_settings(body: SaveSettingsIn, user_id: str = Depends(verify_token)):
    try:
        return await service.save_settings(body.model_dump())
    except Exception as exc:  # noqa: BLE001
        raise _handle_error(exc) from exc


@router.post("/larkagentx/install")
async def install_plugin(user_id: str = Depends(verify_token)):
    try:
        return await service.install_only()
    except Exception as exc:  # noqa: BLE001
        raise _handle_error(exc) from exc


@router.post("/larkagentx/enable")
async def enable_plugin(user_id: str = Depends(verify_token)):
    try:
        return await service.enable_plugin()
    except Exception as exc:  # noqa: BLE001
        if not isinstance(exc, (service.PluginError, RuntimeError_, UpstreamError, bridge.BridgeError)):
            logger.exception("启用 LarkAgentX 失败")
        raise _handle_error(exc) from exc


@router.post("/larkagentx/disable")
async def disable_plugin(user_id: str = Depends(verify_token)):
    try:
        return await service.disable_plugin()
    except Exception as exc:  # noqa: BLE001
        raise _handle_error(exc) from exc


@router.post("/larkagentx/runtime/restart")
async def restart_runtime(user_id: str = Depends(verify_token)):
    try:
        return await service.restart_runtime()
    except Exception as exc:  # noqa: BLE001
        raise _handle_error(exc) from exc


@router.get("/larkagentx/accounts")
async def list_accounts(user_id: str = Depends(verify_token)):
    try:
        return await service.list_accounts()
    except Exception as exc:  # noqa: BLE001
        raise _handle_error(exc) from exc


@router.post("/larkagentx/accounts/add")
async def add_account(body: RegionIn, user_id: str = Depends(verify_token)):
    try:
        return await service.add_account_qr(body.region)
    except Exception as exc:  # noqa: BLE001
        raise _handle_error(exc) from exc


@router.get("/larkagentx/accounts/{account_id}/login/status")
async def login_status(account_id: str, user_id: str = Depends(verify_token)):
    try:
        return await service.login_status(account_id)
    except Exception as exc:  # noqa: BLE001
        raise _handle_error(exc) from exc


@router.delete("/larkagentx/accounts/{account_id}/login")
async def cancel_login(account_id: str, user_id: str = Depends(verify_token)):
    try:
        return await service.cancel_login(account_id)
    except Exception as exc:  # noqa: BLE001
        raise _handle_error(exc) from exc


@router.post("/larkagentx/accounts/{account_id}/{action}")
async def account_action(account_id: str, action: Literal["start", "stop", "restart"], user_id: str = Depends(verify_token)):
    try:
        return await service.account_action(account_id, action)
    except Exception as exc:  # noqa: BLE001
        raise _handle_error(exc) from exc


@router.delete("/larkagentx/accounts/{account_id}")
async def delete_account(account_id: str, user_id: str = Depends(verify_token)):
    try:
        return await service.delete_account(account_id)
    except Exception as exc:  # noqa: BLE001
        raise _handle_error(exc) from exc


@router.get("/larkagentx/accounts/{account_id}/memory")
async def get_memory(account_id: str, user_id: str = Depends(verify_token)):
    try:
        return await service.get_memory(account_id)
    except Exception as exc:  # noqa: BLE001
        raise _handle_error(exc) from exc


@router.post("/larkagentx/accounts/{account_id}/memory")
async def add_memory(account_id: str, body: MemoryIn, user_id: str = Depends(verify_token)):
    try:
        return await service.memory_add(account_id, body.text)
    except Exception as exc:  # noqa: BLE001
        raise _handle_error(exc) from exc


@router.put("/larkagentx/accounts/{account_id}/memory/{n}")
async def update_memory(account_id: str, n: int, body: MemoryIn, user_id: str = Depends(verify_token)):
    try:
        return await service.memory_update(account_id, n, body.text)
    except Exception as exc:  # noqa: BLE001
        raise _handle_error(exc) from exc


@router.delete("/larkagentx/accounts/{account_id}/memory/{n}")
async def delete_memory(account_id: str, n: int, user_id: str = Depends(verify_token)):
    try:
        return await service.memory_delete(account_id, n)
    except Exception as exc:  # noqa: BLE001
        raise _handle_error(exc) from exc


@router.post("/larkagentx/accounts/{account_id}/memory/review")
async def review_memory(account_id: str, user_id: str = Depends(verify_token)):
    try:
        return await service.memory_review(account_id)
    except Exception as exc:  # noqa: BLE001
        raise _handle_error(exc) from exc


def _require_bridge(request: Request) -> None:
    host = request.client.host if request.client else ""
    try:
        loopback = ipaddress.ip_address(host).is_loopback
    except ValueError:
        loopback = False
    if not loopback:
        raise HTTPException(status_code=403, detail="桥接仅允许本机回环调用")
    runtime_state = read_state().get("runtime") or {}
    expected = str(runtime_state.get("bridge_token") or "")
    provided = request.headers.get(BRIDGE_TOKEN_HEADER, "")
    if not expected or not provided or not hmac.compare_digest(provided, expected):
        raise HTTPException(status_code=403, detail="桥接令牌无效")
    if not service._plugin_cfg().enabled:
        raise HTTPException(status_code=409, detail="LarkAgentX 插件未启用")


@router.post("/larkagentx/_bridge/run")
async def bridge_run(body: BridgeRunIn, request: Request):
    _require_bridge(request)
    owner = service._owner() or ""
    try:
        return await bridge.run_bridge(body.model_dump(), owner_user_id=owner)
    except bridge.BridgeError as exc:
        raise HTTPException(status_code=int(exc.status_code), detail=exc.detail) from exc
    except Exception as exc:  # noqa: BLE001
        logger.warning("LarkAgentX 桥接执行失败: %s", type(exc).__name__)
        raise HTTPException(status_code=503, detail="Ethan 暂时无法回复，请稍后重试") from exc


@router.post("/larkagentx/_bridge/reset")
async def bridge_reset(body: BridgeResetIn, request: Request):
    _require_bridge(request)
    return bridge.reset_bridge_session(body.account_id, body.session_key)
