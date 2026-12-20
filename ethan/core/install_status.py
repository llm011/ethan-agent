"""进程内安装进度日志：让前端在长时间安装（pip/npm/venv/克隆）时看到实时输出。

按 key（插件名或 `larkagentx`）维护最近若干行日志、当前阶段与起止时间；
只保留内存中的环形缓冲，不落盘、不跨进程共享。日志写入前做基本脱敏。
"""
from __future__ import annotations

import re
import threading
import time
from collections import deque
from typing import Any

_MAX_LINES = 300
_MAX_LINE_LEN = 500

# RLock：phase() 在锁内调用 log()，普通 Lock 会自锁。
_LOCK = threading.RLock()
_STATE: dict[str, dict[str, Any]] = {}

_REDACT_PATTERNS = (
    re.compile(r"(?i)(authorization:\s*(?:bearer\s+)?)[^\s]+"),
    re.compile(r"(?i)((?:api[_-]?key|token|secret|password|passwd)\s*[=:]\s*)[^\s,;\"']+"),
    re.compile(r"(?i)(bearer\s+)[A-Za-z0-9._~+/=-]{8,}"),
    re.compile(r"\b(?:sk|ghp|gho|github_pat|xox[baprs])[-_][A-Za-z0-9_-]{8,}\b"),
)


def _redact(line: str) -> str:
    text = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]", "", str(line)).strip()
    for pattern in _REDACT_PATTERNS:
        text = pattern.sub(lambda m: m.group(1) + "***", text)
    if len(text) > _MAX_LINE_LEN:
        text = text[: _MAX_LINE_LEN - 1] + "…"
    return text


def begin(key: str, phase: str = "") -> None:
    """开始一轮安装：清空旧日志并标记运行中。"""
    with _LOCK:
        clean_phase = _redact(phase) if phase else ""
        _STATE[key] = {
            "running": True,
            "phase": clean_phase,
            "logs": deque([clean_phase] if clean_phase else [], maxlen=_MAX_LINES),
            "error": None,
            "started_at": time.time(),
            "finished_at": None,
        }


def log(key: str, line: str) -> None:
    """追加一行日志；未 begin 过也自动创建状态（running=True）。"""
    text = _redact(line)
    if not text:
        return
    with _LOCK:
        entry = _STATE.get(key)
        if entry is None:
            entry = {
                "running": True,
                "phase": "",
                "logs": deque(maxlen=_MAX_LINES),
                "error": None,
                "started_at": time.time(),
                "finished_at": None,
            }
            _STATE[key] = entry
        entry["logs"].append(text)


def phase(key: str, name: str) -> None:
    """更新当前阶段并记一行日志。"""
    with _LOCK:
        entry = _STATE.get(key)
        if entry is None:
            entry = {
                "running": True,
                "phase": "",
                "logs": deque(maxlen=_MAX_LINES),
                "error": None,
                "started_at": time.time(),
                "finished_at": None,
            }
            _STATE[key] = entry
        entry["phase"] = _redact(name)
    log(key, name)


def finish(key: str, error: str | None = None) -> None:
    """结束一轮安装；error 非空时记录错误信息。"""
    with _LOCK:
        entry = _STATE.get(key)
        if entry is None:
            entry = {
                "running": False,
                "phase": "",
                "logs": deque(maxlen=_MAX_LINES),
                "error": None,
                "started_at": time.time(),
                "finished_at": time.time(),
            }
            _STATE[key] = entry
        entry["running"] = False
        entry["finished_at"] = time.time()
        if error:
            entry["error"] = _redact(error)


def snapshot(key: str) -> dict[str, Any]:
    """读取当前安装状态快照（不存在时 running=False）。"""
    with _LOCK:
        entry = _STATE.get(key)
        if entry is None:
            return {
                "running": False,
                "phase": "",
                "logs": [],
                "error": None,
                "started_at": None,
                "finished_at": None,
            }
        return {
            "running": bool(entry["running"]),
            "phase": entry["phase"],
            "logs": list(entry["logs"]),
            "error": entry["error"],
            "started_at": entry["started_at"],
            "finished_at": entry["finished_at"],
        }


def reset() -> None:
    """测试用：清空所有状态。"""
    with _LOCK:
        _STATE.clear()
