"""Tests for MCP client — 外部 MCP server 集成（滴答清单用的 streamable-http 路径）。

覆盖：
1. HTTP 传输：本地起一个 FastMCP server（streamable-http），验证连接、工具发现、调用。
2. Bearer Token：校验 client 确实把 Authorization: Bearer <token> 发给了 server。
3. 工具命名：外部工具带 server 前缀（dida365_*）。
4. 无配置时 get_tools() 返回空，不产生连接。
5. 配置解析：Config 能接受 tools.mcp.servers。
"""
from __future__ import annotations

import asyncio
import socket
import threading
import time

import pytest
import uvicorn
from mcp.server.fastmcp import FastMCP

from ethan.core.config import MCPConfig, MCPServerConfig, ToolsConfig
from ethan.tools.mcp_client import MCPManager


def _free_port() -> int:
    """要一个空闲端口。

    不要写死端口：8765 正好是本地 ethan-tts 服务的默认端口，写死会让
    `uvicorn` 绑定失败（`[Errno 48] address already in use`），测试拿到空
    工具列表后误报成「MCP 连接失败」。绑定 0 让内核分配，再立刻释放。
    """
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]

captured_headers: dict[str, str] = {}


class _HeaderCapture:
    """包装 ASGI app，记录最近一次 HTTP 请求的 Authorization 头。"""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http":
            headers = {k.decode(): v.decode() for k, v in scope["headers"]}
            captured_headers["auth"] = headers.get("authorization")
        await self.app(scope, receive, send)


def _build_test_server():
    mcp = FastMCP("dida365-test")

    @mcp.tool()
    def get_tasks() -> str:
        return "任务列表: [买牛奶, 准备会议材料]"

    @mcp.tool()
    def add_task(title: str, priority: str = "low") -> str:
        return f"已创建任务: {title} ({priority})"

    return _HeaderCapture(mcp.streamable_http_app())


@pytest.fixture()
def http_server():
    """起一个真实的 streamable-http MCP server，返回 (server, base_url)。"""
    app = _build_test_server()
    port = _free_port()
    config_ = uvicorn.Config(app, host="127.0.0.1", port=port, log_level="error")
    server = uvicorn.Server(config_)
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    for _ in range(200):
        if server.started:
            break
        time.sleep(0.05)
    if not server.started:
        raise RuntimeError("测试用 MCP server 启动失败（端口可能被占用）")
    try:
        # FastMCP 的 streamable-http 路由挂在 /mcp 上，客户端 URL 必须带这个后缀。
        yield server, f"http://127.0.0.1:{port}/mcp"
    finally:
        server.should_exit = True
        thread.join(timeout=5)


def _stop_loop(mgr: MCPManager) -> None:
    """停掉管理器常驻事件循环线程，避免 pytest 挂住。"""
    if mgr._loop is not None and mgr._loop.is_running():
        mgr._loop.call_soon_threadsafe(mgr._loop.stop)
        if mgr._thread is not None:
            mgr._thread.join(timeout=5)


def test_config_accepts_mcp_servers():
    cfg = MCPServerConfig(name="dida365", url="https://mcp.dida365.com", bearer_token="tk")
    tools = ToolsConfig(mcp=MCPConfig(servers=[cfg]))
    assert tools.mcp.servers[0].name == "dida365"
    assert tools.mcp.servers[0].bearer_token == "tk"
    assert tools.mcp.servers[0].enabled is True
    # 缺省 enabled=True
    assert MCPServerConfig(name="x", url="u").enabled is True


def test_no_config_returns_empty():
    mgr = MCPManager()
    mgr._configured_servers = lambda: []  # noqa: E731
    assert mgr.get_tools() == []
    _stop_loop(mgr)


def test_http_connect_and_tool_call(http_server):
    _server, base = http_server
    cfg = MCPServerConfig(name="dida365", url=base, bearer_token="test-token")
    mgr = MCPManager()
    mgr._configured_servers = lambda: [cfg]  # noqa: E731
    try:
        tools = mgr.get_tools()
        names = sorted(t.name for t in tools)
        assert names == ["dida365_add_task", "dida365_get_tasks"]

        # Bearer Token 确实随请求发出
        assert captured_headers.get("auth") == "Bearer test-token"

        # 调用工具：走常驻循环桥接，返回文本
        add = [t for t in tools if t.name == "dida365_add_task"][0]
        out = asyncio.run(add.run(title="写周报", priority="high"))
        assert "写周报" in out and "high" in out

        get = [t for t in tools if t.name == "dida365_get_tasks"][0]
        out2 = asyncio.run(get.run())
        assert "买牛奶" in out2

        # 缓存命中：第二次 get_tools 不重连
        tools2 = mgr.get_tools()
        assert len(tools2) == 2
    finally:
        mgr.disconnect_all()
        _stop_loop(mgr)


def test_bad_server_skipped_not_reported(http_server):
    _server, base = http_server
    bad = MCPServerConfig(name="bad", url="http://127.0.0.1:1")
    good = MCPServerConfig(name="dida365", url=base)
    mgr = MCPManager()
    mgr._configured_servers = lambda: [bad, good]  # noqa: E731
    try:
        tools = mgr.get_tools()
        # 坏的 server 被跳过，好的 server 工具正常注册。
        # 顺序取决于服务端 list_tools 的返回顺序，不能断言固定次序。
        assert sorted(t.name for t in tools) == ["dida365_add_task", "dida365_get_tasks"]
    finally:
        mgr.disconnect_all()
        _stop_loop(mgr)

def test_tool_call_strips_server_prefix():
    """对外名字带 server 前缀，发给服务端的必须是原始名。

    回归背景：MCPTool 曾把带前缀的注册名直接发给服务端，服务端只认原始名，
    报 `Unknown tool: dida365_add_task` —— 工具能列出来却永远调不通。
    这里不走网络，直接盯 call_tool 的入参，避免集成测试因环境问题跑不起来时
    这个 bug 再次静默回归。
    """
    import asyncio as _asyncio

    from ethan.tools.mcp_client import MCPTool

    seen: dict = {}

    class _FakeSession:
        async def call_tool(self, name, arguments=None):
            seen["name"] = name
            seen["arguments"] = arguments

            class _Result:
                content = []

            return _Result()

    class _FakeRunner:
        async def run(self, coro):
            return await coro

    tool = MCPTool(
        name="dida365_add_task",
        description="",
        parameters={"type": "object", "properties": {}},
        session=_FakeSession(),
        runner=_FakeRunner(),
        remote_name="add_task",
    )

    _asyncio.run(tool.run(title="写周报"))

    assert tool.name == "dida365_add_task"      # 对外仍是带前缀的名字
    assert seen["name"] == "add_task"           # 发给服务端的是原始名
    assert seen["arguments"] == {"title": "写周报"}


def test_tool_call_without_remote_name_falls_back_to_name():
    """没传 remote_name 时保持旧行为（向后兼容）。"""
    import asyncio as _asyncio

    from ethan.tools.mcp_client import MCPTool

    seen: dict = {}

    class _FakeSession:
        async def call_tool(self, name, arguments=None):
            seen["name"] = name

            class _Result:
                content = []

            return _Result()

    class _FakeRunner:
        async def run(self, coro):
            return await coro

    tool = MCPTool(
        name="plain_tool",
        description="",
        parameters={"type": "object", "properties": {}},
        session=_FakeSession(),
        runner=_FakeRunner(),
    )

    _asyncio.run(tool.run())

    assert seen["name"] == "plain_tool"


# ── OAuth 模式（幕布）─────────────────────────────────────────────


def test_oauth_server_uses_token_store(http_server, monkeypatch, tmp_path):
    """auth="oauth" 时，Authorization 头里的 token 来自令牌存储（不是 config）。

    幕布没有静态 bearer_token：connect 前必须从 ~/.ethan/.secrets/mcp-oauth/
    取（必要时 refresh）。这里把 mcp_oauth_store 指到 tmp_path，验证
    MCPServerConfig.auth="oauth" 的 server 真的带着令牌存储里的 token 连上去。
    """
    from ethan.core.services import mcp_oauth, mcp_oauth_store

    _server, base = http_server
    monkeypatch.setattr(mcp_oauth_store, "_dir", lambda: tmp_path / "mcp-oauth")
    mcp_oauth_store.save("mubu", {
        "client": {"client_id": "cid"},
        "tokens": {"access_token": "oauth-token", "expires_at": 2 ** 31 - 1},
    })

    cfg = MCPServerConfig(name="mubu", url=base, auth="oauth")
    assert cfg.bearer_token == ""  # oauth 模式不需要静态 token

    mgr = MCPManager()
    mgr._configured_servers = lambda: [cfg]  # noqa: E731
    try:
        tools = mgr.get_tools()
        assert sorted(t.name for t in tools) == ["mubu_add_task", "mubu_get_tasks"]
        assert captured_headers.get("auth") == "Bearer oauth-token"
    finally:
        mgr.disconnect_all()
        _stop_loop(mgr)


def test_oauth_server_without_token_is_skipped(http_server, monkeypatch, tmp_path):
    """未授权的 oauth server 被跳过，同批的其它 server 照常注册。

    这是「开关打开但还没点去授权」时的实际状态：不能因此让整个 MCP 挂掉。
    """
    from ethan.core.services import mcp_oauth_store

    _server, base = http_server
    monkeypatch.setattr(mcp_oauth_store, "_dir", lambda: tmp_path / "mcp-oauth")

    unauthorized = MCPServerConfig(name="mubu", url=base, auth="oauth")
    good = MCPServerConfig(name="dida365", url=base)
    mgr = MCPManager()
    mgr._configured_servers = lambda: [unauthorized, good]  # noqa: E731
    try:
        tools = mgr.get_tools()
        assert sorted(t.name for t in tools) == ["dida365_add_task", "dida365_get_tasks"]
    finally:
        mgr.disconnect_all()
        _stop_loop(mgr)


def test_oauth_token_is_not_cached_on_client(monkeypatch, tmp_path):
    """每次 connect 都重新取 token —— 过期 refresh 后不能还用旧的。

    不走网络：只验证 _resolve_token 每次都问 mcp_oauth.access_token。
    """
    import asyncio as _asyncio

    from ethan.core.services import mcp_oauth
    from ethan.tools.mcp_client import MCPClient

    calls: list[str] = []

    async def _fake_access_token(name: str = "mubu") -> str:
        calls.append(name)
        return f"token-{len(calls)}"

    monkeypatch.setattr(mcp_oauth, "access_token", _fake_access_token)

    client = MCPClient(name="mubu", url="http://127.0.0.1:1/mcp", auth="oauth")
    assert _asyncio.run(client._resolve_token()) == "token-1"
    assert _asyncio.run(client._resolve_token()) == "token-2"
    assert calls == ["mubu", "mubu"]


def test_static_bearer_token_still_works():
    """auth 缺省时保持旧行为（向后兼容滴答清单）。"""
    import asyncio as _asyncio

    from ethan.tools.mcp_client import MCPClient

    client = MCPClient(name="dida365", url="http://127.0.0.1:1/mcp", bearer_token="static")
    assert _asyncio.run(client._resolve_token()) == "static"


def test_cached_tool_names_does_not_connect(http_server):
    """cached_tool_names 只读缓存，绝不能触发握手。

    状态接口（/api/mcp-oauth/mubu/status）在 async 路由里调用，get_tools() 内部是
    同步阻塞的 _run()，会把事件循环卡住并顺手连一遍所有 server —— 前端授权后
    每 2s 轮询一次，那样会把服务打挂。
    """
    _server, base = http_server
    captured_headers.pop("auth", None)
    cfg = MCPServerConfig(name="mubu", url=base, bearer_token="tk")
    mgr = MCPManager()
    mgr._configured_servers = lambda: [cfg]  # noqa: E731
    try:
        # 从没连过：直接空，不发任何请求
        assert mgr.cached_tool_names("mubu_") == []
        assert captured_headers.get("auth") is None

        mgr.get_tools()
        assert mgr.cached_tool_names("mubu_") == ["mubu_add_task", "mubu_get_tasks"]
        # 不带前缀时返回全部
        assert mgr.cached_tool_names() == ["mubu_add_task", "mubu_get_tasks"]
        # 前缀不匹配时为空
        assert mgr.cached_tool_names("flomo_") == []
    finally:
        mgr.disconnect_all()
        _stop_loop(mgr)
