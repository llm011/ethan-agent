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


# ── 总开关 + 方式，两个控件分开 ──────────────────────────────────────────
# 前端是两个控件：左边一个「是否启用」开关，下面一个左右二选一的「用哪种方式」。
# 所以后端必须能把「关掉总开关」和「记住偏好」分开表达：关着的时候左右切方式
# 不该把工具打开，开回来时也不该逼用户重选。


def test_default_preference_is_internal(reset_calls):
    from ethan.interface.routers.mubu import preferred_mode

    assert preferred_mode() == "internal"


def test_switch_off_keeps_preference(reset_calls):
    from ethan.interface.routers.mubu import apply_mode, current_mode, preferred_mode

    apply_mode("mcp")
    apply_mode("mcp", enabled=False)
    assert current_mode() == "off", "总开关关掉后两条路都不该生效"
    assert preferred_mode() == "mcp", "关掉开关不该丢掉用户选的方式"
    cfg = _cfg()
    assert cfg.tools.mubu.enabled is False
    assert all(not s.enabled for s in cfg.tools.mcp.servers if s.name == "mubu")


def test_changing_way_while_off_does_not_enable(reset_calls):
    from ethan.interface.routers.mubu import apply_mode, current_mode, preferred_mode

    apply_mode("internal", enabled=False)
    apply_mode("mcp", enabled=False)
    assert current_mode() == "off"
    assert preferred_mode() == "mcp"
    assert all(not s.enabled for s in _cfg().tools.mcp.servers if s.name == "mubu")


def test_turning_on_reuses_preferred_way(reset_calls):
    from ethan.interface.routers.mubu import apply_mode, current_mode, preferred_mode

    apply_mode("mcp", enabled=False)
    # 前端只知道「打开开关」，方式沿用后端记住的偏好
    way = preferred_mode()
    assert apply_mode(way, enabled=True) == "mcp"
    assert current_mode() == "mcp"
    mcp = [s for s in _cfg().tools.mcp.servers if s.name == "mubu"]
    assert len(mcp) == 1 and mcp[0].enabled


def test_status_reports_enabled_and_preference(reset_calls, monkeypatch):
    import ethan.interface.routers.mubu as mubu_router

    mubu_router.apply_mode("mcp", enabled=False)
    st = mubu_router.MubuModeStatus(
        mode=mubu_router.current_mode(),
        enabled=mubu_router.current_mode() != "off",
        preferred_mode=mubu_router.preferred_mode(),
        internal_ready=False,
        mcp_authorized=False,
        mcp_client_registered=False,
    )
    assert st.mode == "off" and st.enabled is False and st.preferred_mode == "mcp"


@pytest.mark.anyio
async def test_set_mode_with_enabled_false_turns_off(reset_calls):
    from ethan.interface.routers.mubu import ModeRequest, set_mode

    res = await set_mode(ModeRequest(mode="mcp", enabled=False))
    assert res.ok is True and res.mode == "off"


def test_legacy_off_call_does_not_reset_preference(reset_calls):
    """老调用方式 `{"mode": "off"}` 只是「关掉」，不该把选好的方式冲回默认。

    回归：apply_mode 里无条件写 preferred_mode 时，一关就把偏好重置成 internal，
    下次打开开关会悄悄从官方 MCP 变成内建接口。
    """
    from ethan.interface.routers.mubu import apply_mode, current_mode, preferred_mode

    apply_mode("mcp")
    assert preferred_mode() == "mcp"
    apply_mode("off")
    assert current_mode() == "off"
    assert preferred_mode() == "mcp", "mode='off' 不该重置偏好"
    # 打开开关仍应沿用官方 MCP
    assert apply_mode(preferred_mode(), enabled=True) == "mcp"

