"""GitHub 集成工具 — 基于本机已登录的 `gh` CLI，不在 Ethan 里保存 token。

只读工具（通知、PR、CI 失败）可安全广播；`github_sync_knowledge` 会把未读
通知与失败 CI 归档到知识库（work/github/），属于写操作。
"""
from __future__ import annotations

import asyncio
import json
import shutil
from datetime import datetime, timezone

from ethan.tools.base import BaseTool

_MISSING_GH = "GitHub 集成依赖 gh CLI。安装：`brew install gh`，登录：`gh auth login`。"
_REPO_DESC = "仓库 owner/name；留空时尝试用当前 git 仓库。"
_LIMIT_DESC = "最多返回条数（默认 20，最大 50）。"


class GitHubError(RuntimeError):
    """gh 调用失败；消息已经是面向用户的短描述。"""


def _parse_muted(value: str | list[str] | None) -> list[str]:
    if isinstance(value, list):
        raw = value
    else:
        raw = str(value or "").split(",")
    return [v.strip().lower() for v in raw if str(v).strip()]


def _muted(repo: str, muted: list[str]) -> bool:
    name = (repo or "").lower()
    return bool(name) and name in muted


async def _run_gh(args: list[str], timeout: int = 30) -> str:
    """执行 gh 命令，返回 stdout；失败时抛出 GitHubError。"""
    if shutil.which("gh") is None:
        raise GitHubError(_MISSING_GH)
    proc = await asyncio.create_subprocess_exec(
        "gh", *args,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    try:
        stdout, stderr = await asyncio.wait_for(proc.communicate(), timeout=timeout)
    except asyncio.TimeoutError:
        proc.kill()
        await proc.wait()
        raise GitHubError(f"gh 命令超时（{timeout}s）")
    out = stdout.decode("utf-8", "replace").strip()
    err = stderr.decode("utf-8", "replace").strip()
    if proc.returncode != 0:
        low = (out + "\n" + err).lower()
        if "not logged" in low or "auth login" in low or "authentication" in low:
            raise GitHubError("gh 未登录或 token 失效，请先运行 `gh auth login`。")
        first = next((ln for ln in (err or out).splitlines() if ln.strip()), "gh 命令失败")
        raise GitHubError(f"gh 失败（exit {proc.returncode}）：{first[:200]}")
    return out


def _json_load(raw: str):
    try:
        return json.loads(raw or "null")
    except json.JSONDecodeError:
        return None


def _date_only(value) -> str:
    return str(value or "")[:10]


def _since_ok(value, since: str) -> bool:
    return _date_only(value) >= since[:10]


def _web_url(subject: dict, repo: str, repo_url: str) -> str:
    """把通知的 API subject.url 转成浏览器可打开的链接（不确定时退回仓库页）。"""
    url = str(subject.get("url") or "")
    prefix = "https://api.github.com/repos/"
    if url.startswith(prefix):
        rest = url[len(prefix):]
        parts = rest.split("/", 3)
        if len(parts) >= 4:
            owner, name, kind, tail = parts
            if kind == "pulls":
                return f"https://github.com/{owner}/{name}/pull/{tail.split('/')[0]}"
            if kind == "issues":
                return f"https://github.com/{owner}/{name}/issues/{tail.split('/')[0]}"
            if kind == "commits":
                return f"https://github.com/{owner}/{name}/commit/{tail.split('/')[0]}"
            if kind == "releases":
                return f"https://github.com/{owner}/{name}/releases"
            if kind in ("check-suites", "actions"):
                return f"https://github.com/{owner}/{name}/actions"
    if repo_url:
        return repo_url
    return f"https://github.com/{repo}" if repo else url


def _fmt_notification(n: dict) -> str:
    subject = n.get("subject") or {}
    repo_obj = n.get("repository") or {}
    repo = str(repo_obj.get("full_name") or "").strip()
    repo_url = str(repo_obj.get("html_url") or "").strip()
    stype = subject.get("type") or "?"
    title = subject.get("title") or "(无标题)"
    reason = n.get("reason") or ""
    updated = _date_only(n.get("updated_at"))
    web = _web_url(subject, repo, repo_url)
    lines = [
        f"- [{repo}] {title}",
        f"  类型：{stype} · 原因：{reason} · 更新：{updated}",
    ]
    if web:
        lines.append(f"  {web}")
    return "\n".join(lines)


async def _fetch_notifications(
    include_muted: bool, muted: list[str], since: str, limit: int,
) -> list[dict]:
    raw = await _run_gh(
        ["api", f"notifications?all=false&per_page={max(1, min(limit * 2, 100))}"]
    )
    data = _json_load(raw)
    if not isinstance(data, list):
        raise GitHubError("GitHub 通知返回了非预期内容。")
    items = []
    for n in data:
        if not isinstance(n, dict):
            continue
        repo = str(((n.get("repository") or {}).get("full_name") or "")).strip()
        if not include_muted and _muted(repo, muted):
            continue
        if since and not _since_ok(n.get("updated_at"), since):
            continue
        items.append(n)
    return items[:limit]


async def _fetch_prs(review_requested: bool, muted: list[str], limit: int) -> list[dict]:
    args = ["search", "prs", "--state", "open", "--limit", str(min(limit, 50))]
    args += ["--review-requested", "@me"] if review_requested else ["--author", "@me"]
    args += ["--json", "number,title,url,repository,updatedAt,state,isDraft"]
    raw = await _run_gh(args)
    data = _json_load(raw)
    if not isinstance(data, list):
        raise GitHubError("GitHub PR 搜索返回了非预期内容。")
    items = []
    for pr in data:
        if not isinstance(pr, dict):
            continue
        repo = str(((pr.get("repository") or {}).get("nameWithOwner") or "")).strip()
        if _muted(repo, muted):
            continue
        items.append(pr)
    return items[:limit]


async def _resolve_repo(repo: str | None) -> str:
    if repo:
        return repo
    raw = await _run_gh(["repo", "view", "--json", "nameWithOwner", "-q", ".nameWithOwner"])
    name = raw.strip()
    if not name or "/" not in name:
        raise GitHubError(
            "当前目录不是 git 仓库，无法确定要查询的仓库；" "请传 repo='owner/name'。"
        )
    return name


async def _current_login() -> str:
    try:
        return (await _run_gh(["api", "user", "--jq", ".login"])).strip()
    except GitHubError:
        return ""


async def _fetch_ci(repo: str, mine_only: bool, muted: list[str], limit: int) -> list[dict]:
    target = await _resolve_repo(repo or None)
    if _muted(target, muted):
        return []
    raw = await _run_gh(
        ["api", f"repos/{target}/actions/runs?status=failure&per_page={max(1, min(limit, 100))}"]
    )
    data = _json_load(raw) or {}
    runs = data.get("workflow_runs") if isinstance(data, dict) else None
    if not isinstance(runs, list):
        raise GitHubError("GitHub Actions 返回了非预期内容。")
    login = await _current_login() if mine_only else ""
    items = []
    for run in runs:
        if not isinstance(run, dict):
            continue
        if mine_only:
            actor = str(((run.get("triggering_actor") or run.get("actor") or {}).get("login") or ""))
            prs = run.get("pull_requests") or []
            if actor != login and not prs:
                continue
        items.append(
            {
                "name": run.get("name") or "",
                "title": run.get("display_title") or "",
                "branch": run.get("head_branch") or "",
                "sha": run.get("head_sha") or "",
                "conclusion": run.get("conclusion") or "",
                "event": run.get("event") or "",
                "created_at": run.get("created_at") or "",
                "url": run.get("html_url") or "",
                "repo": target,
            }
        )
    return items[:limit]


def _fmt_ci_run(run: dict) -> str:
    return (
        f"- [{run['repo']}] {run['name'] or '(workflow)'} · {run['title']}\n"
        f"  分支：{run['branch']} · 事件：{run['event']} · 时间：{_date_only(run['created_at'])}\n"
        f"  {run['url']}"
    )


class _GitHubTool(BaseTool):
    fast_path = False
    cacheable = False
    no_compress = True  # 输出含仓库/PR/run 标识与链接，后续操作需原样引用

    def __init__(self, user_id: str = ""):
        self._user_id = user_id


def _github_cfg():
    from ethan.core.config import get_config

    return get_config().tools.github


class GitHubNotificationsTool(_GitHubTool):
    name = "github_notifications"
    description = (
        "列出当前 GitHub 账号的未读通知（提及、评审请求、CI 等），只读。"
        "返回仓库、标题、类型、原因、更新时间与可读链接。"
    )
    parameters = {
        "type": "object",
        "properties": {
            "include_muted": {"type": "boolean", "description": "是否包含静音仓库", "default": False},
            "since": {"type": "string", "description": "只返回该日期之后更新的条目，YYYY-MM-DD"},
            "limit": {"type": "integer", "description": _LIMIT_DESC, "default": 20},
        },
        "required": [],
    }

    async def run(self, include_muted: bool = False, since: str = "",
                  limit: int = 20) -> str:
        cfg = _github_cfg()
        muted = _parse_muted(cfg.mute_repos)
        try:
            items = await _fetch_notifications(
                include_muted, muted, since, max(1, min(int(limit or 20), 50))
            )
        except GitHubError as exc:
            return str(exc)
        if not items:
            return "没有未读的 GitHub 通知。"
        lines = [f"未读 GitHub 通知（{len(items)} 条）："]
        lines += [_fmt_notification(n) for n in items]
        return "\n".join(lines)


class GitHubPullRequestsTool(_GitHubTool):
    name = "github_prs"
    description = (
        "列出我创建的或等待我评审的 GitHub Pull Request，只读。"
        "scope=created（默认）看我创建的，scope=review 看等我评审的。"
    )
    parameters = {
        "type": "object",
        "properties": {
            "scope": {
                "type": "string",
                "description": "created（我创建的，默认）或 review（等待我评审的）",
                "enum": ["created", "review"],
                "default": "created",
            },
            "limit": {"type": "integer", "description": _LIMIT_DESC, "default": 20},
        },
        "required": [],
    }

    async def run(self, scope: str = "created", limit: int = 20) -> str:
        cfg = _github_cfg()
        muted = _parse_muted(cfg.mute_repos)
        review = scope == "review"
        try:
            items = await _fetch_prs(review, muted, max(1, min(int(limit or 20), 50)))
        except GitHubError as exc:
            return str(exc)
        if not items:
            return "没有匹配的 Pull Request。"
        label = "等待我评审" if review else "我创建的"
        lines = [f"GitHub Pull Request（{label}，{len(items)} 个）："]
        for pr in items:
            repo = str(((pr.get("repository") or {}).get("nameWithOwner") or "")).strip()
            draft = "（草稿）" if pr.get("isDraft") else ""
            lines.append(
                f"- [{repo}] #{pr.get('number')} {pr.get('title')}{draft}\n"
                f"  更新：{_date_only(pr.get('updatedAt'))}\n"
                f"  {pr.get('url') or ''}"
            )
        return "\n".join(lines)


class GitHubCiTool(_GitHubTool):
    name = "github_ci"
    description = (
        "列出最近失败的 GitHub Actions workflow run，只读。"
        "scope 留空走配置 ci_scope（all=全部，mine=我触发的或有 PR 关联的，off=关闭）。"
    )
    parameters = {
        "type": "object",
        "properties": {
            "repo": {"type": "string", "description": _REPO_DESC},
            "scope": {
                "type": "string",
                "description": "all / mine；留空用配置",
                "enum": ["", "all", "mine"],
                "default": "",
            },
            "limit": {"type": "integer", "description": _LIMIT_DESC, "default": 20},
        },
        "required": [],
    }

    async def run(self, repo: str = "", scope: str = "", limit: int = 20) -> str:
        cfg = _github_cfg()
        effective = scope or cfg.ci_scope
        if effective == "off":
            return "GitHub CI 检查已在设置里关闭（ci_scope=off）。"
        muted = _parse_muted(cfg.mute_repos)
        try:
            items = await _fetch_ci(
                repo, effective == "mine", muted, max(1, min(int(limit or 20), 50))
            )
        except GitHubError as exc:
            return str(exc)
        if not items:
            return "没有失败的 workflow run。"
        lines = [f"失败的 GitHub Actions（{len(items)} 条）："]
        lines += [_fmt_ci_run(run) for run in items]
        return "\n".join(lines)


class GitHubSyncKnowledgeTool(_GitHubTool):
    name = "github_sync_knowledge"
    description = (
        "把未读 GitHub 通知与失败的 Actions 归档到知识库（work/github/），"
        "按日期分笔记，同一天重跑覆盖当天内容。静音仓库会被跳过。写操作。"
    )
    side_effect = True
    parameters = {
        "type": "object",
        "properties": {
            "scene": {"type": "string", "description": "目标知识库场景，默认 work", "default": "work"},
            "repo": {"type": "string", "description": _REPO_DESC},
            "include_prs": {"type": "boolean", "description": "同时归档我的 PR", "default": False},
        },
        "required": [],
    }

    async def run(self, scene: str = "work", repo: str = "",
                  include_prs: bool = False) -> str:
        from ethan.knowledge.registry import get_knowledge_backend

        cfg = _github_cfg()
        muted = _parse_muted(cfg.mute_repos)
        errors: list[str] = []
        try:
            notes = await _fetch_notifications(False, muted, "", 50)
        except GitHubError as exc:
            notes = []
            errors.append(f"通知拉取失败：{exc}")
        ci_runs: list[dict] = []
        if cfg.ci_scope != "off":
            try:
                ci_runs = await _fetch_ci(repo, cfg.ci_scope == "mine", muted, 50)
            except GitHubError as exc:
                errors.append(f"CI 拉取失败：{exc}")
        prs: list[dict] = []
        if include_prs:
            try:
                prs = await _fetch_prs(False, muted, 50)
            except GitHubError as exc:
                errors.append(f"PR 拉取失败：{exc}")

        when = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
        day = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        title = f"github-daily-{day}"
        lines = ["# GitHub 每日同步", "", f"生成时间：{when}", ""]
        if notes:
            lines.append(f"## 未读通知（{len(notes)}）")
            lines += [_fmt_notification(n) for n in notes]
            lines.append("")
        if ci_runs:
            lines.append(f"## 失败 CI（{len(ci_runs)}）")
            lines += [_fmt_ci_run(run) for run in ci_runs]
            lines.append("")
        if prs:
            lines.append(f"## 我的 PR（{len(prs)}）")
            for pr in prs:
                repo_name = str(((pr.get("repository") or {}).get("nameWithOwner") or "")).strip()
                lines.append(
                    f"- [{repo_name}] #{pr.get('number')} {pr.get('title')} {pr.get('url') or ''}"
                )
            lines.append("")
        if errors:
            lines.append("## 拉取异常")
            lines += [f"- {e}" for e in errors]
            lines.append("")
        if not notes and not ci_runs and not prs and not errors:
            lines.append("今天没有新的 GitHub 通知或失败 CI。")
        body = "\n".join(lines)
        try:
            kb = get_knowledge_backend(self._user_id, scene=scene or "work")
            tags = ["work/github"]
            meta = {"type": "github-sync", "generated_at": when}

            def _write() -> str:
                # 按天分笔记；同一天重跑时覆盖当天已有内容，避免追加重复。
                for item in kb.list_all():
                    if item.title == title:
                        kb.update(item.source, title, body, tags=tags, frontmatter=meta)
                        return item.source
                return kb.add(title, body, tags=tags, frontmatter=meta)

            path = await asyncio.to_thread(_write)
        except Exception as exc:  # noqa: BLE001 — 返回可读错误给模型，不泄露堆栈
            return f"写入知识库失败：{type(exc).__name__}: {exc}"
        return (
            f"已同步到知识库：{path}\n"
            f"通知 {len(notes)} 条 · 失败 CI {len(ci_runs)} 条 · PR {len(prs)} 条"
        )


GITHUB_TOOLS = [
    GitHubNotificationsTool,
    GitHubPullRequestsTool,
    GitHubCiTool,
    GitHubSyncKnowledgeTool,
]
