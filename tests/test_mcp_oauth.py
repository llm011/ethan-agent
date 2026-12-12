"""Tests for MCP OAuth（幕布）—— 公共客户端 + PKCE(S256) + 动态客户端注册流程。

覆盖：
1. PKCE：verifier/challenge 长度与 S256 算法正确。
2. ensure_client：已有 client_id 时不重复注册；没有时 POST /mcp/register 并落盘。
3. start：授权 URL 带齐 client_id/redirect_uri/state/code_challenge(S256)/resource。
4. finish：state 匹配才换码；state 不匹配、缺失、超时一律拒绝（防 CSRF）。
5. access_token：未过期直接返回；过期且有 refresh_token 走刷新并回写；
   过期且没有 refresh_token 时报错而不是静默清空授权。
6. revoke：远端失败也清本地存储。
7. 路由 set_enabled：开关写 config.tools.mcp.servers，不产生重复条目。

网络全部用 monkeypatch 把 mcp_oauth._client 换成 httpx.MockTransport，不打真实幕布。
"""
from __future__ import annotations

import base64
import hashlib
import time
from typing import Any

import httpx
import pytest

from ethan.core.services import mcp_oauth, mcp_oauth_store


@pytest.fixture
def anyio_backend():
    return "asyncio"


@pytest.fixture(autouse=True)
def _isolated_store(tmp_path, monkeypatch):
    """把令牌存储重定向到 tmp_path，避免测试污染 ~/.ethan/.secrets/。"""
    monkeypatch.setattr(mcp_oauth_store, "_dir", lambda: tmp_path / "mcp-oauth")


def _mock_client(monkeypatch, handler) -> list[httpx.Request]:
    """把 mcp_oauth._client 换成走 MockTransport 的 client，并记录发出的请求。"""
    seen: list[httpx.Request] = []

    def _wrapped(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return handler(request)

    transport = httpx.MockTransport(_wrapped)

    def _client(timeout: float = 30.0) -> httpx.AsyncClient:
        return httpx.AsyncClient(timeout=timeout, transport=transport)

    monkeypatch.setattr(mcp_oauth, "_client", _client)
    return seen


def _json(payload: dict[str, Any], status: int = 200) -> httpx.Response:
    return httpx.Response(status, json=payload)


# ── PKCE ──────────────────────────────────────────────────────────


def test_pkce_is_s256():
    verifier, challenge = mcp_oauth._pkce()
    assert 43 <= len(verifier) <= 128  # RFC 7636 允许范围
    expected = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    assert challenge == expected


def test_pkce_is_random_each_time():
    assert mcp_oauth._pkce()[0] != mcp_oauth._pkce()[0]


# ── 动态客户端注册 ────────────────────────────────────────────────


@pytest.mark.anyio
async def test_ensure_client_registers_once(monkeypatch):
    calls: list[str] = []

    def handler(req: httpx.Request) -> httpx.Response:
        calls.append(str(req.url))
        return _json({"client_id": "cid-123", "token_endpoint_auth_method": "none"})

    _mock_client(monkeypatch, handler)

    client = await mcp_oauth.ensure_client("mubu")
    assert client["client_id"] == "cid-123"
    assert calls == [mcp_oauth.MUBU_REGISTER_ENDPOINT]

    # 第二次已有 client_id，不再打注册端点
    again = await mcp_oauth.ensure_client("mubu")
    assert again["client_id"] == "cid-123"
    assert len(calls) == 1

    # 落盘了
    assert mcp_oauth_store.load("mubu")["client"]["client_id"] == "cid-123"


@pytest.mark.anyio
async def test_ensure_client_rejects_response_without_client_id(monkeypatch):
    _mock_client(monkeypatch, lambda req: _json({"oops": True}))
    with pytest.raises(mcp_oauth.OAuthError):
        await mcp_oauth.ensure_client("mubu")


@pytest.mark.anyio
async def test_ensure_client_surfaces_http_error(monkeypatch):
    _mock_client(monkeypatch, lambda req: httpx.Response(400, text="bad"))
    with pytest.raises(mcp_oauth.OAuthError) as e:
        await mcp_oauth.ensure_client("mubu")
    assert "400" in str(e.value)


# ── start / finish ────────────────────────────────────────────────


@pytest.mark.anyio
async def test_start_builds_authorize_url(monkeypatch):
    _mock_client(
        monkeypatch,
        lambda req: _json({"client_id": "cid-abc"}),
    )
    url = await mcp_oauth.start("mubu")
    assert url.startswith(mcp_oauth.MUBU_AUTH_ENDPOINT + "?")
    assert "client_id=cid-abc" in url
    assert "code_challenge_method=S256" in url
    assert "response_type=code" in url
    assert "scope=mcp" in url
    # redirect_uri 必须与注册时用的同一个（带端口的回调地址）
    assert "mcp-oauth%2Fmubu%2Fcallback" in url
    # resource 参数：PRM 里声明的受保护资源
    assert "mcp%2Fserver" in url

    pending = mcp_oauth_store.load("mubu")["pending"]
    assert pending["state"] and pending["code_verifier"]
    # 落盘的 verifier 算出来的 challenge 就是 URL 里那个
    expected = base64.urlsafe_b64encode(
        hashlib.sha256(pending["code_verifier"].encode()).digest()
    ).rstrip(b"=").decode()
    assert f"code_challenge={expected}" in url


@pytest.mark.anyio
async def test_finish_exchanges_code(monkeypatch):
    _mock_client(
        monkeypatch,
        lambda req: _json({"client_id": "cid-abc"}),
    )
    await mcp_oauth.start("mubu")
    pending = mcp_oauth_store.load("mubu")["pending"]

    posted: dict[str, str] = {}

    def token_handler(req: httpx.Request) -> httpx.Response:
        posted.update(dict(httpx.QueryParams(req.content.decode())))
        return _json({
            "access_token": "at-1",
            "refresh_token": "rt-1",
            "token_type": "Bearer",
            "expires_in": 3600,
        })

    _mock_client(monkeypatch, token_handler)
    tokens = await mcp_oauth.finish("mubu", "code-xyz", pending["state"])

    assert tokens["access_token"] == "at-1"
    assert tokens["refresh_token"] == "rt-1"
    assert tokens["expires_at"] > int(time.time())
    assert posted["grant_type"] == "authorization_code"
    assert posted["code"] == "code-xyz"
    assert posted["code_verifier"] == pending["code_verifier"]
    assert posted["client_id"] == "cid-abc"

    # pending 用完即删，token 落盘
    stored = mcp_oauth_store.load("mubu")
    assert "pending" not in stored
    assert stored["tokens"]["access_token"] == "at-1"


@pytest.mark.anyio
async def test_finish_rejects_wrong_state(monkeypatch):
    _mock_client(monkeypatch, lambda req: _json({"client_id": "cid-abc"}))
    await mcp_oauth.start("mubu")

    def must_not_be_called(req: httpx.Request) -> httpx.Response:  # pragma: no cover
        raise AssertionError("state 不匹配却去换了 token")

    _mock_client(monkeypatch, must_not_be_called)
    with pytest.raises(mcp_oauth.OAuthError):
        await mcp_oauth.finish("mubu", "code-xyz", "some-other-state")


@pytest.mark.anyio
async def test_finish_rejects_expired_pending(monkeypatch):
    _mock_client(monkeypatch, lambda req: _json({"client_id": "cid-abc"}))
    await mcp_oauth.start("mubu")
    data = mcp_oauth_store.load("mubu")
    data["pending"]["created_at"] = int(time.time()) - (mcp_oauth._PENDING_TTL_SEC + 10)
    mcp_oauth_store.save("mubu", data)

    _mock_client(
        monkeypatch,
        lambda req: pytest.fail("超时的 pending 不该换 token"),
    )
    with pytest.raises(mcp_oauth.OAuthError) as e:
        await mcp_oauth.finish("mubu", "code-xyz", data["pending"]["state"])
    assert "超时" in str(e.value)
    # 超时的 pending 顺手清掉
    assert "pending" not in mcp_oauth_store.load("mubu")


@pytest.mark.anyio
async def test_finish_rejects_when_no_pending(monkeypatch):
    _mock_client(monkeypatch, lambda req: pytest.fail("没有 pending 不该发请求"))
    with pytest.raises(mcp_oauth.OAuthError):
        await mcp_oauth.finish("mubu", "code-xyz", "whatever")


@pytest.mark.anyio
async def test_finish_surfaces_token_error(monkeypatch):
    _mock_client(monkeypatch, lambda req: _json({"client_id": "cid-abc"}))
    await mcp_oauth.start("mubu")
    pending = mcp_oauth_store.load("mubu")["pending"]

    _mock_client(
        monkeypatch,
        lambda req: _json(
            {"error": "invalid_grant", "error_description": "授权码无效或已过期"},
            status=400,
        ),
    )
    with pytest.raises(mcp_oauth.OAuthError) as e:
        await mcp_oauth.finish("mubu", "code-xyz", pending["state"])
    assert "授权码无效或已过期" in str(e.value)


# ── access_token ──────────────────────────────────────────────────


@pytest.mark.anyio
async def test_access_token_without_authorization_raises(monkeypatch):
    _mock_client(monkeypatch, lambda req: pytest.fail("没授权不该发请求"))
    assert mcp_oauth.is_authorized("mubu") is False
    with pytest.raises(mcp_oauth.OAuthError):
        await mcp_oauth.access_token("mubu")


@pytest.mark.anyio
async def test_access_token_returns_valid_token_without_refresh(monkeypatch):
    mcp_oauth_store.save("mubu", {
        "client": {"client_id": "cid"},
        "tokens": {"access_token": "at-ok", "refresh_token": "rt", "expires_at": int(time.time()) + 3600},
    })
    _mock_client(monkeypatch, lambda req: pytest.fail("未过期不该刷新"))
    assert await mcp_oauth.access_token("mubu") == "at-ok"


@pytest.mark.anyio
async def test_access_token_refreshes_when_expired(monkeypatch):
    mcp_oauth_store.save("mubu", {
        "client": {"client_id": "cid"},
        "tokens": {"access_token": "at-old", "refresh_token": "rt-old", "expires_at": int(time.time()) - 10},
    })

    posted: dict[str, str] = {}

    def handler(req: httpx.Request) -> httpx.Response:
        posted.update(dict(httpx.QueryParams(req.content.decode())))
        # 服务端不轮换 refresh_token
        return _json({"access_token": "at-new", "expires_in": 3600})

    _mock_client(monkeypatch, handler)
    assert await mcp_oauth.access_token("mubu") == "at-new"
    assert posted["grant_type"] == "refresh_token"
    assert posted["refresh_token"] == "rt-old"

    stored = mcp_oauth_store.load("mubu")["tokens"]
    assert stored["access_token"] == "at-new"
    assert stored["refresh_token"] == "rt-old"  # 没回新的就保留旧的


@pytest.mark.anyio
async def test_access_token_without_refresh_token_does_not_wipe_auth(monkeypatch):
    mcp_oauth_store.save("mubu", {
        "client": {"client_id": "cid"},
        "tokens": {"access_token": "at-old", "expires_at": int(time.time()) - 10},
    })
    _mock_client(monkeypatch, lambda req: pytest.fail("没有 refresh_token 不该发请求"))
    with pytest.raises(mcp_oauth.OAuthError):
        await mcp_oauth.access_token("mubu")
    # 授权没被静默清掉
    assert mcp_oauth_store.load("mubu")["tokens"]["access_token"] == "at-old"


# ── revoke ────────────────────────────────────────────────────────


@pytest.mark.anyio
async def test_revoke_clears_local_even_if_remote_fails(monkeypatch):
    mcp_oauth_store.save("mubu", {
        "client": {"client_id": "cid"},
        "tokens": {"access_token": "at-1", "refresh_token": "rt-1"},
    })

    def handler(req: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("boom", request=req)

    _mock_client(monkeypatch, handler)
    await mcp_oauth.revoke("mubu")
    assert mcp_oauth_store.load("mubu") == {}


# ── 存储 ──────────────────────────────────────────────────────────


def test_store_rejects_unsafe_server_name():
    """server 名直接拼文件名，路径穿越必须被挡掉。"""
    assert mcp_oauth_store.load("../../etc/passwd") == {}
    assert mcp_oauth_store.save("../evil", {"tokens": {}}) is False


def test_store_roundtrip_and_clear():
    assert mcp_oauth_store.save("mubu", {"tokens": {"access_token": "a"}}) is True
    assert mcp_oauth_store.load("mubu")["tokens"]["access_token"] == "a"
    assert mcp_oauth_store.clear("mubu") is True
    assert mcp_oauth_store.load("mubu") == {}
    # 删不存在的文件也算成功（幂等）
    assert mcp_oauth_store.clear("mubu") is True


def test_store_load_tolerates_garbage():
    path = mcp_oauth_store._dir()
    path.mkdir(parents=True, exist_ok=True)
    (path / "mubu.json").write_text("{not json", encoding="utf-8")
    assert mcp_oauth_store.load("mubu") == {}


# ── 开关（set_enabled）─────────────────────────────────────────────


def test_set_enabled_toggles_single_server_entry(monkeypatch):
    from ethan.core.config import MCPServerConfig, ToolsConfig
    from ethan.core.config_parts import models as _models

    cfg = _models.Config(tools=ToolsConfig())
    monkeypatch.setattr("ethan.core.config.get_config", lambda: cfg)
    saved: list[Any] = []
    monkeypatch.setattr("ethan.core.config.save_config", lambda c: saved.append(c))
    monkeypatch.setattr("ethan.interface.routers.mcp_oauth.get_config", lambda: cfg)
    monkeypatch.setattr("ethan.interface.routers.mcp_oauth.save_config", lambda c: saved.append(c))
    monkeypatch.setattr("ethan.interface.routers.mcp_oauth._reset_mcp_and_tools", lambda: None)

    from ethan.interface.routers.mcp_oauth import set_enabled

    set_enabled(True)
    assert len(cfg.tools.mcp.servers) == 1
    s = cfg.tools.mcp.servers[0]
    assert (s.name, s.auth, s.enabled) == ("mubu", "oauth", True)
    assert s.url == mcp_oauth.MUBU_SERVER_URL

    # 重复打开不新增条目，只把已有那条置 true
    set_enabled(True)
    assert len(cfg.tools.mcp.servers) == 1

    set_enabled(False)
    assert len(cfg.tools.mcp.servers) == 1
    assert cfg.tools.mcp.servers[0].enabled is False

    # 已有的同名 server（用户手写的）被复用并补齐 auth/url
    cfg.tools.mcp.servers = [MCPServerConfig(name="mubu", url="https://old", enabled=False)]
    set_enabled(True)
    assert cfg.tools.mcp.servers[0].url == mcp_oauth.MUBU_SERVER_URL
    assert cfg.tools.mcp.servers[0].auth == "oauth"
