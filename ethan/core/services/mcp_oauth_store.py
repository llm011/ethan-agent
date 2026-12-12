"""MCP OAuth 令牌存储 —— 落盘在 ~/.ethan/.secrets/mcp-oauth/<server>.json。

为什么不进 config.yaml：config 会被备份、分享、截图，OAuth access_token /
refresh_token 落进去等于把幕布账号交出去。.secrets/ 是本机明文（0700 目录 /
0600 文件），且 secrets_store 的 mask_text 会把其中的值在工具输出里脱敏。

结构：
    {
      "client":  {"client_id": ..., "registration_access_token": ...},
      "tokens":  {"access_token": ..., "refresh_token": ..., "expires_at": 1730000000, ...},
      "pending": {"state": ..., "code_verifier": ..., "redirect_uri": ...}
    }

所有函数容错：读不到 / 解析失败一律返回 None 或空 dict，绝不抛异常阻断主流程
（与 secrets_store.py 的风格一致）。
"""
from __future__ import annotations

import json
import logging
import os
import re
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

# server 名直接拼进文件名，只放行安全字符，避免 ../ 逃逸出 .secrets 目录
_SAFE_NAME = re.compile(r"^[A-Za-z0-9_.-]+$")


def _dir() -> Path:
    from ethan.core.config import CONFIG_DIR

    return CONFIG_DIR / ".secrets" / "mcp-oauth"


def _path(name: str) -> Path | None:
    if not name or not _SAFE_NAME.match(name):
        return None
    return _dir() / f"{name}.json"


def load(name: str) -> dict[str, Any]:
    """读出该 server 的完整存储（client/tokens/pending）；没有就返回空 dict。"""
    p = _path(name)
    if p is None:
        return {}
    try:
        raw = p.read_text(encoding="utf-8")
    except OSError:
        return {}
    try:
        data = json.loads(raw)
    except (json.JSONDecodeError, ValueError):
        logger.warning("[mcp-oauth] %s 令牌文件解析失败，按未授权处理", p.name)
        return {}
    return data if isinstance(data, dict) else {}


def save(name: str, data: dict[str, Any]) -> bool:
    """整体覆写该 server 的存储。成功返回 True，失败只记日志不抛。"""
    p = _path(name)
    if p is None:
        return False
    try:
        d = p.parent
        d.mkdir(parents=True, exist_ok=True)
        os.chmod(d, 0o700)
        tmp = p.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        os.chmod(tmp, 0o600)
        tmp.replace(p)
        os.chmod(p, 0o600)
    except OSError:
        logger.warning("[mcp-oauth] 写 %s 失败", p, exc_info=True)
        return False
    return True


def clear(name: str) -> bool:
    """删除该 server 的存储（断开授权时调用）。文件本来就不在也算成功。"""
    p = _path(name)
    if p is None:
        return False
    try:
        p.unlink()
    except FileNotFoundError:
        return True
    except OSError:
        logger.warning("[mcp-oauth] 删 %s 失败", p, exc_info=True)
        return False
    return True
