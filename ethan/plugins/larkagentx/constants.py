"""LarkAgentX 插件的常量与私有路径。

这里不读取真实凭证、不创建目录、不启动任何进程；路径在调用时从
ethan.core.config.CONFIG_DIR 动态解析，方便测试隔离数据目录。
"""
from __future__ import annotations

import json
import os
import re
from pathlib import Path
from typing import Any

from ethan.core import config as _config

PLUGIN_NAME = "larkagentx"
SKILL_NAME = "larkagentx"
UPSTREAM_REPO = "https://github.com/cv-cat/LarkAgentX.git"
UPSTREAM_PIN = "d288ef4df8a42f6286c5506b7185f64430071490"
UPSTREAM_VERSION = "2.1.0"
BRIDGE_TOKEN_HEADER = "X-LarkAgentX-Bridge-Token"
ACCOUNT_ID_RE = r"^[A-Za-z0-9_-]{1,32}$"


def install_root() -> Path:
    return Path(_config.CONFIG_DIR) / "plugins" / PLUGIN_NAME


def source_dir() -> Path:
    return install_root() / "source"


def venv_dir() -> Path:
    return install_root() / ".venv"


def home_dir() -> Path:
    return install_root() / "home"


def logs_dir() -> Path:
    return install_root() / "logs"


def state_path() -> Path:
    return install_root() / "state.json"


def sessions_path() -> Path:
    return install_root() / "sessions.json"


def skill_manifest_path() -> Path:
    return install_root() / "skills_manifest.json"


def python_bin() -> Path:
    if os.name == "nt":
        return venv_dir() / "Scripts" / "python.exe"
    return venv_dir() / "bin" / "python"


def read_json(path: Path) -> dict[str, Any]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def write_private_json(path: Path, data: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    fd = os.open(str(tmp), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        json.dump(data, fh, ensure_ascii=False, indent=2, sort_keys=True)
    os.replace(tmp, path)
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass


def read_state() -> dict[str, Any]:
    return read_json(state_path())


def update_state(**fields: Any) -> dict[str, Any]:
    state = read_state()
    state.update(fields)
    write_private_json(state_path(), state)
    return state


def sanitize_error(message: str, max_len: int = 400) -> str:
    """错误信息展示给前端前的最后一道裁剪：去换行、去常见密钥形态、限长。"""
    text = str(message or "").replace("\r", " ").replace("\n", " ").strip()
    text = re.sub(r"(?i)(bearer\s+)[A-Za-z0-9._~+/=-]+", r"\1***", text)
    text = re.sub(r"(?i)(token|secret|password|cookie)\s*[=:]\s*[^\s,;]+", r"\1=***", text)
    if len(text) > max_len:
        text = text[:max_len] + "…"
    return text
