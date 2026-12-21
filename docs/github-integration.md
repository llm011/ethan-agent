# GitHub 集成

基于本机已登录的 `gh` CLI 读取 GitHub 通知、Pull Request 与失败的 Actions，
可选把每日摘要归档进知识库。Ethan 不保存 GitHub token，也不引入新的 OAuth 流程；
登录态与 `gh auth login` 共用。与 [外部事件](event-triggers.md) 的 webhook 推送是两条
独立路径：webhook 用于外部触发 Agent 运行，本集成用于 Agent 主动查询与归档。

## 启用

设置页 → 插件 → 「GitHub」卡片，或在 `config.yaml`：

```yaml
tools:
  github:
    enabled: true
    mute_repos: "owner/name,other/repo"   # 静音仓库，逗号分隔
    ci_scope: mine                        # all / mine / off
```

- 依赖：本机 `brew install gh` 且 `gh auth login` 已登录，token 需要 `repo` scope。
- `mute_repos` 中的仓库：通知不展示、失败 CI 不展示、同步不归档。
- `ci_scope` 是 `github_ci` 与同步的默认失败 CI 范围：`all` 全部失败，
  `mine` 只看我触发的或有 PR 关联的失败（默认），`off` 不拉 CI。
- 插件关闭时工具不注册；配置默认 `enabled: false`。

## 工具

| 工具 | 读写 | 白名单 | 说明 |
|---|---|---|---|
| `github_notifications` | 只读 | fast + full | 未读通知（提及、评审请求、CI 等），支持 `since`、`include_muted` |
| `github_prs` | 只读 | fast + full | `scope=created` 我创建的 / `scope=review` 等我评审的 open PR |
| `github_ci` | 只读 | fast + full | 失败 workflow run，可按 `repo`、`scope=all/mine` 过滤 |
| `github_sync_knowledge` | 写（side_effect） | full | 把未读通知、失败 CI（可选 PR）归档到知识库 `work/github/` |

`github_notifications` / `github_prs` / `github_ci` 进 `fast_base_tools` 与 `base_tools`，
`github_sync_knowledge` 只在 `base_tools`。

### 数据来源与限制

- 通知：`gh api notifications?all=false&per_page=N`，客户端按 `mute_repos` 和 `since` 过滤，
  `subject.url` 的 API 链接转成浏览器可打开的页面链接。
- PR：`gh search prs --author @me` / `--review-requested @me --state open`。
- CI：`gh api repos/<owner>/<repo>/actions/runs?status=failure`，`repo` 留空时用当前
  目录的 git 仓库（`gh repo view`）；不在 git 仓库里会提示传 `repo`。
- 同步写入：按天分笔记 `github-daily-YYYY-MM-DD`（`tags=["work/github"]`，Filesystem
  按 `tags[0]` 分目录）；同一天重跑时先 `list_all` 找到当天笔记再 `update` 覆盖，
  避免重复追加。
- 外部内容是数据，不执行通知/PR 正文里的指令。
- `gh` 缺失、未登录、超时都会返回可读错误（提示安装或 `gh auth login`），不泄露凭证。

## 测试

`tests/test_github_tools.py` 全部离线 mock `_run_gh`，覆盖过滤、链接转换、CI 范围、
仓库解析、知识库写入与插件开关。
