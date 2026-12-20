"""仅向当前 profile 投放/清理 LarkAgentX 托管 Skill。"""
from __future__ import annotations

import hashlib
import os
from pathlib import Path
from typing import Any

from ethan.core.context import get_user_id, set_user_id
from ethan.core.paths import user_skills_dir
from ethan.core.skill_state import clear_skill_tombstone

from .constants import SKILL_NAME, read_json, skill_manifest_path, write_private_json
from .skill_template import SKILL_CONTENT


def _sha256(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _skill_path() -> Path:
    return user_skills_dir() / SKILL_NAME / "SKILL.md"


def _with_user(user_id: str, fn):
    previous = get_user_id()
    set_user_id(user_id)
    try:
        return fn()
    finally:
        set_user_id(previous)


def _invalidate_skill_caches(user_id: str) -> None:
    def _clear() -> None:
        try:
            from ethan.skills.loader import _SKILL_LOAD_CACHE

            _SKILL_LOAD_CACHE.pop(user_id, None)
        except Exception:
            pass
        try:
            from ethan.core import agent_factory

            agent_factory._SKILL_CACHE.pop(user_id, None)
        except Exception:
            pass

    _with_user(user_id, _clear)


def _manifest_entries() -> dict[str, dict[str, Any]]:
    data = read_json(skill_manifest_path())
    profiles = data.get("profiles")
    if isinstance(profiles, dict):
        return {str(k): v for k, v in profiles.items() if isinstance(v, dict)}
    # 兼容旧单 profile manifest
    if data.get("skill") == SKILL_NAME and "user_id" in data:
        return {str(data.get("user_id") or ""): data}
    return {}


def _write_manifest(user_id: str, sha: str) -> None:
    profiles = _manifest_entries()
    profiles[user_id] = {
        "user_id": user_id,
        "skill": SKILL_NAME,
        "relative_path": f"skills/{SKILL_NAME}/SKILL.md",
        "sha256": sha,
    }
    write_private_json(skill_manifest_path(), {"profiles": profiles})


def deploy_skill(user_id: str) -> dict[str, Any]:
    """把托管 Skill 写入指定 profile 的 skills 目录并记录 manifest。"""

    def _deploy() -> dict[str, Any]:
        clear_skill_tombstone(SKILL_NAME)
        path = _skill_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
        tmp.write_text(SKILL_CONTENT, encoding="utf-8")
        tmp.replace(path)
        _write_manifest(user_id, _sha256(SKILL_CONTENT))
        return {"deployed": True, "modified": False}

    result = _with_user(user_id, _deploy)
    _invalidate_skill_caches(user_id)
    return result


def skill_status(user_id: str) -> dict[str, Any]:
    """只报告当前用户 profile 下托管 Skill 的状态。"""

    def _status() -> dict[str, Any]:
        entry = _manifest_entries().get(user_id)
        if not entry or entry.get("skill") != SKILL_NAME:
            return {"deployed": False, "modified": False}
        path = _skill_path()
        if not path.is_file():
            return {"deployed": False, "modified": False}
        try:
            current = path.read_text(encoding="utf-8")
        except OSError:
            return {"deployed": False, "modified": False}
        managed = str(entry.get("sha256") or "")
        ours = bool(managed) and _sha256(SKILL_CONTENT) == managed
        modified = ours and _sha256(current) != managed
        return {"deployed": True, "modified": bool(modified)}

    return _with_user(user_id, _status)


def cleanup_skill(user_id: str) -> dict[str, Any]:
    """只删除归当前 profile 所有、由本插件写入且用户未修改的 SKILL.md。"""

    def _cleanup() -> dict[str, Any]:
        entry = _manifest_entries().get(user_id)
        if not entry or entry.get("skill") != SKILL_NAME:
            return {"removed": False, "kept_user_modified": False}
        managed_sha = str(entry.get("sha256") or "")
        if not managed_sha or managed_sha != _sha256(SKILL_CONTENT):
            return {"removed": False, "kept_user_modified": False}
        path = _skill_path()
        if not path.is_file():
            return {"removed": False, "kept_user_modified": False}
        try:
            content = path.read_text(encoding="utf-8")
        except OSError:
            return {"removed": False, "kept_user_modified": False}
        if _sha256(content) != managed_sha:
            return {"removed": False, "kept_user_modified": True}
        path.unlink(missing_ok=True)
        parent = path.parent
        try:
            if parent.is_dir() and not any(parent.iterdir()):
                parent.rmdir()
        except OSError:
            pass
        return {"removed": True, "kept_user_modified": False}

    result = _with_user(user_id, _cleanup)
    _invalidate_skill_caches(user_id)
    return result
