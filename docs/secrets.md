# 密钥管理

> 按审计 HEAD `1.0.0b93` 核对。这里只说明代码的存储与授权边界，不读取任何用户凭据。密钥存储是**本地明文文件，不是加密保险箱**。

## 存在哪

默认 `~/.ethan/.secrets/`；设置 `ETHAN_DATA_DIR` 后是 `<ETHAN_DATA_DIR>/.secrets/`。实现位于 `ethan/core/services/secrets_store.py` 与 `ethan/tools/builtin/secrets.py`。

- 工具 / CLI 创建目录时尝试设置 `0700`，写文件时尝试设置 `0600`；权限设置失败会容错，Windows 权限也不等价于 POSIX，不能视为强制保证。
- 目录通常在代码仓库外，但数据目录可被用户覆盖，**不能保证天然不进仓库**；不要把数据目录设在受版本控制的位置。
- Provider API Key 也可能直接存在 `config.yaml`，渠道、外部 CLI 还可能有各自凭据文件；`.secrets/` 并不囊括全部凭据。

### MCP OAuth 令牌

需要浏览器授权的 MCP server（如幕布）把 `client` / `tokens`（access_token、refresh_token）/
`pending`（授权中间态）存在 `~/.ethan/.secrets/mcp-oauth/<server>.json`（0700 目录 / 0600 文件），
实现见 `ethan/core/services/mcp_oauth_store.py`。令牌**绝不写进 `config.yaml`**——config 会被
备份、分享、截图，落进去等于把账号交出去。这些文件同样是本地明文，不是加密保险箱。

### 幕布凭据（两条路各自一份）

插件页的「幕布」卡片是一个启用开关 + 左右二选一的方式（内建接口 / 官方 MCP，见 `docs/tools.md`），两条路
用到的凭据完全分开存在 `.secrets/` 下，**都不写进 `config.yaml`**：

- **官方 MCP（OAuth）**：上面「MCP OAuth 令牌」那套，`~/.ethan/.secrets/mcp-oauth/mubu.json`。
- **内建接口（内部 API）**：账号密码放 `~/.ethan/.secrets/mubu.env`（`MUBU_PHONE` /
  `MUBU_PASSWORD`），换来的 JWT、`userId`、`userName` 存 `~/.ethan/.secrets/mubu.json`
  （0700 目录 / 0600 文件），实现见 `ethan/tools/builtin/mubu_api.py`。删掉 `mubu.json`
  会触发下次调用时用 `mubu.env` 自动重新登录。

从官方 MCP 切到内建接口**不会**撤销 OAuth 令牌（只把 server 条目置 `enabled: false`），
反之亦然 —— 想彻底清掉另一条路的凭据，要在卡片上点「断开授权」或手动删对应文件。
两者都是本地明文，不是加密保险箱。

### `.env` 多值文件

例如 `~/.ethan/.secrets/example.env`（全部为占位符）：

```dotenv
EXAMPLE_API_KEY="YOUR_API_KEY"
EXAMPLE_CLIENT_ID="YOUR_CLIENT_ID"
```

每行 `KEY=value`；空行与 `#` 开头的行忽略，成对引号会移除。不做 shell 求值 / 变量展开，也不剥离值中的行尾注释。

### 单值文件

文件名自动 slugify（小写，`_` → `-`），新格式内容为 `KEY=value`。

```text
文件：api-yuntoken
内容：API_YUNTOKEN=YOUR_TOKEN
```

旧格式（只有原始值）可由 `get_secret` 读取，但**不会注入 shell 环境**。

## 取用方式

### 子进程环境注入（优先）

`ShellTool` 调用 `load_secret_env()`，递归读取密钥目录中的 `.env` 和新格式单值文件，合并注入子进程环境；同名键按排序后的扫描顺序由后者覆盖。单值文件注入键是文件名的逆 slug（大写、`-` → `_`），因此 `getnote` 注入为 **`$GETNOTE`**，不是 `$getnote`。

脚本使用变量而不主动索取真值，例如：

```bash
curl https://example.com/api -H "Authorization: Bearer $EXAMPLE_API_KEY"
```

值通常不直接写入 prompt，但它存在于子进程环境中，子进程可以读取 / 外传它。引用已注入密钥变量、列举环境变量等命令会进入授权判定；授权豁免、超级权限、不同入口会影响最终行为。不要把环境注入理解为安全沙箱。

shell 工具禁止命令中直接访问 `.secrets` 的路径；请使用专门的密钥工具。实现见 `ethan/tools/builtin/shell.py`。

### Agent 工具

- `set_secret(name, value)`：写入单值密钥文件。
- `get_secret(name)`：有授权检查，读取后**可将明文送入模型上下文**；如仅需执行请求，优先使用环境变量。
- `list_secrets()`：只列名称 / `.env` 中的键名，不返回值。

`.env` 中单个值使用 `get_secret("example.env:EXAMPLE_API_KEY")`。工具授权不是每个入口都不可绕过的强制确认；非交互 / 自动授权模式需格外谨慎。

### 用户终端 CLI

以下值都是占位符；真值作为命令参数可能留在历史 / 进程列表，优先用自己的本地编辑器写受限权限文件，勿让 Agent 执行凭据读取来“验证”。

```bash
ethan secret set API_YUNTOKEN YOUR_TOKEN
# 文件 api-yuntoken；shell 使用 $API_YUNTOKEN

ethan secret set-env example EXAMPLE_API_KEY=YOUR_API_KEY EXAMPLE_CLIENT_ID=YOUR_CLIENT_ID
# 默认覆盖 example.env；追加需 --append
ethan secret set-env example EXAMPLE_OTHER_KEY=YOUR_OTHER_KEY --append

ethan secret list
```

`ethan secret get <name>` 与 `ethan secret get example.env:EXAMPLE_API_KEY` **明文打印到终端**，没有 Agent 授权弹窗。不要在录屏、共享终端、CI 或审计中运行。CLI 实现见 `ethan/interface/commands/secret.py`。

## 脱敏安全网与局限

`ethan/tools/registry.py::ToolExecutor._run_one` 对工具结果正文及 receipt 调用 `mask_text()`；`get_secret` 是授权取值路径，跳过该脱敏。

- 已知密钥真值替换为 **`<secret:名称>`**（不是保留前四位的星号掩码）。
- 仅处理长度 ≥ 8 的值；`http://` / `https://` 开头的公开 URL 不参与。
- 按文件路径、mtime、大小缓存解析结果，发生变化时重扫。
- 精确字符串匹配不覆盖编码、切片、未知凭据、所有日志、直接模型输入或所有最终回复；脱敏失败会告警并放行原文。

因此这只是补充安全网，**不能宣称“密钥永远不会泄漏”或“只在一处脱敏就充分安全”**。不要用 `echo`、环境变量 dump 或 `get_secret` 回读真实凭据作测试。

## Skill 作者约定

- 不把真值写进代码、`SKILL.md`、references、脚本或示例。
- 用 `$ENV_VAR` 引用，指导用户在本机受限文件中配置。
- 不让工具打印请求头、完整环境、认证响应等可能含凭据的信息。
- 仓库只保留占位符，备份 / 同步数据目录时按敏感数据处理。

## 实现入口

- `ethan/core/services/secrets_store.py`：解析、注入、缓存、脱敏。
- `ethan/tools/builtin/secrets.py`：Agent 工具与路径校验。
- `ethan/interface/commands/secret.py`：终端 CLI。
- `ethan/tools/builtin/shell.py`：授权判定与环境注入。
- `ethan/tools/registry.py`：结果脱敏。
- [安装指南](installation.md)：数据目录、服务隔离与部署注意事项。
