"""热加载 accounts/<id>/account.json 的手动修改，并把插件配置同步到上游。

上游只在启动和收到 ``PUT /accounts/{id}/settings`` 时把设置热更新进监听器，
直接编辑 account.json 不会生效。这里定时扫描账号目录：

- 插件配置（config.yaml）是基线，按账号推送给上游。
- 账号文件 ``settings`` 里相对于「上次推送快照」被手动修改的字段，作为
  逐字段覆盖叠加在基线之上；改回基线值或删除该字段即撤销覆盖。
- 插件配置变化（或首次接管）时重新推送，修复「config.yaml 与上游不一致」。
- 覆盖集合持久化在 ``account_sync.json``，不会因插件其他字段变化而丢失；
  在设置页保存插件设置时保留账号手动覆盖，只更新基线未覆盖的字段。
"""
from __future__ import annotations

import asyncio
import json
import logging
import re
from pathlib import Path
from typing import Any

from ethan.core.config_parts.models import LarkAgentXConfig
from ethan.plugins.larkagentx import runtime
from ethan.plugins.larkagentx.constants import (
    ACCOUNT_ID_RE,
    home_dir,
    install_root,
    read_json,
    sanitize_error,
    write_private_json,
)
from ethan.plugins.larkagentx.runtime import UpstreamError
from ethan.plugins.larkagentx.settings import from_upstream_settings, to_upstream_settings

POLL_INTERVAL = 3.0
SETTING_KEYS = (
    "agent_backend", "agent_model", "workdir", "agent_timeout", "system_prompt",
    "context_scope", "mark_read", "reply_in_topic", "reply_mode", "reply_signature",
    "ack_reaction", "deny_reply", "memory_enabled", "memory_review_at", "triggers",
)
TRIGGER_KEYS = (
    "prefix", "chat_types", "include_chats", "exclude_chats", "include_senders",
    "exclude_senders", "keywords", "group_at_only", "dm_enabled", "self_chat_enabled",
)
_BACKEND_ALIASES = {"ethan": "claude"}
_ACCOUNT_ID_RE = re.compile(ACCOUNT_ID_RE)
_MISSING = object()

_locks: dict[int, asyncio.Lock] = {}
_errors: dict[str, str] = {}
_watcher_task: asyncio.Task | None = None
log = logging.getLogger(__name__)


def sync_path() -> Path:
    return install_root() / "account_sync.json"


def account_file(account_id: str) -> Path:
    if account_id == "default":
        return home_dir() / "account.json"
    return home_dir() / "accounts" / account_id / "account.json"


def reset_state() -> None:
    """清空内存错误记录（测试隔离用）；持久化快照由 sync_path 控制。"""
    _errors.clear()


def last_errors() -> dict[str, str]:
    return dict(_errors)


def _get_lock() -> asyncio.Lock:
    loop = asyncio.get_running_loop()
    key = id(loop)
    lock = _locks.get(key)
    if lock is None:
        lock = _locks[key] = asyncio.Lock()
    return lock


def _load_sync() -> dict[str, dict[str, Any]]:
    data = read_json(sync_path())
    accounts = data.get("accounts")
    if not isinstance(accounts, dict):
        return {}
    return {str(k): v for k, v in accounts.items() if isinstance(v, dict)}


def _save_sync(accounts: dict[str, dict[str, Any]]) -> None:
    write_private_json(sync_path(), {"accounts": accounts})


def settings_view(payload: dict[str, Any]) -> dict[str, Any]:
    """只取上游会写入 account.json 的 settings 子集。"""
    out: dict[str, Any] = {}
    for key in SETTING_KEYS:
        if key not in payload:
            continue
        value = payload[key]
        if key == "triggers":
            if isinstance(value, dict):
                out[key] = {k: value[k] for k in TRIGGER_KEYS if k in value}
        else:
            out[key] = value
    return out


def fingerprint(payload: dict[str, Any]) -> str:
    return json.dumps(settings_view(payload), ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def account_dirs() -> list[tuple[str, Path]]:
    """返回 [(account_id, 账号目录)]，兼容旧版单账号 default（位于 home 根目录）。"""
    root = home_dir() / "accounts"
    out: list[tuple[str, Path]] = []
    base = home_dir()
    if (base / "account.json").is_file() or (base / "credentials.json").is_file():
        out.append(("default", base))
    if root.is_dir():
        try:
            entries = sorted(root.iterdir())
        except OSError:
            entries = []
        out.extend(
            (d.name, d) for d in entries if d.is_dir() and _ACCOUNT_ID_RE.match(d.name)
        )
    return out


def read_account_meta(account_id: str) -> dict[str, Any]:
    """读账号目录下的 account.json；不存在/半截 JSON 返回空字典。"""
    try:
        data = json.loads(account_file(account_id).read_text(encoding="utf-8"))
    except Exception:
        return {}
    return data if isinstance(data, dict) else {}


def read_meta_file(path: Path) -> dict[str, Any] | None:
    """读 account.json；JSON 损坏或不存在返回 None。"""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return None
    return data if isinstance(data, dict) else None


def _current_settings(meta: dict[str, Any]) -> dict[str, Any]:
    raw = meta.get("settings")
    return settings_view(raw) if isinstance(raw, dict) else {}


def _baseline(
    cfg: LarkAgentXConfig,
    meta: dict[str, Any],
    *,
    remark: str | None = None,
    autostart: bool | None = None,
) -> dict[str, Any]:
    return to_upstream_settings(
        cfg,
        remark=str(meta.get("name") or "") if remark is None else remark,
        autostart=bool(meta.get("autostart", False)) if autostart is None else autostart,
    )


def apply_overrides(baseline: dict[str, Any], overrides: dict[str, Any]) -> dict[str, Any]:
    """基线设置叠加账号级手动覆盖（triggers 逐键合并）。"""
    payload = json.loads(json.dumps(baseline))
    for key, value in (overrides or {}).items():
        if key not in SETTING_KEYS:
            continue
        if key == "triggers":
            if isinstance(value, dict):
                payload["triggers"] = {
                    **payload["triggers"],
                    **{k: value[k] for k in TRIGGER_KEYS if k in value},
                }
            continue
        if key == "agent_backend":
            value = _BACKEND_ALIASES.get(str(value), value)
            if value not in ("claude", "none"):
                raise ValueError("agent_backend 只支持 ethan 或 none")
        payload[key] = value
    return payload


def validate_payload(payload: dict[str, Any]) -> dict[str, Any]:
    """用 Ethan 的配置模型校验合并后的设置，并归一化成上游结构。"""
    try:
        cfg = from_upstream_settings(payload)
    except Exception as exc:  # noqa: BLE001
        raise ValueError(f"settings 校验失败: {sanitize_error(str(exc), 160)}") from exc
    return to_upstream_settings(
        cfg,
        remark=str(payload.get("remark") or ""),
        autostart=bool(payload.get("autostart", False)),
    )


def current_overrides(account_id: str) -> dict[str, Any]:
    entry = _load_sync().get(account_id) or {}
    overrides = entry.get("overrides")
    return overrides if isinstance(overrides, dict) else {}


def diff_against_baseline(current: dict[str, Any], baseline: dict[str, Any]) -> dict[str, Any]:
    """把 current 中与基线不同的字段整理成 overrides（首次接管用）。"""
    out: dict[str, Any] = {}
    for key in SETTING_KEYS:
        if key == "triggers":
            continue
        if key in current and current[key] != baseline.get(key):
            out[key] = current[key]
    cur_t = current.get("triggers") if isinstance(current.get("triggers"), dict) else {}
    base_t = baseline.get("triggers") if isinstance(baseline.get("triggers"), dict) else {}
    trigger_diff = {k: cur_t[k] for k in TRIGGER_KEYS if k in cur_t and cur_t[k] != base_t.get(k)}
    if trigger_diff:
        out["triggers"] = trigger_diff
    return out


def update_overrides(
    current: dict[str, Any],
    snapshot: dict[str, Any],
    baseline: dict[str, Any],
    overrides: dict[str, Any],
) -> dict[str, Any]:
    """比对当前 settings 与上次快照，更新手动覆盖集合。

    改回插件基线值、或删除该字段，都会撤销对应覆盖。
    """
    result = json.loads(json.dumps(overrides or {}))
    triggers_snapshot = snapshot.get("triggers") if isinstance(snapshot.get("triggers"), dict) else {}
    triggers_current = current.get("triggers") if isinstance(current.get("triggers"), dict) else {}
    triggers_baseline = baseline.get("triggers") if isinstance(baseline.get("triggers"), dict) else {}
    trigger_overrides = result.get("triggers")
    if not isinstance(trigger_overrides, dict):
        trigger_overrides = {}
    for key in SETTING_KEYS:
        if key == "triggers":
            continue
        was = snapshot.get(key, _MISSING)
        now = current.get(key, _MISSING)
        if now is _MISSING and was is _MISSING:
            continue
        if now is not _MISSING and was is not _MISSING and now == was:
            continue
        if now is not _MISSING and now != baseline.get(key):
            result[key] = now
        else:
            result.pop(key, None)
    for key in TRIGGER_KEYS:
        was = triggers_snapshot.get(key, _MISSING)
        now = triggers_current.get(key, _MISSING)
        if now is _MISSING and was is _MISSING:
            continue
        if now is not _MISSING and was is not _MISSING and now == was:
            continue
        if now is not _MISSING and now != triggers_baseline.get(key):
            trigger_overrides[key] = now
        else:
            trigger_overrides.pop(key, None)
    if trigger_overrides:
        result["triggers"] = trigger_overrides
    else:
        result.pop("triggers", None)
    return result


def desired_push(
    cfg: LarkAgentXConfig,
    account_id: str,
    *,
    remark: str,
    autostart: bool,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """供 service 推送时复用：返回 (实际要 PUT 的完整设置, 账号手动覆盖)。"""
    meta = read_account_meta(account_id)
    baseline = _baseline(cfg, meta, remark=remark, autostart=autostart)
    entry = _load_sync().get(account_id) or {}
    current = _current_settings(meta)
    if "snapshot" not in entry:
        overrides = diff_against_baseline(current, baseline)
    else:
        snapshot = settings_view(entry.get("snapshot") or {})
        stored = entry.get("overrides") if isinstance(entry.get("overrides"), dict) else {}
        overrides = update_overrides(current, snapshot, baseline, stored)
    overrides = _prune_overrides(overrides, baseline)
    payload = validate_payload(apply_overrides(baseline, overrides))
    return payload, overrides


def _prune_overrides(overrides: dict[str, Any], baseline: dict[str, Any]) -> dict[str, Any]:
    """基线变化后，与基线相同的旧覆盖视为已撤销。"""
    result = json.loads(json.dumps(overrides or {}))
    for key in list(result):
        if key == "triggers":
            continue
        if key in baseline and result[key] == baseline.get(key):
            result.pop(key, None)
    trigger_overrides = result.get("triggers")
    if isinstance(trigger_overrides, dict):
        baseline_triggers = baseline.get("triggers") if isinstance(baseline.get("triggers"), dict) else {}
        for key in list(trigger_overrides):
            if key in baseline_triggers and trigger_overrides[key] == baseline_triggers.get(key):
                trigger_overrides.pop(key, None)
        if not trigger_overrides:
            result.pop("triggers", None)
    return result


def validate_updates(updates: dict[str, Any]) -> None:
    """校验账号级设置更新入参的字段名；值由 validate_payload 统一校验。"""
    if not isinstance(updates, dict) or not updates:
        raise ValueError("updates 必须是非空对象")
    unknown = sorted(k for k in updates if k not in SETTING_KEYS)
    if unknown:
        raise ValueError(f"不支持的设置字段: {', '.join(unknown)}")
    triggers = updates.get("triggers")
    if "triggers" in updates:
        if triggers is not None and not isinstance(triggers, dict):
            raise ValueError("triggers 必须是对象")
        if isinstance(triggers, dict):
            bad = sorted(k for k in triggers if k not in TRIGGER_KEYS)
            if bad:
                raise ValueError(f"不支持的 triggers 字段: {', '.join(bad)}")


def merge_updates(overrides: dict[str, Any], baseline: dict[str, Any], updates: dict[str, Any]) -> dict[str, Any]:
    """把更新合并进手动覆盖集合；值为 None 表示撤销该覆盖。"""
    result = json.loads(json.dumps(overrides or {}))
    for key, value in updates.items():
        if key == "triggers":
            continue
        if value is None:
            result.pop(key, None)
        else:
            result[key] = value
    if "triggers" in updates and updates.get("triggers") is None:
        result.pop("triggers", None)
    triggers = updates.get("triggers")
    if isinstance(triggers, dict):
        merged = dict(result.get("triggers") or {})
        for key, value in triggers.items():
            if value is None:
                merged.pop(key, None)
            else:
                merged[key] = value
        if merged:
            result["triggers"] = merged
        else:
            result.pop("triggers", None)
    return _prune_overrides(result, baseline)


async def update_account_settings(
    cfg: LarkAgentXConfig,
    account_id: str,
    updates: dict[str, Any],
    *,
    remark: str | None = None,
    autostart: bool | None = None,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """把账号级设置更新并入手动覆盖，校验后直接 PUT 给上游热生效。"""
    validate_updates(updates)
    async with _get_lock():
        meta = read_account_meta(account_id)
        baseline = _baseline(cfg, meta, remark=remark, autostart=autostart)
        entry = _load_sync().get(account_id) or {}
        current = _current_settings(meta)
        if "snapshot" not in entry:
            overrides = diff_against_baseline(current, baseline)
        else:
            snapshot = settings_view(entry.get("snapshot") or {})
            stored = entry.get("overrides") if isinstance(entry.get("overrides"), dict) else {}
            overrides = update_overrides(current, snapshot, baseline, stored)
        overrides = merge_updates(overrides, baseline, updates)
        payload = validate_payload(apply_overrides(baseline, overrides))
        try:
            await runtime.upstream_call(
                "PUT", f"/accounts/{account_id}/settings", json_body=payload
            )
        except UpstreamError as exc:
            _note_error(account_id, exc.detail)
            raise
        except Exception as exc:  # noqa: BLE001
            _note_error(account_id, str(exc))
            raise
        record_pushed(account_id, payload, overrides)
        return payload, overrides


def record_pushed(
    account_id: str,
    payload: dict[str, Any],
    overrides: dict[str, Any] | None = None,
) -> None:
    """PUT 成功后更新快照；overrides 保留该账号已有的手动覆盖。"""
    sync = _load_sync()
    sync[account_id] = {
        "snapshot": settings_view(payload),
        "overrides": dict(overrides or {}),
    }
    _save_sync(sync)
    _errors.pop(account_id, None)


def adopt_account_change(cfg: LarkAgentXConfig, account_id: str) -> dict[str, Any]:
    """上游自己改了 account.json（如会话开关）后，把差异登记为手动覆盖，不重复 PUT。"""
    meta = read_account_meta(account_id)
    entry = _load_sync().get(account_id) or {}
    baseline = _baseline(cfg, meta)
    current = _current_settings(meta)
    if "snapshot" not in entry:
        overrides = diff_against_baseline(current, baseline)
    else:
        snapshot = settings_view(entry.get("snapshot") or {})
        stored = entry.get("overrides") if isinstance(entry.get("overrides"), dict) else {}
        overrides = update_overrides(current, snapshot, baseline, stored)
    payload = validate_payload(apply_overrides(baseline, overrides))
    record_pushed(account_id, payload, overrides)
    return overrides


def _note_error(account_id: str, detail: str) -> None:
    detail = sanitize_error(detail, 200)
    if _errors.get(account_id) != detail:
        log.warning("LarkAgentX 同步账号 %s 的设置失败: %s", account_id, detail)
    _errors[account_id] = detail


async def reconcile(cfg: LarkAgentXConfig) -> list[str]:
    """扫描所有账号文件并推送差异；返回错误摘要。"""
    errors: list[str] = []
    async with _get_lock():
        sync = _load_sync()
        changed_sync = False
        for account_id, directory in account_dirs():
            meta_path = directory / "account.json"
            if not meta_path.is_file() or not (directory / "credentials.json").is_file():
                continue
            meta = read_meta_file(meta_path)
            if meta is None:
                _note_error(account_id, "account.json 解析失败")
                errors.append(f"账号 {account_id}: account.json 解析失败")
                continue
            if meta.get("pending"):
                continue
            entry = sync.get(account_id) or {}
            first_takeover = "snapshot" not in entry
            baseline = _baseline(cfg, meta)
            current = _current_settings(meta)
            if first_takeover:
                snapshot = current
                overrides = diff_against_baseline(current, baseline)
            else:
                snapshot = settings_view(entry.get("snapshot") or {})
                stored = entry.get("overrides") if isinstance(entry.get("overrides"), dict) else {}
                overrides = update_overrides(current, snapshot, baseline, stored)
            try:
                desired = validate_payload(apply_overrides(baseline, overrides))
            except ValueError as exc:
                _note_error(account_id, str(exc))
                errors.append(f"账号 {account_id}: {sanitize_error(str(exc), 200)}")
                continue
            # 快照已对齐且文件内容也一致时无需重复 PUT；文件缺字段/被手动清空时
            # 即使基线未变也要写回，避免上游重启后从残缺文件加载出不同的设置。
            if (
                not first_takeover
                and fingerprint(desired) == fingerprint(snapshot)
                and fingerprint(current) == fingerprint(desired)
            ):
                new_entry = {"snapshot": snapshot, "overrides": overrides}
                if new_entry != entry:
                    sync[account_id] = new_entry
                    changed_sync = True
                continue
            try:
                await runtime.upstream_call(
                    "PUT", f"/accounts/{account_id}/settings", json_body=desired
                )
            except UpstreamError as exc:
                _note_error(account_id, exc.detail)
                errors.append(f"账号 {account_id}: {sanitize_error(exc.detail, 200)}")
                continue
            except Exception as exc:  # noqa: BLE001
                _note_error(account_id, str(exc))
                errors.append(f"账号 {account_id}: {sanitize_error(str(exc), 200)}")
                continue
            sync[account_id] = {"snapshot": settings_view(desired), "overrides": overrides}
            changed_sync = True
            _errors.pop(account_id, None)
        existing = {aid for aid, _ in account_dirs()}
        for aid in [a for a in sync if a not in existing]:
            sync.pop(aid, None)
            changed_sync = True
        for aid in [a for a in _errors if a not in existing]:
            _errors.pop(aid, None)
        if changed_sync:
            _save_sync(sync)
    return errors


async def watch(cfg_getter) -> None:
    """后台循环：定时 reconcile；取消时直接退出。"""
    while True:
        try:
            cfg = cfg_getter()
            if getattr(cfg, "enabled", False):
                rt = await runtime.runtime_status()
                if rt.get("state") == "running":
                    await reconcile(cfg)
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001
            log.warning("LarkAgentX 热加载扫描失败", exc_info=False)
        await asyncio.sleep(POLL_INTERVAL)


def start_watcher(cfg_getter) -> None:
    global _watcher_task
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return
    if _watcher_task and not _watcher_task.done() and _watcher_task.get_loop() is loop:
        return
    _watcher_task = loop.create_task(watch(cfg_getter))


async def stop_watcher() -> None:
    global _watcher_task
    task, _watcher_task = _watcher_task, None
    if task is None or task.done():
        return
    task.cancel()
    try:
        await task
    except (asyncio.CancelledError, Exception):  # noqa: BLE001
        pass
