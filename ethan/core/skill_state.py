"""内置 skill 的删除状态（tombstone）。

`_init_default_skills()` 每次启动都会把内置 skill 整树同步进用户 skills 目录，
"只增不删"——用户在管理页删掉的内置 skill 会在下次启动自动回来，看起来像
删除失败。本模块用一个空文件记录"用户明确不要这个内置 skill"，播种时跳过。

设计取舍：不用"首装后不再同步"，因为那会让内置 skill 的升级无法再分发；
tombstone 只表达单个 skill 的删除意图，其余 skill 仍可正常增量更新。
"""
from __future__ import annotations

from pathlib import Path

from ethan.core.paths import disabled_skills_dir, user_skills_dir


def _tombstone_path(name: str, skills_dir: Path | None = None) -> Path:
    base = skills_dir if skills_dir is not None else user_skills_dir()
    return base / ".disabled" / name


def is_skill_tombstoned(name: str, skills_dir: Path | None = None) -> bool:
    """该 skill 是否被用户显式删除（启动播种时应跳过）。"""
    return _tombstone_path(name, skills_dir).exists()


def tombstone_skill(name: str, skills_dir: Path | None = None) -> None:
    """记录用户删除意图。幂等。"""
    path = _tombstone_path(name, skills_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("", encoding="utf-8")


def clear_skill_tombstone(name: str, skills_dir: Path | None = None) -> None:
    """用户重新启用该 skill 时清除删除意图。幂等。"""
    try:
        _tombstone_path(name, skills_dir).unlink()
    except FileNotFoundError:
        pass


def tombstoned_names(skills_dir: Path | None = None) -> set[str]:
    """当前所有被删除的内置 skill 名称。"""
    directory = (
        (skills_dir / ".disabled") if skills_dir is not None else disabled_skills_dir()
    )
    try:
        return {p.name for p in directory.iterdir() if p.is_file()}
    except OSError:
        return set()
