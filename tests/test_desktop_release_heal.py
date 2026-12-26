r"""桌面端发布修复通道的契约。

## 真实症状（2026-12-26 实测）

v1.0.50 ~ v1.0.53 连续四次 `Publish Desktop App` 失败。每次都是某个 macOS
build job 在 job 创建后约 15 分钟被 cancelled，而该 job 的 API 字段是：

    conclusion: "cancelled"
    runner_id: 0          ← 从未分配到 runner
    runner_name: ""
    steps: []             ← 一个 step 都没开始

对照同一 run 里成功的另一个 mac job：拿到 runner 后 ~8 分钟就 success。
→ 根因是 **mac runner 排队等不到被 GitHub 取消**，不是构建失败。
→ build 矩阵有一个 job 不 success → `fix-updater-json` /
  `mirror-updater-json` 的 `needs.build.result == 'success'` 不成立 →
  skipped → release 上没有 latest.json，Pages 镜像停在 1.0.49。

## 契约

1. 保留 `fix-updater-json` 的硬校验：缺任何平台就拒绝发布（SystemExit(1)）。
   —— 缺架构会让 M 系列 Mac 报 "None of the fallback platforms ..."。
2. 新增 `heal-desktop-release.yml` 修复通道：检测「最新 release 缺 latest.json
   或版本落后于最新 tag」→ `gh run rerun <run_id> --failed` 重跑失败 job。
3. 同一 run 最多自动重跑到 attempt 2，避免无限重跑（再失败要显性 ::error::）。
4. 每个 job 都有 `timeout-minutes`，不让一个卡死的 job 挂满默认 6 小时。
5. 所有 `if:` 都别再依赖 `github.event_name == 'workflow_dispatch'` 之外的
   宽松条件把 build 失败掩盖掉。
"""
from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PUBLISH = ROOT / ".github/workflows/publish-desktop.yml"
HEAL = ROOT / ".github/workflows/heal-desktop-release.yml"


def _src(p: Path) -> str:
    return p.read_text(encoding="utf-8")


# ── 保留安全校验 ─────────────────────────────────────────────


def test_fix_updater_json_still_refuses_partial_manifest():
    """缺任何平台必须拒绝发布——不能为了「修好」放宽这个校验。"""
    src = _src(PUBLISH)
    assert 'missing = [pname for pname in REQUIRED if pname not in platforms]' in src
    assert "拒绝发布残缺的更新清单" in src
    assert "raise SystemExit(1)" in src


def test_required_platforms_all_present():
    """6 个平台 key 一个都不能少。"""
    src = _src(PUBLISH)
    for key in (
        "darwin-aarch64",
        "darwin-aarch64-app",
        "darwin-x86_64",
        "darwin-x86_64-app",
        "windows-x86_64",
        "windows-x86_64-nsis",
    ):
        assert f'"{key}"' in src, f"REQUIRED 里缺 {key}"


def test_post_publish_verification_still_checks_both_macos_arches():
    src = _src(PUBLISH)
    idx = src.index("Verify latest.json covers all macOS arches")
    # 取到这个 step 结束为止
    nxt = src.find("\n      - name:", idx)
    branch = src[idx : nxt if nxt != -1 else len(src)]
    # 校验循环遍历两个 arch
    assert 'for arch in ("aarch64", "x86_64")' in branch
    assert 'f"darwin-{arch}"' in branch
    assert "sys.exit(1)" in branch, "缺平台必须失败退出"


# ── 每个 job 都有超时 ────────────────────────────────────────


def test_every_job_has_timeout_minutes():
    """一个卡死的 job 不能挂满默认 6 小时。"""
    import yaml

    data = yaml.safe_load(_src(PUBLISH))
    jobs = data["jobs"]
    assert jobs, "找不到 job 定义"
    for name, job in jobs.items():
        assert "timeout-minutes" in job, f"job {name} 没有 timeout-minutes"


# ── 修复通道存在且正确 ────────────────────────────────────────


def test_heal_workflow_exists_and_is_triggered():
    src = _src(HEAL)
    assert "workflow_run:" in src, "需要用 workflow_run 在原 run 结束时检查"
    assert 'workflows: ["Publish Desktop App"]' in src
    assert "schedule:" in src, "需要定时兜底"
    assert "workflow_dispatch:" in src, "需要手动触发"


def test_heal_workflow_reruns_failed_jobs():
    src = _src(HEAL)
    assert "gh run rerun" in src or '"run", "rerun"' in src
    assert "--failed" in src, "只重跑失败的 job，不要整条 run 重来"


def test_heal_workflow_caps_rerun_attempts():
    """同一 run 最多 attempt 2，避免无限重跑。"""
    src = _src(HEAL)
    assert "attempt" in src
    assert ">= 2" in src or "attempt >= 2" in src
    assert "::error::" in src, "超过重跑上限必须显性报错"


def test_heal_workflow_checks_latest_json_missing_or_stale():
    """检测条件覆盖两种：没有 latest.json、或版本落后于 tag。"""
    src = _src(HEAL)
    assert "latest.json" in src
    assert "没有 latest.json" in src
    assert "落后" in src


def test_heal_workflow_uses_workflow_run_head_branch_as_tag():
    """workflow_run 触发时直接用刚结束那个 run 的 tag，不靠 releases/latest 猜。"""
    src = _src(HEAL)
    assert "github.event.workflow_run.head_branch" in src
    assert "EVENT_TAG" in src


def test_heal_workflow_skips_successful_runs():
    """成功的 run 不需要 heal，别每次发版都多跑一个 job。"""
    import yaml

    data = yaml.safe_load(_src(HEAL))
    cond = data["jobs"]["heal"].get("if") or ""
    assert "workflow_run.conclusion != 'success'" in cond


def test_heal_workflow_never_merges_old_manifest():
    """绝不能把旧清单拼进来凑平台——version 说新、包是旧。"""
    src = _src(HEAL)
    assert "合并旧清单" in src or "合并" in src
    # heal 不自己写 latest.json，只负责重跑 build
    assert "gh release upload" not in src and '"release", "upload"' not in src


def test_heal_workflow_uses_only_github_token():
    """修复通道只用仓库自带的 GITHUB_TOKEN，不引入新 secret。"""
    src = _src(HEAL)
    assert "secrets.GITHUB_TOKEN" in src
    assert "secrets.PAT" not in src


def test_heal_workflow_permissions_allow_actions_write():
    src = _src(HEAL)
    idx = src.index("permissions:")
    block = src[idx : idx + 200]
    assert "actions: write" in block, "rerun 需要 actions: write"
