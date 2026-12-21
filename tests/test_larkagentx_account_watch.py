"""LarkAgentX account.json 热加载与设置查看/会话触发工具测试（全部离线）。"""
from __future__ import annotations

import asyncio
import json

import pytest

from ethan.core import config as config_mod
from ethan.core.config_parts.models import LarkAgentXConfig
from ethan.plugins.larkagentx import constants, installer, monitor, runtime, service


@pytest.fixture(autouse=True)
def isolated_config(tmp_path, monkeypatch):
    cfg_dir = tmp_path / ".ethan"
    cfg_dir.mkdir()
    monkeypatch.setattr(config_mod, "CONFIG_DIR", cfg_dir)
    monkeypatch.setattr("ethan.core.paths.CONFIG_DIR", cfg_dir)
    monkeypatch.setattr("ethan.skills.loader.CONFIG_DIR", cfg_dir)
    cfg = config_mod.Config()
    cfg.tools.larkagentx = LarkAgentXConfig()
    monkeypatch.setattr(config_mod, "_config", cfg)
    monitor.reset_state()
    yield cfg_dir
    monitor.reset_state()


def run(coro):
    return asyncio.run(coro)


def _write_account(account_id: str, meta: dict) -> None:
    directory = constants.home_dir() / "accounts" / account_id
    directory.mkdir(parents=True, exist_ok=True)
    (directory / "credentials.json").write_text("{}", encoding="utf-8")
    (directory / "account.json").write_text(json.dumps(meta, ensure_ascii=False), encoding="utf-8")


def _read_meta(account_id: str) -> dict:
    return json.loads(monitor.account_file(account_id).read_text(encoding="utf-8"))


def _fake_upstream(puts, *, write_back=True, on_call=None):
    """模拟上游 PUT settings：成功时把 settings 与 remark/autostart 写回 account.json。"""
    async def fake_call(method, path, *, json_body=None, timeout=15.0):
        puts.append((method, path, json_body))
        if on_call is not None:
            result = on_call(method, path, json_body)
            if result is not None:
                return result
        if method == "PUT" and path.endswith("/settings") and write_back:
            account_id = path.split("/")[2]
            meta = _read_meta(account_id)
            body = dict(json_body or {})
            settings = {k: v for k, v in body.items() if k not in ("remark", "autostart")}
            meta["name"] = body.get("remark", meta.get("name", ""))
            meta["autostart"] = bool(body.get("autostart", False))
            meta["settings"] = settings
            _write_account(account_id, meta)
        return {"applied": True}
    return fake_call


def _setup_cfg(monkeypatch, *, exclude=(), group_at_only=False, mark_read=True):
    cfg = config_mod.get_config().tools.larkagentx
    cfg.enabled = True
    cfg.exclude_chats = list(exclude)
    cfg.group_at_only = group_at_only
    cfg.mark_read = mark_read
    constants.update_state(owner_user_id="")
    monkeypatch.setattr(installer, "is_installed", lambda: True)
    return cfg


def test_first_takeover_pushes_config_baseline_and_then_stays_quiet(monkeypatch):
    cfg = _setup_cfg(monkeypatch, exclude=["111"], group_at_only=True, mark_read=False)
    _write_account("a123", {"name": "我的号", "autostart": True, "pending": False})
    puts = []
    monkeypatch.setattr(runtime, "upstream_call", _fake_upstream(puts))
    errors = run(monitor.reconcile(cfg))
    assert errors == []
    assert len(puts) == 1
    method, path, body = puts[0]
    assert method == "PUT" and path == "/accounts/a123/settings"
    assert body["remark"] == "我的号" and body["autostart"] is True
    assert body["mark_read"] is False
    assert body["triggers"]["group_at_only"] is True
    assert body["triggers"]["exclude_chats"] == ["111"]
    assert monitor.current_overrides("a123") == {}
    sync = json.loads(monitor.sync_path().read_text(encoding="utf-8"))
    assert sync["accounts"]["a123"]["snapshot"]["mark_read"] is False

    # 再次 reconcile 不重复 PUT
    errors = run(monitor.reconcile(cfg))
    assert errors == [] and len(puts) == 1


def test_manual_account_json_edit_hot_pushes_and_survives_other_config_changes(monkeypatch):
    cfg = _setup_cfg(monkeypatch, exclude=["111"])
    _write_account("a123", {"name": "我的号", "autostart": False, "pending": False})
    puts = []
    monkeypatch.setattr(runtime, "upstream_call", _fake_upstream(puts))
    run(monitor.reconcile(cfg))
    assert len(puts) == 1

    # 手动在 account.json 里追加 settings 覆盖
    meta = _read_meta("a123")
    meta["settings"] = {"mark_read": False, "triggers": {"group_at_only": True, "keywords": ["天气"]}}
    _write_account("a123", meta)
    errors = run(monitor.reconcile(cfg))
    assert errors == []
    assert len(puts) == 2
    body = puts[-1][2]
    assert body["mark_read"] is False
    assert body["triggers"]["group_at_only"] is True
    assert body["triggers"]["keywords"] == ["天气"]
    assert body["triggers"]["exclude_chats"] == ["111"]  # 基线字段仍在
    assert monitor.current_overrides("a123") == {
        "mark_read": False,
        "triggers": {"group_at_only": True, "keywords": ["天气"]},
    }

    # 插件其它字段变化时，手动覆盖保留
    cfg.ack_reaction = True
    errors = run(monitor.reconcile(cfg))
    assert errors == [] and len(puts) == 3
    body = puts[-1][2]
    assert body["ack_reaction"] is True
    assert body["mark_read"] is False
    assert body["triggers"]["group_at_only"] is True

    # 手动改回基线值 → 撤销覆盖并推送基线
    meta = _read_meta("a123")
    meta["settings"] = {"mark_read": True, "triggers": {"group_at_only": False, "keywords": ["天气"]}}
    _write_account("a123", meta)
    errors = run(monitor.reconcile(cfg))
    assert errors == [] and len(puts) == 4
    body = puts[-1][2]
    assert body["mark_read"] is True
    assert body["triggers"]["group_at_only"] is False
    assert monitor.current_overrides("a123") == {"triggers": {"keywords": ["天气"]}}


def test_manual_edit_preserves_remark_autostart_and_survives_settings_save(monkeypatch):
    cfg = _setup_cfg(monkeypatch)
    _write_account("a123", {"name": "我的号", "autostart": True, "pending": False})
    puts = []

    def _on_call(method, path, body):
        if method == "GET" and path == "/accounts":
            return [{"id": "a123"}]
        if method == "GET" and path == "/accounts/a123/settings":
            return {"remark": "我的号", "autostart": True}
        return None

    monkeypatch.setattr(runtime, "upstream_call", _fake_upstream(puts, on_call=_on_call))

    async def running():
        return {"state": "running", "healthy": True, "started_at": None}

    monkeypatch.setattr(runtime, "runtime_status", running)

    run(monitor.reconcile(cfg))
    assert len(puts) == 1
    meta = _read_meta("a123")
    meta["settings"] = {"deny_reply": "稍后回复"}
    _write_account("a123", meta)
    run(monitor.reconcile(cfg))
    assert puts[-1][2]["deny_reply"] == "稍后回复"

    # 设置页手动保存：保留账号手动覆盖与 remark/autostart，只更新基线
    res = run(service.save_settings({"keywords": ["提醒"]}))
    assert res["ok"] is True
    put = [p for p in puts if p[0] == "PUT"][-1][2]
    assert put["remark"] == "我的号" and put["autostart"] is True
    assert put["deny_reply"] == "稍后回复"
    assert put["triggers"]["keywords"] == ["提醒"]
    assert monitor.current_overrides("a123") == {"deny_reply": "稍后回复"}

    # 基线改到与手动覆盖一致时，旧覆盖自动撤销
    res = run(service.save_settings({"deny_reply": "稍后回复"}))
    assert res["ok"] is True
    assert monitor.current_overrides("a123") == {}


def test_invalid_account_json_is_reported_and_does_not_push(monkeypatch):
    cfg = _setup_cfg(monkeypatch)
    directory = constants.home_dir() / "accounts" / "a123"
    directory.mkdir(parents=True)
    (directory / "credentials.json").write_text("{}", encoding="utf-8")
    (directory / "account.json").write_text("{broken", encoding="utf-8")
    puts = []

    async def fake_call(method, path, *, json_body=None, timeout=15.0):
        puts.append((method, path, json_body))
        return await _fake_upstream([])(method, path, json_body=json_body, timeout=timeout)

    monkeypatch.setattr(runtime, "upstream_call", fake_call)
    errors = run(monitor.reconcile(cfg))
    assert len(errors) == 1 and "解析失败" in errors[0]
    assert puts == [] and "解析失败" in monitor.last_errors()["a123"]


def test_upstream_error_is_recorded_and_retried_next_round(monkeypatch):
    cfg = _setup_cfg(monkeypatch)
    _write_account("a123", {"name": "号", "pending": False})
    attempts = []

    async def fake_call(method, path, *, json_body=None, timeout=15.0):
        attempts.append((method, path, json_body))
        if len(attempts) == 1:
            raise runtime.UpstreamError("422", "bad triggers")
        return await _fake_upstream([])(method, path, json_body=json_body, timeout=timeout)

    monkeypatch.setattr(runtime, "upstream_call", fake_call)
    errors = run(monitor.reconcile(cfg))
    assert errors and "bad triggers" in errors[0]
    assert monitor.last_errors().get("a123")
    assert "snapshot" not in json.loads(monitor.sync_path().read_text()) if monitor.sync_path().exists() else True
    errors = run(monitor.reconcile(cfg))
    assert errors == [] and len(attempts) == 2
    assert monitor.last_errors() == {}


def test_enable_starts_watcher_and_disable_stops_it(monkeypatch):
    _setup_cfg(monkeypatch)
    _write_account("a123", {"name": "号", "pending": False})
    puts = []
    monkeypatch.setattr(runtime, "upstream_call", _fake_upstream(puts))

    async def running():
        return {"state": "running", "healthy": True, "started_at": None}

    async def fake_start(**kw):
        return {"running": True}

    async def fake_stop(**kw):
        return None

    monkeypatch.setattr(runtime, "runtime_status", running)
    monkeypatch.setattr(runtime, "start_runtime", fake_start)
    monkeypatch.setattr(runtime, "stop_runtime", fake_stop)
    monkeypatch.setattr(service.skills, "deploy_skill", lambda uid: {"deployed": True})
    monkeypatch.setattr(service.skills, "cleanup_skill", lambda uid: {"removed": True})

    async def scenario():
        await service.enable_plugin()
        assert monitor._watcher_task is not None and not monitor._watcher_task.done()
        await service.disable_plugin()
        assert monitor._watcher_task is None

    run(scenario())


def test_watch_loop_reconciles_only_when_enabled_and_running(monkeypatch):
    cfg = _setup_cfg(monkeypatch)
    _write_account("a123", {"name": "号", "pending": False})
    puts = []
    states = {"state": "stopped"}

    async def fake_status():
        return {"state": states["state"], "healthy": states["state"] == "running", "started_at": None}

    monkeypatch.setattr(runtime, "upstream_call", _fake_upstream(puts))
    monkeypatch.setattr(runtime, "runtime_status", fake_status)
    monkeypatch.setattr(monitor, "POLL_INTERVAL", 0.01)

    async def scenario():
        task = asyncio.create_task(monitor.watch(lambda: cfg))
        await asyncio.sleep(0.05)
        assert puts == []  # runtime stopped → 不推送
        states["state"] = "running"
        for _ in range(100):
            await asyncio.sleep(0.01)
            if puts:
                break
        assert len(puts) == 1
        await asyncio.sleep(0.05)
        assert len(puts) == 1  # 不重复推送
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    run(scenario())


def test_get_settings_tool_is_readonly_and_hides_secrets(monkeypatch):
    from ethan.tools.builtin.larkagentx_tools import LarkAgentxGetSettingsTool

    _setup_cfg(monkeypatch, exclude=["111"], group_at_only=True)

    async def ready():
        return None

    monkeypatch.setattr(service, "_ensure_runtime_ready", ready)
    monitor.record_pushed(
        "a123",
        {**service._plugin_cfg().model_dump(), "triggers": {"group_at_only": True}},
        {"triggers": {"group_at_only": True}},
    )

    async def fake_call(method, path, *, json_body=None, timeout=15.0):
        assert method == "GET"
        return {
            "remark": "号", "autostart": False, "agent_backend": "claude",
            "agent_model": "", "workdir": "", "agent_timeout": 7200, "system_prompt": "",
            "context_scope": "anchor", "mark_read": True, "reply_in_topic": True,
            "reply_mode": "direct", "reply_signature": "", "ack_reaction": False,
            "deny_reply": "", "memory_enabled": False, "memory_review_at": "00:00",
            "triggers": {
                "prefix": "", "chat_types": [], "include_chats": [], "exclude_chats": ["111"],
                "include_senders": [], "exclude_senders": [], "keywords": [],
                "group_at_only": True, "dm_enabled": True, "self_chat_enabled": False,
            },
            "web_token": "secret-token", "cookies": ["secret"],
        }

    monkeypatch.setattr(runtime, "upstream_call", fake_call)
    tool = LarkAgentxGetSettingsTool()
    assert tool.side_effect is False
    out = json.loads(run(tool.run(account_id="a123")))
    assert out["account_id"] == "a123"
    assert out["plugin"]["exclude_chats"] == ["111"]
    assert out["account_effective"]["backend"] == "ethan"
    assert out["account_effective"]["group_at_only"] is True
    assert out["account_effective"]["remark"] == "号"
    assert out["manual_overrides"] == {"triggers": {"group_at_only": True}}
    assert out["account_file"].endswith("accounts/a123/account.json")
    flat = json.dumps(out)
    assert "secret-token" not in flat and "cookies" not in flat and "web_token" not in flat


def test_set_chat_trigger_tool_updates_upstream_and_records_override(monkeypatch):
    from ethan.tools.builtin.larkagentx_tools import LarkAgentxSetChatTriggerTool

    _setup_cfg(monkeypatch)
    _write_account("a123", {"name": "号", "pending": False})

    async def ready():
        return None

    monkeypatch.setattr(service, "_ensure_runtime_ready", ready)
    calls = []

    async def fake_call(method, path, *, json_body=None, timeout=15.0):
        calls.append((method, path, json_body))
        if path == "/accounts":
            return [{"id": "a123"}]
        if path == "/accounts/a123/settings":
            return {"remark": "号", "autostart": False}
        if path == "/accounts/a123/chats/999/agent":
            meta = _read_meta("a123")
            settings = dict(meta.get("settings") or {})
            triggers = dict(settings.get("triggers") or {})
            triggers["exclude_chats"] = ["999"]
            settings["triggers"] = triggers
            meta["settings"] = settings
            _write_account("a123", meta)
            return {"agent_enabled": False}
        return {"applied": True}

    monkeypatch.setattr(runtime, "upstream_call", fake_call)
    tool = LarkAgentxSetChatTriggerTool()
    assert tool.side_effect is True
    assert "开启" in tool.consent_check(chat_id="999", enabled=True)
    assert "关闭" in tool.consent_check(chat_id="999", enabled=False)
    assert tool.consent_scope(chat_id="999") != tool.consent_scope(chat_id="888")

    out = json.loads(run(tool.run(chat_id="999", enabled=False, account_id="a123")))
    assert out["ok"] is True and out["agent_enabled"] is False
    assert calls[0] == ("PUT", "/accounts/a123/chats/999/agent", {"enabled": False})
    # 上游改 account.json 后由 plugin 侧登记为手动覆盖
    assert out["manual_overrides"] == {"triggers": {"exclude_chats": ["999"]}}

    out_bad = run(tool.run(chat_id="   ", enabled=False, account_id="a123"))
    assert "非法 chat_id" in out_bad


def test_on_startup_running_aligns_account_settings(monkeypatch):
    _setup_cfg(monkeypatch, exclude=["111"], group_at_only=True)
    _write_account("a123", {"name": "号", "pending": False})
    deployed = []
    monkeypatch.setattr(service.skills, "deploy_skill", lambda uid: deployed.append(uid))
    puts = []

    async def running():
        return {"state": "running", "healthy": True, "started_at": None}

    async def no_start(**kw):
        raise AssertionError("should not restart running runtime")

    monkeypatch.setattr(runtime, "runtime_status", running)
    monkeypatch.setattr(runtime, "start_runtime", no_start)
    monkeypatch.setattr(runtime, "upstream_call", _fake_upstream(puts))
    run(service.on_startup())
    assert deployed == [""]
    assert len(puts) == 1
    body = puts[0][2]
    assert body["triggers"]["exclude_chats"] == ["111"]
    assert body["triggers"]["group_at_only"] is True
    # on_shutdown 取消 watcher 不报错
    run(service.on_shutdown())


def test_update_settings_tool_merges_overrides_and_null_resets(monkeypatch):
    from ethan.tools.builtin.larkagentx_tools import LarkAgentxUpdateSettingsTool

    _setup_cfg(monkeypatch, exclude=["111"], group_at_only=True)
    _write_account("a123", {"name": "号", "pending": False})
    puts = []

    async def ready():
        return None

    monkeypatch.setattr(service, "_ensure_runtime_ready", ready)

    async def fake_call(method, path, *, json_body=None, timeout=15.0):
        if method == "GET" and path == "/accounts/a123/settings":
            meta = _read_meta("a123")
            body = {
                "remark": meta.get("name", ""),
                "autostart": bool(meta.get("autostart", False)),
                **{k: v for k, v in (meta.get("settings") or {}).items()},
            }
            return body
        if method == "PUT" and path == "/accounts/a123/settings":
            puts.append(json_body)
            meta = _read_meta("a123")
            body = dict(json_body or {})
            meta["name"] = body.get("remark", meta.get("name", ""))
            meta["autostart"] = bool(body.get("autostart", False))
            meta["settings"] = {k: v for k, v in body.items() if k not in ("remark", "autostart")}
            _write_account("a123", meta)
            return {"applied": True}
        return {"applied": True}

    monkeypatch.setattr(runtime, "upstream_call", fake_call)
    tool = LarkAgentxUpdateSettingsTool()
    assert tool.side_effect is True
    assert "a123" in tool.consent_check(account_id="a123", updates={"mark_read": False})
    assert tool.consent_scope(account_id="a123", updates={"mark_read": False}) != tool.consent_scope(
        account_id="a123", updates={"ack_reaction": True}
    )
    assert tool.consent_scope(account_id="a123", updates={"mark_read": False}) != tool.consent_scope(
        account_id="a123", updates={"mark_read": True}
    )

    out = json.loads(run(tool.run(updates={"mark_read": False}, account_id="a123")))
    assert out["ok"] is True
    assert out["manual_overrides"]["mark_read"] is False
    assert puts[-1]["mark_read"] is False
    assert puts[-1]["triggers"]["exclude_chats"] == ["111"]  # 基线保留
    assert puts[-1]["remark"] == "号" and puts[-1]["autostart"] is False

    out2 = json.loads(run(tool.run(updates={"triggers": {"group_at_only": False}}, account_id="a123")))
    assert out2["manual_overrides"] == {
        "mark_read": False,
        "triggers": {"group_at_only": False},
    }
    assert out2["account_effective"]["group_at_only"] is False
    assert out2["account_effective"]["backend"] == "ethan"

    out3 = json.loads(
        run(tool.run(updates={"mark_read": None, "triggers": None}, account_id="a123"))
    )
    assert out3["manual_overrides"] == {}
    assert out3["account_effective"]["mark_read"] is True
    assert out3["account_effective"]["group_at_only"] is True

    bad = run(tool.run(updates={"nope": 1}, account_id="a123"))
    assert "不支持的设置字段" in bad
    bad2 = run(tool.run(updates={"triggers": {"nope": 1}}, account_id="a123"))
    assert "不支持的 triggers 字段" in bad2
    bad3 = run(tool.run(updates="[]", account_id="a123"))
    assert "必须是对象" in bad3
    bad4 = run(tool.run(updates={"reply_mode": "bogus"}, account_id="a123"))
    assert "设置校验失败" in bad4
