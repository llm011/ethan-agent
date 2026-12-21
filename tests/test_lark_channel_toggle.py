"""飞书渠道「停用/启用」回归测试。

需求：设置页插件管理里对「飞书渠道依赖」点「停用」只断开与飞书的长连接，
并持久化 `lark.enabled=false`（下次启动也不连接）；不删除 lark-oapi / lark-cli，
也不清空 app_id / app_secret 等凭证。之后点「启用」恢复连接。

注意：本仓库未启用 pytest-asyncio，协程用例统一走 asyncio.run()。
"""
from __future__ import annotations

import asyncio
import importlib.util

import yaml

from ethan.core.config_parts.models import LarkConfig
from ethan.interface.routers import plugins


def _write_config(tmp_path, monkeypatch, *, enabled):
    import ethan.core.config as cfg_mod

    cfg_mod.CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    cfg_mod.CONFIG_FILE.write_text(
        yaml.safe_dump(
            {
                "lark": {
                    "enabled": enabled,
                    "app_id": "cli_test_app",
                    "app_secret": "test_secret",
                }
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr(cfg_mod, "_config", None)
    monkeypatch.setattr(cfg_mod, "_last_saved_raw", None)
    return cfg_mod.reload_config()


def _read_lark_on_disk():
    import ethan.core.config as cfg_mod

    raw = yaml.safe_load(cfg_mod.CONFIG_FILE.read_text(encoding="utf-8")) or {}
    return raw.get("lark", {})


def test_lark_config_defaults_to_enabled_for_old_configs():
    assert LarkConfig().enabled is None
    # 未写 enabled 的旧配置：dump 里没有 enabled 字段（向下兼容自动启用）
    assert "enabled" not in LarkConfig(app_id="a", app_secret="s").model_dump(
        exclude_defaults=True, exclude_none=True
    )
    # 显式停用必须落盘
    assert LarkConfig(app_id="a", app_secret="s", enabled=False).model_dump(
        exclude_defaults=True, exclude_none=True
    )["enabled"] is False


def test_remove_lark_channel_only_disables_and_keeps_deps_and_creds(monkeypatch):
    from ethan.interface import api as api_mod
    from ethan.interface.channels.lark import events
    from ethan.interface.commands import setup

    _write_config(None, monkeypatch, enabled=True)
    monkeypatch.setattr(api_mod, "_lark_available", None)
    monkeypatch.setattr(importlib.util, "find_spec", lambda name: object())

    stopped = {"stop": 0, "wait": 0}
    monkeypatch.setattr(events, "stop_lark_listener", lambda: stopped.__setitem__("stop", stopped["stop"] + 1))

    async def fake_wait():
        stopped["wait"] += 1

    monkeypatch.setattr(events, "_wait_lark_listener_stopped", fake_wait)

    def must_not_install(*_a, **_kw):
        raise AssertionError("停用不应触发安装/卸载依赖")

    monkeypatch.setattr(setup, "_do_install", must_not_install)
    monkeypatch.setattr(setup, "_install_lark_channel_deps", must_not_install)

    result = asyncio.run(plugins.remove_plugin("lark-channel"))

    assert result.ok
    assert result.restart_required is False
    assert "停用" in result.message
    # 长连接确实被停掉并等待子进程退出
    assert stopped == {"stop": 1, "wait": 1}
    # 配置持久化为停用，但凭证原样保留
    on_disk = _read_lark_on_disk()
    assert on_disk["enabled"] is False
    assert on_disk["app_id"] == "cli_test_app"
    assert on_disk["app_secret"] == "test_secret"
    # 运行时缓存已复位，重新判定为不可用
    assert api_mod._lark_available is None
    assert api_mod._lark_ready() is False


def test_add_lark_channel_reconnects_without_reinstalling(monkeypatch):
    from ethan.interface import api as api_mod
    from ethan.interface.channels.lark import events
    from ethan.interface.commands import setup

    _write_config(None, monkeypatch, enabled=False)
    monkeypatch.setattr(api_mod, "_lark_available", None)

    monkeypatch.setattr(setup, "_is_lark_channel_ready", lambda: True)

    def must_not_install(*_a, **_kw):
        raise AssertionError("依赖已就绪时启用不应重装")

    monkeypatch.setattr(setup, "_do_install", must_not_install)
    monkeypatch.setattr(importlib.util, "find_spec", lambda name: object())

    started = {"n": 0}
    monkeypatch.setattr(events, "start_lark_listener", lambda: started.__setitem__("n", started["n"] + 1))

    result = asyncio.run(plugins.add_plugin("lark-channel", plugins.AddPluginRequest()))

    assert result.ok
    assert result.restart_required is False
    assert started["n"] == 1
    assert _read_lark_on_disk()["enabled"] is True
    assert _read_lark_on_disk()["app_id"] == "cli_test_app"
    assert api_mod._lark_available is True


def test_lark_ready_respects_explicit_disable(monkeypatch):
    from ethan.interface import api as api_mod

    monkeypatch.setattr(importlib.util, "find_spec", lambda name: object())
    monkeypatch.setattr(api_mod, "_lark_available", None)
    _write_config(None, monkeypatch, enabled=False)
    assert api_mod._lark_ready() is False

    monkeypatch.setattr(api_mod, "_lark_available", None)
    _write_config(None, monkeypatch, enabled=True)
    assert api_mod._lark_ready() is True

    # 旧配置没写 enabled：向下兼容仍启用
    monkeypatch.setattr(api_mod, "_lark_available", None)
    import ethan.core.config as cfg_mod

    cfg_mod.CONFIG_FILE.write_text(
        yaml.safe_dump({"lark": {"app_id": "cli_test_app", "app_secret": "test_secret"}}),
        encoding="utf-8",
    )
    cfg_mod.reload_config()
    assert api_mod._lark_ready() is True


def test_start_lark_listener_skips_when_disabled(monkeypatch):
    from ethan.interface.channels.lark import events

    _write_config(None, monkeypatch, enabled=False)
    monkeypatch.setattr(events, "_listeners", [])
    events.start_lark_listener()
    assert events._listeners == []


def test_event_loop_disabled_does_not_touch_deps_or_spawn(monkeypatch):
    from ethan.interface.channels.lark import events

    _write_config(None, monkeypatch, enabled=False)
    monkeypatch.setattr(events.shutil, "which", lambda *a, **kw: (_ for _ in ()).throw(
        AssertionError("停用状态不应探测或自动安装 lark-cli")
    ))
    asyncio.run(events._event_loop("im.message.receive_v1"))


def test_list_plugins_reports_lark_channel_disabled(monkeypatch):
    from ethan.interface.commands import setup

    _write_config(None, monkeypatch, enabled=False)
    monkeypatch.setattr(setup, "_check_plugin_installed", lambda _p: True)

    result = asyncio.run(plugins.list_plugins())
    items = result["plugins"] if isinstance(result, dict) else result
    lark = next(p for p in items if p["name"] == "lark-channel")
    assert lark["status"] == "disabled"
    assert "保留本机依赖与凭证" in lark["install_hint"]
