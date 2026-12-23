"""config 的 Pydantic 配置模型定义（纯数据结构）。

从 core/config.py 抽出；Config.model_rebuild() 需要在 UserConfig 导入后执行，
时序与原模块保持一致。运行时的加载/保存/锁/单例仍在 core/config.py。
"""
from __future__ import annotations

import re
from pathlib import Path
from typing import Literal, Optional

from pydantic import BaseModel, Field, field_validator


class ProviderConfig(BaseModel):
    api_key: str = ""
    base_url: Optional[str] = None
    proxy: Optional[str] = None  # provider 级别代理，覆盖全局
    type: str = "openai_compat"  # "anthropic" | "openai_compat"
    disable_prompt_cache: bool = False  # 第三方 Anthropic 兼容服务不支持 cache_control 时设为 true


class ModelEntry(BaseModel):
    id: str
    provider: str
    description: str = ""
    alias: list[str] = Field(default_factory=list)  # 短名，如 ["flash", "gemini"]
    # 是否支持图片输入。None = 未声明 → 照发图片（让上游显式报错，而不是
    # 静默剥掉，详见 OpenAICompatProvider._supports_vision）。
    # 显式 True/False 为权威值，优先于任何按模型名的推测。
    vision: Optional[bool] = None
    fallback_providers: list[str] = Field(default_factory=list)  # 主 provider 不可用时依次尝试的备选 provider key 列表


class TaskReviewKey(BaseModel):
    """`POST /v1/task-review` 的专用 key：单一用途 + 固定 scope。

    **只存摘要**：`sha256` 是 key 明文的 SHA-256 十六进制（加前缀 `sha256:` 也可，
    读取时会规范化）。不存明文、不在任何接口回显。
    单独吊销 = 从 `network.task_review_keys` 里删掉这一条（或 `enabled: false`）；
    这些 key **不**进入 `network.api_keys`，互不通用。

    也可以只写 `secret_ref`：一个环境变量名或 `~/.ethan/.secrets` 里的键名，
    运行时解析出明文后同样只做 constant-time 比较（明文不落 config.yaml）。
    """

    id: str = ""  # 展示/日志用（可选，不参与鉴权）
    scope: Literal["work", "life"]
    sha256: str = ""  # key 明文的 SHA-256 hex
    secret_ref: str = ""  # 或：环境变量名（解析明文，比较后不落盘）
    enabled: bool = True
    description: str = ""

    @field_validator("sha256")
    @classmethod
    def _normalize_digest(cls, v: str) -> str:
        value = (v or "").strip().lower()
        for prefix in ("sha256:", "sha256-"):
            if value.startswith(prefix):
                value = value[len(prefix):]
        if value and (len(value) != 64 or any(c not in "0123456789abcdef" for c in value)):
            raise ValueError("task_review_keys[].sha256 必须是 64 位十六进制 SHA-256")
        return value


class NetworkConfig(BaseModel):
    proxy: Optional[str] = None  # http://127.0.0.1:7890
    base_url: str = ""  # 服务端外部可达地址（如 http://localhost:8900），用于拼接 assets URL；空=自动推断
    auth_token: str = ""  # Web UI 浏览器登录 token（default profile 的 web_token）
    api_keys: list[str] = Field(default_factory=list)  # /v1/chat/completions API keys（default profile）
    mcp_api_key: str = ""  # MCP Server 端点鉴权 key（豆包等外部 MCP 客户端连接时使用）
    # /v1/task-review 专用 key：每把绑定 scope=work|life，和 api_keys 完全隔离。
    # 见 ethan/interface/routers/task_review.py 与 ethan/core/task_review.py 的说明。
    task_review_keys: list[TaskReviewKey] = Field(default_factory=list)


class ServerConfig(BaseModel):
    """ethan serve（HTTP API + Web UI）的监听地址。

    优先级：显式命令行参数 > 本配置 > 内置默认（0.0.0.0:8900）。
    注意 save_config 用 exclude_defaults=True，两个字段都等于默认值时不会写进
    config.yaml——改过端口才会落盘。
    """

    host: str = "0.0.0.0"  # 监听地址；只想本机访问可设 127.0.0.1
    port: int = 8900  # 监听端口


class TtsConfig(BaseModel):
    """媒体技能（article-to-video / book-audio-digest）的 TTS 后端配置。

    默认 edge-tts（在线）；backend=ethan-tts 时改用本机安装的 ethan-tts CLI。
    加进 Config 模型是为了让 config.yaml 的 tts: 段能随 save_config 往返保存——
    pydantic 会忽略模型外的顶层字段，不加这段的话用户手写的 tts 配置会在下一次
    设置保存时被静默丢掉。
    """

    backend: str = "edge-tts"  # edge-tts | ethan-tts（edge / ethan 为兼容别名）
    voice: str = ""  # ethan 后端音色（id 或名称，如 preset:Vivian）
    instruct: str = ""  # ethan 后端语气指令
    base_url: str = ""  # ethan-tts 服务地址，空=用 CLI 默认 127.0.0.1:8765
    command: str = ""  # ethan-tts 可执行文件，空=用 PATH 里的 ethan-tts
    timeout_sec: float = 0.0  # 单次合成超时，0=用内置默认 300s
    autostart: bool = True  # 服务没跑时是否让 CLI 后台拉起本地 ethan-tts
    # 默认语速，edge 的 +N% 写法；ethan 后端换算成保音高倍率（+10% → 1.1×）。
    # 留空 = 跟随 manifest 的 voice.rate（旧行为）；设了就覆盖 manifest 默认值。
    rate: str = ""


class AsrConfig(BaseModel):
    """语音识别（ASR）后端配置。

    与 TtsConfig 对称：语音输入和语音输出是同一个「本地 vs 云端」的取舍，
    分开配置是因为两者可用的后端不同（本地 ASR 依赖 ethan-tts 的 stt 模块，
    云端则可能只有 TTS 没有 ASR）。

    默认 off：语音输入需要麦克风权限 + 模型权重，不该默认开启。
    """

    backend: str = "off"  # off | ethan-tts
    model: str = ""  # ethan-tts 的 ASR 模型 key（空=用它自己的默认）
    language: str = ""  # 识别语言提示（空=自动）
    base_url: str = ""  # 空=与 tts.base_url 同源
    timeout_sec: float = 0.0  # 0=内置默认


class WeChatConfig(BaseModel):
    enabled: bool = False  # 设为 true 后 ethan serve 自动启动 iLink 长轮询
    # 登录凭证由 ethan wechat login（或首次启动时扫码）自动写入
    # ~/.ethan/memory/wechat_credentials.json，无需手动填写。
    owner_user_id: str = ""  # 主人的 iLink user_id，首次私聊自动记录


class LarkConfig(BaseModel):
    # 飞书渠道开关：
    #   None  = 未显式设置（兼容旧配置：配了 app_id 就自动启动监听）
    #   True  = 启用（ethan serve 启动时建立长连接）
    #   False = 已停用（断开长连接，下次启动也不连接；保留 lark-oapi/lark-cli 与凭证）
    enabled: bool | None = None
    app_id: str = ""
    app_secret: str = ""
    verification_token: str = ""  # for event subscription verification
    encrypt_key: str = ""  # optional, for encrypted events
    # 复杂(high/full)回复是否用卡片(interactive)发送以支持流式编辑。
    # True：full 档用卡片流式 patch；fast 档始终用 post markdown 一次性发。
    # False：所有档位都用 post markdown 一次性发（无流式编辑，但有 thinking 表情指示）。
    use_card: bool = True
    # 主人识别（飞书按发消息者 open_id 认主人）。空 = 还没认主人，首条消息后会询问。
    owner_open_id: str = ""
    # 主会话：用于发通知 / 定时任务结果的 chat_id。空 = 未设。
    main_chat_id: str = ""
    # 群聊响应模式（开通 im:message.group_msg:readonly 后生效，bot 可收到全量群消息）：
    # mention_only - 只回复 @mention（默认；未开通全量权限时也能工作）
    # always       - 所有群消息都回复
    # keywords     - 消息含任一 group_keywords 才回复（支持 * 通配）
    # llm_filter   - 调小模型判断是否需要处理（额外延迟约 0.5-1s，但可过滤无关闲聊）
    group_response_mode: str = "mention_only"
    # keywords 模式的关键词列表，例如 ["ethan", "帮我*", "查一下*"]
    group_keywords: list[str] = Field(default_factory=list)
    # llm_filter 模式的自定义过滤提示词（空则用内置默认提示）
    group_llm_filter_hint: str = ""
    # 本 bot 在飞书群里的显示名 / open_id（mention_only 模式用于识别是否 @ 了本 bot）。
    # 留空时运行时会通过 /open-apis/bot/v3/info 自动解析并缓存（见 lark/client.py），
    # 不再把「任意 @」当成 @ 本 bot。显式填写可覆盖自动解析结果（例如多 bot 重名时填 open_id）。
    bot_name: str = ""
    bot_open_id: str = ""


class FastRule(BaseModel):
    """一条快捷路由规则：命中任一关键字 → 走 Fast Path，并按需加载指定的工具/技能。

    设计意图：fast 档默认只挂基础系统工具（见 RoutingConfig.fast_base_tools）。
    某条规则命中时，在基础工具之上额外挂载本规则声明的 tools，并强制注入 skills。
    若挂载的工具/技能仍不足以完成任务，模型可自行调 find_tools 激活全部进阶工具兜底。
    """
    name: str = ""                                   # 规则显示名（UI 展示用，可空）
    keywords: list[str] = Field(default_factory=list)  # 命中任一即触发（支持 * 通配）
    tools: list[str] = Field(default_factory=list)     # 额外挂载的工具名
    skills: list[str] = Field(default_factory=list)    # 强制注入 prompt 的技能名


class KernelSelectionConfig(BaseModel):
    """内核选择配置（见 ethan/kernel/runtime.py）。

    默认 `default=""` 等价于 ethan 原生内核，行为与引入多内核之前完全一致。
    配成外部内核（claude_code / codex / opencode）时，那一轮对话的执行权交给
    对应的外部 runtime —— 注意它不走 Ethan 的工具/技能/记忆，也不做中途授权，
    详见 ethan/kernel/claude_kernel.py 的取舍说明。

    task_rules 是「按任务类型选内核」的映射，key 为 task_kind
    （coding / chat / research ...），value 为内核名。未命中的走 default。
    """
    default: str = ""  # "" = 原生 Ethan；可选 ethan | claude_code | dsh | opencode | antigravity | codex | pi
    task_rules: dict[str, str] = Field(default_factory=dict)  # {"coding": "claude_code"}
    # 外部内核能用多少 Ethan 的工具（通过 /kernel-tools MCP 端点注入）。
    #   "all"      —— 除 shell 外的全部（默认）。用户要求「内核作为 Ethan 的心脏」，
    #                 只读不够，外部内核写不了文件就等于干不了活。
    #   "readonly" —— 只有只读工具
    #   "off"      —— 完全注入，外部内核只用它自己的工具
    # 无论哪种，shell 与 delegate_coding 永不暴露（见 kernel/tool_bridge.py）。
    share_tools: str = "all"
    # 注入给外部内核的 Ethan 上下文粒度：
    #   "off"           —— 不注入人格/准则/画像（仅保留工具共享时的技能索引与记忆提示）
    #   "rules_profile" —— 默认。注入核心执行准则（soul.md）、用户画像（user_profile.md）、
    #                      行为准则（behavioral_guidelines）与运行时上下文（runtime_context），
    #                      保留外部内核原本的说话风格
    #   "full"          —— 全部注入，再追加身份人设（identity.md）与模式人格（mode_identity/persona）
    inject_context: str = "rules_profile"


class RoutingConfig(BaseModel):
    """任务路由配置：命中某条 fast_rule 的关键字 → 走 Fast Path（受限工具集 + 可选 lite 模型）。

    Fast 路由由 fast_rules 关键字驱动；未命中则走 Full Path。
    迭代上限统一用 defaults.max_tool_iterations，不分档——stuck detection 才是真正的兜底。
    """
    fast_base_tools: list[str] = Field(default_factory=lambda: [
        "shell", "file_read", "file_write", "skill_read", "skill_list", "find_tools",
        "schedule_create", "schedule_list", "schedule_remove", "schedule_pause",
        "decide",  # Adaptive Planning 的决策出口（虚拟工具，agent loop 拦截不执行）
        "progress_note",  # 长任务中途用一句话汇报进展（两档都常驻）
        "note_gap",  # 信息缺口跨轮保留
        "ui_card",
        # doc_save/doc_list 与 ui_card 同理：<documents_protocol> 在两个档位都注入，
        # 提示词引用的工具就必须在上下文里，否则模型只能退回 file_write 写 /tmp。
        "doc_save", "doc_list",
        "browser_client",  # 多浏览器连接时的客户端选择入口，必须随浏览器工具一起广播
        # mubu 只读工具：用户把幕布当默认的思维导图/大纲载体，短句「画个思维导图」「读下幕布」
        # 一旦命中某条 fast_rule 走 fast 档，读不到工具就会退回 shell 满盘 grep（同 base_tools
        # 注释里那个实测故障）。只放读类：写操作是低频长尾，交给 find_tools 激活即可。
        "mubu_search_docs", "mubu_get_doc", "mubu_list_docs", "mubu_recent_docs",
        # 速记读取也是只读高频（「今天记了啥」），写速记（mubu_daily_note）留在 full 档。
        "mubu_read_daily_note",
        # LarkAgentX 只读工具：查账号/会话/消息/记忆高频且安全，写操作留在 full 档。
        "larkagentx_list_accounts", "larkagentx_list_chats",
        "larkagentx_chat_messages", "larkagentx_memory",
        "larkagentx_get_settings",
        # GitHub 只读工具：与 LarkAgentX 同款，未启用时不注册、白名单名字无匹配零开销。
        "github_notifications", "github_prs", "github_ci",
    ])  # fast 档永远挂载的基础系统工具；find_tools 用于「规则工具不够时」兜底激活进阶工具
    # ui_card 纳入 fast 档：短的结构化请求（对比/排行/统计/时间轴等）通常走 fast 档，
    # 若不在此广播，模型连工具都不可见 → A2UI 卡片几乎不触发。纳入后两档都能渲染卡片。
    base_tools: list[str] = Field(default_factory=lambda: [
        # 常用核心工具：full 档的初始广播集。
        # 长尾工具不在初始集里，模型按需调 find_tools 激活，避免白白广播 headers 和 schema。
        # browser 工具已移入初始集：扩展连上时直接可用；未连时模型调用后会得到
        # "扩展未连接"的明确报错，优于因 find_tools 激活失败陷入发现死循环超时。
        "shell", "web_search", "web_fetch", "get_weather", "generate_chart",
        "file_read", "file_write", "file_edit", "file_list",
        # doc_save/doc_list 必须在初始集里：它们的存在意义就是「别把产出丢到 /tmp」，
        # 而模型只能调用可见的工具。最初漏放（只注册不广播）→ 提示词教了 doc_save，
        # 工具却不在上下文里，模型只能退回 file_write，问题原样复发。
        "doc_save", "doc_list",
        "skill_read", "skill_list", "find_tools",
        "rg_search", "fd_find",
        "knowledge_search", "knowledge_read", "knowledge_add", "knowledge_edit",
        "knowledge_import_history", "people_event_write",
        "memory_write", "procedure_write", "profile_update",
        "schedule_create", "schedule_list", "schedule_remove", "schedule_pause",
        "agenda_add", "agenda_update", "agenda_remove", "agenda_list",
        # agenda_*：默认 enabled=False 时工具不注册，白名单里的名字无匹配 → 零开销；
        # 日程页开关打开后工具注册即广播进提示词（full 档）。
        "decide",  # Adaptive Planning 的决策出口（虚拟工具，agent loop 拦截不执行）
        "progress_note",  # 长任务中途用一句话汇报进展
        "note_gap",  # 信息缺口跨轮保留
        "set_secret", "get_secret", "list_secrets",
        "skill_create", "install_skill",
        "browser_session", "browser_tab", "browser_page", "browser_client",
        "ui_card",
        "desktop_notify",  # 桌面通知：高频且明确，full 档直接可见，避免模型在 Docker/无头环境绕路用 shell
        # mubu_*：与 agenda_* 同款——插件未启用时工具不注册，白名单里的名字无匹配 → 零开销；
        # 启用后必须在这里，否则「只注册不广播」，模型看不见幕布就会去 grep 本地文件
        # （实测踩过：用户问「我幕布里有个内容…」，模型调了 rg_search/shell 满盘找）。
        "mubu_whoami", "mubu_list_docs", "mubu_search_docs", "mubu_recent_docs",
        "mubu_get_doc", "mubu_create_doc", "mubu_create_folder", "mubu_rename",
        "mubu_delete", "mubu_delete_nodes", "mubu_append_node", "mubu_append_children",
        "mubu_indent_nodes", "mubu_append_tree",
        # mubu_delete_nodes 删单篇文档里的节点（带子树），和 mubu_delete 同级不可恢复；
        # 不广播的话模型会被迫「新建一篇代替」，实测已经把日程写成重复两套（2026-12-13）。
        # 导出也必须广播：#577 加了 mubu_export 却只注册没进名单，模型看不见就转头用
        # browser_session 去开幕布网页（实测踩过）。
        "mubu_export",
        # 今日速记：读写都广播——用户说「记一下今天」「今天速记里有啥」时模型得知道有这组工具。
        # mubu_daily_note 虽然是写操作，但幂等且只在自己的速记里建日期节点（不删、不外发），
        # 风险远低于 share/delete，所以和 mubu_delete 同款直接进初始集。
        "mubu_daily_notes", "mubu_read_daily_note", "mubu_daily_note",
        # LarkAgentX 插件工具：未启用时工具不注册，白名单名字无匹配 → 零开销。
        # 启用后必须在这里，否则「只注册不广播」，模型看不见就会绕路用 shell/lark-cli。
        "larkagentx_list_accounts", "larkagentx_list_chats",
        "larkagentx_chat_messages", "larkagentx_send_message", "larkagentx_memory",
        "larkagentx_get_settings", "larkagentx_update_settings",
        "larkagentx_set_chat_trigger",
        # GitHub 集成工具：未启用时工具不注册，白名单名字无匹配 → 零开销。
        "github_notifications", "github_prs", "github_ci", "github_sync_knowledge",
        # mubu_share / mubu_unshare 刻意**不**广播：分享链接是**对外可访问**的，等于把文档
        # 公开出去，而 ChannelGuardProvider 这条「非主人不许跑 side_effect 工具」的硬守卫
        # 只有飞书渠道装了（lark/agent.py 里 owner_claimed 才 set_consent_provider），
        # 微信渠道是 create_agent(channel="wechat", toolset="full") 且全程没有守卫，
        # 群里任何人都能让它生成主人文档的公开链接。要用时模型仍可 find_tools 激活。
        # deliver_file 不进 base_tools：它会把 home 下任意文件推成聊天里的文件卡片（对外
        # 交付语义），若无条件广播，飞书非主人会话或被注入的消息就能诱导模型交付任意文件，
        # 而它 side_effect=False、ChannelGuardProvider 拦不住。改为在 agent 层「仅 owner
        # 注入 tools_list」（见 agent.py _prepare_route，与 recall_memory 同款思路）：
        # 可见性对 owner 恒定、不依赖散文里的字符位置，同时非 owner 永不广播。
        # 飞书工具不再放在 base_tools：仅飞书渠道注册时才暴露（agent_factory.py）。
    ])
    fast_rules: list[FastRule] = Field(default_factory=lambda: [
        FastRule(
            name="智能家居控制",
            keywords=[
                "关*灯", "开*灯",
                "关*窗帘", "开*窗帘",
                "关*空调", "开*空调",
                "关*电视", "开*电视",
                "关*风扇", "开*风扇",
                "调*亮度", "调*温度", "调*音量",
                "播放音乐", "暂停", "下一首", "上一首",
            ],
            tools=["shell"],
            skills=["home-assistant-control"],
        ),
        FastRule(
            name="定时提醒",
            keywords=[
                "提醒我", "设置一个", "定时任务",
                "schedule", "reminder", "每天*点",
            ],
            tools=["schedule_create", "schedule_list", "schedule_remove", "schedule_pause"],
            skills=[],
        ),
        FastRule(
            name="快捷查询",
            keywords=[
                "查*票", "查*天气", "查*价格", "查*汇率",
                "今天天气", "明天天气", "天气怎么样",
                "*多少钱", "*什么价",
            ],
            tools=["web_search", "get_weather"],
            skills=[],
        ),
        FastRule(
            name="金融行情",
            keywords=[
                "A股", "股票", "上证", "深证", "指数", "行情",
                "大盘", "涨跌", "收盘", "开盘", "基金净值",
                "港股", "美股", "K线", "PE", "PB", "估值",
                "市值", "财报", "ROE", "市盈率", "板块",
                "茅台", "腾讯", "苹果", "AAPL", "TSLA",
                "利润表", "资产负债", "现金流", "EPS",
                "技术指标", "MA", "RSI", "MACD", "KDJ",
                "均线", "成交量", "ETF", "涨幅榜",
            ],
            tools=["shell", "web_search", "generate_chart"],
            skills=["finance-query"],
        ),
        FastRule(
            name="macOS App自动化",
            keywords=[
                "备忘录", "提醒事项", "日历*会议", "日历*日程",
                "滴答清单", "osascript", "AppleScript",
            ],
            tools=["shell"],
            skills=["macos-automation"],
        ),
        FastRule(
            name="出行查询",
            keywords=[
                "12306", "高铁", "火车", "动车", "车次", "列车",
                "北京到", "上海到", "广州到", "深圳到", "杭州到",
                "车票", "时刻表", "最早", "最晚",
            ],
            tools=["shell"],
            skills=["travel-query"],
        ),
    ])
    fast_use_lite_model: bool = True  # Fast Path 用 lite 模型（设备控制/状态查询等简单任务，省钱提速）


class HeartbeatConfig(BaseModel):
    enabled: bool = True
    interval_minutes: int = 10
    # 画像每日压缩触发钟点（北京时间 0-23）。该点之后的首个心跳 tick 触发，每天一次。
    profile_consolidate_hour: int = 2
    model: str = ""  # 心跳任务使用的模型；空则跟随 defaults.model


class DefaultsConfig(BaseModel):
    workspace: str = str(Path.home() / ".ethan")
    model: str = "claude-sonnet-4.6"
    lite_model: str = ""  # 轻量模型，用于记忆压缩/标题生成/skill 生成等（空则按主模型推断）
    fallback_model: str = ""  # 主模型不可用时的兜底模型（模型 id，支持 provider/model 格式）；空=不兜底
    agent_name: str = "Ethan"
    language: str = "zh"
    timezone: str = ""  # IANA 时区名（如 "Asia/Shanghai"）。空 = 自动探测系统时区。
    max_tokens: int = 8192
    max_tool_iterations: int = 100
    # 定时任务 session 轮转阈值：当天执行次数超此值则新建对话，避免高频任务会话无限膨胀
    schedule_session_rotate_threshold: int = 24
    schedule_model: str = ""  # 定时任务使用的模型；空则跟随 defaults.model
    # 定时/心跳任务是否跟随默认模型：true（默认）时设置页隐藏独立模型选择器，
    # 切默认模型二者一起变；false 时二者各自独立配置（留空仍等于跟随默认）。
    model_sync: bool = True
    routing: RoutingConfig = Field(default_factory=RoutingConfig)
    kernel: KernelSelectionConfig = Field(default_factory=KernelSelectionConfig)
    heartbeat: HeartbeatConfig = Field(default_factory=HeartbeatConfig)


class WebSearchToolConfig(BaseModel):
    provider: str = "duckduckgo"  # "duckduckgo" | "tavily" | "searxng" | "deepseek"
    api_key: str = ""  # tavily 用
    base_url: str = ""  # searxng 用，如 http://localhost:8888（自建）或第三方现成实例地址
    image_search_enabled: bool = True  # 图片搜索工具开关；Wallhaven 为主力来源，无需 SearXNG 也能用
    # DeepSeek 自研搜索（2026-10 开放）。与上面三个 provider 并列，不替代它们——
    # 它只是「优先级更高的一档」，DuckDuckGo/Bing 继续做兜底（见 web_search 的 order）。
    # 单独一个 key 字段而不复用 api_key，是因为 tavily 与 deepseek 的 key 不能混用。
    deepseek_api_key: str = ""
    deepseek_base_url: str = "https://api.deepseek.com"


class WebFetchToolConfig(BaseModel):
    """web_fetch 的后端配置。

    `backend` 决定抓取路径：
      · "http"     —— 内置 httpx 抓取 + 正文本地提取（默认，零依赖零成本）
      · "deepseek" —— 走 DeepSeek Fetch API，返回现成 Markdown

    为什么默认 http：内置路径零成本、无网络外部依赖，多数页面够用。
    DeepSeek Fetch 的价值在于反爬/JS 渲染/正文提取这些内置路径搞不定的情况，
    所以它是「增强后端」而不是默认路径——不该让每个抓取都产生费用。

    fallback_to_http：DeepSeek 失败时是否退回内置抓取。默认 True——
    抓网页这种事，多一条路总比直接失败好。
    """

    backend: str = "http"  # "http" | "deepseek"
    api_key: str = ""
    base_url: str = "https://api.deepseek.com"
    fallback_to_http: bool = True


class KnowledgeConfig(BaseModel):
    backend: str = "filesystem"  # "filesystem" | "obsidian" | "external" | "notion"
    obsidian_vault_path: str = ""  # Obsidian vault 根目录绝对路径
    obsidian_folder: str = "."  # Vault 内用于知识库的子目录名（"." 表示根目录）
    external_base_url: str = ""  # 外部知识库 REST API 的 base URL
    external_api_key: str = ""  # 外部知识库认证 key
    notion_token: str = ""  # Notion integration token（secret_xxx / ntn_xxx）
    notion_root_page_id: str = ""  # 作为知识库根的 Notion 页面 ID（条目作为其子页面）


class MCPServerConfig(BaseModel):
    name: str = ""  # 唯一标识（如 "dida365"），工具名前缀
    url: str = ""  # MCP server 地址；streamable-http 用（如 https://mcp.dida365.com）
    bearer_token: str = ""  # 可选 Bearer Token（滴答清单 API 口令等）
    # 认证方式：""（同 bearer，用 bearer_token）| "bearer" | "oauth"。
    # oauth 时 bearer_token 不用填，连接前从 ~/.ethan/.secrets/mcp-oauth/<name>.json
    # 取（必要时自动 refresh）——令牌绝不写进 config.yaml（会被备份/分享）。
    auth: str = ""
    # 本地 stdio server：设置了 command 则优先走 stdio 子进程（url 忽略）
    command: str = ""
    args: list[str] = Field(default_factory=list)
    enabled: bool = True


class DidaConfig(BaseModel):
    enabled: bool = False  # 滴答清单 CLI 插件开关；true 时注册 dida_* 工具


class AgendaConfig(BaseModel):
    # 日程（agenda）插件开关：true 时注册 agenda_* 工具（加/改/删/查日程）。
    # 特殊插件：调度与桌面通知始终可用，本开关只控制 agent 是否能通过对话操作日程。
    # 由日程页面（AgendaView）的开关切换，写入 config.yaml。
    enabled: bool = False


class MCPConfig(BaseModel):
    servers: list[MCPServerConfig] = Field(default_factory=list)


class FlomoConfig(BaseModel):
    # flomo 官方 MCP 插件开关：true 时把 https://flomoapp.com/mcp 的工具注册成 flomo_*。
    # Token 不写在这里（config.yaml 会进备份/分享），只从 ~/.ethan/.secrets/flomo-mcp.env
    # 的 FLOMO_MCP_TOKEN 或同名环境变量读；缺 Token 时插件保持未注册。
    enabled: bool = False
    url: str = "https://flomoapp.com/mcp"  # 官方端点；一般不用改


class GitHubConfig(BaseModel):
    """GitHub 集成（走本机已登录的 `gh` CLI，Ethan 不保存 token）。"""

    enabled: bool = False
    # 静音的仓库 owner/name，逗号分隔：这些仓库的通知与失败 CI 不再展示/同步。
    mute_repos: str = ""
    # 失败 CI 的默认范围：all=全部；mine=我触发的或关联 PR；off=关闭 CI 工具。
    ci_scope: Literal["all", "mine", "off"] = "mine"

    @field_validator("ci_scope", mode="before")
    @classmethod
    def _coerce_ci_scope(cls, value):
        # 插件弹窗是自由文本输入框：写进未知值时不要让整个配置加载失败。
        text = str(value or "").strip().lower()
        return text if text in ("all", "mine", "off") else "mine"


class MubuConfig(BaseModel):
    # 幕布内建工具开关：true 时注册 mubu_* 内建工具（走内部 API，普通会员可用）。
    # 凭据（JWT + userId）落 ~/.ethan/.secrets/mubu.json，不写 config.yaml。
    # 与「幕布官方 MCP」（tools.mcp.servers 里 name=mubu + auth=oauth，需领航员会员）
    # 是两条并存的路：两条都开时官方 MCP 优先，本组内建工具不注册，避免工具名撞车。
    enabled: bool = False
    # 总开关关掉时也记住用户上次选的是哪条路，下次打开直接沿用，不用重选。
    # 只存偏好，不代表「生效」：两条都开时仍由 agent_factory 只注册官方 MCP。
    preferred_mode: str = "internal"  # "internal" | "mcp"


class LarkAgentXConfig(BaseModel):
    """LarkAgentX 插件配置（上游使用个人的飞书网页会话，不是飞书开放平台机器人）。"""

    enabled: bool = False
    region: Literal["feishu", "lark"] = "feishu"  # 仅用于首次扫码，登录后以凭证为准
    web_port: int = Field(8765, ge=1024, le=65535)
    context_scope: Literal["anchor", "chat", "global"] = "anchor"
    # Agent 绑到 Ethan（使用本地 Ethan 原生能力），或沿用上游的 claude / codex / none。
    backend: Literal["ethan", "none"] = "ethan"
    model: str = ""  # 仅 Ethan 后端：留空跟随 Ethan 当前默认模型
    workdir: str = ""  # 任务工作目录；留空使用 Ethan 当前目录
    timeout_seconds: int = Field(7200, ge=0, le=86400)  # 0 表示不限
    system_prompt: str = Field("", max_length=8000)
    mark_read: bool = True
    reply_in_topic: bool = True
    reply_mode: Literal["direct", "quote", "thread"] = "direct"
    reply_signature: str = Field("", max_length=100)
    ack_reaction: bool = False
    deny_reply: str = Field("", max_length=500)
    memory_enabled: bool = False
    memory_review_at: str = "00:00"
    trigger_prefix: str = Field("", max_length=64)
    trigger_chat_types: list[Literal["p2p", "group", "topic_group"]] = Field(default_factory=list, max_length=200)
    include_chats: list[str] = Field(default_factory=list, max_length=200)
    exclude_chats: list[str] = Field(default_factory=list, max_length=200)
    include_senders: list[str] = Field(default_factory=list, max_length=200)
    exclude_senders: list[str] = Field(default_factory=list, max_length=200)
    keywords: list[str] = Field(default_factory=list, max_length=200)
    group_at_only: bool = False
    dm_enabled: bool = True
    self_chat_enabled: bool = False

    @field_validator("model")
    @classmethod
    def _validate_model(cls, v: str) -> str:
        if len(v) > 100:
            raise ValueError("模型名最长 100 个字符")
        if v and not re.match(r"^([A-Za-z0-9][A-Za-z0-9_.:/-]*)?$", v):
            raise ValueError("模型名只能以字母或数字开头，包含字母、数字、._:/-")
        return v

    @field_validator("workdir")
    @classmethod
    def _validate_workdir(cls, v: str) -> str:
        if len(v) > 500:
            raise ValueError("工作目录最长 500 个字符")
        return v

    @field_validator("memory_review_at")
    @classmethod
    def _validate_memory_review_at(cls, v: str) -> str:
        if not re.match(r"^(([01]\d|2[0-3]):[0-5]\d)?$", v):
            raise ValueError("记忆整理时间格式应为 HH:MM 或留空")
        return v

    @field_validator("include_chats", "exclude_chats", "include_senders", "exclude_senders", "keywords")
    @classmethod
    def _validate_id_list(cls, v: list[str]) -> list[str]:
        if len(v) > 200:
            raise ValueError("列表最多 200 项")
        for item in v:
            if not isinstance(item, str) or len(item) > 200:
                raise ValueError("列表项必须是不超过 200 字符的字符串")
        return v


class ToolsConfig(BaseModel):
    web_search: WebSearchToolConfig = Field(default_factory=WebSearchToolConfig)
    web_fetch: WebFetchToolConfig = Field(default_factory=WebFetchToolConfig)
    knowledge: KnowledgeConfig = Field(default_factory=KnowledgeConfig)
    mcp: MCPConfig = Field(default_factory=MCPConfig)
    dida: DidaConfig = Field(default_factory=DidaConfig)
    agenda: AgendaConfig = Field(default_factory=AgendaConfig)
    flomo: FlomoConfig = Field(default_factory=FlomoConfig)
    github: GitHubConfig = Field(default_factory=GitHubConfig)
    mubu: MubuConfig = Field(default_factory=MubuConfig)
    larkagentx: LarkAgentXConfig = Field(default_factory=LarkAgentXConfig)
    # 信任目录白名单：这些目录（含子目录）内的文件写入/编辑不再弹授权提示。
    # .secrets 永不豁免。用 `ethan trust add <dir>` 管理，持久化在 config.yaml。
    trusted_dirs: list[str] = Field(default_factory=list)


class Config(BaseModel):
    providers: dict[str, ProviderConfig] = Field(default_factory=dict)
    models: list[ModelEntry] = Field(default_factory=list)
    network: NetworkConfig = Field(default_factory=NetworkConfig)
    server: ServerConfig = Field(default_factory=ServerConfig)
    defaults: DefaultsConfig = Field(default_factory=DefaultsConfig)
    lark: LarkConfig = Field(default_factory=LarkConfig)
    wechat: WeChatConfig = Field(default_factory=WeChatConfig)
    tts: TtsConfig = Field(default_factory=TtsConfig)
    asr: AsrConfig = Field(default_factory=AsrConfig)
    tools: ToolsConfig = Field(default_factory=ToolsConfig)
    users: list["UserConfig"] = Field(default_factory=list)  # 多用户体系；为空时自动生成 admin

    def get_model(self, model_id: str) -> Optional[ModelEntry]:
        # 检查是否为数字索引
        if model_id.isdigit():
            idx = int(model_id) - 1
            if 0 <= idx < len(self.models):
                return self.models[idx]

        # 复合格式 "provider/id"：按第一个 "/" 拆分，前面是 provider 名，后面整段都是
        # model id（id 本身允许再含 "/"，如聚合网关的 "trae/glm-5.3-flash"）。
        target_provider = None
        target_model = model_id
        if "/" in model_id:
            parts = model_id.split("/", 1)
            target_provider = parts[0]
            target_model = parts[1]

        for m in self.models:
            # 如果指定了 provider，强制匹配
            if target_provider and m.provider != target_provider:
                continue
            if m.id == target_model or target_model in m.alias:
                return m

        # 复合键失配后的兜底：把整串当注册 id 精确匹配。会话/定时任务落库的 model
        # 是解析后的裸 id（如 "codebuddy/deepseek-v4.1-flash"，注册在 provider
        # "buddy-proxy" 下），按第一个 "/" 拆会把 id 的首段误当 provider 名而匹配
        # 失败 → 记忆沉淀等「拿裸 id 回查」的路径报 Provider not found。
        # 放在复合匹配之后：复合键能命中时语义不变（见 test_model_id_with_slash）。
        for m in self.models:
            if m.id == model_id or model_id in m.alias:
                return m
        return None

    def get_provider_config(self, provider_key: str) -> Optional[ProviderConfig]:
        return self.providers.get(provider_key)

    def model_ids(self) -> list[str]:
        return [m.id for m in self.models]


# 多用户体系：UserConfig 前向引用在此解析（users.py 仅在函数内 import config，无循环）
from ethan.core.users import UserConfig  # noqa: E402

Config.model_rebuild()


# 多用户体系：UserConfig 前向引用在此解析（users.py 仅在函数内 import config，无循环）

Config.model_rebuild()
