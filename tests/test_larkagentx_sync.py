"""LarkAgentX 自动同步、安装日志与账号路由的离线测试。"""
from __future__ import annotations

import asyncio
import importlib.util
from pathlib import Path

import pytest

from ethan.core import install_status


def run(coro):
    return asyncio.run(coro)


def _load_entry():
    spec = importlib.util.spec_from_file_location(
        "larkagentx_upstream_entry_sync", "ethan/plugins/larkagentx/upstream_entry.py"
    )
    module = importlib.util.module_from_spec(spec)
    assert spec and spec.loader
    spec.loader.exec_module(module)
    return module


def test_initial_catchup_from_floors_empty_and_keeps_recent_history():
    entry = _load_entry()
    now = 10_000_000
    assert entry._initial_catchup_from(0, now) == now - 86400
    assert entry._initial_catchup_from(None, now) == now - 86400
    assert entry._initial_catchup_from(now - 100, now) == now - 100
    # 最后一条比 24 小时更早：仍只回看 24 小时，不无限往前拉
    assert entry._initial_catchup_from(now - 999999, now) == now - 86400


def test_catchup_done_flag_is_persisted_per_account():
    entry = _load_entry()

    class FakeAccounts:
        def __init__(self):
            self.meta = {}

        def read_meta(self, account_id):
            return dict(self.meta.get(account_id, {}))

        def update_meta(self, account_id, **fields):
            self.meta.setdefault(account_id, {}).update(fields)
            return self.meta[account_id]

    fake = FakeAccounts()
    assert entry._catchup_already_done(fake, "a1") is False
    entry._mark_catchup_done(fake, "a1")
    assert entry._catchup_already_done(fake, "a1") is True
    # 每个账号独立：a2 仍然需要做首次补收
    assert entry._catchup_already_done(fake, "a2") is False
    # 异常时安全回退为「未完成」，不阻断监听启动
    class Broken:
        def read_meta(self, _account_id):
            raise OSError("disk")

        def update_meta(self, _account_id, **_fields):
            raise OSError("disk")

    broken = Broken()
    assert entry._catchup_already_done(broken, "a1") is False
    entry._mark_catchup_done(broken, "a1")


def test_install_status_phase_log_finish_and_redaction():
    install_status.reset()
    install_status.begin("demo", "安装 演示")
    # phase 内部会调 log；普通 Lock 会在这里死锁
    install_status.phase("demo", "拉取依赖")
    install_status.log("demo", "token=sk-abcdefgh12345678 Authorization: Bearer abcdefghijkl")
    snap = install_status.snapshot("demo")
    assert snap["running"] is True
    assert snap["phase"] == "拉取依赖"
    assert snap["logs"] == ["安装 演示", "拉取依赖", "token=*** Authorization: Bearer ***"]
    install_status.finish("demo", "失败 password=secretvalue")
    snap = install_status.snapshot("demo")
    assert snap["running"] is False
    assert snap["error"] == "失败 password=***"
    # 未知 key 返回安全的空快照
    empty = install_status.snapshot("missing")
    assert empty["running"] is False and empty["logs"] == []


def test_install_status_log_autocreates_state_and_truncates():
    install_status.reset()
    install_status.log("auto", "x" * 800)
    snap = install_status.snapshot("auto")
    assert snap["running"] is True
    assert len(snap["logs"][0]) == 500


@pytest.fixture(autouse=True)
def isolated_config(tmp_path, monkeypatch):
    from ethan.core import config as config_mod
    from ethan.core.config_parts.models import LarkAgentXConfig

    cfg_dir = tmp_path / ".ethan"
    cfg_dir.mkdir()
    monkeypatch.setattr(config_mod, "CONFIG_DIR", cfg_dir)
    monkeypatch.setattr("ethan.core.paths.CONFIG_DIR", cfg_dir)
    monkeypatch.setattr("ethan.skills.loader.CONFIG_DIR", cfg_dir)
    cfg = config_mod.Config()
    cfg.tools.larkagentx = LarkAgentXConfig()
    monkeypatch.setattr(config_mod, "_config", cfg)
    return cfg_dir


def test_resolve_account_id_variants(monkeypatch):
    from ethan.plugins.larkagentx import runtime, service
    from ethan.plugins.larkagentx.runtime import UpstreamError

    async def ready():
        return None

    monkeypatch.setattr(service, "_ensure_runtime_ready", ready)
    calls = []

    def fake_upstream(data):
        async def call(method, path, **kwargs):
            calls.append((method, path))
            if isinstance(data, Exception):
                raise data
            return data
        return call

    monkeypatch.setattr(runtime, "upstream_call", fake_upstream([
        {"id": "a1c75a8", "state": "running", "has_credentials": True},
    ]))
    assert run(service._resolve_account_id("default")) == "a1c75a8"
    assert run(service._resolve_account_id("")) == "a1c75a8"

    # 显式账号原样校验
    assert run(service._resolve_account_id("a1c75a8")) == "a1c75a8"
    with pytest.raises(service.PluginError) as exc:
        run(service._resolve_account_id("bad id!"))
    assert int(exc.value.status_code) == 400

    # 非 list / 旧版上游：回退 default
    monkeypatch.setattr(runtime, "upstream_call", fake_upstream({}))
    assert run(service._resolve_account_id("default")) == "default"

    monkeypatch.setattr(runtime, "upstream_call", fake_upstream(UpstreamError("409", "down")))
    assert run(service._resolve_account_id("default")) == "default"

    # 多账号：唯一 running 才能自动选，否则要求先列账号
    monkeypatch.setattr(runtime, "upstream_call", fake_upstream([
        {"id": "a1", "state": "stopped", "has_credentials": True},
        {"id": "a2", "state": "running", "has_credentials": True},
    ]))
    assert run(service._resolve_account_id("default")) == "a2"

    monkeypatch.setattr(runtime, "upstream_call", fake_upstream([
        {"id": "a1", "state": "stopped", "has_credentials": True},
        {"id": "a2", "state": "stopped", "has_credentials": True},
    ]))
    with pytest.raises(service.PluginError) as exc:
        run(service._resolve_account_id("default"))
    assert int(exc.value.status_code) == 400
    assert "a1" in exc.value.detail and "a2" in exc.value.detail


def test_install_status_api_route():
    import httpx
    from fastapi import FastAPI

    from ethan.plugins.larkagentx import router as router_mod

    app = FastAPI()
    app.include_router(router_mod.router, prefix="/api")

    async def fake_verify():
        return "owner"

    app.dependency_overrides[router_mod.verify_token] = fake_verify
    install_status.reset()
    install_status.begin("larkagentx", "安装 LarkAgentX")
    install_status.log("larkagentx", "hello")

    async def call():
        transport = httpx.ASGITransport(app=app, client=("127.0.0.1", 12345))
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as ac:
            return await ac.get("/api/larkagentx/install-status")

    resp = run(call())
    assert resp.status_code == 200
    body = resp.json()
    assert body["running"] is True
    assert body["phase"] == "安装 LarkAgentX"
    assert body["logs"] == ["安装 LarkAgentX", "hello"]
    install_status.finish("larkagentx")


def test_plugins_install_status_api_route():
    import httpx
    from fastapi import FastAPI

    from ethan.interface.routers import plugins as plugins_mod

    app = FastAPI()
    app.include_router(plugins_mod.router, prefix="/api")

    async def fake_verify():
        return "owner"

    app.dependency_overrides[plugins_mod.verify_token] = fake_verify
    install_status.reset()
    install_status.begin("computer-use", "安装插件")
    install_status.log("computer-use", "pip install")

    async def call():
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as ac:
            return await ac.get("/api/plugins/install-status/computer-use")

    resp = run(call())
    assert resp.status_code == 200
    assert resp.json()["logs"] == ["安装插件", "pip install"]
    install_status.finish("computer-use")


def test_installer_emits_progress_logs(tmp_path):
    from ethan.plugins.larkagentx import constants, installer

    class _Result:
        def __init__(self, returncode=0, stdout="", stderr=""):
            self.returncode, self.stdout, self.stderr = returncode, stdout, stderr

    def fake_fetch(src: Path):
        pack = src / "larkx"
        pack.mkdir(parents=True, exist_ok=True)
        (pack / "__init__.py").write_text('__version__ = "2.1.0"\n', encoding="utf-8")
        (src / "pyproject.toml").write_text("[project]\nname='larkx'\nversion='2.1.0'\n", encoding="utf-8")
        return installer.UPSTREAM_PIN

    def fake_runner(args, *, cwd=None, env=None, timeout=600):
        if "-m" in args and "venv" in args:
            venv_path = Path(args[-1])
            py = venv_path / "bin" / "python"
            py.parent.mkdir(parents=True, exist_ok=True)
            py.write_text("#!/bin/sh\n", encoding="utf-8")
        return _Result()

    logs: list[str] = []
    installer.install(fetch_fn=fake_fetch, python_executable="python3", runner=fake_runner, on_log=logs.append)
    joined = "\n".join(logs)
    assert "获取上游固定版本" in joined
    assert "创建私有虚拟环境" in joined
    assert "安装上游依赖" in joined
    assert "写入安装标记" in joined
    assert installer.verify_installed.__name__ == "verify_installed"
    # 坏回调不能影响安装流程
    installer.install(
        fetch_fn=fake_fetch, python_executable="python3", runner=fake_runner,
        on_log=lambda _line: (_ for _ in ()).throw(RuntimeError("boom")), force=True,
    )
    assert constants.source_dir().exists()
