"""MCP OAuth 路由（幕布）：状态 / 发起授权 / 回调 / 断开。

为什么 callback 不带 verify_token：幕布是把**浏览器**重定向回这个端点的，
浏览器不会带 Ethan 的 Authorization header。安全性靠 `state` —— 32 字节
urlsafe 随机值存在本地 pending 段里、一次性、15 分钟过期（见 mcp_oauth.finish）。
其余三个端点都要 Bearer。

路径都挂在 /api 下（api.py 里 include_router(prefix="/api")），所以：
    GET  /api/mcp-oauth/mubu/status
    POST /api/mcp-oauth/mubu/start
    GET  /api/mcp-oauth/mubu/callback
    POST /api/mcp-oauth/mubu/disconnect
"""
from __future__ import annotations

import logging

from fastapi import APIRouter, Depends, Query
from fastapi.responses import RedirectResponse
from pydantic import BaseModel

from ethan.core.config import get_config, save_config
from ethan.core.services import mcp_oauth

from .deps import verify_token

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/mcp-oauth/mubu")

_SERVER_NAME = "mubu"


class MubuStatus(BaseModel):
    enabled: bool  # 开关是否打开（config.tools.mcp.servers 里有启用的 mubu）
    authorized: bool  # 本地是否已有 access_token
    client_registered: bool  # 是否已完成动态客户端注册
    tools: list[str] = []  # 当前已连上的 mubu_* 工具名
    server_url: str = mcp_oauth.MUBU_SERVER_URL


class StartResponse(BaseModel):
    ok: bool
    authorize_url: str = ""
    message: str = ""


class ActionResponse(BaseModel):
    ok: bool
    message: str


def _mubu_enabled() -> bool:
    try:
        return any(
            s.name == _SERVER_NAME and s.enabled
            for s in get_config().tools.mcp.servers
        )
    except Exception:
        return False


def _reset_mcp_and_tools() -> None:
    """断开 MCP 连接 + 清 ToolRegistry 缓存，让开关/授权变化立即生效。"""
    try:
        from ethan.tools.mcp_client import get_mcp_manager

        get_mcp_manager().disconnect_all()
    except Exception:  # noqa: BLE001 — 复位失败不该让接口本身报错
        logger.warning("[mcp-oauth] 断开 MCP 连接失败", exc_info=True)
    try:
        from ethan.core.agent_factory import invalidate_tool_cache

        invalidate_tool_cache()
    except Exception:  # noqa: BLE001
        logger.warning("[mcp-oauth] 清工具缓存失败", exc_info=True)


@router.get("/status", dependencies=[Depends(verify_token)])
async def status() -> MubuStatus:
    from ethan.core.services import mcp_oauth_store

    data = mcp_oauth_store.load(_SERVER_NAME)
    tools: list[str] = []
    try:
        from ethan.tools.mcp_client import get_mcp_manager

        # 只读已缓存的连接，不调 get_tools()：后者内部是同步阻塞的 _run()，
        # 在 async 路由里会把事件循环卡住，还会把配置里所有 MCP server 都握手
        # 一遍——前端授权后每 2s 轮询一次 status，那样会把服务打挂。
        # 这里只回答「当前有没有连上」，真正的连接由下一条消息建 registry 时触发。
        tools = get_mcp_manager().cached_tool_names("mubu_")
    except Exception:  # noqa: BLE001 — 状态接口不该因连接失败而报错
        logger.debug("[mcp-oauth] 读取已连接工具失败", exc_info=True)

    return MubuStatus(
        enabled=_mubu_enabled(),
        authorized=mcp_oauth.is_authorized(_SERVER_NAME),
        client_registered=bool((data.get("client") or {}).get("client_id")),
        tools=tools,
    )


@router.post("/start", dependencies=[Depends(verify_token)])
async def start() -> StartResponse:
    """发起 OAuth：返回授权页 URL，前端用系统浏览器外开。"""
    if not _mubu_enabled():
        return StartResponse(ok=False, message="请先打开「幕布 MCP」开关")
    try:
        url = await mcp_oauth.start(_SERVER_NAME)
    except mcp_oauth.OAuthError as e:
        return StartResponse(ok=False, message=str(e))
    except Exception as e:  # noqa: BLE001
        logger.warning("[mcp-oauth] 发起授权失败", exc_info=True)
        return StartResponse(ok=False, message=f"发起授权失败：{e}")
    return StartResponse(ok=True, authorize_url=url)


@router.get("/callback")
async def callback(
    code: str = Query(default=""),
    state: str = Query(default=""),
    error: str = Query(default=""),
) -> RedirectResponse:
    """幕布授权回调：用 code 换 token，然后跳回插件页。

    不带 verify_token —— 幕布重定向过来的浏览器请求没有 Ethan 的 Bearer；
    安全性由一次性 state 保证（见模块 docstring）。
    """
    target = "/settings/plugins"
    if error:
        return RedirectResponse(f"{target}?mubu_error={error}", status_code=302)
    if not code or not state:
        return RedirectResponse(f"{target}?mubu_error=missing_code", status_code=302)
    try:
        await mcp_oauth.finish(_SERVER_NAME, code, state)
    except mcp_oauth.OAuthError as e:
        logger.warning("[mcp-oauth] 授权回调失败: %s", e)
        return RedirectResponse(f"{target}?mubu_error=auth_failed", status_code=302)
    except Exception:  # noqa: BLE001
        logger.warning("[mcp-oauth] 授权回调异常", exc_info=True)
        return RedirectResponse(f"{target}?mubu_error=internal", status_code=302)

    _reset_mcp_and_tools()
    return RedirectResponse(f"{target}?mubu=ok", status_code=302)


@router.post("/disconnect", dependencies=[Depends(verify_token)])
async def disconnect() -> ActionResponse:
    """撤销远端令牌、清本地存储，并让工具立刻消失。"""
    try:
        await mcp_oauth.revoke(_SERVER_NAME)
    except Exception:  # noqa: BLE001 — revoke 内部已兜底，这里再兜一层
        logger.warning("[mcp-oauth] 撤销失败", exc_info=True)
    _reset_mcp_and_tools()
    return ActionResponse(ok=True, message="已断开幕布授权")


def set_enabled(enabled: bool) -> None:
    """打开/关闭幕布 MCP 开关（写 config.tools.mcp.servers），供 plugins 路由复用。

    打开时若已有同名 server 就复用并置 enabled，避免重复注册两条 mubu 配置。
    """
    from ethan.core.config_parts.models import MCPServerConfig

    config = get_config()
    servers = config.tools.mcp.servers
    existing = next((s for s in servers if s.name == _SERVER_NAME), None)
    if existing is None:
        if not enabled:
            return  # 本来就没有，关它无事可做
        servers.append(
            MCPServerConfig(
                name=_SERVER_NAME,
                url=mcp_oauth.MUBU_SERVER_URL,
                auth="oauth",
                enabled=True,
            )
        )
    else:
        existing.url = mcp_oauth.MUBU_SERVER_URL
        existing.auth = "oauth"
        existing.enabled = enabled
    save_config(config)
    _reset_mcp_and_tools()
