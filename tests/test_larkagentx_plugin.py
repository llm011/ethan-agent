"""LarkAgentX 插件后端测试：配置、映射、安装、技能、桥接安全与生命周期。

全部离线：不访问真实飞书/Lark、不启动真实子进程、不读真实凭证/配置目录。
"""
from __future__ import annotations

import asyncio
import json
import os
import stat
from pathlib import Path

import pytest

from ethan.core import config as config_mod
from ethan.core.config_parts.models import LarkAgentXConfig
from ethan.plugins.larkagentx import bridge, constants, installer, runtime, service, settings, skills
from ethan.plugins.larkagentx.runtime import UpstreamError


@pytest.fixture(autouse=True)
def isolated_config(tmp_path, monkeypatch):
    """把 CONFIG_DIR 指到临时目录，避免读/写真实 ~/.ethan。"""
    cfg_dir = tmp_path / ".ethan"
    cfg_dir.mkdir()
    monkeypatch.setattr(config_mod, "CONFIG_DIR", cfg_dir)
    # Some modules imported CONFIG_DIR earlier; constants resolves dynamically.
    monkeypatch.setattr("ethan.core.paths.CONFIG_DIR", cfg_dir)
    monkeypatch.setattr("ethan.skills.loader.CONFIG_DIR", cfg_dir)
    # reset config singleton so tests don't leak
    cfg = config_mod.Config()
    cfg.tools.larkagentx = LarkAgentXConfig()
    monkeypatch.setattr(config_mod, "_config", cfg)
    yield cfg_dir


def run(coro):
    return asyncio.run(coro)


# ── 配置校验 ──────────────────────────────────────────────────────

def test_config_validators():
    c = LarkAgentXConfig()
    assert c.backend == "ethan"
    assert c.web_port == 8765
    for bad in (
        {"backend": "claude"},
        {"backend": "codex"},
        {"region": "wechat"},
        {"web_port": 80},
        {"web_port": 70000},
        {"timeout_seconds": -1},
        {"memory_review_at": "24:00"},
        {"model": "-bad"},
        {"model": "a" * 101},
        {"trigger_chat_types": ["bogus"]},
        {"keywords": ["x"] * 201},
        {"deny_reply": "x" * 501},
    ):
        with pytest.raises(Exception):
            LarkAgentXConfig.model_validate(bad)


def test_settings_roundtrip_maps_backend_and_triggers():
    cfg = LarkAgentXConfig(
        region="lark",
        backend="ethan",
        reply_mode="quote",
        context_scope="chat",
        timeout_seconds=30,
        trigger_prefix="!x",
        trigger_chat_types=["p2p", "group"],
        include_chats=["c1"],
        exclude_senders=["s1"],
        keywords=["天气"],
        group_at_only=True,
        memory_review_at="",
    )
    payload = settings.to_upstream_settings(cfg, remark="备注", autostart=True)
    assert payload["agent_backend"] == "claude"  # 上游 sentinel，entry 映射为受限 Ethan
    assert payload["remark"] == "备注" and payload["autostart"] is True
    assert payload["triggers"]["prefix"] == "!x"
    assert payload["triggers"]["chat_types"] == ["p2p", "group"]
    assert payload["agent_timeout"] == 30
    back = settings.from_upstream_settings(payload, base=cfg)
    assert back.backend == "ethan"
    assert back.trigger_prefix == "!x"

    none_payload = settings.to_upstream_settings(LarkAgentXConfig(backend="none"))
    assert none_payload["agent_backend"] == "none"
    assert settings.from_upstream_settings(none_payload).backend == "none"


# ── 安装器 ────────────────────────────────────────────────────────

class _FakeResult:
    def __init__(self, stdout="", returncode=0, stderr=""):
        self.stdout = stdout
        self.returncode = returncode
        self.stderr = stderr


def _make_fake_source(src: Path, pin: str) -> str:
    pack = src / "larkx"
    pack.mkdir(parents=True, exist_ok=True)
    (pack / "__init__.py").write_text('__version__ = "2.1.0"\n', encoding="utf-8")
    (src / "pyproject.toml").write_text("[project]\nname='larkx'\nversion='2.1.0'\n", encoding="utf-8")
    return pin


def test_installer_rejects_wrong_pin_and_keeps_old_install():
    calls = {"n": 0}

    def fake_fetch(src: Path):
        calls["n"] += 1
        return _make_fake_source(src, "0" * 40)  # mismatch

    with pytest.raises(installer.InstallError, match="固定版本"):
        installer.install(fetch_fn=fake_fetch, python_executable="python3")
    assert not constants.source_dir().exists()
    assert calls["n"] == 1
    assert not installer.is_installed()


def test_installer_uses_staging_venv_and_writes_marker():
    def fake_fetch(src: Path):
        return _make_fake_source(src, installer.UPSTREAM_PIN)

    def fake_runner(args, *, cwd=None, env=None, timeout=600):
        # 不真的跑网络/venv：模拟 venv 创建成功，pip/import 校验成功
        if "-m" in args and "venv" in args:
            venv_path = Path(args[-1])
            py = venv_path / "bin" / "python"
            py.parent.mkdir(parents=True, exist_ok=True)
            py.write_text("#!/bin/sh\n", encoding="utf-8")
        return _FakeResult()

    result = installer.install(
        fetch_fn=fake_fetch, python_executable="python3", runner=fake_runner
    )
    assert result["installed"] and result["changed"]
    assert installer.is_installed()
    marker = installer.read_marker()
    assert marker["pin"] == installer.UPSTREAM_PIN
    assert (constants.source_dir() / "larkx" / "ethan_entry.py").is_file()
    # entry 同时存在 source 与 venv 中依赖；is_installed 不启动子进程
    assert installer.install(fetch_fn=fake_fetch, python_executable="python3", runner=fake_runner)["changed"] is False


def test_installer_rolls_back_when_new_install_fails():
    old_marker = {"pin": installer.UPSTREAM_PIN, "git_head": installer.UPSTREAM_PIN, "entry_version": installer.ENTRY_VERSION}
    constants.source_dir().mkdir(parents=True)
    (constants.source_dir() / "larkx").mkdir()
    (constants.source_dir() / "larkx" / "__init__.py").write_text("", encoding="utf-8")
    (constants.source_dir() / "larkx" / "ethan_entry.py").write_text("old", encoding="utf-8")
    constants.install_root().mkdir(parents=True, exist_ok=True)
    constants.write_private_json(installer._marker_path(), old_marker)
    # old venv
    py = constants.python_bin()
    py.parent.mkdir(parents=True, exist_ok=True)
    py.write_text("#!/bin/sh\n", encoding="utf-8")

    def fake_fetch(src: Path):
        _make_fake_source(src, installer.UPSTREAM_PIN)
        return installer.UPSTREAM_PIN

    def failing_runner(args, *, cwd=None, env=None, timeout=600):
        raise installer.InstallError("pip failed")

    with pytest.raises(installer.InstallError):
        installer.install(fetch_fn=fake_fetch, python_executable="python3", runner=failing_runner, force=True)
    # 旧安装仍在
    assert (constants.source_dir() / "larkx" / "ethan_entry.py").read_text(encoding="utf-8") == "old"
    assert installer.is_installed()


# ── 技能投放/清理 ─────────────────────────────────────────────────

def test_skill_deploy_only_current_profile_and_cleanup_guards():
    # default profile
    res = skills.deploy_skill("")
    default_skill = Path(config_mod.CONFIG_DIR) / "skills" / "larkagentx" / "SKILL.md"
    assert default_skill.is_file() and res["deployed"]
    assert skills.skill_status("")["deployed"]
    # named profile: 不同目录
    skills.deploy_skill("alice")
    alice_skill = Path(config_mod.CONFIG_DIR) / "profiles" / "alice" / "skills" / "larkagentx" / "SKILL.md"
    assert alice_skill.is_file()
    # alice 状态与 default 互不影响
    assert skills.skill_status("alice")["deployed"]
    # 修改后的 skill 停用时保留
    alice_skill.write_text(alice_skill.read_text(encoding="utf-8") + "\n我的修改", encoding="utf-8")
    cleanup = skills.cleanup_skill("alice")
    assert cleanup["removed"] is False and cleanup["kept_user_modified"] is True
    assert alice_skill.is_file()
    # default 未被修改，可以清理
    cleanup2 = skills.cleanup_skill("")
    assert cleanup2["removed"] is True
    assert not default_skill.exists()


def test_skill_deploy_replaces_stale_tombstone():
    from ethan.core.context import get_user_id, set_user_id
    from ethan.core.skill_state import tombstone_skill
    prev = get_user_id()
    set_user_id("bob")
    try:
        tombstone_skill("larkagentx")
    finally:
        set_user_id(prev)
    skills.deploy_skill("bob")
    assert (Path(config_mod.CONFIG_DIR) / "profiles" / "bob" / "skills" / "larkagentx" / "SKILL.md").is_file()
    assert not (Path(config_mod.CONFIG_DIR) / "profiles" / "bob" / "skills" / ".disabled" / "larkagentx").exists()


# ── 运行时安全 ────────────────────────────────────────────────────

def test_child_env_scrubs_sensitive_vars(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "sk-secret")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant")
    monkeypatch.setenv("LARKX_WEB_TOKEN", "inherited")
    monkeypatch.setenv("ETHAN_TOKEN", "ethan-secret")
    env = runtime.build_child_env(
        port=9999, web_token="wtok", bridge_token="btok",
        parent_url="http://127.0.0.1:8900",
    )
    assert env["LARKX_HOME"] == str(constants.home_dir())
    assert env["LARKX_WEB_TOKEN"] == "wtok"
    assert env["LARKX_ETHAN_BRIDGE_TOKEN"] == "btok"
    assert env["LARKX_NO_DOTENV"] == "1"
    assert "OPENAI_API_KEY" not in env and "ANTHROPIC_API_KEY" not in env
    assert "ETHAN_TOKEN" not in env
    assert env["NO_PROXY"].find("127.0.0.1") >= 0


def test_terminate_pid_only_own_pid_guard(monkeypatch):
    calls = []
    monkeypatch.setattr(runtime, "_pid_alive", lambda pid: True)
    monkeypatch.setattr(runtime.os, "killpg", lambda pid, sig: calls.append(("killpg", pid, sig)))
    monkeypatch.setattr(runtime.time, "sleep", lambda s: None)
    # 当 pid == 当前进程时不杀
    runtime._terminate_pid(os.getpid())
    assert calls == []
    # 状态里没有 pid 时 stop 不杀任何进程
    calls.clear()
    monkeypatch.setattr(runtime, "read_state", lambda: {})
    run(runtime.stop_runtime())
    assert calls == []


def test_status_does_not_expose_tokens_or_cookies(monkeypatch):
    cfg = config_mod.get_config()
    cfg.tools.larkagentx.enabled = True
    monkeypatch.setattr(installer, "is_installed", lambda: True)
    async def fake_rt():
        return {"state": "running", "healthy": True, "started_at": 1.0}
    monkeypatch.setattr(runtime, "runtime_status", lambda: fake_rt())
    # 绕过 event loop: replace awaitable via custom coroutine function
    async def wrapped(): return await fake_rt()
    monkeypatch.setattr(runtime, "runtime_status", wrapped)
    st = run(service.get_status())
    flat = json.dumps(st)
    for secret in ("web_token", "bridge_token", "cookie", "password"):
        assert secret not in flat
    assert "port" not in st and "pid" not in st
    assert st["enabled"] and st["runtime"] == "running"


# ── 账号/配置/桥接安全 ────────────────────────────────────────────

def test_status_for_other_profile_is_read_only(monkeypatch):
    cfg = config_mod.get_config()
    cfg.tools.larkagentx.enabled = True
    monkeypatch.setattr(installer, "is_installed", lambda: True)
    async def wrapped(): return {"state": "stopped", "healthy": False, "started_at": None}
    monkeypatch.setattr(runtime, "runtime_status", wrapped)
    constants.update_state(owner_user_id="owner")
    from ethan.core.context import set_user_id
    set_user_id("other")
    try:
        st = run(service.get_status())
        assert st["can_manage"] is False
        with pytest.raises(service.PluginError) as exc:
            run(service.list_accounts())
        assert exc.value.status_code == 403
        with pytest.raises(service.PluginError):
            run(service.save_settings({"backend": "none"}))
    finally:
        set_user_id("")


def test_save_settings_pushes_to_accounts_preserving_remark(monkeypatch):
    cfg = config_mod.get_config()
    cfg.tools.larkagentx.enabled = True
    calls = []

    async def fake_call(method, path, *, json_body=None, timeout=15.0):
        calls.append((method, path, json_body))
        if method == "GET" and path == "/accounts":
            return [{"id": "a123"}]
        if method == "GET" and path == "/accounts/a123/settings":
            return {"remark": "我的号", "autostart": True}
        if method == "PUT":
            return {"applied": True}
        return {}

    monkeypatch.setattr(runtime, "upstream_call", fake_call)
    monkeypatch.setattr(installer, "is_installed", lambda: True)
    async def wrapped(): return {"state": "running", "healthy": True, "started_at": None}
    monkeypatch.setattr(runtime, "runtime_status", wrapped)
    res = run(service.save_settings({"backend": "none", "deny_reply": "不行"}))
    assert res["ok"] is True
    put = [c for c in calls if c[0] == "PUT"][0][2]
    assert put["agent_backend"] == "none"
    assert put["remark"] == "我的号" and put["autostart"] is True
    assert put["deny_reply"] == "不行"


def test_account_sanitizer_drops_unexpected_fields():
    raw = {
        "id": "a123", "name": "N", "remark": "R", "region": "feishu",
        "has_credentials": True, "state": "running", "backend": "claude",
        "login": {"account_id": "a123", "state": "waiting", "qr": "data:image/png;base64,xx", "token": "secret", "cookie": "secret"},
        "avatar": "/api/accounts/a123/avatars/user/xx",
        "cookies": ["secret"], "web_token": "secret",
    }
    safe = service._safe_account(raw)
    flat = json.dumps(safe)
    assert "secret" not in flat and "avatar" not in flat and "cookies" not in flat
    assert safe["backend"] == "ethan"
    assert safe["login"]["qr"].startswith("data:image/png")


# ── 桥接：prompt/回复语义与端点鉴权 ───────────────────────────────

def test_bridge_deny_consent_and_allowed_tools(monkeypatch):
    names = {t.name for t in bridge._safe_tool_registry().all()}
    assert names == {"get_weather", "lunar_calendar", "web_search"}
    consent = bridge.BridgeConsent()
    assert run(consent.request("x", "shell", "rm")) is False
    assert consent.policy_check("shell", True)


def test_bridge_run_rejects_empty_or_oversized_prompt():
    with pytest.raises(bridge.BridgeError):
        bridge._sanitize_prompt("   ")
    with pytest.raises(bridge.BridgeError):
        bridge._sanitize_prompt("x" * (bridge.MAX_PROMPT_CHARS + 1))


def test_bridge_session_mapping_private_and_reset():
    bridge.map_session("a1", "chat:anchor", "sess1")
    assert bridge.get_mapped_session("a1", "chat:anchor") == "sess1"
    path = constants.sessions_path()
    mode = stat.S_IMODE(path.stat().st_mode)
    assert mode == 0o600
    assert bridge.reset_bridge_session("a1", "chat:anchor")["reset"] is True
    assert bridge.get_mapped_session("a1", "chat:anchor") is None


def test_upstream_prompt_patch_removes_cli_instructions():
    # 在子进程语义下直接静态检查 entry 模板，避免真的 import 上游依赖
    src = Path("ethan/plugins/larkagentx/upstream_entry.py").read_text(encoding="utf-8")
    assert "lark send" not in src and "lark memory" not in src and "larkx.cli" not in src
    assert "DisabledCliBackend" in src and "our_get_backend" in src
    assert "enqueue_review" in src and "reply_fn" in src
    # 入口里的 main() 会用到 sys.stderr，缺少 import 会导致子进程启动即崩溃
    assert "import sys" in src


def test_upstream_entry_module_loads_with_stdlib_globals():
    import importlib.util

    spec = importlib.util.spec_from_file_location(
        "larkagentx_upstream_entry_check", "ethan/plugins/larkagentx/upstream_entry.py"
    )
    module = importlib.util.module_from_spec(spec)
    assert spec and spec.loader
    spec.loader.exec_module(module)
    assert module.sys.stderr is not None


# ── 桥接端到端（假 provider，不访问网络） ─────────────────────────

class _FakeProvider:
    model = "fake-model"

    async def chat(self, messages, tools=None, system=None, max_tokens=None, disable_thinking=False):
        from ethan.providers.base import Message as P
        self.last_messages = list(messages)
        self.last_tools = tools
        self.last_system = system
        return P(role="assistant", content="你好，这是受限回复")

    async def stream_chat(self, messages, tools=None, system=None):
        yield None


def test_run_bridge_end_to_end_with_fake_provider(monkeypatch):
    from ethan.core import agent as agent_mod
    provider = _FakeProvider()
    monkeypatch.setattr(agent_mod, "create_provider", lambda model=None: provider)
    # 会话 DB 在临时目录（isolated_config 已指向 tmp）
    from ethan.memory.session import _session_stores
    from ethan.plugins.larkagentx import bridge as bridge_mod
    _session_stores.clear()
    out = run(bridge_mod.run_bridge(
        {"account_id": "acc1", "session_key": "chat:anchor", "prompt": "你好", "chat_id": "c", "anchor": ""},
        owner_user_id="alice",
    ))
    assert out == {"ok": True, "text": "你好，这是受限回复"}
    # 工具只广播白名单
    names = {t.name for t in (provider.last_tools or [])}
    assert names <= {"get_weather", "lunar_calendar", "web_search"}
    # 系统提示不含用户私有 profile / 不注入私有记忆
    assert "user_profile" not in (provider.last_system or "")
    # 会话映射写入且持久化
    assert bridge_mod.get_mapped_session("acc1", "chat:anchor")
    # 第二次请求带历史
    out2 = run(bridge_mod.run_bridge(
        {"account_id": "acc1", "session_key": "chat:anchor", "prompt": "继续", "chat_id": "c", "anchor": ""},
        owner_user_id="alice",
    ))
    assert out2["text"] == "你好，这是受限回复"
    roles = [m.role for m in provider.last_messages]
    assert "user" in roles and "assistant" in roles
    # reset 后新会话
    old_sid = bridge_mod.get_mapped_session("acc1", "chat:anchor")
    assert bridge_mod.reset_bridge_session("acc1", "chat:anchor")["reset"] is True
    out3 = run(bridge_mod.run_bridge(
        {"account_id": "acc1", "session_key": "chat:anchor", "prompt": "新会话", "chat_id": "c", "anchor": ""},
        owner_user_id="alice",
    ))
    assert out3["ok"] is True
    assert bridge_mod.get_mapped_session("acc1", "chat:anchor") != old_sid
    from ethan.memory.session import _session_stores
    _session_stores.clear()


def test_run_bridge_never_leaks_exception_detail(monkeypatch):
    from ethan.core import agent as agent_mod
    def boom(model=None):
        raise RuntimeError("secret-token=sk-1234567890 /Users/secret")
    monkeypatch.setattr(agent_mod, "create_provider", boom)
    from ethan.plugins.larkagentx import bridge as bridge_mod

    class _Wrapper:
        def __init__(self, session):
            self.session = session

        async def load(self, sid):
            return None

        async def create(self, **kw):
            class _S:
                id = "s1"
                messages = []

            return _S()

        async def save_message(self, sid, msg):
            return 1
    async def fake_store(_path): return _Wrapper(None)
    monkeypatch.setattr(bridge_mod, "get_session_store", fake_store)
    with pytest.raises(bridge_mod.BridgeError) as exc:
        run(bridge_mod.run_bridge({"account_id": "a", "session_key": "k", "prompt": "hi"}, owner_user_id=""))
    assert int(exc.value.status_code) == 503
    assert "secret" not in exc.value.detail and "sk-" not in exc.value.detail


def test_bridge_requires_loopback_and_token(monkeypatch):
    import httpx
    from fastapi import FastAPI

    from ethan.plugins.larkagentx import router as router_mod

    app = FastAPI()
    app.include_router(router_mod.router, prefix="/api")

    async def call(client_host, token):
        async def fake_verify():
            return "owner"
        # direct dependency override for verify_token
        app.dependency_overrides[router_mod.verify_token] = fake_verify
        transport = httpx.ASGITransport(app=app, client=(client_host, 12345))
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as ac:
            return await ac.post(
                "/api/larkagentx/_bridge/run",
                json={"account_id": "a", "session_key": "k", "prompt": "hi"},
                headers={router_mod.BRIDGE_TOKEN_HEADER: token},
            )

    constants.update_state(runtime={"bridge_token": "tok", "pid": 1, "port": 1})
    cfg = config_mod.get_config()
    cfg.tools.larkagentx.enabled = True
    # non-loopback rejected
    r = run(call("10.0.0.5", "tok"))
    assert r.status_code == 403
    # wrong token rejected
    r = run(call("127.0.0.1", "bad"))
    assert r.status_code == 403
    # disabled rejected
    cfg.tools.larkagentx.enabled = False
    r = run(call("127.0.0.1", "tok"))
    assert r.status_code == 409


def test_enable_rolls_back_on_start_failure(monkeypatch):
    cfg = config_mod.get_config()
    cfg.tools.larkagentx.enabled = False
    cfg.tools.larkagentx.workdir = ""
    constants.update_state(owner_user_id=None)
    # 清理 state 中的 owner 键以便首次启用
    st = constants.read_state()
    st.pop("owner_user_id", None)
    constants.write_private_json(constants.state_path(), st)

    called = {"install": 0, "stop": 0, "cleanup": 0, "deploy": 0}
    monkeypatch.setattr(installer, "is_installed", lambda: True)

    async def failing_start(**kwargs):
        raise runtime.RuntimeError_("500", "启动失败")
    async def fake_stop(**kwargs):
        called["stop"] += 1
    monkeypatch.setattr(runtime, "start_runtime", failing_start)
    monkeypatch.setattr(runtime, "stop_runtime", fake_stop)
    monkeypatch.setattr(skills, "deploy_skill", lambda uid: called.__setitem__("deploy", called["deploy"] + 1) or {"deployed": True})
    monkeypatch.setattr(skills, "cleanup_skill", lambda uid: called.__setitem__("cleanup", called["cleanup"] + 1) or {"removed": True})
    with pytest.raises(runtime.RuntimeError_):
        run(service.enable_plugin())
    assert cfg.tools.larkagentx.enabled is False
    assert "owner_user_id" not in constants.read_state()
    assert called["deploy"] == 0
    assert called["cleanup"] == 1


def test_disable_cleans_skill_and_disables(monkeypatch):
    cfg = config_mod.get_config()
    cfg.tools.larkagentx.enabled = True
    constants.update_state(owner_user_id="")
    called = {"stop": 0, "cleanup": 0}
    async def fake_stop(**kwargs):
        called["stop"] += 1
    monkeypatch.setattr(runtime, "stop_runtime", fake_stop)
    monkeypatch.setattr(skills, "cleanup_skill", lambda uid: called.__setitem__("cleanup", called["cleanup"] + 1) or {"removed": True})
    async def wrapped(): return {"state": "stopped", "healthy": False, "started_at": None}
    monkeypatch.setattr(runtime, "runtime_status", wrapped)
    monkeypatch.setattr(installer, "is_installed", lambda: True)
    st = run(service.disable_plugin())
    assert config_mod.get_config().tools.larkagentx.enabled is False
    assert called["stop"] == 1 and called["cleanup"] == 1
    assert st["enabled"] is False


def test_memory_review_disabled_and_get_memory_shape(monkeypatch):
    cfg = config_mod.get_config()
    cfg.tools.larkagentx.enabled = True
    constants.update_state(owner_user_id="")
    async def fake_call(method, path, *, json_body=None, timeout=15.0):
        return {"entries": [], "used": 0, "limit": 1000}
    monkeypatch.setattr(runtime, "upstream_call", fake_call)
    async def ready():
        return None
    monkeypatch.setattr(service, "_ensure_runtime_ready", ready)
    mem = run(service.get_memory("a1"))
    assert mem["auto_review_disabled"] is True
    with pytest.raises(service.PluginError) as exc:
        run(service.memory_review("a1"))
    assert exc.value.status_code == 409


# ── 补充：配置/账号/权限/生命周期边界 ──────────────────────────────

def test_save_settings_rejects_bad_workdir_and_unknown_backend(monkeypatch):
    cfg = config_mod.get_config()
    cfg.tools.larkagentx.enabled = True
    constants.update_state(owner_user_id="")
    # workdir 不存在 → 400
    with pytest.raises(service.PluginError) as exc:
        run(service.save_settings({"workdir": "/definitely/not/a/real/dir/xyz"}))
    assert int(exc.value.status_code) == 400
    # 非法 backend
    with pytest.raises(service.PluginError) as exc2:
        run(service.save_settings({"backend": "codex"}))
    assert int(exc2.value.status_code) == 400


def test_push_failure_is_reported_and_save_does_not_claim_success(monkeypatch):
    cfg = config_mod.get_config()
    cfg.tools.larkagentx.enabled = True
    constants.update_state(owner_user_id="")

    async def fake_call(method, path, *, json_body=None, timeout=15.0):
        if method == "GET" and path == "/accounts":
            return [{"id": "a1"}]
        if method == "GET":
            return {"remark": "r", "autostart": False}
        raise UpstreamError("502", "token=secret-failed")

    monkeypatch.setattr(runtime, "upstream_call", fake_call)
    monkeypatch.setattr(installer, "is_installed", lambda: True)
    async def wrapped(): return {"state": "running", "healthy": True, "started_at": None}
    monkeypatch.setattr(runtime, "runtime_status", wrapped)
    with pytest.raises(service.PluginError) as exc:
        run(service.save_settings({"backend": "none"}))
    assert int(exc.value.status_code) == 502
    assert "secret" not in exc.value.detail


def test_account_action_validates_account_id_and_requires_running(monkeypatch):
    cfg = config_mod.get_config()
    cfg.tools.larkagentx.enabled = True
    constants.update_state(owner_user_id="")
    monkeypatch.setattr(installer, "is_installed", lambda: True)
    async def stopped(): return {"state": "stopped", "healthy": False, "started_at": None}
    monkeypatch.setattr(runtime, "runtime_status", stopped)
    with pytest.raises(service.PluginError) as exc:
        run(service.account_action("good", "start"))
    assert int(exc.value.status_code) == 409
    async def ready():
        return None
    monkeypatch.setattr(service, "_ensure_runtime_ready", ready)
    with pytest.raises(service.PluginError) as exc2:
        run(service.account_action("bad id!", "start"))
    assert int(exc2.value.status_code) == 400


def test_enable_requires_owner_profile(monkeypatch):
    cfg = config_mod.get_config()
    cfg.tools.larkagentx.enabled = False
    constants.update_state(owner_user_id="alice")
    from ethan.core.context import set_user_id
    set_user_id("bob")
    try:
        with pytest.raises(service.PluginError) as exc:
            run(service.enable_plugin())
        assert int(exc.value.status_code) == 403
    finally:
        set_user_id("")


def test_bridge_run_rejects_bad_account_or_session_lengths():
    with pytest.raises(bridge.BridgeError) as exc:
        run(bridge.run_bridge({"account_id": "a" * 65, "session_key": "k", "prompt": "hi"}, owner_user_id=""))
    assert int(exc.value.status_code) == 400
    with pytest.raises(bridge.BridgeError) as exc2:
        run(bridge.run_bridge({"account_id": "a", "session_key": "k" * 201, "prompt": "hi"}, owner_user_id=""))
    assert int(exc2.value.status_code) == 400


# ── agent tools ──────────────────────────────────────────────────

def test_agent_tools_hidden_until_plugin_enabled(monkeypatch):
    from ethan.core.agent_factory import build_tool_registry

    cfg = config_mod.get_config()
    cfg.tools.larkagentx.enabled = False
    names = {t.name for t in build_tool_registry().all()}
    assert not any(n.startswith("larkagentx_") for n in names)

    cfg.tools.larkagentx.enabled = True
    names = {t.name for t in build_tool_registry().all()}
    assert {
        "larkagentx_list_accounts", "larkagentx_list_chats",
        "larkagentx_chat_messages", "larkagentx_send_message", "larkagentx_memory",
        "larkagentx_get_settings", "larkagentx_update_settings",
        "larkagentx_set_chat_trigger",
    } <= names


def test_agent_tools_enforce_enabled_guard(monkeypatch):
    from ethan.tools.builtin.larkagentx_tools import LarkAgentxListAccountsTool

    cfg = config_mod.get_config()
    cfg.tools.larkagentx.enabled = False
    out = run(LarkAgentxListAccountsTool().run())
    assert "未启用" in out


def test_agent_tools_proxy_and_sanitize(monkeypatch):
    from ethan.tools.builtin.larkagentx_tools import (
        LarkAgentxChatMessagesTool,
        LarkAgentxListChatsTool,
        LarkAgentxSendMessageTool,
    )

    cfg = config_mod.get_config()
    cfg.tools.larkagentx.enabled = True
    constants.update_state(owner_user_id="")
    monkeypatch.setattr(service, "_ensure_runtime_ready", lambda: asyncio.sleep(0))

    seen = {}

    async def fake_call(method, path, *, json_body=None, timeout=15.0):
        seen["call"] = (method, path, json_body)
        if path.endswith("/chats"):
            return [{
                "chat_id": "c1", "name": "群", "chat_type": 3, "count": 2,
                "last_content": "hi", "avatar": "/avatars/secret",
            }]
        if "/messages" in path and method == "GET":
            return {"has_more": False, "messages": [{
                "id": 1, "msg_id": "m1", "time": 100, "direction": "in",
                "sender": "张三", "content": "你好", "avatar_url": "http://secret",
            }]}
        if method == "POST":
            return {"msg_id": "m2"}
        return {}

    monkeypatch.setattr(runtime, "upstream_call", fake_call)

    chats = json.loads(run(LarkAgentxListChatsTool().run(limit=10)))
    assert chats == [{"chat_id": "c1", "name": "群", "chat_type": 3, "count": 2, "last_content": "hi"}]
    assert "secret" not in json.dumps(chats)

    msgs = json.loads(run(LarkAgentxChatMessagesTool().run(chat_id="c1", limit=5)))
    assert msgs["messages"][0]["content"] == "你好"
    assert "secret" not in json.dumps(msgs)
    assert "anchor" not in seen["call"][1]

    sent = json.loads(run(LarkAgentxSendMessageTool().run(chat_id="c1", text="收到")))
    assert sent == {"ok": True, "msg_id": "m2"}
    assert seen["call"][0] == "POST" and seen["call"][2] == {"text": "收到"}


def test_send_and_memory_tools_need_consent_and_validate(monkeypatch):
    from ethan.tools.builtin.larkagentx_tools import LarkAgentxMemoryTool, LarkAgentxSendMessageTool

    send = LarkAgentxSendMessageTool()
    assert send.side_effect is True
    assert send.consent_check(account_id="default", chat_id="c1") and "c1" in send.consent_check(account_id="default", chat_id="c1")
    assert send.consent_scope(account_id="default", chat_id="c1") != send.consent_scope(account_id="default", chat_id="c2")

    mem = LarkAgentxMemoryTool()
    assert mem.side_effect is True
    assert mem.consent_check(action="list") is None
    assert mem.consent_check(action="add", account_id="default")

    cfg = config_mod.get_config()
    cfg.tools.larkagentx.enabled = True
    constants.update_state(owner_user_id="")
    monkeypatch.setattr(service, "_ensure_runtime_ready", lambda: asyncio.sleep(0))
    out = run(mem.run(action="add", text="  "))
    assert "需要非空 text" in out
    out2 = run(mem.run(action="update", index=0, text="x"))
    assert "需要 index" in out2


def test_service_chat_helpers_validate_ids():
    cfg = config_mod.get_config()
    cfg.tools.larkagentx.enabled = True
    constants.update_state(owner_user_id="")
    async def ready():
        return None
    original = service._ensure_runtime_ready
    service._ensure_runtime_ready = ready
    try:
        with pytest.raises(service.PluginError) as exc:
            run(service.list_chat_messages("bad id!", "c1"))
        assert int(exc.value.status_code) == 400
        with pytest.raises(service.PluginError) as exc2:
            run(service.send_message("default", "c1", "   "))
        assert int(exc2.value.status_code) == 400
        with pytest.raises(service.PluginError) as exc3:
            run(service.list_topics("default", ""))
        assert int(exc3.value.status_code) == 400
    finally:
        service._ensure_runtime_ready = original


def test_on_startup_deploys_skill_even_when_runtime_running(monkeypatch):
    cfg = config_mod.get_config()
    cfg.tools.larkagentx.enabled = True
    constants.update_state(owner_user_id="")
    monkeypatch.setattr(installer, "is_installed", lambda: True)
    deployed = []
    monkeypatch.setattr(service.skills, "deploy_skill", lambda uid: deployed.append(uid) or {"deployed": True})
    async def running():
        return {"state": "running", "healthy": True, "started_at": None}
    monkeypatch.setattr(runtime, "runtime_status", running)
    async def no_start(**kw):
        raise AssertionError("runtime already running, should not restart")
    monkeypatch.setattr(runtime, "start_runtime", no_start)
    run(service.on_startup())
    assert len(deployed) == 1
