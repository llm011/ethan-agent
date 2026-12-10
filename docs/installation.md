# 安装指南

> 按本次审计 HEAD（`pyproject.toml`: `1.0.0b93`）核对。发行版本以 [Releases](https://github.com/llm011/ethan-agent/releases) 为准，源码依赖以锁文件为准。默认 API / 内置 Web UI 端口是 **8900**，不是本机开发端口。

## 方式一：桌面端

到 [GitHub Releases](https://github.com/llm011/ethan-agent/releases) 下载对应平台的安装包：

| 平台 | 文件 |
|---|---|
| macOS Apple Silicon | `Ethan.Agent_<ver>_aarch64.dmg` |
| macOS Intel | `Ethan.Agent_<ver>_x64.dmg` |
| Windows 10/11 x64 | `Ethan.Agent_<ver>_x64-setup.exe`（NSIS；当前不发布 MSI） |

桌面端内嵌前端，但**不内嵌 Python 后端，也不自动安装或启动 Ethan 服务**。先按下方方式安装并运行后端，再连接服务；服务地址可在设置中修改，默认使用 8900，也会读取配置 / `ETHAN_SERVER_HOST`、`ETHAN_SERVER_PORT`。

### macOS 首次打开

未签名 / 未公证应用可能被 Gatekeeper 拦截。先确认安装包来自可信 Release；仅在确认来源后，才考虑解除该应用的隔离标记：

```bash
xattr -dr com.apple.quarantine "/Applications/Ethan Agent.app"
```

此操作绕过系统隔离检查，不代表安装包已通过签名验证。

## 方式二：pip 安装

需要 Python **3.12+**：

```bash
pip3 install --pre ethan-agent
```

当前版本线是预发布版，`--pre` 用于允许安装它。若只需要正式版可省略；升级加 `--upgrade`。

首次运行会创建 `~/.ethan/config.yaml`、系统文件和默认技能。配置模型示例（示例 key 不是真实凭据；命令行中的真值可能留在 shell 历史中）：

```bash
ethan provider set openai_compat --api-key YOUR_API_KEY --base-url https://api.openai.com/v1
ethan model add gpt-5.4 --provider openai_compat
ethan model default openai_compat/gpt-5.4

# Anthropic 官方接口：注册时显式指定协议
ethan provider set anthropic --api-key YOUR_ANTHROPIC_KEY
ethan model add claude-sonnet-4-6 --provider anthropic --type anthropic
ethan model default anthropic/claude-sonnet-4-6
```

模型名必须在你的上游服务中可用；`model default` 不会替你注册未知模型。也可通过 Web / Desktop 的设置页配置，避免把 key 放进命令历史。

```bash
# 启动本机后端（前台运行，HTTP API + 内置 Web UI）
ethan serve --host 127.0.0.1

# 另一个终端打开 Web UI；必要时会自行拉起后端
ethan web

# 交互式对话，也会尝试拉起并打开 Web UI
ethan
```

访问 http://localhost:8900；`ethan web token` 会**明文打印**登录 Token，仅在自己的终端使用，不要粘贴到日志、截图或审计报告。即使环境变量 `ETHAN_AUTH_TOKEN` 留空，初始化仍会生成随机 Token，并非关闭鉴权。

## 方式三：Docker（服务器）

当前生产镜像是 **API + Web UI 单容器、同端口 8900**；官方 Compose 还启动 SearXNG。不是旧版 backend / web 两容器，也没有默认 3000 Web 端口。

需要 Docker 与 Compose v2。推荐克隆仓库，以同时获得 Compose 引用的搜索配置和入口脚本：

```bash
git clone https://github.com/llm011/ethan-agent.git
cd ethan-agent/deploy
cp .env.example .env
```

在本地编辑 `.env`（不要提交或公开），按需设置 `ANTHROPIC_API_KEY` / `OPENAI_API_KEY`、相应 `*_BASE_URL`、`AGENT_DEFAULT_MODEL`、`ETHAN_AUTH_TOKEN`、`ETHAN_PROXY`。空 Token 不禁用鉴权；非空 Token 覆盖配置值。模型 ID 与所选 Provider 必须对应。

启动前检查 `deploy/docker-compose.yml`：它将宿主机 `~/.ethan` 挂到 `/root/.ethan`，还挂载 `~/.config`，后者可能暴露其他应用凭据，**不需要时删除该挂载**。注释写了只读，但当前挂载未带 `:ro`，实际可写；不要仅凭注释判断权限。已有本机服务时，先选独立的数据挂载目录，勿让宿主机和容器同时使用同一库。

```bash
docker compose pull
docker compose up -d
```

默认访问 http://localhost:8900，健康检查 http://localhost:8900/api/health。`ETHAN_PORT` 只改宿主机映射端口。默认映射对外开放，请自行限制绑定地址 / 防火墙并通过 HTTPS 反向代理提供远程访问。

```bash
docker compose logs -f ethan   # 启动日志可能包含登录 Token，不要公开
docker compose restart ethan
docker compose down
docker compose pull && docker compose up -d
```

数据是 **宿主机目录 bind mount**，不是旧版 named volume `ethan-data`；重建容器前确认挂载仍指向原数据目录。

## 方式四：源码开发

| 依赖 | 要求 |
|---|---|
| Python | 3.12+ |
| uv | 可用的最新版 |
| Node.js | 22.13+（Web workspace / pnpm 11） |
| pnpm | CI 的 Web / Docker 构建固定 11.24.0 |
| Rust | 本地构建 Tauri 时需要 |

克隆后不要在 main 直接开发，创建 worktree：

```bash
git clone https://github.com/llm011/ethan-agent.git
cd ethan-agent
git worktree add ../ethan-ai-my-feature -b feature/my-feature
cd ../ethan-ai-my-feature
uv sync --frozen
pnpm install --frozen-lockfile
```

源码命令使用 `uv run ethan ...`，避免误用系统安装的旧版本。开发必须使用独立数据目录、随机端口和 `ETHAN_NO_WATCHDOG=1`：

```bash
export ETHAN_DATA_DIR="$(mktemp -d /tmp/ethan-dev.XXXXXX)"
export ETHAN_NO_WATCHDOG=1
PORT=$((RANDOM % 99 + 8901))
uv run ethan serve --host 127.0.0.1 --port "$PORT"
```

先确认端口空闲，保持该终端运行。在第二个终端配置相同的独立数据目录，再配置 Provider / 模型。`ETHAN_NO_WATCHDOG=1` 避免写 `/tmp/ethan/server.pid`、启动 watchdog，并跳过共享 DB 的重复实例检测；**它不提供数据隔离**，不能替代 `ETHAN_DATA_DIR`。不要用 `pkill -f "ethan serve"`，仅停止自己启动的 PID。

### Web 开发与静态产物

在 worktree 根目录：

```bash
NEXT_PUBLIC_API_URL="http://127.0.0.1:<你的开发端口>" pnpm dev:web
```

将占位端口替换为实际端口，开发页面默认 http://localhost:3000。Web 默认静态导出至 `web/out`；`ethan serve` 托管包内 `ethan/web_dist`（或 `WEB_DIST_PATH` 指定目录），**不是读取 Web 源码热更新**。

```bash
pnpm build:web
# 不覆盖仓库内旧产物，直接让新进程使用导出目录
WEB_DIST_PATH="$PWD/web/out" ETHAN_NO_WATCHDOG=1 uv run ethan serve --host 127.0.0.1 --port <空闲开发端口>
```

运行前停止自己旧的测试实例。构建时的 API 地址也应指向对应测试后端；只重启服务不会重新编译前端。

### Desktop 开发

依赖从根 workspace 安装，不能在子目录单独 `npm install`：

```bash
pnpm --filter ethan-desktop tauri dev
pnpm --filter ethan-desktop tauri build
```

Desktop 开发也需要已运行的独立后端。两端共享 `packages/shared`；业务改动需验证 Web / Desktop。

## macOS 常驻服务（非开发测试）

```bash
ethan server install
ethan server status
ethan server restart
ethan server stop
ethan server uninstall
```

生成 `~/Library/LaunchAgents/com.ethan.agent.plist`。launchd 模板带 `ETHAN_NO_WATCHDOG=1`，避免两个守护者互相复活服务；不要再启动另一套 watchdog。`restart` 会检查模板并等待 `/api/health` 就绪，超时非零退出。上述命令会影响真实常驻服务，**不要在文档审计 / 单元测试中运行**。

启动失败优先检查端口占用和重复数据目录：即使端口不同，两个实例仍可能同时持有同一个 `db/sessions.db`。不要将旧文档的 DELETE journal 模式当作所有当前数据库的保证。默认 serve 会获取单实例 `flock` 锁；Windows 无 `fcntl` 时降级，`--force` 不推荐。

## 日志与轮转

日志**在写的地方就按天轮转**，不需要外部定时任务，也不需要重启服务。服务启动时给 uvicorn 传自定义 `log_config`（`ethan/interface/logging_setup.py`），把 handler 换成 `TimedRotatingFileHandler`（`when="midnight"`、`backupCount=14`、本地时区）。

| 文件 | 内容 |
|---|---|
| `~/.ethan/logs/api.out.log` | uvicorn access log |
| `~/.ethan/logs/api.err.log` | `ethan` 业务日志 |
| `~/.ethan/logs/uvicorn.err.log` | uvicorn 自身 + 未配 handler 的第三方库 warning |

归档名形如 `api.out.log.2026-12-11`，保留 14 天后自动删除，**不会 gzip**（想压缩可自行加 cron）。

launchd 仍然把 stdout / stderr 重定向到 `api.{out,err}.log`，但进程内已不再往这两个 fd 写日志，只有崩溃前的输出会落进去——所以**不要靠 `tail -f api.err.log` 排错了，业务日志还在这个文件名下，access log 也是，但 uvicorn 自身的启动信息换到了 `uvicorn.err.log`**。

**为什么不用 copytruncate**：早期版本靠 launchd 定时任务 + 外部脚本做 `cp` + 截断。`TimedRotatingFileHandler` 内部是 rename + 新建，进程自己的 fd 在 rename 后跟着走，不会丢日志，也不需要第二个守护进程。

**为什么每个文件只挂一个 handler**：两个 `TimedRotatingFileHandler` 指向同一路径时，先 rollover 的把文件 rename 走，后一个发现 `baseFilename` 已不存在会直接 return，它的 stream 还指着旧 inode——后续日志写进归档文件，跨天那一刻必然有一方错位。所以按来源拆成三个文件。

前端轮询（`/api/health`、`/api/poll`）是 access log 的主要增长来源，实测不轮转会攒到 245MB+。

## 数据目录

默认 `~/.ethan/`；`ETHAN_DATA_DIR` 可覆盖。命名 profile 位于 `profiles/<name>/`，记忆、技能、知识库、会话按 profile 隔离，配置 / system 全局共享。

```text
~/.ethan/
├── config.yaml          # Provider、模型、server、network、tts 等（可能含凭据）
├── .secrets/            # 本地明文密钥，勿公开
├── system/              # identity/soul/agent/tools/naming/heartbeat 等
├── db/
│   ├── memory.db        # 结构化记忆与向量索引
│   └── sessions.db      # 会话历史
├── memory/
│   ├── playbook.json
│   └── user_profile.md
├── skills/
├── knowledge/
├── uploads/             # 聊天附件
├── archive/             # 已归档会话数据库
└── profiles/<name>/     # profile 自身的数据目录
```

旧 `memory/memory.db` / 顶层 `sessions.db` 有兼容迁移，不再是现行写入路径。备份时保留数据库及其 WAL/SHM，并避免活动写入。

下一步：[快速上手](quickstart.md)、[密钥管理](secrets.md)、[发版流程](release.md)、[TTS 配置](tts.md)。
