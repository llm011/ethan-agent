"""flomo 官方 MCP 插件：开关、Token 来源、工具注册与前缀。

覆盖：
1. 配置默认关闭；插件注册表里能开关（设置页插件页走的就是这条路径）。
2. Token 只从环境变量 / ~/.ethan/.secrets 读，不进 config.yaml。
3. 启用但缺 Token 时不注册任何工具（否则 agent 会一直看到必然 401 的工具）。
4. 端到端：本地起一个 streamable-http MCP server 当 flomo，验证工具以 flomo_ 前缀
   注册、Authorization: Bearer <token> 确实发出、调用能通。
"""
from __future__ import annotations

import asyncio
import socket
import threading
import time
from types import SimpleNamespace

import pytest
import uvicorn
from mcp.server.fastmcp import FastMCP

from ethan.core.config_parts.models import Config, ToolsConfig
from ethan.interface.commands.plugin import (
    PLUGIN_REGISTRY,
    _apply_plugin_config,
    _clear_plugin_config,
    _is_enabled,
)
from ethan.tools.mcp_client import MCPManager, _flomo_token, _plugin_servers

captured_headers: dict[str, str] = {}


def _fake_config(enabled: bool, url: str = "https://flomoapp.com/mcp"):
    """最小 config 替身：只需要 tools.mcp.servers 与 tools.flomo。"""
    return SimpleNamespace(
        tools=SimpleNamespace(
            mcp=SimpleNamespace(servers=[]),
            flomo=SimpleNamespace(enabled=enabled, url=url),
        )
    )


def _no_token(monkeypatch) -> None:
    monkeypatch.delenv("FLOMO_MCP_TOKEN", raising=False)
    monkeypatch.setattr(
        "ethan.core.services.secrets_store.load_secret_env", lambda: {}, raising=True
    )


# ── 配置与插件注册表 ────────────────────────────────────────────────


def test_flomo_disabled_by_default():
    tools = ToolsConfig()
    assert tools.flomo.enabled is False
    assert tools.flomo.url == "https://flomoapp.com/mcp"
    # 默认配置里不应带任何 token 字段——token 不进 config.yaml
    assert not hasattr(tools.flomo, "bearer_token")


def test_plugin_registry_exposes_flomo_toggle():
    plugin = PLUGIN_REGISTRY["flomo"]
    assert plugin.config_path == "tools.flomo"
    assert [f.key for f in plugin.fields] == ["enabled"]
    assert plugin.fields[0].boolean is True

    config = Config()
    assert _is_enabled(config, plugin) is False

    _apply_plugin_config(config, plugin, {"enabled": "true"})
    assert config.tools.flomo.enabled is True
    assert _is_enabled(config, plugin) is True

    _clear_plugin_config(config, plugin)
    assert config.tools.flomo.enabled is False
    assert _is_enabled(config, plugin) is False


# ── Token 来源 ─────────────────────────────────────────────────────


def test_token_prefers_env_then_secrets(monkeypatch):
    monkeypatch.setenv("FLOMO_MCP_TOKEN", "from-env")
    monkeypatch.setattr(
        "ethan.core.services.secrets_store.load_secret_env",
        lambda: {"FLOMO_MCP_TOKEN": "from-secrets"},
    )
    assert _flomo_token() == "from-env"

    monkeypatch.delenv("FLOMO_MCP_TOKEN", raising=False)
    assert _flomo_token() == "from-secrets"


def test_plugin_servers_require_enabled_and_token(monkeypatch):
    # 关闭 → 不注册
    monkeypatch.setattr("ethan.core.config.get_config", lambda: _fake_config(False))
    monkeypatch.setenv("FLOMO_MCP_TOKEN", "tk")
    assert _plugin_servers() == []

    # 启用但没 token → 也不注册（避免一堆必然 401 的工具进提示词）
    monkeypatch.setattr("ethan.core.config.get_config", lambda: _fake_config(True))
    _no_token(monkeypatch)
    assert _plugin_servers() == []

    # 启用 + token → 一个 flomo server
    monkeypatch.setenv("FLOMO_MCP_TOKEN", "tk")
    servers = _plugin_servers()
    assert len(servers) == 1
    assert servers[0].name == "flomo"
    assert servers[0].url == "https://flomoapp.com/mcp"
    assert servers[0].bearer_token == "tk"


# ── 端到端：工具注册与调用 ─────────────────────────────────────────


class _HeaderCapture:
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http":
            headers = {k.decode(): v.decode() for k, v in scope["headers"]}
            captured_headers["auth"] = headers.get("authorization")
        await self.app(scope, receive, send)


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


@pytest.fixture()
def flomo_like_server():
    mcp = FastMCP("flomo-test")

    @mcp.tool()
    def memo_search(keywords: str = "") -> str:
        return f"搜到: {keywords}"

    @mcp.tool()
    def tag_tree() -> str:
        return "标签树: #读书"

    app = _HeaderCapture(mcp.streamable_http_app())
    port = _free_port()
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="error"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    for _ in range(200):
        if server.started:
            break
        time.sleep(0.05)
    if not server.started:
        raise RuntimeError("测试用 MCP server 启动失败")
    try:
        yield f"http://127.0.0.1:{port}/mcp"
    finally:
        server.should_exit = True
        thread.join(timeout=5)


def _stop_loop(mgr: MCPManager) -> None:
    if mgr._loop is not None and mgr._loop.is_running():
        mgr._loop.call_soon_threadsafe(mgr._loop.stop)
        if mgr._thread is not None:
            mgr._thread.join(timeout=5)


def test_flomo_tools_registered_with_prefix_and_bearer(flomo_like_server, monkeypatch):
    monkeypatch.setattr(
        "ethan.core.config.get_config", lambda: _fake_config(True, url=flomo_like_server)
    )
    monkeypatch.setenv("FLOMO_MCP_TOKEN", "fmcp-test-token")

    mgr = MCPManager()
    try:
        tools = mgr.get_tools()
        assert sorted(t.name for t in tools) == ["flomo_memo_search", "flomo_tag_tree"]
        assert captured_headers.get("auth") == "Bearer fmcp-test-token"

        search = next(t for t in tools if t.name == "flomo_memo_search")
        out = asyncio.run(search.run(keywords="复盘"))
        assert "复盘" in out
    finally:
        mgr.disconnect_all()
        _stop_loop(mgr)


def test_disabled_plugin_registers_nothing(monkeypatch):
    monkeypatch.setattr("ethan.core.config.get_config", lambda: _fake_config(False))
    monkeypatch.setenv("FLOMO_MCP_TOKEN", "tk")
    mgr = MCPManager()
    try:
        assert mgr.get_tools() == []
    finally:
        _stop_loop(mgr)


def test_manual_server_with_same_name_wins(monkeypatch):
    """手写 tools.mcp.servers 里已有同名 flomo 时，插件那份必须跳过。

    否则 _clients["flomo"] 被覆盖、旧的连接再也断不掉，工具还会注册两遍。
    """
    manual = SimpleNamespace(
        name="flomo", url="https://manual.example/mcp", command="", args=[],
        bearer_token="manual-token", enabled=True,
    )
    cfg = _fake_config(True)
    cfg.tools.mcp.servers = [manual]
    monkeypatch.setattr("ethan.core.config.get_config", lambda: cfg)
    monkeypatch.setenv("FLOMO_MCP_TOKEN", "plugin-token")

    mgr = MCPManager()
    try:
        servers = mgr._configured_servers()
        assert len(servers) == 1
        assert servers[0] is manual
    finally:
        _stop_loop(mgr)


def test_enable_without_token_returns_warning(monkeypatch):
    """启用但没 Token 时，插件接口要回 warning（前端会在卡片上显著提示）。"""
    import asyncio as _asyncio

    from ethan.interface.routers import plugins as plugins_router

    _no_token(monkeypatch)
    monkeypatch.setattr(plugins_router, "_reset_mcp_manager", lambda: None)

    class _Cfg:
        class tools:  # noqa: N801 — 只需要 tools.flomo 这条路径
            class flomo:  # noqa: N801
                enabled = False

    monkeypatch.setattr("ethan.core.config.get_config", lambda: _Cfg())
    monkeypatch.setattr("ethan.core.config.save_config", lambda cfg: None)

    res = _asyncio.run(plugins_router.add_plugin("flomo", plugins_router.AddPluginRequest()))
    assert res.ok is True
    assert "FLOMO_MCP_TOKEN" in res.warning

