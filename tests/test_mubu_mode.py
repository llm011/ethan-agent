"""幕布统一卡片（routers/mubu.py）的三态互斥测试。"""
from __future__ import annotations

import pytest


@pytest.fixture(autouse=True)
def _isolate(tmp_path, monkeypatch):
    """配置与凭据都指到 tmp，避免读写真实 ~/.ethan。"""
    import ethan.core.config as cfg_mod

    monkeypatch.setattr(cfg_mod, "CONFIG_DIR", tmp_path, raising=False)
    monkeypatch.setattr(cfg_mod, "CONFIG_FILE", tmp_path / "config.yaml", raising=False)
    monkeypatch.setattr(cfg_mod, "_config", None, raising=False)
    yield


@pytest.fixture
def reset_calls(monkeypatch):
    calls: list[int] = []
    import ethan.interface.routers.mcp_oauth as oauth_router

    monkeypatch.setattr(oauth_router, "_reset_mcp_and_tools", lambda: calls.append(1))
    return calls


def _cfg():
    from ethan.core.config import get_config

    return get_config()


def test_default_mode_is_off():
    from ethan.interface.routers.mubu import current_mode

    assert current_mode() == "off"


def test_switch_to_internal_only_touches_internal_flag(reset_calls):
    from ethan.interface.routers.mubu import apply_mode, current_mode

    apply_mode("internal")
    cfg = _cfg()
    assert cfg.tools.mubu.enabled is True
    assert [s for s in cfg.tools.mcp.servers if s.name == "mubu"] == []
    assert current_mode() == "internal"
    assert reset_calls, "切换后必须清 ToolRegistry 缓存，否则要重启才生效"


def test_switch_to_mcp_disables_internal(reset_calls):
    from ethan.interface.routers.mubu import apply_mode, current_mode

    apply_mode("internal")
    apply_mode("mcp")
    cfg = _cfg()
    assert cfg.tools.mubu.enabled is False, "走官方 MCP 时内建那组必须关掉，否则工具名撞车"
    mcp = [s for s in cfg.tools.mcp.servers if s.name == "mubu"]
    assert len(mcp) == 1 and mcp[0].enabled and mcp[0].auth == "oauth"
    assert current_mode() == "mcp"


def test_switch_back_from_mcp_keeps_server_entry(reset_calls):
    """切回内建时只置 enabled=False、不删条目：切回官方 MCP 不用重新走 OAuth。"""
    from ethan.interface.routers.mubu import apply_mode

    apply_mode("mcp")
    apply_mode("internal")
    cfg = _cfg()
    mcp = [s for s in cfg.tools.mcp.servers if s.name == "mubu"]
    assert len(mcp) == 1 and mcp[0].enabled is False
    assert cfg.tools.mubu.enabled is True


def test_off_disables_both(reset_calls):
    from ethan.interface.routers.mubu import apply_mode, current_mode

    apply_mode("mcp")
    apply_mode("off")
    cfg = _cfg()
    assert cfg.tools.mubu.enabled is False
    assert all(not s.enabled for s in cfg.tools.mcp.servers if s.name == "mubu")
    assert current_mode() == "off"


def test_repeated_mcp_switch_does_not_duplicate_server(reset_calls):
    from ethan.interface.routers.mubu import apply_mode

    apply_mode("mcp")
    apply_mode("mcp")
    assert len([s for s in _cfg().tools.mcp.servers if s.name == "mubu"]) == 1


def test_both_on_reports_mcp():
    """两条都开时 agent_factory 只注册官方 MCP 的工具，「生效」的必须是 mcp。"""
    from ethan.core.config_parts.models import MCPServerConfig
    from ethan.interface.routers.mubu import current_mode

    cfg = _cfg()
    cfg.tools.mubu.enabled = True
    cfg.tools.mcp.servers.append(
        MCPServerConfig(name="mubu", url="https://mubu.com/mcp/server", auth="oauth", enabled=True)
    )
    assert current_mode() == "mcp"


@pytest.mark.anyio
async def test_set_mode_rejects_unknown():
    from ethan.interface.routers.mubu import ModeRequest, set_mode

    res = await set_mode(ModeRequest(mode="whatever"))
    assert res.ok is False


@pytest.mark.anyio
async def test_set_mode_warns_when_internal_has_no_credentials(monkeypatch):
    import ethan.interface.routers.mubu as mubu_router
    from ethan.interface.routers.mubu import ModeRequest, set_mode

    monkeypatch.setattr(mubu_router, "_internal_ready", lambda: False)
    res = await set_mode(ModeRequest(mode="internal"))
    assert res.ok is True
    assert "凭据" in res.message and "MUBU_PHONE" in res.message
