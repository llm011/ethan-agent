"""幕布统一卡片后端：内建接口与官方 MCP 两条路互斥，前端只认一个 mode。

为什么需要它：插件页原来有**两张都叫「幕布」**的卡片——通用插件卡
`mubu-internal`（内建接口）和专属卡（官方 MCP），只有描述小字能区分；而两条路
在 agent_factory 里是互斥的（官方 MCP 开着时内建工具不注册）。用户分不清，也
没法表达「我要走哪条」。这里把选择收敛成三态：

    off       两条都不开
    internal  内建接口（内部 API，普通会员可用；凭据在 .secrets/mubu.env）
    mcp       官方 MCP（OAuth 网页授权，需领航员会员）

写 mode 时**原子地同时**改 `tools.mubu.enabled` 与 `tools.mcp.servers` 里的 mubu
条目，避免出现「两条都开」这种 agent_factory 只会静默忽略一边的状态。

路径挂在 /api 下（api.py 里 include_router(prefix="/api")）：
    GET  /api/mubu/status
    POST /api/mubu/mode
"""
from __future__ import annotations

import logging

from fastapi import APIRouter, Depends
from pydantic import BaseModel

from ethan.core.config import get_config, save_config

from .deps import verify_token

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/mubu")

_SERVER_NAME = "mubu"
_MODES = ("off", "internal", "mcp")

_INTERNAL_HINT = (
    "账号密码写在 ~/.ethan/.secrets/mubu.env 的 MUBU_PHONE / MUBU_PASSWORD"
    "（或同名环境变量）；首次调用工具时用它换 JWT 并落 ~/.ethan/.secrets/mubu.json。"
)


class MubuModeStatus(BaseModel):
    mode: str  # "off" | "internal" | "mcp"
    enabled: bool  # 总开关：off 时两条路都不注册
    preferred_mode: str  # 总开关关着时，记住用户上次选的路；打开开关时沿用
    internal_ready: bool  # 内建这条路凭据是否就位（已有 JWT，或有账号密码可自动登录）
    internal_hint: str = _INTERNAL_HINT
    mcp_authorized: bool  # 本地是否已有 OAuth access_token
    mcp_client_registered: bool  # 是否已完成动态客户端注册
    mcp_tools: list[str] = []  # 当前已连上的官方 MCP 工具名
    server_url: str = ""


class ModeRequest(BaseModel):
    mode: str
    # 总开关单独走一次请求：前端把它和「方式」拆成两个控件
    enabled: bool | None = None


class ModeResponse(BaseModel):
    ok: bool
    message: str
    mode: str = ""


def _mcp_enabled() -> bool:
    try:
        return any(
            s.name == _SERVER_NAME and s.enabled
            for s in get_config().tools.mcp.servers
        )
    except Exception:  # noqa: BLE001 — 状态接口不该因配置异常而报错
        return False


def _internal_enabled() -> bool:
    try:
        return bool(get_config().tools.mubu.enabled)
    except Exception:  # noqa: BLE001
        return False


def _internal_ready() -> bool:
    """与 agent_factory 的 _mubu_ready 同一判据：已有 JWT，或有账号密码可自动登录。"""
    try:
        from ethan.tools.builtin.mubu_api import _secret_env, load_credentials

        if (load_credentials().get("token") or "").strip():
            return True
        return bool(_secret_env("MUBU_PHONE") and _secret_env("MUBU_PASSWORD"))
    except Exception:  # noqa: BLE001
        return False


def current_mode() -> str:
    """当前生效的连接方式。

    两条都开着时返回 "mcp"：agent_factory 在这种情况下只注册官方 MCP 的工具，
    内建那组根本不会出现——所以「生效」的那条是官方 MCP。
    """
    if _mcp_enabled():
        return "mcp"
    if _internal_enabled():
        return "internal"
    return "off"


def preferred_mode() -> str:
    """用户上次选的方式（与总开关开没开无关）。读不到就按默认的内建接口。"""
    try:
        mode = (get_config().tools.mubu.preferred_mode or "").strip()
    except Exception:  # noqa: BLE001
        return "internal"
    return mode if mode in ("internal", "mcp") else "internal"


def apply_mode(mode: str, enabled: bool | None = None) -> str:
    """把两条路的开关一次性写成同一种状态，返回最终生效的 mode。

    `enabled` 单独给（None=不动总开关）时，`mode` 只是「记住偏好」：
    关掉总开关后用户仍能左右切换方式，切回打开时直接沿用，不用重选。

    切走官方 MCP 时只把 server 条目置 enabled=False，**不删条目、不撤销令牌**：
    用户切回来时不用重新走一遍 OAuth。
    """
    from ethan.core.config_parts.models import MCPServerConfig
    from ethan.core.services import mcp_oauth
    from ethan.interface.routers.mcp_oauth import _reset_mcp_and_tools

    config = get_config()
    mubu = config.tools.mubu
    # 只在明确选了一条路时才记偏好。mode="off"（老调用方式）只是「关掉」，
    # 不该把用户之前选的方式冲回默认的内建接口。
    if mode in ("internal", "mcp"):
        mubu.preferred_mode = mode

    if enabled is None:
        enabled = mode != "off"
    on = enabled and mode != "off"
    mubu.enabled = on and mode == "internal"

    servers = config.tools.mcp.servers
    existing = next((s for s in servers if s.name == _SERVER_NAME), None)
    if mode == "mcp":
        if existing is None:
            existing = MCPServerConfig(name=_SERVER_NAME)
            servers.append(existing)
        existing.url = mcp_oauth.MUBU_SERVER_URL
        existing.auth = "oauth"
        existing.enabled = on
    elif existing is not None:
        existing.enabled = False

    save_config(config)
    _reset_mcp_and_tools()
    return current_mode()


@router.get("/status", dependencies=[Depends(verify_token)])
async def status() -> MubuModeStatus:
    from ethan.core.services import mcp_oauth, mcp_oauth_store

    data = mcp_oauth_store.load(_SERVER_NAME)
    tools: list[str] = []
    try:
        from ethan.tools.mcp_client import get_mcp_manager

        # 只读已缓存的连接，不调 get_tools()：后者内部是同步阻塞的 _run()，
        # 在 async 路由里会把事件循环卡住（前端还会轮询这个接口）。
        tools = get_mcp_manager().cached_tool_names("mubu_")
    except Exception:  # noqa: BLE001
        logger.debug("[mubu] 读取已连接工具失败", exc_info=True)

    return MubuModeStatus(
        mode=current_mode(),
        enabled=current_mode() != "off",
        preferred_mode=preferred_mode(),
        internal_ready=_internal_ready(),
        mcp_authorized=mcp_oauth.is_authorized(_SERVER_NAME),
        mcp_client_registered=bool((data.get("client") or {}).get("client_id")),
        mcp_tools=tools,
        server_url=mcp_oauth.MUBU_SERVER_URL,
    )


@router.post("/mode", dependencies=[Depends(verify_token)])
async def set_mode(req: ModeRequest) -> ModeResponse:
    if req.mode not in _MODES:
        return ModeResponse(ok=False, message=f"未知连接方式：{req.mode}")
    try:
        final = apply_mode(req.mode, req.enabled)
    except Exception as e:  # noqa: BLE001 — 写配置失败要如实报给前端
        logger.warning("[mubu] 切换连接方式失败", exc_info=True)
        return ModeResponse(ok=False, message=f"切换失败：{e}")

    if final == "off":
        return ModeResponse(ok=True, mode=final, message="已关闭幕布")
    if final == "internal" and not _internal_ready():
        return ModeResponse(
            ok=True,
            mode=final,
            message=f"已选内建接口，但还没找到凭据，工具暂时不会注册。{_INTERNAL_HINT}",
        )
    return ModeResponse(ok=True, mode=final, message="已切换连接方式")
