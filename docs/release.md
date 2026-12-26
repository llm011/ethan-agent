# 发版流程

> 按本次审计 HEAD（`pyproject.toml`: `1.0.0b93`）核对。本文是操作手册，历史事故只作背景；本次文档审计没有打 tag、推送、发布或触碰真实服务。

## 版本来源

项目版本来源是 `pyproject.toml` 的 `project.version`，**`uv.lock` 必须同步**。桌面 / Android 在构建 CI 中读取并转换该值；前端 package 的静态版本不代表当前发行版本。运行时 `ethan --version` 使用已安装的包元数据，可能与工作树不同。

| 生态 | 示例（不是当前待发布版本） |
|---|---|
| PyPI / PEP 440 | `1.0.0b25` |
| Tauri / semver | `1.0.0-beta.25`（CI 转换） |
| Windows | NSIS `.exe`；当前不打 MSI |
| Android | Gradle 从 pyproject 派生 versionName / versionCode |
| Docker | `v*` tag 触发镜像发布；镜像标签由 workflow 生成 |

`publish-pypi.yml` 会再次用 tag 去掉 `v` 后的值写入 pyproject 并执行 `uv lock`，所以 **tag、源码版本与 lock 必须在发布前确认一致**。

## 自动 bump

`auto-bump-version.yml` 监听 main push，跳过版本 bump 自身的提交，并忽略仅改 `pyproject.toml` / `web/public/**` 的 push。它：

1. 正式版 patch +1，预发布版序号 +1（`1.0.0b25` → `1.0.0b26`，不自动跨正式版）。
2. 执行 `uv lock`。
3. 提交 `pyproject.toml` + `uv.lock`，推 main 与 `v<版本>` tag。

需要仓库配置 `PAT`；由 `GITHUB_TOKEN` 引发的事件可能不会触发后续 workflow。**不是每次合并都保证发版成功**，须查看实际运行记录。文件头有历史 `workflow_dispatch` 补发建议，但当前 auto-bump 的 `on` 没有该入口，不要据注释尝试手动 dispatch 它。

## 显式发版

只在用户明确要求发版时执行。所有版本修改在 feature worktree 完成；不要直接改主仓库 main。先确认是否需要手动版本，避免与合并后的自动 bump 重复。

```bash
# 在 feature worktree 修改 pyproject.toml 后
uv lock
uv lock --check
# 运行本次改动所需测试，检查 diff 与 pyproject / uv.lock 版本一致
```

按正常 PR 流程合并。多数情况下自动 bump 会生成 tag；显式选定版本时，先确认合并结果、auto-bump 状态和最终 commit，再只对预期 commit 打 tag，避免把旧版本号或自动生成的另一版本发布出去：

```bash
# <version> 和 <verified-commit> 都需替换；仅明确授权发布时运行
git tag v<version> <verified-commit>
git push origin v<version>
```

PyPI 不允许覆盖已发布的同名版本；重推旧 tag 不能解决，需要新版本号。不要为了复跑 CI 擅自删除 / 重写公开 tag。

## tag 触发的产物

| Workflow | 产物与条件 |
|---|---|
| `publish-pypi.yml` | wheel；先构建 Web 静态文件，并复制 docs 到包内 |
| `publish-desktop.yml` | macOS arm64 / x64、Windows NSIS、签名与 `latest.json`；检查 desktop / shared / pyproject 改动，可能跳过构建并沿用清单 |
| `publish-docker.yml` | linux/amd64 + arm64 的单容器 API + Web UI 镜像 |
| `android.yml` | release APK 与校验文件；tag 时按 Android 路径改动检查，可能跳过新构建 |

Desktop 手动 `workflow_dispatch` 用于历史 tag 清单修复 / 镜像部署，不等同于重新构建所有平台。Android 也有手动入口。**工作流触发不等于本次 release 一定有四类新产物**。

Web / Docker 构建使用 Node 22、pnpm 11.24.0；当前 Desktop workflow 仍使用 Node 20 与其自身 pnpm 安装步骤，勿将 Web 的工具链要求说成所有 workflow 已统一。真实依赖以各 workflow 和锁文件为准。

## 已踩过的坑与现有防线

### updater 清单被并行覆盖

三个平台不能各自上传 `latest.json`。当前 build job 设置 `uploadUpdaterJson: false`，下游 `fix-updater-json` 统一合成；可从安装包 + `.sig` 重建缺失平台项，最终校验所需平台存在。构建失败重试一次；矩阵 `fail-fast: false` 仍需逐项检查。

### Windows MSI 不接受预发布版本

MSI 对版本格式限制更严，当前 Windows 只构建 NSIS（`--bundles nsis`）。别把 `.msi` 重新写进用户安装指引。

### PEP 440 与 semver 不相同

`1.0.0b25` 不能直接填到 Tauri 版本字段，需边界转换。Android 比较也要识别无横杠的 `b7` / `b10`，不能只按 `-` 拆分。

### 一条流水线成功不代表整个 release 完整

GitHub API / 网络超时可能只损坏单个平台。检查各 job 与实际资产，不把“Release 页面存在”当作发版成功。

### mac runner 排队被取消 → 清单缺失（heal-desktop-release.yml）

2026-12-26 实测：v1.0.50 ~ v1.0.53 连续四次 `publish-desktop` 失败，每次都是某个 macOS build job 在 job 创建后约 15 分钟被 `cancelled`。查该 job 的 API 字段是 `runner_id: 0`、`runner_name: ""`、`steps: []`——从未分配到 runner；同 run 里另一个 mac job 拿到 runner 后约 8 分钟就 success。所以根因不是构建失败，而是 **mac runner 排队等不到被取消**。后果：build 矩阵有一个 job 不 success → `fix-updater-json` / `mirror-updater-json` 的 `needs.build.result == 'success'` 不成立 → 两个 job skipped → release 上没有 `latest.json`（404），Pages 镜像停在旧版本。Windows job 每次都能拿到 runner，所以总成功。

防线：`fix-updater-json` 的完整性校验（6 个平台 key 缺一就 `SystemExit(1)`）**不能放宽**——缺架构会让 M 系列 Mac 报 "None of the fallback platforms ..."。所以新增 `heal-desktop-release.yml` 修复通道：`workflow_run`（Publish Desktop App completed）+ 每 30 分钟定时 + 手动 `workflow_dispatch`，检测「最新 release 缺 latest.json 或其版本落后于最新 tag」时执行 `gh run rerun <run_id> --failed` 重跑失败/被取消的 build job；重跑成功 → 原 run 的 `fix-updater-json` 条件满足 → 正常合成并发布完整清单。同一 run 最多自动重跑到 attempt 2，再失败显性 `::error::`（不无限重跑）。不做「合并旧清单补平台」——`latest.json` 只有一个顶层 `version`，旧清单拼进来会出现「版本号说新、包是旧」。

手动修某个历史 release 时也可以 `gh workflow run heal-desktop-release.yml -f tag=vX.Y.Z`（加 `-f dry_run=true` 只检查不重跑）；修完仍要确认 `latest.json` 覆盖全部 6 个平台。`workflow_run` 触发时优先用 `github.event.workflow_run.head_branch` 当 tag（按 tag 发布时它就是 tag 名），避免 release 还没被 docker workflow 创建时查到旧 release。`publish-desktop.yml` 里每个 job 都有 `timeout-minutes`（build 45 分钟），但它只兜住真正卡死的构建，救不了已被取消的排队 job。

### 更新说明的生成

`latest.json.notes`（桌面端更新弹窗 / 关于页）与 GitHub Release body（Android 更新弹窗）由 `scripts/release_notes.py` 从「上一个 tag..当前 tag」的提交标题生成。完整 Release 正文由 `--body` 输出「更新说明 + Docker 部署说明」，`publish-desktop.yml` 与 `publish-docker.yml` 共用这份模板，谁先创建/更新 Release 都不会覆盖对方写入的内容；`fix-updater-json` 会替换旧的占位文案并写回 Release。提交信息保持 conventional commit 格式，更新说明才干净；`chore: bump version`（含带 scope 的写法）会被忽略。没有可用提交时使用兜底句「本次更新包含若干改进与修复。」，后续生成出真实说明时会被替换。手动修复历史 release 直接触发 `gh workflow run publish-desktop.yml -f tag=vX.Y.Z`，即可重新生成并上传 `latest.json`、写回 Release body 并触发 Pages。

## 客户端更新

Desktop updater 使用 GitHub `releases/latest/download/latest.json` 与 Pages 镜像。启动 5 秒后检查，之后每小时检查；下载 5 分钟超时，状态卡住 6 分钟可重置。检测到更新后台下载，完成后由用户决定重启安装。见 `desktop/src/lib/use-updater.ts`、`desktop/src-tauri/tauri.conf.json`。

Android 启动 30 秒后尝试检查，自动检查节流 30 分钟，仅成功检查记录时间戳；手动检查不受该节流限制。见 `app/android/app/src/main/kotlin/com/ethan/agent/data/AppUpdater.kt`、`ui/components/UpdateDialog.kt` 和 shared 的 UpdateViewModel。

## 发版后自检（只读，但需联网）

仅发布操作阶段运行，本次审计不执行这些联网命令。用实际 tag / commit 筛选，不只看“最近 5 条”混合记录：

```bash
gh run list --commit <release-commit> --json workflowName,status,conclusion
gh release view v<version> --json assets
gh release download v<version> -p latest.json -O /tmp/ethan-release-latest.json --clobber
python3 -c "import json; d=json.load(open('/tmp/ethan-release-latest.json')); print(sorted(d['platforms']))"
curl -fsSL https://github.com/llm011/ethan-agent/releases/latest/download/latest.json
curl -fsSL https://llm011.github.io/ethan-agent/latest.json
```

检查 updater 的六个键：

```json
["darwin-aarch64", "darwin-aarch64-app", "darwin-x86_64", "darwin-x86_64-app", "windows-x86_64", "windows-x86_64-nsis"]
```

还要核对版本、安装包 URL 与对应 `.sig`，以及本次期望的 APK / 校验文件；若 workflow 按改动跳过，明确记录产物是沿用还是新建。GitHub Release 的 prerelease 标志与 PEP 440 版本标识是两回事，`latest` 是否指向目标版本也需核对。

## 修改发布配置后的验证

先跑本地 YAML / 脚本检查与对应版本比较测试；只有在明确授权的发布阶段，才用 tag 验证真实 CI。文档审计和单元测试**不要发布、重启服务或访问用户 DB**。安装、独立数据目录与静态文件托管见 [安装指南](installation.md)。
