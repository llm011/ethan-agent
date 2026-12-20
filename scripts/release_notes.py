#!/usr/bin/env python3
"""从 git 提交生成面向用户的更新说明。

桌面端 update toast、关于页以及 Android 更新弹窗读取的 `latest.json.notes` /
GitHub Release body，此前都是固定占位文案。这里按 `上一个 tag..当前 tag` 聚合
提交标题，去掉 conventional 前缀与 PR 编号，输出简短的中文要点，保证用户能在
更新提示里直接看到这次改了什么。
"""
from __future__ import annotations

import argparse
import re
import subprocess
import sys
from pathlib import Path

SKIP_SUBJECT_RE = re.compile(r"^chore:\s*bump version\b", re.IGNORECASE)
PREFIX_RE = re.compile(
    r"^(?:feat|fix|docs|style|refactor|perf|test|build|ci|chore|revert)"
    r"(?:\([^)]*\))?!?:\s*"
)
PR_SUFFIX_RE = re.compile(r"\s*\(#\d+\)\s*$")


def clean_subject(subject: str) -> str:
    text = subject.strip()
    text = PREFIX_RE.sub("", text)
    text = PR_SUFFIX_RE.sub("", text)
    return text.strip()


def _git(repo: Path, *args: str) -> str | None:
    result = subprocess.run(
        ["git", "-C", str(repo), *args],
        capture_output=True,
        text=True,
    )
    if result.returncode != 0:
        return None
    return result.stdout.strip()


def resolve_previous_tag(repo: Path, tag: str) -> str | None:
    """找当前 tag 的上一个版本 tag。优先按提交祖先关系，其次按版本排序。"""
    prev = _git(repo, "describe", "--tags", "--abbrev=0", "--match", "v*", f"{tag}^")
    if prev:
        return prev
    tags = _git(repo, "tag", "--list", "v*", "--sort=-v:refname") or ""
    ordered = [t.strip() for t in tags.splitlines() if t.strip()]
    if tag in ordered:
        idx = ordered.index(tag)
        if idx + 1 < len(ordered):
            return ordered[idx + 1]
    return None


def generate_notes(
    tag: str,
    repo: Path,
    previous_tag: str | None = None,
    max_items: int = 6,
) -> str:
    prev = previous_tag or resolve_previous_tag(repo, tag)
    if not prev:
        rev_range = tag
    else:
        rev_range = f"{prev}..{tag}"
    raw = _git(repo, "log", "--no-merges", "--format=%s", rev_range)
    if not raw:
        return ""
    items: list[str] = []
    seen: set[str] = set()
    for line in raw.splitlines():
        subject = line.strip()
        if not subject or SKIP_SUBJECT_RE.match(subject):
            continue
        cleaned = clean_subject(subject)
        if not cleaned or cleaned in seen:
            continue
        seen.add(cleaned)
        items.append(cleaned)
    if not items:
        return ""
    shown = items[:max_items]
    lines = [f"· {item}" for item in shown]
    if len(items) > max_items:
        lines.append(f"· 等共 {len(items)} 项更新")
    return "\n".join(lines)



PLACEHOLDERS = (
    "桌面端应用，下载对应平台的安装包即可使用。",
    "Android 客户端，下载 APK 安装即可。",
)


def merge_release_body(existing_body: str, changelog: str) -> str:
    """把更新日志合进 GitHub Release body。

    - 旧占位文案 → 直接替换成更新日志
    - 空 body → 更新日志
    - 已有其他说明（如 Docker 部署说明）→ 更新日志放最前，保留原内容；
      已包含更新日志时原样返回，重复运行不叠加
    """
    body = (existing_body or "").strip()
    if not changelog:
        return body
    merged = body
    for placeholder in PLACEHOLDERS:
        if placeholder in merged:
            merged = merged.replace(placeholder, changelog).strip()
    if not merged:
        return changelog
    if changelog in merged:
        return merged
    return f"{changelog}\n\n---\n\n{merged}"

def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Generate release notes from git commits")
    parser.add_argument("--tag", required=True)
    parser.add_argument("--previous-tag", default=None)
    parser.add_argument("--repo", default=".")
    parser.add_argument("--max-items", type=int, default=6)
    args = parser.parse_args(argv)
    notes = generate_notes(
        tag=args.tag,
        repo=Path(args.repo),
        previous_tag=args.previous_tag,
        max_items=args.max_items,
    )
    if not notes:
        print("no release notes generated", file=sys.stderr)
        return 1
    print(notes)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
