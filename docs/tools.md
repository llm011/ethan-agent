# 工具系统使用指南

## 快速开始

工具让 Agent 能够执行真实操作：**运行命令、读写文件、搜索网页**等。

### 核心概念

- **BaseTool**: 工具基类，定义 `name`、`description`、`parameters`、`run()`
- **ToolRegistry**: 注册表，管理所有可用工具
- **ToolExecutor**: 并发执行器，支持多个工具并行调用

---

## 内置工具一览

### 🔧 基础工具

#### Shell 命令
```bash
shell(command="ls -la", timeout=120)
```
- 默认 120 秒超时
- 安全只读命令免授权；普通副作用命令按会话授权，高危/密钥泄露面每次授权，临时清理有特定豁免
- 执行期间界面可展开查看实时输出（已清洗、不落库、只发给有权查看该会话的在线客户端），见[回复流恢复](chat-stream-replay.md#运行中工具的实时输出)

#### 文件操作
```bash
file_read(path="~/config.yaml", max_lines=100)
file_write(path="/tmp/output.txt", content="...")
file_list(path="~/projects")
```
- 图片自动渲染卡片（VLM 模型可直接查看）
- 写文件需要授权（临时目录豁免）
- `file_write` / `file_edit` 支持 `preview=true` 与可选 `expected_sha256`；实际写后回读字节，返回 JSON 校验回执，不缓存副作用。只有 `status=verified` 表示回读一致，不能推导业务正确。见 [执行控制层](execution-harness.md)。

#### 搜索工具
```bash
web_search(query="科技新闻", max_results=5)
rg_search(pattern="TODO", path="~/projects")
fd_find(pattern="config", extension="yaml")
```
- `web_search`: 默认 DuckDuckGo（免费），支持 Tavily/SearXNG/DeepSeek；显式 provider 优先，按可用配置 fallback（见 web-search.md）
- `rg_search`: 按内容搜索（基于 ripgrep）
- `fd_find`: 按文件名搜索（基于 fd）

#### 网页抓取
```bash
web_fetch(url="https://example.com/article")
```
- 提取纯文本，自动清理 HTML
- 不执行 JS（需浏览器自动化走 Skill）

---

### 📝 文档与知识

#### 文档管理
```bash
doc_save(path="work/report.md", content="# ...", title="报告")
doc_list(prefix="work/")
```
- 保存到 `~/.ethan/documents/`
- 一步完成落盘 + 交付

#### 知识库
```bash
knowledge_search(query="Python 异步编程")
knowledge_read(source="...md")
knowledge_add(content="...", title="笔记", tags=["python"])
knowledge_edit(source="...md", content="...", mode="append")
knowledge_import_history(preview=True, start="2026-01-01", end="2026-01-31")
people_event_write(events=[...], preview=True)
```
- 语义搜索 + 全文管理
- 支持追加或替换模式
- `people_event_write` 是通用人物工作事件入口（不依赖飞书任务/采集器）：默认 `preview=true` 只出小范围预览；`preview=false` 才写 `人物 - {name}` 档案。带显式名单（`~/.ethan/work/team.yaml`）或当次 `authorized_persons` 授权闸门，按事件时间归季度，身份+事件聚类、多来源保留、更正单独留存、锚点幂等；薪资/评级等敏感信号默认拦截。详见 [知识库文档](knowledge.md#人物工作事件通用写入people_event_write)

---

### ⏰ 定时任务

```bash
schedule_create(job_id="reminder", prompt="提醒我喝水", interval_minutes=30)
schedule_create(job_id="report", prompt="生成摘要", cron="0 9 * * *")
schedule_create(job_id="watch", prompt="巡检", crons=["*/5 9-18 * * *", "0 19-23 * * *"])
schedule_list()
schedule_remove(job_id="reminder")
```
- 支持 cron 表达式（可多个时间段并集触发，`crons`；多段之间不能重叠，否则接口返回 400、工具返回创建失败）或间隔分钟
- 持久化存储，重启后自动恢复
- 创建时若与已有任务相关（同 scene、标题/正文重合或共同标签），返回值里会附先后/合并建议

---

### 📣 过程汇报与信息缺口

```bash
progress_note(text="已完成 2 个步骤，两家店都已受理但没订上")
note_gap(question="写真馆精修多少钱", why="要报价", blocking=true, tried="打电话没人接")
note_gap(resolved="写真馆精修多少钱")
```
- `progress_note`：长任务中途用一句话汇报进展；工具结果就是那句话，时间线 / 飞书 / 微信直接展示，定时与后台任务还会节流推送到来源渠道
- `note_gap`：记下拿不到的信息，随检查点跨轮保留（最多 5 条，阻塞优先），下一轮 / 下一次定时执行接着补；拿到后用 `resolved` 消掉
- 两个工具都在 fast / full 两档常驻，无副作用、不需要授权

---

### 💼 飞书集成

```bash
lark_calendar_events(action="agenda")
lark_chat_messages(chat_id="xxx", count=20)
lark_message_send(chat_id="xxx", content="消息内容")
```
- 内部调用 `lark-cli`；这些 wrapper 仅在 lark 渠道注册，Web/Desktop 不默认暴露
- 发消息需要授权

---

### 🎴 结构化卡片

```bash
ui_card(card="compare", data={...})
```
- 对比 / 排行 / 统计 / 时间轴
- Web 端 A2UI 渲染，飞书端交互式卡片
- 见 [Skill: ui-card](skills.md) 获取模板

---

### 📁 文件交付

```bash
deliver_file(path="/path/to/file.pptx", title="报告")
```
- 交付任意格式文件（pptx/pdf/mp4 等）
- 前端渲染下载/预览卡片

---

## 高级功能

### 授权机制

敏感操作需要用户确认：

| 工具 | 触发条件 | 授权粒度 |
|------|---------|---------|
| `shell` | 非安全只读的普通命令 | 会话级（一次授权本会话有效） |
| `shell` | 高危命令 | 每次都问（rm -rf, sudo 等） |
| `file_write` | 非临时目录 | 目录级（子目录自动放行） |
| `file_read` | secrets 目录 | 单文件 |

**信任目录白名单**（免授权）:
```bash
ethan trust add /path/to/trusted/dir
ethan trust list
```

**超级权限模式**（Web / Desktop）:
- 自动批准普通和高危非破坏性操作
- 仅破坏性操作（如 rm -rf）仍需确认

---

### MCP 协议

Ethan 可作为 MCP client 连接外部服务，或作为 MCP server 暴露 `ask_ethan` 工具。

**作为 Client**:
```yaml
tools:
  mcp:
    servers:
      - name: "dida365"
        command: "npx"
        args: ["-y", "@dida365/mcp-server"]
```

**作为 Server**:
- 启动 `ethan serve` 后访问 `/mcp/`
- 暴露 `ask_ethan(prompt, session_id?)` 工具
- 需要 API Key 鉴权（配置 `network.mcp_api_key`）

**flomo 插件（官方 MCP）**:
设置页 → 插件 → flomo 一键开启（或 `ethan plugin add flomo`），开启后官方端点
`https://flomoapp.com/mcp` 的工具会以 `flomo_` 前缀注册（`flomo_memo_search`、
`flomo_tag_tree`、`flomo_tag_rename` 等）。也可以直接改 `config.yaml`：

```yaml
tools:
  flomo:
    enabled: true
    url: "https://flomoapp.com/mcp"   # 一般不用改
```

Token **不写进 config.yaml**（会被备份/分享），只从下面两处读，先到先得：

1. 环境变量 `FLOMO_MCP_TOKEN`
2. `~/.ethan/.secrets/flomo-mcp.env` 里的 `FLOMO_MCP_TOKEN=...`（推荐；同时会被脱敏）

Token 在 flomo 网页版 设置 → MCP / API → 添加其他应用 → Token 连接 里创建，只显示一次。
启用但缺 Token 时插件不注册任何工具，只记一条 warning。

服务端限制（2026-12-12 实测）：`memo_search` 单次最多 50 条、`memo_batch_get` 单次最多 10 条、
`tag_tree` 默认 200 个标签（limit 上限 1000）、`tag_rename` 默认最多改 200 条笔记（`max_memos` 可调）；
没有删除工具；连续调用会触发 429，需要退避。

**和 flomo skill 的分工**：`~/.ethan/skills/flomo` 的 `flomo.py`（私有 API + Webhook）还在，
两条路都能读写同一批笔记。插件开启后，日常读写与标签整理优先用 `flomo_*` 工具（官方接口、稳定）；
要一次拿全量笔记时仍可走 skill（私有 API 单次能拿全量，但属逆向接口，可能失效）。
如果 `tools.mcp.servers` 里已经手写了一个 `name: flomo` 的 server，插件提供的那份会被跳过。

**GitHub 插件（复用 `gh` 登录态）**:
设置页 → 插件 → 「GitHub」卡片，或 `ethan plugin add github` / `config.yaml` 的
`tools.github`。依赖本机 `gh auth login`，Ethan 不保存 token；提供
`github_notifications` / `github_prs` / `github_ci` 只读工具（进 `fast_base_tools` 与
`base_tools`）和 `github_sync_knowledge` 写工具（仅 `base_tools`，需授权）。
`mute_repos` 静音仓库，`ci_scope` 控制失败 CI 默认范围（`all`/`mine`/`off`）。
详见 [GitHub 集成](github-integration.md)。

**幕布（两张卡合成一张：一个启用开关 + 左右二选一）**:
设置页 → 插件 → **只有一张「幕布」卡片**，两个控件各管一件事：

- 标题行右侧的**开关** = 是否启用幕布（关掉时两条路都不开，`mubu_*` 工具不注册）；
- 下面**左右二选一** = 用哪种方式，**默认「内建接口」**：

| 方式 | 说明 |
|---|---|
| 内建接口（默认） | 内部 API，**普通会员可用**；账号密码写在 `~/.ethan/.secrets/mubu.env` |
| 官方 MCP | OAuth 网页授权，**需领航员（Max）会员** |

两条路**互斥**（官方 MCP 开着时内建工具不注册，否则工具名撞车），所以方式是二选一而不是
两个独立开关。切换走 `POST /api/mubu/mode`（body `{mode: "off"|"internal"|"mcp", enabled?: bool}`），
后端**原子地同时**改 `tools.mubu.enabled` 与 `tools.mcp.servers` 里的 `mubu` 条目，
不会出现「两条都开」这种 agent_factory 只会静默忽略一边的状态；切换后清 ToolRegistry
缓存，**下一条消息即生效**，不用重启。从官方 MCP 切走时只置 `enabled: false`、不删条目
也不撤销令牌，切回来不用重新走 OAuth。

关掉总开关**不会丢**选好的方式：后端把它记在 `tools.mubu.preferred_mode` 里，下次打开开关
直接沿用，不用重选。`enabled: false` 时左右切换只改偏好、不会把工具打开。

> 为什么不用通用插件开关：`_PluginDef` 的 `config_path` 是点分路径，`tools.mcp` 只解析到
> `MCPConfig`（没有 `enabled` 字段），`_apply_plugin_config` 靠 `hasattr` 静默跳过，开了等于
> 没开。所以 `mubu-internal` 仍在 `PLUGIN_REGISTRY` 里（`/api/plugins/mubu-internal` 照旧可用），
> 但 `GET /api/plugins` 不再把它列出来——否则插件页会同时出现两张都叫「幕布」的卡片。

**官方 MCP 这条路**（卡片里选「官方 MCP」后出现「去授权 / 断开授权」）。幕布的 MCP 只支持
OAuth 2.1 网页授权（公共客户端 + PKCE S256 + 动态客户端注册，**没有 client_secret**），
所以不能用静态 `bearer_token`，需要 `auth: "oauth"`：

```yaml
tools:
  mcp:
    servers:
      - name: "mubu"
        url: "https://mubu.com/mcp/server"
        auth: "oauth"      # 令牌从 ~/.ethan/.secrets/mcp-oauth/mubu.json 读，不写这里
        enabled: true
```

授权流程（前端点「去授权」触发，不需要重启服务）：

1. `POST /api/mcp-oauth/mubu/start` — 幂等动态注册 client（`https://mubu.com/mcp/register`），
   生成 PKCE + 一次性 `state` 落本地 pending（15 分钟 TTL），返回授权页 URL；
2. 浏览器打开 `https://mubu.com/mcp/authorize`，登录幕布并同意；
3. 幕布回跳 `GET /api/mcp-oauth/mubu/callback?code=...&state=...` —— 这个端点**不验 Ethan 的
   Bearer**（浏览器重定向带不上），安全性靠一次性 32 字节 `state` 校验；
4. 后端用 `code` 去 `https://mubu.com/mcp/token` 换 access_token / refresh_token，
   落 `~/.ethan/.secrets/mcp-oauth/mubu.json`（0700 目录 / 0600 文件），302 回插件页；
5. 前端轮询 `GET /api/mubu/status`，`mcp_authorized` 变 true 后卡片显示已连接。

连接 MCP 时每次都重新取 token：过期且有 `refresh_token` 时自动 refresh 并回写
（服务端不轮换时保留旧 refresh_token）。`POST /api/mcp-oauth/mubu/disconnect` 撤销远端令牌
并清本地存储（远端失败也照清）。

开关切换与授权变化都会 `disconnect_all()` + 清 ToolRegistry 缓存，**下一条消息即生效**，
不需要重启服务。

限制（2026-12-12 实测）：需要幕布**领航员（Max）会员**——OAuth 流程本身不校验会员，
校验发生在调用工具时；加密文档不可读；加密文件夹与今日速记文件夹不出现在目录列表。

**内建接口这条路**（卡片里选「内建接口」）：
官方 MCP 要领航员会员。这条路走幕布内部接口，**普通会员即可用**。

- 后端：`ethan/tools/builtin/mubu_api.py`（接口层）+ `ethan/tools/builtin/mubu.py`（工具层），
  走幕布桌面端/网页端实际使用的 `https://api2.mubu.com`，鉴权头是 `jwt-token`。
  接口面参考 zxsos/mubu-mcp（MIT 协议），已用 Python 重写。
- 开关：`tools.mubu.enabled`（统一卡片写它；旧的 `mubu-internal` 插件入口仍可用）。
- 账号密码**不写 config.yaml**：放 `~/.ethan/.secrets/mubu.env` 的 `MUBU_PHONE` /
  `MUBU_PASSWORD`（或同名环境变量）。首次调用工具时用它换 JWT，落
  `~/.ethan/.secrets/mubu.json`（0700 目录 / 0600 文件），之后长期复用；JWT 过期后
  工具会报错，删掉 `mubu.json` 即可自动重新登录。
- 与官方 MCP **互斥**：两条都开着时官方 MCP 优先，内建 `mubu_*` 工具不注册（避免工具名撞车）。
  统一卡片保证不会写进这种状态。
- 工具注册 ≠ 广播：`mubu_*` 必须同时列在 `defaults.routing.base_tools`（full 档）与
  `fast_base_tools`（fast 档，只放只读工具）里，否则工具注册进了 registry 却不在
  广播集里，模型看不见就会去 `rg_search` / `shell` 满盘 grep 本地文件（实测踩过）。
  ⚠️ **新增 mubu 工具时必须同步加进 `base_tools`**：`mubu_export` 加的时候漏了，
  模型看不见就转头用 `browser_session` 去开幕布网页（实测踩过）。
  `tests/test_mubu.py::test_every_mubu_tool_is_broadcast_in_full_path` 现在锁着这条。
  **唯一刻意不广播的是 `mubu_share` / `mubu_unshare`**：分享链接对外可访问，而
  「非主人不许跑 side_effect 工具」的硬守卫（`ChannelGuardProvider`）只在飞书渠道装了，
  微信渠道 `create_agent(channel="wechat", toolset="full")` 全程没有守卫，广播出去等于
  群里谁都能把主人的文档公开。要用时模型仍可 `find_tools` 激活。
- 「思维导图 / 大纲」默认落幕布：`system_prompt.py` 的 `_mindmap_protocol()` 只在
  本轮**真正广播**了 `mubu_*` 时注入（`agent._select_route` 把 `tools_list` 传进来，
  判据不是完整 registry——fast 档只广播 4 个只读工具，按 registry 写会教模型去调
  `mubu_create_doc` 这类本轮不在上下文里的工具；也不是现读凭据——工具表按
  `(toolset, channel, mode)` 缓存，凭据实时读会和它不同步）。fast 档没有写工具时，
  协议会明说「先用 `find_tools` 激活写工具」而不是点名不存在的工具；文件导出（`mubu_export`）
  同理——fast 档也不广播它，同样是「先 `find_tools` 激活」，full 档才直接点名。
  协议里还有一条**图片**规则：幕布没有图片导出能力（服务端不提供图片导出），用户要图时
  如实说明导不了，**不要**用 `browser_*` 开幕布网页截图、也不要自己画图交差。
- `mubu_whoami` 输出的手机号**脱敏**（`138****5678`；非 11 位纯 ASCII 数字一律整串打星，
  全角数字也算——`isdigit()` 对全角返回 True，只判它会漏出前 3 后 4）——
  模型和对话记录都不需要明文手机号。
- 工具：`mubu_whoami` / `mubu_list_docs` / `mubu_search_docs` / `mubu_recent_docs` /
  `mubu_get_doc` / `mubu_create_doc` / `mubu_create_folder` / `mubu_rename` / `mubu_delete` /
  `mubu_delete_nodes` / `mubu_append_node` / `mubu_append_children` / `mubu_append_tree` /
  `mubu_indent_nodes` / `mubu_share` /
  `mubu_unshare` / `mubu_export` / `mubu_daily_notes` / `mubu_read_daily_note` /
  `mubu_daily_note`。
  输出含 doc_id / folder_id / 导出 URL 等要回填的
  标识符，所以全部 `no_compress=True`；`mubu_delete` / `mubu_delete_nodes` /
  `mubu_indent_nodes` 是 `consent_always=True`。
  没有 `mubu_login` 工具 —— 账号密码不经过模型。
- 写入走协作通道 `POST /v3/api/colla/events`，body 是 create action：
  `events:[{name:"create", created:[{index, parentId, node, path}]}]`，`parentId` 为 null
  表示挂根节点下，`path` 是从根到该节点的子节点下标路径。
  ⚠️ 参考实现里那种「提交整棵节点树」的 update 写法服务端会返回 latestVersion 但**不落盘**，
  读回来节点数不变 —— 已按桌面端 `postChangeset` 的真实格式重写。
- 删节点走同一个通道，event 是 `{name:"delete", deleted:[{id, node:{id}}]}`。
  几个实测结论（临时文档上反复验过）：`deleted` 这个键名必须对（写 `deleteItem` 报
  `code=5002 deleteItem is illegal`）；每个元素**必须有 `node` 字段**（哪怕只给
  `{"id": ...}`，只写 `{id, path}` 同样报 5002）；删父节点**连带整棵子树**；
  id 不存在时静默成功（版本号照样 +1），所以 `delete_nodes` 会先读一遍把「找不到」的 id
  单独报出来、且一个都没命中时直接不发写请求；版本被别处改过报 `code=5009
  DUPLICATE_REQUEST`，工具会把这句话翻译成「重读再试一次」而不是原样丢给模型。
  `mubu_delete_nodes` 和 `mubu_delete`（删整篇文档/文件夹）是两回事，别混用。
- 缩进已有节点用 `mubu_indent_nodes`（等价于 app 里按 Tab）。服务端**只有 create / delete
  两种事件**，`move` / `update` 实测分别报 `event name is illegal: move`、
  `updateItem is illegal`（枚举 update/change/modify/set/changeText/edit 也都试过），
  所以实现是「在 parent 下 create 出同名副本 → delete 原节点」。由此带来的固定副作用：
  节点 id 会变；副本落在 parent 子节点列表**末尾**（没法插到中间）；文本和原有子节点
  保持不变。`append_children` 本身**是支持层级的**（`parent_id` / `parent_text` 指定挂到哪个
  节点下），坑在于「标题 + 它的内容」塞进同一个 batch create 就都成了兄弟——多层级内容要用
  `mubu_append_tree` **一次**写完（见下条）。
- 带层级写入用 `mubu_append_tree`（2026-12-14 实测，临时文档）：一次请求写整棵子树，
  每层都嵌套正确，不需要之后再 indent（避免节点 id 变化）。`tree` 接受三种写法：
  1. 嵌套对象：`[{"text":"上午","children":[{"text":"9:00 起床","done":true}]}]`
     （节点可带 `note` 备注、`done` 待办勾选）；
  2. 指针列表：`[{"id":"a","text":"上午"},{"id":"b","text":"9:00","parent":"a"}]`
     —— id 由调用方自拟、只在本次请求内有效（不是幕布节点 id），`parent` 为 `null` 表示根，
     支持先引用后定义；重复 id / 父节点不存在 / 成环无根都会报错；
  3. Markdown 缩进列表字符串：`"- 上午\n  - 9:00 起床\n- 下午"`（Tab 按 4 空格，非列表行报错）。
  裸字符串视为 `{"text": ...}`。父节点**必须已存在**：给节点 id（`parent_id`，任意层级）
  或**顶层**节点的精确文本（`parent_text`，0 个 / 多个匹配都报错）；两者都匹配不上就直接
  报错、**不会自动新建父节点**——要新建父节点就把它一起写进 `tree` 的顶层。
  服务端实测：同批 create 里 `parentId` 可以是本批刚生成的节点 id（父事件在前即可）；
  **`parentId` 才是层级真源，`path` 只是记录**（写错甚至写成平级下标也照样正确嵌套）；
  父节点 `node.children` 自带子数组也有效。⚠️ `parentId` 指向不存在的节点时服务端回
  `code=0` 但**整批静默不落盘**（版本号不变），所以实现先读文档校验父节点存在。
  已有的 `mubu_indent_nodes` 保留，只用于**重新嵌套已经存在**的节点。
  缩进和追加都走同一个 `_retry_on_version_conflict`：撞 `5009 DUPLICATE_REQUEST`
  自动重读最新 `baseVersion` 再提交一次（只重试一轮，持续冲突就报错让调用方重来）。
- 数据格式：`mubu_get_doc` 默认把节点树渲染成 Markdown（`## 顶层` / `- 子节点` /
  `[x]` `[ ]` / `> 备注`），**会丢掉节点 id 和 HTML 富文本**；要原样结构传 `raw=true`，
  返回带节点 id / `done` / `task` / `children` 的原始节点树 JSON。
- 实测修正（2026-12-13，真实账号跑通）：搜索参数名是 `keywords`（复数，传 `keyword`
  会回 code=1 system error）；`list/get_all_documents_page` 不认 page/pageSize，
  返回的是全量 {folders, documents}（167 篇 + 47 个文件夹），所以「最近编辑」是
  拉全量后按 updateTime 倒序截断；三个目录接口统一用 `folders` + `documents` 键，
  时间字段是毫秒 `updateTime`。
- 分享（2026-12-13 真实账号实测）：`POST /v3/api/document/create_link`，**字段名必须是
  `docId`**（传 `id` / `documentId` 都回 code=1 system error）；域名取
  `POST /v3/api/common/share_domain`（实测 `share.imubu.com`），链接格式
  `https://share.imubu.com/doc/{shareId}`（`/{shareId}` 少一层是 404）。默认 7 天有效、
  不允许另存（`shareSave=0`），**只生成链接、不改文档权限**；撤销用
  `POST /v3/api/document/close_link`（同样带 `docId`，幂等）。
  ⚠️ 分享链接是**对外可访问**的，等同于把全文公开给拿到链接的人 —— 工具描述里写明了这一点。
  接口只有文档级，**没有「只分享某个节点及子树」的参数**；节点级请用导出（`node_text`）。
- 导出（2026-12-13 真实账号实测）：`POST /convert/export/v2`，body
  `{type, definition, title, userId, nodeId}` —— `definition` 是 `document/edit/get` 的文档
  模型 JSON **原样透传**（服务端按它渲染），`nodeId` 传节点 id 即**只导出该节点及其子树**，
  留空导出整篇（实测子树 PDF 4727 bytes vs 整篇 7185）。返回
  `{taskId, path, errorPath, state}`，异步任务：HEAD 轮询 `path` 到 200 即下载。
  服务端类型白名单只有 **markdown / pdf / docx / doc / html**（其他值一律 HTTP 400，
  代码里提前本地拒掉）。
- **没有图片导出**：导图是前端 minder 组件在浏览器里渲染的（bundle 里 `generateMinderImage` /
  `generateMinderSvg` / `generateMinderPngFromSvg`），大纲图片、Word（`generateDocxBlob`）
  同理，全在前端跑，**没有服务端接口**。曾经做过一个 `mubu_export_image`（起无头 Chrome
  用 CDP 打开真实编辑器、走幕布自己的渲染管线出图），因为要拖一个浏览器进链路、依赖本机
  Chrome、还得临时切文档视图再还原，**已整条移除**，图片导出不再支持 —— 用户要图时如实
  说明导不了，别用 `browser_*` 开幕布网页截图，也别自己画图交差。
- 节点级导出只拉一次文档：工具层用 `api.load_definition` 取 definition 换 `node_id`，
  再把同一份 definition/title 传给 `export_file`，不重复请求。
  节点没带 `id` 时**直接报错**，不退化成「导出整篇」。
- 分享/导出（`mubu_share` / `mubu_unshare` / `mubu_export`）都标 `side_effect=True`：
  前两个产生对外可访问的链接，`mubu_export` 在幕布服务端建导出任务。三方渠道认主人后，
  非主人调这些工具会被守卫拦掉。
  ⚠️ `/v3/api/export/image` 看着像图片接口但**不可用**：任意输入（真实 doc_id、空 body、
  假 id）都回 `code=0` + `null.png`，完全不校验，别拿它做实现依据。
- 今日速记（2026-12-13 真实账号实测，逆向自网页端 bundle）：
  - 列表 `GET /v3/api/document/dailyNotes?action=1`（**只读**；`action=0` 会顺手把今天的日节点
    建出来，所以默认传 1），返回 `{folderId, docs:[{id, name, updateTime}]}` —— 幕布按年开一篇
    大笔记（`2025年` / `2026年` / 用户自建的 `openclaw`），都在文件夹 `Daily Notes` 下。
  - 节点靠两个**非通用**字段被幕布认成日期节点，缺了就只是普通节点：
    `dailyNoteDate` = **本地零点**毫秒时间戳（`1797091200000` = 本地 2026-12-13 00:00），
    `dailyNoteDateType` 1=日 / 2=月；文案格式 `12月` / `12 月 13 日，周日`，
    `heading` 月=2 日=3。
  - 层级固定 **根 → 月 → 日**：幕布自己的 `isDailyDateNode` 要求「父节点是月节点」，
    日节点直接挂根上幕布不认。
  - 写入仍是 `colla/events` create，但**月节点和日节点必须分两批提交** —— 塞同一批实测
    `code=5007 unknown error`；空文档 `base_version` 必须原样带 `0`（发 `1` 也报 5007）。
  - 工具：`mubu_daily_notes`（列速记笔记）/ `mubu_read_daily_note`（读某天 Markdown）/
    `mubu_daily_note`（幂等建某天节点，`side_effect=True`）。不传 `doc_id` 时按年份**精确匹配**
    `YYYY年` 那篇；找不到时提示先 `mubu_daily_notes` 列一下传 id（笔记被改名时「去幕布里点一次」
    不会新建，别把用户卡在那句提示上）。
  - 幂等命中时 `children` 会被丢弃（节点已存在就一行都不动），返回里会明说「children 没有写入」，
    要写内容得用 `mubu_append_tree(parent_id=...)`（平铺内容才用 `mubu_append_children`）。
  - 同一天出现多个日节点（手点过 / 残留）时，`mubu_read_daily_note` 只读第一个，
    但会在返回里提示「还有 N 个重复节点」。
  - 模板读不到：偏好接口 `GET /v4/api/user/preferences/settings` 能拿到
    `daily_note_template.template_id`，但那篇模板文档走常规接口读是 `code=16`，
    所以工具**无法自动灌模板**，只能靠调用方传 `children`。
- 风险：这是逆向幕布内部接口，接口可能随版本变化；账号密码交给本机程序换取 JWT，
  JWT 落本地明文（与 `.secrets` 其它凭据同等待遇，不是加密保险箱）。
  加密文档不可读；加密文件夹与今日速记文件夹不出现在目录列表（服务端限制，与走哪条路无关）。

---

## 自定义工具

继承 `BaseTool` 并注册即可：

```python
from ethan.tools.base import BaseTool

class MyTool(BaseTool):
    name = "my_tool"
    description = "Does something useful"
    parameters = {"type": "object", "properties": {...}}
    
    async def run(self, **kwargs) -> str:
        # 实现逻辑
        return "结果"

# 注册
registry.register(MyTool())
```

无需修改 Agent Loop 或其他代码！

---

## 性能提示

- **Fast Path 模式**: 部分工具（`shell`, `file_read`）在 fast path 下可用
- **缓存**: 可缓存工具（`cacheable=True`）避免重复调用
- **无压缩**: 关键工具（`no_compress=True`）输出不被压缩，保持原始结构

---

## 常见问题

**Q: 如何切换搜索引擎？**  
A: 编辑 `~/.ethan/config.yaml`:
```yaml
tools:
  web_search:
    provider: tavily  # 或 searxng
    api_key: tvly-xxx
```

**Q: 为什么我的文件读不了图？**  
A: 确保图片格式为 png/jpeg/gif/webp，且未损坏。SVG/BMP 仅显示卡片。

**Q: 如何禁用某个工具？**  
A: 搜索/日程等可选工具按实际配置开关门控；`defaults.routing.base_tools` / `fast_base_tools` 只控制初始广播，不是安全禁用，find_tools 仍可激活已注册工具。彻底禁用需从注册链路移除，不应建议普通用户直接改源码。

---

## 参考文档

- [工具注册实现](../ethan/core/agent_factory.py)（注册与渠道/模式门控）
- [工具注册表与执行器](../ethan/tools/registry.py)
- [Skill 系统](./skills.md)
- [接口文档](./interface.md)
