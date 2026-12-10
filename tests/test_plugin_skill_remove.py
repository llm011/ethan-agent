import asyncio

from ethan.interface.routers import plugins


def test_builtin_skill_removal_and_tombstone(tmp_path, monkeypatch):
    from ethan.core import paths
    from ethan.core.skill_state import is_skill_tombstoned
    from ethan.interface.commands import setup

    monkeypatch.setattr(paths, 'user_skills_dir', lambda: tmp_path)
    folder = tmp_path / 'companion-listen'
    folder.mkdir()
    (folder / 'SKILL.md').write_text('---\nname: companion-listen\n---\nlisten')
    result = asyncio.run(plugins.remove_plugin('companion-listen'))
    assert result.ok and result.restart_required
    assert not folder.exists()
    assert is_skill_tombstoned('companion-listen', tmp_path)
    assert not setup._check_plugin_installed(next(p for p in setup.PRESET_PLUGINS if p['name'] == 'companion-listen'))
    again = asyncio.run(plugins.remove_plugin('companion-listen'))
    assert again.ok and not again.restart_required


def test_named_profile_tombstone_overrides_packaged_default(tmp_path, monkeypatch):
    from ethan.core import context, paths
    from ethan.core.skill_state import tombstone_skill
    from ethan.skills import loader

    monkeypatch.setattr(paths, 'user_skills_dir', lambda: tmp_path)
    monkeypatch.setattr(context, 'get_user_id', lambda: 'test-profile')
    loader._SKILL_LOAD_CACHE.pop('test-profile', None)
    tombstone_skill('companion-listen', tmp_path)
    assert 'companion-listen' not in {s.name for s in loader.load_all_skills('test-profile')}
    loader._SKILL_LOAD_CACHE.pop('test-profile', None)


def test_preset_install_does_not_nest_event_loop(monkeypatch):
    from ethan.interface.commands import setup

    def install(_preset):
        asyncio.run(asyncio.sleep(0))
    monkeypatch.setattr(setup, '_do_install', install)
    result = asyncio.run(plugins.add_plugin('companion-listen', plugins.AddPluginRequest()))
    assert result.ok


def test_unknown_plugin_does_not_touch_files(tmp_path, monkeypatch):
    from ethan.core import paths

    monkeypatch.setattr(paths, 'user_skills_dir', lambda: tmp_path)
    result = asyncio.run(plugins.remove_plugin('unregistered'))
    assert not result.ok
    assert list(tmp_path.iterdir()) == []
