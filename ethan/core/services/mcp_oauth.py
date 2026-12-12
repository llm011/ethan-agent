"""MCP OAuth 2.1 公共客户端流程（幕布等需要浏览器授权的 MCP server）。

幕布实测规格（https://mubu.com/help/124）：
  - 传输：Streamable HTTP，服务地址 https://mubu.com/mcp/server
  - AS 元数据：https://mubu.com/.well-known/oauth-authorization-server
      authorization_endpoint = https://mubu.com/mcp/authorize
      token_endpoint         = https://mubu.com/mcp/token
      registration_endpoint  = https://mubu.com/mcp/register   ← 动态客户端注册可用
      revocation_endpoint    = https://mubu.com/mcp/revoke
      scopes_supported = ["mcp"]，code_challenge_methods_supported = ["S256"]
      token_endpoint_auth_methods_supported = ["none", ...]    ← 公共客户端，无 client_secret
  - 未授权 POST /mcp/server → 401，Www-Authenticate 指向上面的 PRM

只依赖 httpx（项目已有），不引入 mcp 包的 OAuthClientProvider —— 那个 provider
要求 redirect_handler/callback_handler 回调，要在 FastAPI 里塞同步阻塞的浏览器
授权很别扭；这里把流程拆成 start()/finish() 两个可路由的步骤，更贴合本项目的
HTTP 路由结构。

令牌只落 ~/.ethan/.secrets/mcp-oauth/<server>.json（见 mcp_oauth_store），绝不进
config.yaml。
"""
from __future__ import annotations

import base64
import hashlib
import logging
import secrets
import time
from typing import Any
from urllib.parse import urlencode

import httpx

from ethan.core.services import mcp_oauth_store

logger = logging.getLogger(__name__)

# 幕布固定端点。做成常量而不是每次 discover()：元数据是死的，discover 失败反而
# 会让「已授权用户重连」在幕布元数据抖动时整体不可用。discover() 仍保留，用于
# 首次注册前校验一次端点是否还在。
MUBU_ISSUER = "https://mubu.com"
MUBU_AUTH_ENDPOINT = f"{MUBU_ISSUER}/mcp/authorize"
MUBU_TOKEN_ENDPOINT = f"{MUBU_ISSUER}/mcp/token"
MUBU_REGISTER_ENDPOINT = f"{MUBU_ISSUER}/mcp/register"
MUBU_REVOKE_ENDPOINT = f"{MUBU_ISSUER}/mcp/revoke"
MUBU_SERVER_URL = f"{MUBU_ISSUER}/mcp/server"
MUBU_SCOPE = "mcp"

CLIENT_NAME = "Ethan"

# access_token 提前 60s 视为过期，避免「刚好在过期瞬间发出去」导致 401
_EXPIRY_SKEW_SEC = 60
# 授权中间态（state / code_verifier）最多存活 15 分钟
_PENDING_TTL_SEC = 900


class OAuthError(Exception):
    """OAuth 流程里的可预期失败（给上层当 400 的 message 用）。"""


def _proxy() -> str | None:
    """只认 config 的 network.proxy，不读环境变量（与 web.py 一致）。"""
    try:
        from ethan.core.config import load_config

        return load_config().network.proxy or None
    except Exception:
        return None


def _client(timeout: float = 30.0) -> httpx.AsyncClient:
    return httpx.AsyncClient(timeout=timeout, proxy=_proxy(), trust_env=False)


# ── PKCE ──────────────────────────────────────────────────────────


def _pkce() -> tuple[str, str]:
    """生成 (code_verifier, code_challenge)，S256。"""
    verifier = base64.urlsafe_b64encode(secrets.token_bytes(32)).rstrip(b"=").decode()
    digest = hashlib.sha256(verifier.encode()).digest()
    challenge = base64.urlsafe_b64encode(digest).rstrip(b"=").decode()
    return verifier, challenge


def redirect_uri() -> str:
    """回调地址：必须与 DCR 注册时完全一致，所以按 config 的 server.port 动态生成。

    固定用 127.0.0.1 而不是 config 里的 server.host：授权回跳是浏览器 → 本机
    Ethan，监听 0.0.0.0 时 127.0.0.1 同样可达；反过来若把 host 写成局域网 IP，
    用户换网络环境后授权会跳到一个连不上的地址。
    """
    try:
        from ethan.core.config import get_config

        port = int(get_config().server.port or 8900)
    except Exception:
        port = 8900
    return f"http://127.0.0.1:{port}/api/mcp-oauth/mubu/callback"


# ── 动态客户端注册 ────────────────────────────────────────────────


async def ensure_client(name: str = "mubu") -> dict[str, Any]:
    """确保本地有 client_id；没有就向 registration_endpoint 动态注册一个。

    幂等：已注册过直接返回存储里的 client。注册失败抛 OAuthError。
    """
    data = mcp_oauth_store.load(name)
    client = data.get("client") or {}
    if client.get("client_id"):
        return client

    payload = {
        "client_name": CLIENT_NAME,
        "redirect_uris": [redirect_uri()],
        "grant_types": ["authorization_code", "refresh_token"],
        "response_types": ["code"],
        "token_endpoint_auth_method": "none",
        "scope": MUBU_SCOPE,
    }
    try:
        async with _client() as c:
            resp = await c.post(
                MUBU_REGISTER_ENDPOINT,
                json=payload,
                headers={"Accept": "application/json"},
            )
    except httpx.HTTPError as e:
        raise OAuthError(f"连接幕布注册端点失败：{e}") from e

    if resp.status_code not in (200, 201):
        raise OAuthError(f"幕布客户端注册失败（HTTP {resp.status_code}）：{resp.text[:300]}")

    try:
        body = resp.json()
    except ValueError as e:
        raise OAuthError("幕布注册响应不是合法 JSON") from e
    if not body.get("client_id"):
        raise OAuthError("幕布注册响应里没有 client_id")

    data["client"] = body
    mcp_oauth_store.save(name, data)
    return body


# ── 授权（浏览器跳幕布同意页）─────────────────────────────────────


async def start(name: str = "mubu") -> str:
    """发起授权：注册 client → 生成 PKCE + state → 返回授权页 URL。

    中间态（state / code_verifier / redirect_uri）落进存储的 pending 段，
    callback 时由 finish() 取出校验；超过 _PENDING_TTL_SEC 视为作废。
    """
    await ensure_client(name)
    data = mcp_oauth_store.load(name)
    client_id = (data.get("client") or {}).get("client_id", "")
    if not client_id:
        raise OAuthError("没有可用的 client_id，请重试")

    verifier, challenge = _pkce()
    state = secrets.token_urlsafe(32)
    rd = redirect_uri()
    data["pending"] = {
        "state": state,
        "code_verifier": verifier,
        "redirect_uri": rd,
        "created_at": int(time.time()),
    }
    mcp_oauth_store.save(name, data)

    query = urlencode({
        "response_type": "code",
        "client_id": client_id,
        "redirect_uri": rd,
        "scope": MUBU_SCOPE,
        "state": state,
        "code_challenge": challenge,
        "code_challenge_method": "S256",
        "resource": MUBU_SERVER_URL,
    })
    return f"{MUBU_AUTH_ENDPOINT}?{query}"


async def finish(name: str, code: str, state: str) -> dict[str, Any]:
    """callback 落地：校验 state → 用 code 换 token → 落盘 → 清 pending。

    state 不匹配 / 超时都直接抛 OAuthError（不放行换码，避免 CSRF）。
    """
    data = mcp_oauth_store.load(name)
    pending = data.get("pending") or {}
    expected = pending.get("state") or ""
    if not expected or not state or not secrets.compare_digest(expected, state):
        raise OAuthError("授权状态校验失败（state 不匹配或已失效），请重新发起授权")
    created = int(pending.get("created_at") or 0)
    if created and time.time() - created > _PENDING_TTL_SEC:
        data.pop("pending", None)
        mcp_oauth_store.save(name, data)
        raise OAuthError("授权请求已超时，请重新发起授权")

    client_id = (data.get("client") or {}).get("client_id", "")
    rd = pending.get("redirect_uri") or redirect_uri()
    form = {
        "grant_type": "authorization_code",
        "code": code,
        "redirect_uri": rd,
        "client_id": client_id,
        "code_verifier": pending.get("code_verifier", ""),
        "resource": MUBU_SERVER_URL,
    }
    tokens = await _post_token(form)
    data["tokens"] = tokens
    data.pop("pending", None)
    mcp_oauth_store.save(name, data)
    return tokens


async def _post_token(form: dict[str, str]) -> dict[str, Any]:
    """POST token_endpoint，把成功响应规整成 {access_token, refresh_token, expires_at, ...}。"""
    try:
        async with _client() as c:
            resp = await c.post(
                MUBU_TOKEN_ENDPOINT,
                data=form,
                headers={"Accept": "application/json"},
            )
    except httpx.HTTPError as e:
        raise OAuthError(f"连接幕布 token 端点失败：{e}") from e

    if resp.status_code != 200:
        try:
            err = resp.json()
            detail = err.get("error_description") or err.get("error") or resp.text[:200]
        except ValueError:
            detail = resp.text[:200]
        raise OAuthError(f"换取令牌失败（HTTP {resp.status_code}）：{detail}")

    try:
        body = resp.json()
    except ValueError as e:
        raise OAuthError("幕布 token 响应不是合法 JSON") from e
    if not body.get("access_token"):
        raise OAuthError("幕布 token 响应里没有 access_token")
    return _normalize_tokens(body)


def _normalize_tokens(body: dict[str, Any]) -> dict[str, Any]:
    """把 token 响应规整成统一结构；expires_in → 绝对 expires_at。"""
    out = {
        "access_token": body.get("access_token", ""),
        "refresh_token": body.get("refresh_token", "") or "",
        "token_type": body.get("token_type", "Bearer") or "Bearer",
        "scope": body.get("scope", "") or "",
    }
    expires_in = body.get("expires_in")
    try:
        if expires_in is not None:
            out["expires_at"] = int(time.time()) + int(expires_in)
    except (TypeError, ValueError):
        pass
    return out


# ── 取可用令牌（连接 MCP 时用）────────────────────────────────────


def is_authorized(name: str = "mubu") -> bool:
    """本地是否已有 access_token（不管过没过期——过期可以 refresh）。"""
    tokens = (mcp_oauth_store.load(name).get("tokens") or {})
    return bool(tokens.get("access_token"))


async def access_token(name: str = "mubu") -> str:
    """返回可用的 access_token；过期且有 refresh_token 时先刷新并回写。

    没有令牌抛 OAuthError（上层按「单个 server 连接失败」跳过即可）。
    """
    data = mcp_oauth_store.load(name)
    tokens = data.get("tokens") or {}
    token = tokens.get("access_token", "")
    if not token:
        raise OAuthError("尚未授权，请在设置 → 插件里完成幕布授权")

    expires_at = tokens.get("expires_at")
    expired = False
    if expires_at:
        try:
            expired = int(expires_at) - _EXPIRY_SKEW_SEC <= int(time.time())
        except (TypeError, ValueError):
            expired = False
    if not expired:
        return token

    refresh = tokens.get("refresh_token", "")
    if not refresh:
        # 没有 refresh_token 只能让用户重新授权；这里不静默清空，避免用户以为
        # 「我只是网络抖了一下」就丢了授权。
        raise OAuthError("access_token 已过期且无法自动刷新，请重新授权")

    client_id = (data.get("client") or {}).get("client_id", "")
    form = {
        "grant_type": "refresh_token",
        "refresh_token": refresh,
        "client_id": client_id,
        "scope": MUBU_SCOPE,
        "resource": MUBU_SERVER_URL,
    }
    new_tokens = await _post_token(form)
    # 服务端没回新 refresh_token 时保留旧的（OAuth 允许不轮换）
    if not new_tokens.get("refresh_token"):
        new_tokens["refresh_token"] = refresh
    data["tokens"] = new_tokens
    mcp_oauth_store.save(name, data)
    return new_tokens["access_token"]


async def revoke(name: str = "mubu") -> None:
    """撤销远端令牌并清本地存储。远端失败也照清（用户点「断开」的语义是一定断开）。"""
    data = mcp_oauth_store.load(name)
    tokens = data.get("tokens") or {}
    client_id = (data.get("client") or {}).get("client_id", "")
    token = tokens.get("access_token") or tokens.get("refresh_token") or ""
    if token:
        try:
            async with _client() as c:
                await c.post(
                    MUBU_REVOKE_ENDPOINT,
                    data={"token": token, "client_id": client_id},
                    headers={"Accept": "application/json"},
                )
        except httpx.HTTPError:
            logger.warning("[mcp-oauth] 撤销远端令牌失败，仅清理本地", exc_info=True)
    mcp_oauth_store.clear(name)
