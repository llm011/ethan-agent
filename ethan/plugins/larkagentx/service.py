"""LarkAgentX 插件编排：启用/禁用、设置推送、账号/登录/记忆代理。"""
from __future__ import annotations

import asyncio
import inspect
import os
import re
import threading
from typing import Any

from ethan.core import install_status
from ethan.core.config import get_config, update_config
from ethan.core.config_parts.models import LarkAgentXConfig
from ethan.core.context import get_user_id
from ethan.plugins.larkagentx import installer, monitor, runtime, skills
from ethan.plugins.larkagentx.constants import (
    ACCOUNT_ID_RE,
    UPSTREAM_PIN,
    UPSTREAM_VERSION,
    read_state,
    sanitize_error,
    update_state,
)
from ethan.plugins.larkagentx.runtime import UpstreamError
from ethan.plugins.larkagentx.settings import from_upstream_settings

_LOCK = threading.Lock()
_INSTALL_KEY = "larkagentx"


def _invalidate_tools() -> None:
    """插件开关改变注册工具集：清 ToolRegistry 缓存让下一条消息立即生效。"""
    try:
        from ethan.core.agent_factory import invalidate_tool_cache

        invalidate_tool_cache()
    except Exception:  # noqa: BLE001
        pass
_ACCOUNT_ID_RE = re.compile(ACCOUNT_ID_RE)

_LOGIN_KEYS = ("account_id", "state", "message", "qr", "attempt")
_ACCOUNT_KEYS = (
    "id", "name", "remark", "region", "region_label", "autostart",
    "has_credentials", "saved_at", "state", "error", "backend", "queue",
)


class PluginError(RuntimeError):
    def __init__(self, status_code: int | str, detail: str):
        super().__init__(detail)
        self.status_code = int(status_code)
        self.detail = detail


def _plugin_cfg() -> LarkAgentXConfig:
    return get_config().tools.larkagentx


def _owner() -> str | None:
    state = read_state()
    if "owner_user_id" in state:
        return str(state.get("owner_user_id") or "")
    return None


def _is_owner(user_id: str | None = None) -> bool:
    owner = _owner()
    uid = get_user_id() if user_id is None else user_id
    return owner is None or owner == (uid or "")


def _require_owner(user_id: str | None = None) -> None:
    if not _is_owner(user_id):
        raise PluginError("403", "LarkAgentX 插件仅由启用它的 profile 管理")


def _require_enabled(user_id: str | None = None) -> None:
    _require_owner(user_id)
    if not _plugin_cfg().enabled:
        raise PluginError("409", "LarkAgentX 插件未启用")


def _status_fields_safe() -> dict[str, Any]:
    return {
        "enabled": bool(_plugin_cfg().enabled),
        "installed": installer.is_installed(),
        "version": UPSTREAM_VERSION,
        "pin": UPSTREAM_PIN,
        "can_manage": _is_owner(),
        "skill": skills.skill_status(get_user_id()) if _is_owner() else {"deployed": False, "modified": False},
    }


async def get_status() -> dict[str, Any]:
    status = _status_fields_safe()
    if status["enabled"] and status["installed"]:
        rt = await runtime.runtime_status()
        status["runtime"] = rt["state"]
        status["healthy"] = rt["healthy"]
        status["started_at"] = rt.get("started_at")
    else:
        status["runtime"] = "not_installed" if not status["installed"] else "stopped"
        status["healthy"] = False
        status["started_at"] = None
    status["error"] = _status_error(status)
    return status


def _status_error(status: dict[str, Any]) -> str | None:
    if not status.get("can_manage"):
        return "LarkAgentX 插件由其他 profile 启用，当前 profile 仅可查看"
    if status["enabled"] and not status["installed"]:
        return "LarkAgentX 尚未安装，请在插件页重试安装"
    if status["enabled"] and status["installed"] and status["runtime"] != "running":
        return "LarkAgentX 服务未运行"
    if status.get("skill", {}).get("modified"):
        return "当前 profile 的 larkagentx Skill 已被修改，停用时会保留"
    return None


def get_plugin_settings() -> dict[str, Any]:
    return _plugin_cfg().model_dump()


async def _push_settings_to_accounts(cfg: LarkAgentXConfig) -> list[str]:
    """把插件设置推给所有现有上游账号，保留 remark/autostart 与账号级手动覆盖。"""
    accounts = await runtime.upstream_call("GET", "/accounts")
    errors: list[str] = []
    if not isinstance(accounts, list):
        return errors
    for account in accounts:
        if not isinstance(account, dict) or not account.get("id"):
            continue
        account_id = str(account["id"])
        current = await runtime.upstream_call("GET", f"/accounts/{account_id}/settings")
        remark = str((current or {}).get("remark") or "")
        autostart = bool((current or {}).get("autostart", False))
        try:
            payload, overrides = monitor.desired_push(
                cfg,
                account_id,
                remark=remark,
                autostart=autostart,
            )
        except ValueError as exc:
            errors.append(f"账号 {account_id}: {sanitize_error(str(exc), 120)}")
            continue
        try:
            await runtime.upstream_call(
                "PUT",
                f"/accounts/{account_id}/settings",
                json_body=payload,
            )
        except UpstreamError as exc:
            errors.append(f"账号 {account_id}: {sanitize_error(exc.detail, 120)}")
            continue
        monitor.record_pushed(account_id, payload, overrides)
    return errors


async def save_settings(payload: dict[str, Any]) -> dict[str, Any]:
    """保存插件级配置；启用且运行中时推送到所有账号并诚实报告失败。"""
    _require_owner()
    try:
        new_cfg = LarkAgentXConfig.model_validate({**_plugin_cfg().model_dump(), **payload, "enabled": _plugin_cfg().enabled})
    except Exception as exc:
        raise PluginError("400", f"配置校验失败: {sanitize_error(str(exc), 200)}") from exc
    if new_cfg.backend == "ethan":
        pass
    workdir = new_cfg.workdir.strip()
    if workdir:
        import os
        if not os.path.isdir(workdir):
            raise PluginError("400", f"工作目录不存在: {sanitize_error(workdir, 120)}")
        new_cfg.workdir = workdir
    errors: list[str] = []
    if new_cfg.enabled and installer.is_installed():
        rt = await runtime.runtime_status()
        if rt["state"] == "running":
            try:
                errors = await _push_settings_to_accounts(new_cfg)
            except UpstreamError as exc:
                raise PluginError(exc.status_code, sanitize_error(exc.detail, 200)) from exc
    def _mutate(c):
        c.tools.larkagentx = new_cfg
        return c
    update_config(_mutate)
    if errors:
        raise PluginError("502", "已保存插件配置，但推送到账号失败: " + "; ".join(errors[:3]))
    return {"ok": True, "settings": new_cfg.model_dump(), "status": await get_status()}


async def install_only() -> dict[str, Any]:
    _require_owner()
    install_status.begin(_INSTALL_KEY, "安装 LarkAgentX")
    try:
        result = await _run_install()
    except installer.InstallError as exc:
        install_status.finish(_INSTALL_KEY, sanitize_error(str(exc), 300))
        raise PluginError("500", sanitize_error(str(exc), 300)) from exc
    except Exception as exc:
        install_status.finish(_INSTALL_KEY, sanitize_error(str(exc), 300))
        raise
    install_status.finish(_INSTALL_KEY)
    return {"ok": True, **result, "status": await get_status()}


def _safe_account(data: dict[str, Any]) -> dict[str, Any]:
    safe: dict[str, Any] = {}
    for key in _ACCOUNT_KEYS:
        if key in data:
            safe[key] = data[key]
    login = data.get("login")
    if isinstance(login, dict):
        safe["login"] = {k: login.get(k) for k in _LOGIN_KEYS if k in login}
    else:
        safe["login"] = None
    backend = safe.get("backend")
    if backend in ("claude", "ethan"):
        safe["backend"] = "ethan"
    return safe


def _safe_login(data: dict[str, Any]) -> dict[str, Any]:
    return {k: data.get(k) for k in _LOGIN_KEYS if k in data}


def _valid_account_id(account_id: str) -> str:
    if not isinstance(account_id, str) or not _ACCOUNT_ID_RE.match(account_id):
        raise PluginError("400", "非法账号 id")
    return account_id


async def _resolve_account_id(account_id: str | None) -> str:
    """把空值 / "default" 解析成真实账号 id；多账号无法自动判断时提示先列账号。"""
    raw = str(account_id or "").strip()
    if raw and raw != "default":
        return _valid_account_id(raw)
    try:
        data = await runtime.upstream_call("GET", "/accounts")
    except UpstreamError:
        return "default"
    if not isinstance(data, list):
        return "default"
    accounts = [a for a in data if isinstance(a, dict) and a.get("id")]
    if not accounts:
        return "default"
    if len(accounts) == 1:
        return _valid_account_id(str(accounts[0]["id"]))
    running = [a for a in accounts if a.get("state") == "running"]
    if len(running) == 1:
        return _valid_account_id(str(running[0]["id"]))
    creds = [a for a in accounts if a.get("has_credentials")]
    if len(creds) == 1:
        return _valid_account_id(str(creds[0]["id"]))
    ids = ", ".join(str(a["id"]) for a in accounts[:5])
    raise PluginError("400", f"存在多个账号，请先调用 larkagentx_list_accounts 获取 account_id 再传（可用: {ids}）")


def _install_log(line: str) -> None:
    install_status.log(_INSTALL_KEY, line)


async def _run_install() -> dict[str, Any]:
    """调用 installer.install 并兼容不接受 on_log 的测试替身。"""
    params = inspect.signature(installer.install).parameters
    supports_log = "on_log" in params or any(
        p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values()
    )
    if supports_log:
        return await asyncio.to_thread(installer.install, on_log=_install_log)
    return await asyncio.to_thread(installer.install)


async def _ensure_runtime_ready() -> None:
    _require_enabled()
    rt = await runtime.runtime_status()
    if rt["state"] != "running":
        raise PluginError("409", "LarkAgentX 服务未运行，请先重启服务")


async def enable_plugin() -> dict[str, Any]:
    """真实安装 -> 启动服务 -> 持久化启用 -> 投放 Skill；任一步失败回滚。"""
    _require_owner()
    install_status.begin(_INSTALL_KEY, "启用 LarkAgentX")
    cfg = _plugin_cfg()
    if cfg.workdir.strip():
        import os
        if not os.path.isdir(cfg.workdir.strip()):
            install_status.finish(_INSTALL_KEY, "工作目录不存在")
            raise PluginError("400", f"工作目录不存在: {sanitize_error(cfg.workdir.strip(), 120)}")
    owner = get_user_id()
    installed_ok = installer.is_installed()
    if not installed_ok:
        try:
            await _run_install()
        except installer.InstallError as exc:
            install_status.finish(_INSTALL_KEY, sanitize_error(str(exc), 300))
            raise PluginError("500", sanitize_error(str(exc), 300)) from exc
    started = False
    try:
        install_status.phase(_INSTALL_KEY, "启动 LarkAgentX 服务")
        await runtime.start_runtime(preferred_port=cfg.web_port, autostart=True)
        started = True
        install_status.phase(_INSTALL_KEY, "推送插件设置到账号")
        try:
            await _push_settings_to_accounts(cfg)
        except UpstreamError as exc:
            raise PluginError(exc.status_code, sanitize_error(exc.detail, 200)) from exc
        install_status.phase(_INSTALL_KEY, "投放 Skill 并保存启用状态")
        skills.deploy_skill(owner)
        def _mutate(c):
            c.tools.larkagentx.enabled = True
            return c
        update_config(_mutate)
        _invalidate_tools()
        update_state(owner_user_id=owner)
        monitor.start_watcher(_plugin_cfg)
        install_status.finish(_INSTALL_KEY)
        return await get_status()
    except Exception as exc:
        install_status.finish(_INSTALL_KEY, sanitize_error(str(exc), 300))
        try:
            await monitor.stop_watcher()
        except Exception:
            pass
        if started:
            try:
                await runtime.stop_runtime(quiet=True)
            except Exception:
                pass
        try:
            skills.cleanup_skill(owner)
        except Exception:
            pass
        if _plugin_cfg().enabled:
            def _rollback(c):
                c.tools.larkagentx.enabled = False
                return c
            try:
                update_config(_rollback)
            except Exception:
                pass
        raise


async def disable_plugin() -> dict[str, Any]:
    _require_owner()
    owner = _owner()
    if owner is None:
        owner = get_user_id()
    def _mutate(c):
        c.tools.larkagentx.enabled = False
        return c
    update_config(_mutate)
    _invalidate_tools()
    try:
        await monitor.stop_watcher()
    except Exception:
        pass
    try:
        await runtime.stop_runtime(quiet=True)
    except Exception as exc:
        raise PluginError("500", f"停止 LarkAgentX 服务失败: {sanitize_error(str(exc), 160)}") from exc
    cleanup = skills.cleanup_skill(owner)
    status = await get_status()
    if cleanup.get("kept_user_modified"):
        status["error"] = "当前 profile 的 larkagentx Skill 已被修改，已保留"
    return status


async def restart_runtime() -> dict[str, Any]:
    _require_enabled()
    install_status.begin(_INSTALL_KEY, "重启 LarkAgentX 服务")
    cfg = _plugin_cfg()
    if not installer.is_installed():
        install_status.finish(_INSTALL_KEY, "LarkAgentX 尚未安装")
        raise PluginError("409", "LarkAgentX 尚未安装")
    install_status.phase(_INSTALL_KEY, "停止旧服务")
    await runtime.stop_runtime()
    try:
        install_status.phase(_INSTALL_KEY, "启动新服务")
        await runtime.start_runtime(preferred_port=cfg.web_port, autostart=True)
        install_status.phase(_INSTALL_KEY, "推送插件设置到账号")
        errors = await _push_settings_to_accounts(cfg)
    except UpstreamError as exc:
        install_status.finish(_INSTALL_KEY, sanitize_error(exc.detail, 200))
        raise PluginError(exc.status_code, sanitize_error(exc.detail, 200)) from exc
    except Exception as exc:
        install_status.finish(_INSTALL_KEY, sanitize_error(str(exc), 300))
        raise
    install_status.finish(_INSTALL_KEY)
    status = await get_status()
    if errors:
        status["error"] = "服务已启动，但部分账号设置推送失败: " + "; ".join(errors[:2])
    return status


async def list_accounts() -> list[dict[str, Any]]:
    await _ensure_runtime_ready()
    data = await runtime.upstream_call("GET", "/accounts")
    return [_safe_account(a) for a in data if isinstance(a, dict)] if isinstance(data, list) else []


_CHAT_KEYS = (
    "chat_id", "name", "chat_type", "count", "last_time", "last_sender",
    "last_direction", "last_content", "peer_id", "agent_enabled",
)
_TOPIC_KEYS = ("anchor", "count", "last_time", "title")
_MESSAGE_KEYS = ("id", "msg_id", "time", "direction", "sender", "sender_id", "type", "content", "anchor", "agent")


def _safe_fields(data: Any, keys: tuple[str, ...]) -> dict[str, Any]:
    if not isinstance(data, dict):
        return {}
    return {k: data[k] for k in keys if k in data}


async def list_chats(account_id: str = "default", limit: int = 200) -> list[dict[str, Any]]:
    """列出账号本地已同步的会话摘要（不含头像 URL 等前端字段）。"""
    await _ensure_runtime_ready()
    account_id = await _resolve_account_id(account_id)
    try:
        limit = max(1, min(int(limit), 200))
    except (TypeError, ValueError):
        limit = 200
    data = await runtime.upstream_call("GET", f"/accounts/{account_id}/chats")
    if not isinstance(data, list):
        return []
    return [_safe_fields(c, _CHAT_KEYS) for c in data if isinstance(c, dict)][:limit]


async def list_topics(account_id: str, chat_id: str) -> list[dict[str, Any]]:
    await _ensure_runtime_ready()
    account_id = await _resolve_account_id(account_id)
    if not isinstance(chat_id, str) or not chat_id.strip() or len(chat_id) > 128:
        raise PluginError("400", "非法 chat_id")
    data = await runtime.upstream_call("GET", f"/accounts/{account_id}/chats/{chat_id}/topics")
    if not isinstance(data, list):
        return []
    return [_safe_fields(t, _TOPIC_KEYS) for t in data if isinstance(t, dict)]


async def list_chat_messages(
    account_id: str,
    chat_id: str,
    *,
    anchor: str | None = None,
    limit: int = 50,
) -> dict[str, Any]:
    """读取某个会话（或话题）的本地消息，按时间正序。"""
    await _ensure_runtime_ready()
    account_id = await _resolve_account_id(account_id)
    if not isinstance(chat_id, str) or not chat_id.strip() or len(chat_id) > 128:
        raise PluginError("400", "非法 chat_id")
    try:
        limit = max(1, min(int(limit), 200))
    except (TypeError, ValueError):
        limit = 50
    params: dict[str, Any] = {"limit": limit}
    if anchor is not None and str(anchor).strip():
        params["anchor"] = str(anchor).strip()
    # runtime.upstream_call 只支持 JSON body；GET 查询参数拼到 path 上。
    from urllib.parse import urlencode

    query = urlencode(params)
    data = await runtime.upstream_call("GET", f"/accounts/{account_id}/chats/{chat_id}/messages?{query}")
    if not isinstance(data, dict):
        return {"has_more": False, "messages": []}
    messages = [
        _safe_fields(m, _MESSAGE_KEYS)
        for m in (data.get("messages") or [])
        if isinstance(m, dict)
    ]
    return {"has_more": bool(data.get("has_more")), "messages": messages}


async def send_message(account_id: str, chat_id: str, text: str, root_id: str | None = None) -> dict[str, Any]:
    """以账号本人身份向会话发送消息（真实对外副作用）。"""
    await _ensure_runtime_ready()
    account_id = await _resolve_account_id(account_id)
    if not isinstance(chat_id, str) or not chat_id.strip() or len(chat_id) > 128:
        raise PluginError("400", "非法 chat_id")
    if not isinstance(text, str) or not text.strip():
        raise PluginError("400", "消息内容不能为空")
    if len(text) > 10000:
        raise PluginError("400", "消息内容最长 10000 字符")
    body: dict[str, Any] = {"text": text}
    if root_id and str(root_id).strip():
        if len(str(root_id)) > 64:
            raise PluginError("400", "非法 root_id")
        body["root_id"] = str(root_id).strip()
    data = await runtime.upstream_call("POST", f"/accounts/{account_id}/chats/{chat_id}/messages", json_body=body, timeout=30.0)
    if not isinstance(data, dict) or not data.get("msg_id"):
        raise PluginError("502", "LarkAgentX 返回格式错误")
    return {"ok": True, "msg_id": str(data["msg_id"])}


async def add_account_qr(region: str) -> dict[str, Any]:
    await _ensure_runtime_ready()
    if region not in ("feishu", "lark"):
        raise PluginError("400", "region 只能是 feishu 或 lark")
    data = await runtime.upstream_call("POST", "/accounts/add", json_body={"region": region}, timeout=30.0)
    if not isinstance(data, dict):
        raise PluginError("502", "LarkAgentX 扫码响应格式错误")
    out = {"account_id": data.get("account_id")} | _safe_login(data)
    return out


async def login_status(account_id: str) -> dict[str, Any]:
    await _ensure_runtime_ready()
    account_id = _valid_account_id(account_id)
    data = await runtime.upstream_call("GET", f"/accounts/{account_id}/login/status")
    return _safe_login(data if isinstance(data, dict) else {})


async def cancel_login(account_id: str) -> dict[str, Any]:
    await _ensure_runtime_ready()
    account_id = _valid_account_id(account_id)
    await runtime.upstream_call("DELETE", f"/accounts/{account_id}/login")
    return {"ok": True}


async def account_action(account_id: str, action: str) -> dict[str, Any]:
    await _ensure_runtime_ready()
    account_id = _valid_account_id(account_id)
    if action not in ("start", "stop", "restart"):
        raise PluginError("400", "未知账号操作")
    data = await runtime.upstream_call("POST", f"/accounts/{account_id}/{action}")
    return _safe_account(data if isinstance(data, dict) else {})


async def delete_account(account_id: str) -> dict[str, Any]:
    await _ensure_runtime_ready()
    account_id = _valid_account_id(account_id)
    await runtime.upstream_call("DELETE", f"/accounts/{account_id}")
    return {"ok": True}


async def get_memory(account_id: str) -> dict[str, Any]:
    await _ensure_runtime_ready()
    account_id = await _resolve_account_id(account_id)
    data = await runtime.upstream_call("GET", f"/accounts/{account_id}/memory")
    if not isinstance(data, dict):
        return {"entries": [], "used": 0, "limit": 2000, "review_at": ""}
    return {
        "entries": list(data.get("entries") or []),
        "used": int(data.get("used") or 0),
        "limit": int(data.get("limit") or 2000),
        "review_at": str(data.get("review_at") or ""),
        "auto_review_disabled": True,
    }


async def memory_add(account_id: str, text: str) -> dict[str, Any]:
    await _ensure_runtime_ready()
    account_id = await _resolve_account_id(account_id)
    await runtime.upstream_call("POST", f"/accounts/{account_id}/memory", json_body={"text": text})
    return await get_memory(account_id)


async def memory_update(account_id: str, n: int, text: str) -> dict[str, Any]:
    await _ensure_runtime_ready()
    account_id = await _resolve_account_id(account_id)
    await runtime.upstream_call("PUT", f"/accounts/{account_id}/memory/{int(n)}", json_body={"text": text})
    return await get_memory(account_id)


async def memory_delete(account_id: str, n: int) -> dict[str, Any]:
    await _ensure_runtime_ready()
    account_id = await _resolve_account_id(account_id)
    await runtime.upstream_call("DELETE", f"/accounts/{account_id}/memory/{int(n)}")
    return await get_memory(account_id)


async def memory_review(account_id: str) -> dict[str, Any]:
    _valid_account_id(account_id)
    raise PluginError("409", "自动记忆整理已禁用（上游回顾依赖 lark CLI，桥接模式不可用）；可手动增删改记忆")


def _safe_effective_settings(cfg: LarkAgentXConfig, data: dict[str, Any]) -> dict[str, Any]:
    """把上游账号级 SettingsIn 转回插件语义；仅保留可见字段。"""
    try:
        mapped = from_upstream_settings(data, base=cfg).model_dump()
    except Exception:  # noqa: BLE001
        mapped = {}
    mapped["remark"] = str(data.get("remark") or "")
    mapped["autostart"] = bool(data.get("autostart", False))
    return mapped


async def get_settings(account_id: str = "default") -> dict[str, Any]:
    """查看插件基线配置、某账号的上游生效设置与手动覆盖（只读）。"""
    await _ensure_runtime_ready()
    account_id = await _resolve_account_id(account_id)
    data = await runtime.upstream_call("GET", f"/accounts/{account_id}/settings")
    cfg = _plugin_cfg()
    payload = data if isinstance(data, dict) else {}
    overrides = monitor.current_overrides(account_id)
    return {
        "account_id": account_id,
        "plugin": cfg.model_dump(),
        "account_effective": _safe_effective_settings(cfg, payload),
        "manual_overrides": overrides,
        "account_file": str(monitor.account_file(account_id)),
        "last_error": monitor.last_errors().get(account_id),
    }


async def update_settings(
    account_id: str = "default",
    updates: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """更新某账号的设置覆盖（写入手动覆盖并立即 PUT 热生效，不影响插件基线）。"""
    await _ensure_runtime_ready()
    account_id = await _resolve_account_id(account_id)
    if not isinstance(updates, dict) or not updates:
        raise PluginError("400", "updates 必须是非空对象")
    try:
        monitor.validate_updates(updates)
    except ValueError as exc:
        raise PluginError("400", str(exc)) from exc
    clean = dict(updates)
    workdir = clean.get("workdir")
    if isinstance(workdir, str):
        workdir = workdir.strip()
        if workdir and not os.path.isdir(workdir):
            raise PluginError("400", f"工作目录不存在: {sanitize_error(workdir, 120)}")
        clean["workdir"] = workdir
    current = await runtime.upstream_call("GET", f"/accounts/{account_id}/settings")
    current = current if isinstance(current, dict) else {}
    cfg = _plugin_cfg()
    try:
        payload, overrides = await monitor.update_account_settings(
            cfg,
            account_id,
            clean,
            remark=str(current.get("remark") or ""),
            autostart=bool(current.get("autostart", False)),
        )
    except ValueError as exc:
        raise PluginError("400", f"设置校验失败: {sanitize_error(str(exc), 200)}") from exc
    return {
        "ok": True,
        "account_id": account_id,
        "manual_overrides": overrides,
        "account_effective": _safe_effective_settings(cfg, payload),
        "last_error": monitor.last_errors().get(account_id),
    }


async def set_chat_trigger(chat_id: str, enabled: bool, account_id: str = "default") -> dict[str, Any]:
    """按会话开关 agent（写入上游 account.json 的 triggers 并热生效）。"""
    await _ensure_runtime_ready()
    account_id = await _resolve_account_id(account_id)
    if not isinstance(chat_id, str) or not chat_id.strip() or len(chat_id) > 128:
        raise PluginError("400", "非法 chat_id")
    chat_id = chat_id.strip()
    data = await runtime.upstream_call(
        "PUT",
        f"/accounts/{account_id}/chats/{chat_id}/agent",
        json_body={"enabled": bool(enabled)},
    )
    # 上游已改 account.json；立刻对齐快照，把该变化登记为账号手动覆盖，避免 watcher 重复 PUT。
    try:
        monitor.adopt_account_change(_plugin_cfg(), account_id)
    except Exception:  # noqa: BLE001
        pass
    applied = bool(data.get("agent_enabled")) if isinstance(data, dict) else bool(enabled)
    return {
        "ok": True,
        "account_id": account_id,
        "chat_id": chat_id,
        "agent_enabled": applied,
        "manual_overrides": monitor.current_overrides(account_id),
        "last_error": monitor.last_errors().get(account_id),
    }


async def on_startup() -> None:
    """应用启动：仅当已启用且已安装时尝试拉起服务；绝不自动安装，失败只记录。"""
    install_status.begin(_INSTALL_KEY, "启动 LarkAgentX 服务")
    try:
        cfg = _plugin_cfg()
        if not cfg.enabled or not installer.is_installed():
            install_status.finish(_INSTALL_KEY)
            return
        owner = _owner() or ""
        # 每次启动都幂等投放一次托管 Skill（文件被删/升级后也能恢复）
        skills.deploy_skill(owner)
        status = await runtime.runtime_status()
        if status["state"] == "running":
            install_status.log(_INSTALL_KEY, "LarkAgentX 服务已在运行")
        else:
            install_status.phase(_INSTALL_KEY, "启动 LarkAgentX 服务")
            await runtime.start_runtime(preferred_port=cfg.web_port, autostart=True)
        # 对齐 config.yaml 与账号 account.json，并启动手动修改的热加载监听。
        try:
            await monitor.reconcile(cfg)
        except Exception:  # noqa: BLE001
            import logging
            logging.getLogger(__name__).warning("LarkAgentX 启动同步失败", exc_info=False)
        monitor.start_watcher(_plugin_cfg)
        install_status.finish(_INSTALL_KEY)
    except Exception as exc:
        install_status.finish(_INSTALL_KEY, sanitize_error(str(exc), 300))
        import logging
        logging.getLogger(__name__).warning("LarkAgentX 自动启动失败", exc_info=False)


async def on_shutdown() -> None:
    try:
        await monitor.stop_watcher()
    except Exception:
        pass
    try:
        await runtime.stop_runtime(quiet=True)
    except Exception:
        import logging
        logging.getLogger(__name__).warning("LarkAgentX 停止失败", exc_info=False)
