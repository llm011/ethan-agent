"""optional_dep 插件的外部依赖探测回归。

背景：`plugin add computer-use` 只装 cua-computer Python 包，没装 cua-driver 守护进程。
前端只看到「已启用」但功能根本不可用。
修复：装了 pip 包后探测外部命令是否在 PATH，缺失时明确告知还差什么。
"""
from __future__ import annotations

import shutil

from ethan.interface.commands.setup import (
    PRESET_PLUGINS,
    _check_plugin_installed,
    probe_external_dep,
)


def _computer_use():
    return next(p for p in PRESET_PLUGINS if p["name"] == "computer-use")


def test_probe_external_dep_missing_cua_driver(monkeypatch):
    monkeypatch.setattr(shutil, "which", lambda b: None)
    monkeypatch.setattr("ethan.interface.commands.setup._is_in_docker", lambda: False)
    ok, reason = probe_external_dep(_computer_use())
    assert ok is False
    assert "cua-driver" in reason
    assert "install.sh" in reason


def test_probe_external_dep_present_cua_driver(monkeypatch):
    monkeypatch.setattr(shutil, "which", lambda b: "/usr/local/bin/cua-driver" if b == "cua-driver" else None)
    monkeypatch.setattr("ethan.interface.commands.setup._is_in_docker", lambda: False)
    ok, reason = probe_external_dep(_computer_use())
    assert ok is True
    assert reason == ""


def test_probe_external_dep_docker_needs_bridge(monkeypatch):
    monkeypatch.setattr("ethan.interface.commands.setup._is_in_docker", lambda: True)
    monkeypatch.setattr("ethan.interface.commands.setup._is_bridge_reachable", lambda: False)
    ok, reason = probe_external_dep(_computer_use())
    assert ok is False
    assert "cua-bridge" in reason


def test_probe_external_dep_other_plugins_default_ok():
    # 没声明 external_dep 的插件默认通过
    ok, reason = probe_external_dep({"name": "some-other"})
    assert ok is True
    assert reason == ""


def test_check_plugin_installed_requires_external_dep(monkeypatch):
    """pip 包已装但 cua-driver 缺失时，整体状态应判定为未安装。"""
    monkeypatch.setattr("ethan.interface.commands.setup._is_in_docker", lambda: False)
    monkeypatch.setattr("ethan.interface.commands.setup._is_optional_dep_installed", lambda p: True)
    monkeypatch.setattr(shutil, "which", lambda b: None)
    assert _check_plugin_installed(_computer_use()) is False

    monkeypatch.setattr(shutil, "which", lambda b: "/usr/local/bin/cua-driver" if b == "cua-driver" else None)
    assert _check_plugin_installed(_computer_use()) is True
