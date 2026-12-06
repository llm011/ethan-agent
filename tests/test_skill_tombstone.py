"""内置 skill 删除 tombstone 的行为回归。

背景：`_init_default_skills()` 每次启动把内置 skill 整树同步进用户 skills 目录，
"只增不删"——用户删了会在下次启动自动回来，看起来像删除失败。
修复：删除时写 `.disabled/<name>` tombstone；播种时跳过；重新启用时清掉。
"""
from __future__ import annotations

import shutil
from pathlib import Path

import pytest

from ethan.core import skill_state
from ethan.core.config import _init_default_skills
from ethan.interface.commands.setup import _get_installed_skill_names
from ethan.interface.routers.skills import delete_skill


@pytest.fixture()
def sandbox(monkeypatch, tmp_path):
    """把 CONFIG_DIR 和用户 skills 目录都指到 tmp，避免动真机。"""
    skills_dir = tmp_path / "skills"
    skills_dir.mkdir()
    monkeypatch.setattr("ethan.core.config.CONFIG_DIR", tmp_path)
    monkeypatch.setattr("ethan.core.paths.CONFIG_DIR", tmp_path)
    from ethan.core import paths as paths_mod
    monkeypatch.setattr(paths_mod, "CONFIG_DIR", tmp_path)
    monkeypatch.setattr(skill_state, "user_skills_dir", lambda: skills_dir)
    monkeypatch.setattr(skill_state, "disabled_skills_dir", lambda: skills_dir / ".disabled")
    # setup._get_installed_skill_names 走 paths.user_skills_dir
    monkeypatch.setattr(paths_mod, "user_skills_dir", lambda: skills_dir)
    return skills_dir


def _make_builtin(skills_dir: Path, name: str) -> Path:
    d = skills_dir / name
    (d / "SKILL.md").parent.mkdir(parents=True, exist_ok=True)
    (d / "SKILL.md").write_text("---\nname: %s\n---\n" % name, encoding="utf-8")
    return d


def test_tombstone_write_and_query(sandbox):
    assert not skill_state.is_skill_tombstoned("companion-listen")
    skill_state.tombstone_skill("companion-listen")
    assert skill_state.is_skill_tombstoned("companion-listen")
    assert skill_state.tombstoned_names() == {"companion-listen"}
    skill_state.clear_skill_tombstone("companion-listen")
    assert not skill_state.is_skill_tombstoned("companion-listen")


def test_init_default_skills_skips_tombstoned(sandbox, monkeypatch):
    # 造一个假的 defaults/skills/companion-listen
    defaults_root = sandbox.parent / "pkg_defaults" / "skills"
    fake_builtin = _make_builtin(defaults_root, "companion-listen")
    # _init_default_skills 用 Path(__file__).parent.parent 定位 defaults/skills，
    # 这里直接用 monkeypatch 改 __file__ 不方便；改用 patch 整体路径解析
    import ethan.core.config as cfg_mod
    real_init = cfg_mod._init_default_skills
    # 替换模块里 Path 的解析入口：用 _load_skill_tombstones 的调用栈验证更直接
    # 这里走集成路径：先播种一次，删除，再播种，应不再回来。
    monkeypatch.setattr(cfg_mod, "CONFIG_DIR", sandbox.parent)
    # 把假 defaults 替换进 ethan/defaults/skills
    real_defaults = Path(cfg_mod.__file__).parent.parent / "defaults" / "skills"
    backup = real_defaults.parent / "skills_backup_test"
    shutil.move(str(real_defaults), str(backup))
    shutil.copytree(str(defaults_root), str(real_defaults))
    try:
        _init_default_skills()
        assert (sandbox / "companion-listen").exists()
        # 用户删除：写 tombstone + 删目录
        skill_state.tombstone_skill("companion-listen")
        shutil.rmtree(sandbox / "companion-listen")
        # 再启动一次
        _init_default_skills()
        assert not (sandbox / "companion-listen").exists()
    finally:
        shutil.rmtree(real_defaults)
        shutil.move(str(backup), str(real_defaults))


def test_delete_skill_writes_tombstone(sandbox):
    _make_builtin(sandbox, "companion-listen")
    # delete_skill 是 async，直接 asyncio.run
    import asyncio
    result = asyncio.run(delete_skill("companion-listen", user_id=""))
    assert result["ok"] is True
    assert not (sandbox / "companion-listen").exists()
    assert skill_state.is_skill_tombstoned("companion-listen")


def test_get_installed_skill_names_excludes_tombstoned(sandbox):
    _make_builtin(sandbox, "companion-listen")
    _make_builtin(sandbox, "people-kb")
    assert {"companion-listen", "people-kb"} <= _get_installed_skill_names()
    skill_state.tombstone_skill("companion-listen")
    assert "companion-listen" not in _get_installed_skill_names()
    assert "people-kb" in _get_installed_skill_names()


def test_re_enable_clears_tombstone(sandbox):
    skill_state.tombstone_skill("companion-listen")
    skill_state.clear_skill_tombstone("companion-listen")
    assert not skill_state.is_skill_tombstoned("companion-listen")
    assert "companion-listen" not in skill_state.tombstoned_names()
