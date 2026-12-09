# 对话模式（Mode）

「模式」是一个命名的人格 / 工作态。切到某模式后，Agent 的身份、可用技能、记忆抽取行为都会随之改变；切回默认（工作助手）则一切恢复常态。模式是数据驱动的——内核只认 [`ethan/core/modes.py`](../ethan/core/modes.py) 里的 `MODES` 表，不认任何具体人格，新增一个垂类模式 = 往表里加一条数据。

## 内置模式

| key | 别名 | 说明 |
|-----|------|------|
| （空） | — | 默认「工作助手」 |
| `companion` | 陪伴 / counselor / 苏念 | 苏念 · 陪伴倾听（人格覆盖，熟读《臣服实验》） |
| `legal` | 法律 / 法律专家 / 法务 | 法律专家（依赖外部技能 `legal-assistant`，按需安装） |
| `minimal` | 精简 / 精简模式 | **精简模式**：只挂基础工具、用极简 system prompt、不注入记忆、不带历史上下文（引用某条消息时才带上那条 + 其 tool 调用与产出文件路径） |

> **key 是稳定的英文 slug**（持久化到 `sessions.mode` / 比较用），中文走 `label`（UI 展示）和 `aliases`（用户输入 `/mode 法律` 也能切）。这样 DB 值与显示名解耦，改显示名不动 key。

## Mode 的字段（modes.py）

| 字段 | 作用 |
|------|------|
| `key` / `aliases` | 规范名 + 可解析别名（持久化用 key） |
| `label` / `icon` / `accent` / `blurb` | UI 展示（Web 下拉、胶囊配色、提示语） |
| `persona_skills` | 人格正文来自哪个 skill（如苏念）；扮演型模式用 |
| `identity` | **模式级身份覆盖**：进模式即注入，不依赖触发词。用于工具型模式声明专业身份（如法律模式声明「执业律师助手」），避免被默认人设/记忆带偏 |
| `requires_skill` / `install_source` / `install_alias` | 该模式依赖的技能、安装来源、`ethan skill add` 友好别名 |
| `extract_psych` | 记忆抽取时是否额外抽心理画像 |

## 怎么切换

- **Web / Desktop**：输入框旁的模式下拉，选「⚖️ 法律专家」等即可；切换即持久化到当前会话，刷新/重进保持。
- **CLI / 飞书等渠道**：`/mode 法律` 切入、`/mode default` 切回默认。模式名无法识别时**保持当前模式不变**（不会误切回默认）。
- 模式存在会话上（`sessions.mode`），恢复同一会话可还原；新建会话不保证继承旧模式。双端从 `/api/modes` 取模式表，随聊天/会话更新传 mode。

## 精简模式（minimal）

`minimal` 是一个「无状态、干活用」的工作态，适合「只想要个干净助手、不要被记忆/历史/人格带偏」的场景。切到它后：

- **工具集固定**：只挂 [`MINIMAL_TOOLS`](../ethan/core/modes.py) 白名单（文件读写 `file_read/write/edit/list`、检索 `rg_search/fd_find`、`shell`、`web_search/web_fetch`、`skill_read/skill_list`、`find_tools`）。记忆 / 定时 / 委派 / 浏览器 / deliver_file 等长尾工具一概不注册。
- **system prompt 极简**：只保留 `<soul>`（基础原则）+ `<identity>`，外加一句模式说明、当前时间/模型/工作目录。不注入 user_profile、行为准则、技能匹配、历史摘要、记忆召回提示、记忆信号。
- **不用记忆**：不注入长期记忆，`recall_memory` 等记忆工具不注册，对话结束后也不触发记忆合并（`_maybe_consolidate` 直接跳过）。
- **不带历史上下文**：每次请求只带「当前这条消息」。只有在**引用某条消息**时，才把那条消息带上——并且若它是执行过工具的 assistant 消息，还会附上其 **tool 调用列表** 和 **产出文件的路径 + 简短描述**（不读文件内容）。引用定位优先用 `quote.message_id`（前端引用按钮已带上），无 message_id 时按内容兜底。

> 实现入口：`ethan/core/modes.py`（`minimal` 标志 + `MINIMAL_TOOLS`）、`ethan/core/agent_factory.py`（工具注册门控）、`ethan/core/agent.py::_select_route`（路由门控）、`ethan/core/system_prompt.py`（精简 prompt 分支）、`ethan/interface/routers/chat.py`（历史裁剪 + 引用增强）、`ethan/interface/routers/helpers.py::_enrich_quote_for_minimal`（引用 tool/文件附带）、`ethan/interface/routers/tasks.py`（跳过记忆合并）。

## 技能与模式的关系（零污染）

Skill 的 frontmatter 可声明 `modes: [法律]`：

- **模式专属**（modes 非空）：只在所列模式生效，且**一旦处于该模式就无条件命中**（用户显式切模式即最强意图信号，不再卡触发词）；其它模式完全不出现。
- **通用**（modes 为空）：所有模式可用，按触发词关键词匹配。
- `modes` 里写规范 key（`legal`）或别名（`法律`）都行——匹配时会归一化。

## 依赖外部技能的模式：按需安装体验

法律模式依赖的 `legal-assistant` 技能**不随主仓库分发**（改写自第三方 CC-BY-NC 内容），托管在独立公开仓库 [`llm011/ethan-legal-skill`](https://github.com/llm011/ethan-legal-skill)。接入体验遵循「自动安装 + 可见反馈 + 失败兜底」：

1. **自动安装**：原生请求发现依赖缺失时，prompt 指示模型先反馈再调用 `install_skill`，不再先问一轮；不是下拉动作本身同步安装。安装后下次对话重载技能，当前轮不保证已取得完整正文。
2. **可见反馈**：安装前先告知「正在为法律模式安装技能…」，不静默联网（符合「副作用可见」原则）。
3. **失败兜底**：离线 / 代理不通装失败时，提示手动 `ethan skill add legal` 后重试。

> 手动安装：`ethan skill add legal`（= `llm011/ethan-legal-skill/skills/legal-assistant`）。docker 下可设 `ETHAN_INSTALL_SKILLS=legal` 在 `docker compose up` 时自动装。

## 新增一个垂类模式（给开发者）

1. 在 `MODES` 加一条 `Mode(...)`，填 key / aliases / label / icon / accent / blurb。
2. 扮演型 → 配 `persona_skills` 指向人格 skill；工具型 → 配 `identity` 声明专业身份。
3. 若依赖外部技能 → 配 `requires_skill` + `install_source` + `install_alias`，按需安装链路自动生效。
4. 技能本体若含第三方内容，托管到独立公开仓库，**不要内置进主仓库**。

这样 Web/Desktop 下拉、`/mode` 命令、技能过滤、按需安装全都自动适配，无需改 agent / 前端。
