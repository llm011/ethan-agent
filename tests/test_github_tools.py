"""github_tools（gh CLI wrapper）单元测试，全部离线 mock。"""
import asyncio
import json

import pytest

from ethan.core.config_parts.models import GitHubConfig
from ethan.tools.builtin import github_tools as gh


def _run(coro):
    return asyncio.run(coro)


def _out(data):
    return json.dumps(data)


def _fake_gh(monkeypatch, handler):
    """handler(args) -> stdout str 或抛 GitHubError。"""
    calls = []

    async def fake(args, timeout=30):
        calls.append(list(args))
        result = handler(args)
        if isinstance(result, Exception):
            raise result
        return result

    monkeypatch.setattr(gh, "_run_gh", fake)
    return calls


def _cfg(monkeypatch, **kw):
    cfg = GitHubConfig(**kw)

    class _Tools:
        github = cfg

    class _Cfg:
        tools = _Tools()

    monkeypatch.setattr(gh, "_github_cfg", lambda: cfg)


NOTIFICATION = {
    "id": "1",
    "unread": True,
    "reason": "review_requested",
    "updated_at": "2026-12-21T03:00:00Z",
    "repository": {"full_name": "llm011/ethan-agent", "html_url": "https://github.com/llm011/ethan-agent"},
    "subject": {
        "title": "fix: something",
        "type": "PullRequest",
        "url": "https://api.github.com/repos/llm011/ethan-agent/pulls/42",
    },
}


def test_parse_muted_and_match():
    assert gh._parse_muted("A/B, c/d ,") == ["a/b", "c/d"]
    assert gh._muted("a/b", ["a/b"]) is True
    assert gh._muted("x/y", ["a/b"]) is False


def test_web_url_conversion():
    sub = {"url": "https://api.github.com/repos/o/r/pulls/42"}
    assert gh._web_url(sub, "o/r", "") == "https://github.com/o/r/pull/42"
    sub = {"url": "https://api.github.com/repos/o/r/issues/7"}
    assert gh._web_url(sub, "o/r", "") == "https://github.com/o/r/issues/7"
    sub = {"url": "https://api.github.com/repos/o/r/commits/abc"}
    assert gh._web_url(sub, "o/r", "") == "https://github.com/o/r/commit/abc"
    assert gh._web_url({"url": ""}, "o/r", "https://github.com/o/r") == "https://github.com/o/r"


def test_notifications_filters_muted_and_since(monkeypatch):
    _cfg(monkeypatch, mute_repos="other/repo")
    _fake_gh(monkeypatch, lambda a: _out([
        NOTIFICATION,
        {**NOTIFICATION, "repository": {"full_name": "other/repo"}, "subject": {"title": "muted"}},
        {**NOTIFICATION, "updated_at": "2026-01-01T00:00:00Z", "subject": {"title": "old"}},
    ]))
    out = _run(gh.GitHubNotificationsTool().run(since="2026-12-01"))
    assert "fix: something" in out
    assert "muted" not in out
    assert "old" not in out
    assert "https://github.com/llm011/ethan-agent/pull/42" in out


def test_notifications_empty(monkeypatch):
    _cfg(monkeypatch)
    _fake_gh(monkeypatch, lambda a: "[]")
    assert "没有未读" in _run(gh.GitHubNotificationsTool().run())


def test_notifications_error(monkeypatch):
    _cfg(monkeypatch)
    _fake_gh(monkeypatch, lambda a: gh.GitHubError("gh 未登录"))
    assert "gh 未登录" in _run(gh.GitHubNotificationsTool().run())


def test_prs_created_and_review(monkeypatch):
    _cfg(monkeypatch, mute_repos="muted/repo")
    calls = _fake_gh(monkeypatch, lambda a: _out([
        {"number": 5, "title": "my pr", "url": "https://github.com/o/r/pull/5",
         "repository": {"nameWithOwner": "o/r"}, "updatedAt": "2026-12-20T00:00:00Z",
         "state": "open", "isDraft": False},
        {"number": 6, "title": "noisy", "url": "https://github.com/muted/repo/pull/6",
         "repository": {"nameWithOwner": "muted/repo"}, "updatedAt": "2026-12-20T00:00:00Z",
         "state": "open", "isDraft": True},
    ]))
    out = _run(gh.GitHubPullRequestsTool().run(scope="created"))
    assert "#5 my pr" in out and "noisy" not in out
    assert "--author" in calls[0]
    calls.clear()
    _run(gh.GitHubPullRequestsTool().run(scope="review"))
    assert "--review-requested" in calls[0]


def test_ci_scope_off_and_mine(monkeypatch):
    _cfg(monkeypatch, ci_scope="off")
    assert "关闭" in _run(gh.GitHubCiTool().run())

    _cfg(monkeypatch, ci_scope="mine")
    run_payload = {
        "name": "test",
        "display_title": "my run",
        "head_branch": "feature/x",
        "head_sha": "abc",
        "conclusion": "failure",
        "event": "pull_request",
        "created_at": "2026-12-20T00:00:00Z",
        "html_url": "https://github.com/o/r/actions/runs/1",
        "triggering_actor": {"login": "me"},
        "pull_requests": [{"number": 1}],
    }
    other = {**run_payload, "display_title": "other run", "triggering_actor": {"login": "x"},
             "pull_requests": []}

    async def fake_run(args, timeout=30):
        if args[:2] == ["api", "user"]:
            return "me\n"
        if "actions/runs" in args[1]:
            return _json({"workflow_runs": [run_payload, other]})
        if args[:2] == ["repo", "view"]:
            return "o/r\n"
        raise AssertionError(args)

    monkeypatch.setattr(gh, "_run_gh", fake_run)
    out = _run(gh.GitHubCiTool().run(scope="mine"))
    assert "my run" in out and "other run" not in out
    assert "https://github.com/o/r/actions/runs/1" in out


def test_resolve_repo_requires_git(monkeypatch):
    async def fake(args, timeout=30):
        raise gh.GitHubError("not a git repo")

    monkeypatch.setattr(gh, "_run_gh", fake)
    with pytest.raises(gh.GitHubError):
        _run(gh._resolve_repo(None))


def test_sync_writes_to_knowledge(monkeypatch):
    _cfg(monkeypatch, ci_scope="all")
    calls = _fake_gh(monkeypatch, lambda a: _out([NOTIFICATION]) if "notifications" in a[1]
                     else _json({"workflow_runs": []}))
    saved = {}

    class FakeKB:
        items = []

        def list_all(self):
            return list(self.items)

        def add(self, title, content, tags=None, frontmatter=None):
            saved.update(title=title, content=content, tags=tags, frontmatter=frontmatter)
            return f"/tmp/kb/{title}.md"

        def update(self, source, title, content, tags=None, frontmatter=None):
            saved.update(title=title, content=content, tags=tags, frontmatter=frontmatter)

    import ethan.knowledge.registry as reg
    monkeypatch.setattr(reg, "get_knowledge_backend", lambda *a, **k: FakeKB())

    async def fake_resolve(repo=None):
        return "llm011/ethan-agent"

    monkeypatch.setattr(gh, "_resolve_repo", fake_resolve)
    out = _run(gh.GitHubSyncKnowledgeTool().run(scene="work"))
    assert "已同步到知识库" in out
    assert saved["title"].startswith("github-daily-")
    assert "# GitHub 每日同步" in saved["content"]
    assert "fix: something" in saved["content"]
    assert any("notifications" in c[1] for c in calls)

    async def fake_resolve2(repo=None):
        return "llm011/ethan-agent"

    monkeypatch.setattr(gh, "_resolve_repo", fake_resolve2)
    async def failing(args, timeout=30):
        raise gh.GitHubError("gh 挂了")

    monkeypatch.setattr(gh, "_run_gh", failing)
    out = _run(gh.GitHubSyncKnowledgeTool().run())
    assert "拉取异常" in saved["content"] or "已同步" in out


def test_sync_same_day_updates_existing(monkeypatch):
    _cfg(monkeypatch, ci_scope="off")
    _fake_gh(monkeypatch, lambda a: _out([NOTIFICATION]))
    from types import SimpleNamespace

    updated = []

    class FakeKB:
        def list_all(self):
            return [SimpleNamespace(title=saved_title, source="/tmp/kb/day.md")]

        def add(self, *a, **k):
            raise AssertionError("同一天已有笔记时应 update 而不是 add")

        def update(self, source, title, content, tags=None, frontmatter=None):
            updated.append((source, title, content))

    saved_title = __import__("datetime").datetime.now(
        __import__("datetime").timezone.utc
    ).strftime("github-daily-%Y-%m-%d")
    import ethan.knowledge.registry as reg
    monkeypatch.setattr(reg, "get_knowledge_backend", lambda *a, **k: FakeKB())
    out = _run(gh.GitHubSyncKnowledgeTool().run())
    assert "已同步到知识库" in out
    assert updated and updated[0][0] == "/tmp/kb/day.md"


def _json(data):
    return json.dumps(data)


def test_github_plugin_registry_and_defaults():
    from ethan.core.config_parts.models import ToolsConfig
    from ethan.interface.commands.plugin import (
        PLUGIN_REGISTRY,
        _apply_plugin_config,
        _clear_plugin_config,
        _is_enabled,
    )

    assert ToolsConfig().github.enabled is False
    assert ToolsConfig().github.ci_scope == "mine"
    plugin = PLUGIN_REGISTRY["github"]
    assert plugin.label == "GitHub"
    assert plugin.config_path == "tools.github"

    class _Cfg:
        tools = ToolsConfig()

    cfg = _Cfg()
    assert _is_enabled(cfg, plugin) is False
    _apply_plugin_config(cfg, plugin, {"enabled": "true", "mute_repos": "a/b", "ci_scope": "all"})
    assert _is_enabled(cfg, plugin) is True
    assert cfg.tools.github.mute_repos == "a/b"
    assert cfg.tools.github.ci_scope == "all"
    _clear_plugin_config(cfg, plugin)
    assert _is_enabled(cfg, plugin) is False
    assert cfg.tools.github.mute_repos == ""
    assert cfg.tools.github.ci_scope == "mine"


def test_enabled_switch_wins_over_default_fields():
    """ci_scope 有非空默认值；关闭状态下插件仍应显示未启用。"""
    from ethan.interface.commands.plugin import PLUGIN_REGISTRY, _is_enabled

    class _Cfg:
        tools = GitHubConfig(enabled=False, ci_scope="mine")

    cfg = _Cfg()
    # 构造与 _resolve_config_obj 兼容的 tools 属性
    from types import SimpleNamespace
    cfg = SimpleNamespace(tools=SimpleNamespace(github=GitHubConfig(enabled=False, ci_scope="mine")))
    assert _is_enabled(cfg, PLUGIN_REGISTRY["github"]) is False
