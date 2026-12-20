r"""发布说明生成脚本的契约。

桌面端更新弹窗 / 关于页读取 latest.json.notes，Android 更新弹窗读取
GitHub Release body。此前 workflow 写死「桌面端应用，下载对应平台的
安装包即可使用。」，弹窗里看不到实际更新内容。

契约：
1. 从上一个 tag 到当前 tag 的提交生成简短中文要点
2. 去掉 conventional commit 前缀与 PR 编号
3. 跳过版本 bump 提交，去重，限制条数
4. 没有可用提交时返回空字符串（调用方保留旧值，不写占位文案）
"""
from __future__ import annotations

import importlib.util
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "scripts/release_notes.py"
WORKFLOW = ROOT / ".github/workflows/publish-desktop.yml"
ANDROID_WORKFLOW = ROOT / ".github/workflows/android.yml"
DOCKER_WORKFLOW = ROOT / ".github/workflows/publish-docker.yml"
TOAST = ROOT / "desktop/src/components/update-toast.tsx"


def _load():
    spec = importlib.util.spec_from_file_location("release_notes", SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(mod)
    return mod


def _git(repo: Path, *args: str) -> None:
    subprocess.run(
        ["git", "-C", str(repo), *args],
        check=True,
        capture_output=True,
        text=True,
    )


def test_clean_subject_strips_prefix_and_pr():
    mod = _load()
    assert mod.clean_subject("feat(ui): 图片网格 (#621)") == "图片网格"
    assert mod.clean_subject("fix: 修复弹窗") == "修复弹窗"
    assert mod.clean_subject("feat!：中文冒号保留") == "feat!：中文冒号保留"


def test_skip_bump_and_dedupe(tmp_path: Path):
    mod = _load()
    _git(tmp_path, "init", "-q")
    _git(tmp_path, "config", "user.email", "t@example.com")
    _git(tmp_path, "config", "user.name", "t")
    (tmp_path / "a").write_text("1", encoding="utf-8")
    _git(tmp_path, "add", ".")
    _git(tmp_path, "commit", "-q", "-m", "feat: 初始功能")
    _git(tmp_path, "tag", "v1.0.0")
    (tmp_path / "a").write_text("2", encoding="utf-8")
    _git(tmp_path, "commit", "-qam", "feat(ui): 新功能 (#1)")
    (tmp_path / "a").write_text("3", encoding="utf-8")
    _git(tmp_path, "commit", "-qam", "feat(ui): 新功能 (#1)")
    (tmp_path / "a").write_text("4", encoding="utf-8")
    _git(tmp_path, "commit", "-qam", "chore: bump version to v1.0.1")
    (tmp_path / "a").write_text("5", encoding="utf-8")
    _git(tmp_path, "commit", "-qam", "fix: 修复问题")
    _git(tmp_path, "tag", "v1.0.1")
    notes = mod.generate_notes("v1.0.1", tmp_path)
    assert notes == "· 修复问题\n· 新功能"


def test_resolve_previous_tag_and_max_items(tmp_path: Path):
    mod = _load()
    _git(tmp_path, "init", "-q")
    _git(tmp_path, "config", "user.email", "t@example.com")
    _git(tmp_path, "config", "user.name", "t")
    (tmp_path / "a").write_text("1", encoding="utf-8")
    _git(tmp_path, "add", ".")
    _git(tmp_path, "commit", "-q", "-m", "init")
    _git(tmp_path, "tag", "v1.0.0")
    for i in range(4):
        (tmp_path / "a").write_text(str(i), encoding="utf-8")
        _git(tmp_path, "commit", "-qam", f"feat: 功能{i}")
    _git(tmp_path, "tag", "v1.0.1")
    assert mod.resolve_previous_tag(tmp_path, "v1.0.1") == "v1.0.0"
    notes = mod.generate_notes("v1.0.1", tmp_path, max_items=2)
    lines = notes.splitlines()
    assert lines[0] == "· 功能3"
    assert lines[1] == "· 功能2"
    assert "共 4 项" in lines[2]


def test_workflow_generates_notes_from_git():
    src = WORKFLOW.read_text(encoding="utf-8")
    assert '"notes": "",' in src
    assert "scripts/release_notes.py" in src
    assert "桌面端应用，下载对应平台的安装包即可使用。" not in src
    assert "needs.check-changes.outputs.release-body" in src, "tauri-action 需要非空 releaseBody，避免清空正文"
    assert "--github-repo" in src, "Release 正文需要与 Docker workflow 共用同一模板"


def test_docker_workflow_uses_shared_release_body():
    src = DOCKER_WORKFLOW.read_text(encoding="utf-8")
    assert "scripts/release_notes.py" in src
    assert "--body" in src
    assert "--generate-notes" not in src, "自动生成正文会与共享模板不一致"
    assert "fetch-depth: 0" in src, "生成更新说明需要完整 git 历史"
    assert "## 🐳 Docker 部署" not in src, "Docker 部署说明统一由脚本维护"


def test_android_workflow_does_not_overwrite_body():
    src = ANDROID_WORKFLOW.read_text(encoding="utf-8")
    assert "body: Android 客户端" not in src


def test_toast_shows_multiline_notes():
    src = TOAST.read_text(encoding="utf-8")
    assert "whitespace-pre-line" in src, "更新说明是多行要点，必须保留换行"
    assert "line-clamp-2" not in src, "两行截断会遮住大部分更新内容"

def test_merge_release_body_replaces_placeholder():
    mod = _load()
    merged = mod.merge_release_body("桌面端应用，下载对应平台的安装包即可使用。", "· 新功能")
    assert merged == "· 新功能"
    merged = mod.merge_release_body("Android 客户端，下载 APK 安装即可。", "· 新功能")
    assert merged == "· 新功能"
    merged = mod.merge_release_body(mod.FALLBACK_NOTES, "· 新功能")
    assert merged == "· 新功能"


def test_build_release_body_shared_and_fallback_replaced():
    mod = _load()
    body = mod.build_release_body("", repo="llm011/ethan-agent", tag="v1.0.2")
    assert body.startswith(mod.FALLBACK_NOTES + "\n\n---\n\n## 🐳 Docker 部署")
    assert "ghcr.io/llm011/ethan-agent:v1.0.2" in body
    assert "ghcr.io/llm011/ethan-agent:latest" in body
    # 兜底句后来被真实更新说明替换时，Docker 部署说明必须保留
    fixed = mod.merge_release_body(body, "· 真实更新")
    assert fixed.startswith("· 真实更新\n\n---\n\n## 🐳 Docker 部署")
    assert mod.FALLBACK_NOTES not in fixed
    assert mod.merge_release_body(fixed, "· 真实更新") == fixed


def test_body_cli_outputs_canonical_body(tmp_path: Path):
    _git(tmp_path, "init", "-q")
    _git(tmp_path, "config", "user.email", "t@example.com")
    _git(tmp_path, "config", "user.name", "t")
    (tmp_path / "a").write_text("1", encoding="utf-8")
    _git(tmp_path, "add", ".")
    _git(tmp_path, "commit", "-q", "-m", "feat: 功能一")
    _git(tmp_path, "tag", "v1.0.0")
    result = subprocess.run(
        [
            "python3", str(SCRIPT), "--tag", "v1.0.0",
            "--repo", str(tmp_path),
            "--previous-tag", "v1.0.0",
            "--github-repo", "llm011/ethan-agent",
            "--body",
        ],
        capture_output=True, text=True, check=True,
    )
    assert result.stdout.startswith("本次更新包含若干改进与修复。\n\n---\n\n## 🐳 Docker 部署")


def test_merge_release_body_prepends_and_is_idempotent():
    mod = _load()
    existing = "## 🐳 Docker 部署\n\n说明"
    merged = mod.merge_release_body(existing, "· 新功能")
    assert merged.startswith("· 新功能\n\n---\n\n## 🐳 Docker 部署")
    assert mod.merge_release_body(merged, "· 新功能") == merged
    assert mod.merge_release_body("", "· 新功能") == "· 新功能"
    assert mod.merge_release_body("", "") == ""

def test_no_commits_exits_nonzero(tmp_path: Path):
    mod = _load()
    _git(tmp_path, "init", "-q")
    _git(tmp_path, "config", "user.email", "t@example.com")
    _git(tmp_path, "config", "user.name", "t")
    (tmp_path / "a").write_text("1", encoding="utf-8")
    _git(tmp_path, "add", ".")
    _git(tmp_path, "commit", "-q", "-m", "chore: bump version to v1.0.0")
    _git(tmp_path, "tag", "v1.0.0")
    assert mod.generate_notes("v1.0.0", tmp_path, previous_tag="v1.0.0") == ""
    assert mod.main(["--tag", "v1.0.0", "--repo", str(tmp_path), "--previous-tag", "v1.0.0"]) == 1
