import contextlib
import functools
import logging
import os
import shutil
import threading
from pathlib import Path
from typing import Optional

from pydantic import BaseModel, Field

CONFIG_DIR = Path(os.environ.get("ETHAN_DATA_DIR", "")) if os.environ.get("ETHAN_DATA_DIR") else Path.home() / ".ethan"
CONFIG_FILE = CONFIG_DIR / "config.yaml"


logger = logging.getLogger(__name__)

# 文件锁的重入计数（每线程独立）
_lock_state = threading.local()

# 上一次成功落盘的内容快照。save_config 用它做 diff 基线——
# 用「当前内存对象」当基线会导致变更集恒为空（见 save_config 注释）。
_last_saved_raw: dict | None = None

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


class NetworkConfig(BaseModel):
    proxy: Optional[str] = None  # http://127.0.0.1:7890
    base_url: str = ""  # 服务端外部可达地址（如 http://localhost:8900），用于拼接 assets URL；空=自动推断
    auth_token: str = ""  # Web UI 浏览器登录 token（default profile 的 web_token）
    api_keys: list[str] = Field(default_factory=list)  # /v1/chat/completions API keys（default profile）
    mcp_api_key: str = ""  # MCP Server 端点鉴权 key（豆包等外部 MCP 客户端连接时使用）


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
    enabled: bool = False  # 设为 true 后 ethan serve 自动启动飞书事件监听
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
    # bot 在飞书群里的显示名（mention_only 模式用于识别 @bot），空则任意 @ 都触发
    bot_name: str = ""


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
        "ui_card",
        # doc_save/doc_list 与 ui_card 同理：<documents_protocol> 在两个档位都注入，
        # 提示词引用的工具就必须在上下文里，否则模型只能退回 file_write 写 /tmp。
        "doc_save", "doc_list",
        "browser_client",  # 多浏览器连接时的客户端选择入口，必须随浏览器工具一起广播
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
        "memory_write", "procedure_write", "profile_update",
        "schedule_create", "schedule_list", "schedule_remove", "schedule_pause",
        "agenda_add", "agenda_update", "agenda_remove", "agenda_list",
        # agenda_*：默认 enabled=False 时工具不注册，白名单里的名字无匹配 → 零开销；
        # 日程页开关打开后工具注册即广播进提示词（full 档）。
        "decide",  # Adaptive Planning 的决策出口（虚拟工具，agent loop 拦截不执行）
        "set_secret", "get_secret", "list_secrets",
        "skill_create", "install_skill",
        "browser_session", "browser_tab", "browser_page", "browser_client",
        "ui_card",
        "desktop_notify",  # 桌面通知：高频且明确，full 档直接可见，避免模型在 Docker/无头环境绕路用 shell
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


class ToolsConfig(BaseModel):
    web_search: WebSearchToolConfig = Field(default_factory=WebSearchToolConfig)
    web_fetch: WebFetchToolConfig = Field(default_factory=WebFetchToolConfig)
    knowledge: KnowledgeConfig = Field(default_factory=KnowledgeConfig)
    mcp: MCPConfig = Field(default_factory=MCPConfig)
    dida: DidaConfig = Field(default_factory=DidaConfig)
    agenda: AgendaConfig = Field(default_factory=AgendaConfig)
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


# ── 持久化 ───────────────────────────────────────────────────────

def _default_config() -> dict:
    return {
        "providers": {
            "anthropic": {
                "api_key": os.environ.get("ANTHROPIC_API_KEY", "") or os.environ.get("ANTHROPIC_AUTH_TOKEN", ""),
                "base_url": os.environ.get("ANTHROPIC_BASE_URL", None),
                "type": "anthropic",
            },
            "openai_compat": {
                "api_key": os.environ.get("OPENAI_API_KEY", ""),
                "base_url": os.environ.get("OPENAI_BASE_URL", None),
                "type": "openai_compat",
            },
        },
        "models": [
            {"id": "claude-opus-4.8",   "provider": "anthropic", "description": "Claude Opus 4.8"},
            {"id": "claude-opus-4.7",   "provider": "anthropic", "description": "Claude Opus 4.7"},
            {"id": "claude-opus-4.6",   "provider": "anthropic", "description": "Claude Opus 4.6"},
            {"id": "claude-sonnet-4.6", "provider": "anthropic", "description": "Claude Sonnet 4.6"},
            {"id": "claude-haiku-4.5",  "provider": "anthropic", "description": "Claude Haiku 4.5（cheap model）"},
        ],
        "network": {
            "proxy": None,
        },
        "server": {
            "host": "0.0.0.0",
            "port": 8900,
        },
        "defaults": {
            "model": os.environ.get("AGENT_DEFAULT_MODEL", "claude-sonnet-4.6"),
            "lite_model": os.environ.get("AGENT_LITE_MODEL", ""),  # 轻量模型（记忆压缩/标题生成等后台任务用）；空则按主模型推断或与主模型相同
            "fallback_model": os.environ.get("AGENT_FALLBACK_MODEL", ""),  # 主模型不可用时的兜底模型（模型 id，支持 provider/model）；空=不兜底
            "schedule_model": os.environ.get("AGENT_SCHEDULE_MODEL", ""),  # 定时任务模型；空则跟随主模型
            "max_tokens": 8192,
            "max_tool_iterations": 100,
        },
        "tools": {
            "web_search": {
                # 图片搜索默认开启；Wallhaven 为主力来源，无需 SearXNG 也能用。
                # 配置了 base_url 时会并行查询 SearXNG 作补充。
                "image_search_enabled": True,
            },
        },
    }


def _init_system_files(agent_name: str) -> None:
    """首次安装时将默认系统文件释放到 ~/.ethan/system/。只在目标文件不存在时创建，不覆盖用户已有配置。"""

    defaults_dir = Path(__file__).parent.parent / "defaults" / "system"
    if not defaults_dir.exists():
        return

    system_dir = CONFIG_DIR / "system"
    system_dir.mkdir(parents=True, exist_ok=True)

    for src in defaults_dir.glob("*.md"):
        dst = system_dir / src.name
        if not dst.exists():
            content = src.read_text(encoding="utf-8")
            content = content.replace("{agent_name}", agent_name)
            dst.write_text(content, encoding="utf-8")


def _init_experience_dir() -> None:
    """创建 ~/.ethan/experience/，供 agent 写入工具踩坑记录。

    只建目录，不放默认文件：经验条目由 agent 在真实踩坑后自写（见 agent.md
    「学到东西往哪写」），空目录就是正确的初始状态。
    """
    from ethan.core.paths import experience_dir

    experience_dir().mkdir(parents=True, exist_ok=True)


def _init_default_skills() -> None:
    """释放内置默认技能到 ~/.ethan/skills/。

    目标目录不存在时首次 copytree；已存在时做**整树增量同步**——遍历源目录下所有文件，
    源文件比目标新（或目标缺失）就覆盖，覆盖范围含 SKILL.md / references / scripts /
    themes / assets 等全部子路径。只增不删：不动用户在技能目录里新增的文件。

    历史 bug：旧实现升级时只同步 SKILL.md + references/，scripts/ 从不更新，导致镜像
    升级后 render_pptx.py 等脚本仍停在首次播种的旧版（技能行为主要在 scripts/ 里，
    公式渲染等修复因此在部署环境静默失效）。改为整树同步从根上消除这类分叉。

    注意：dst 可能是用户主动建的符号链接（如指向 .agents/skills/<name> 开发挂载），
    此时跳过——既不 copytree 也不 sync，完全保留用户自定义的链接。

    用户主动删除的内置 skill（`.disabled/<name>` tombstone）也跳过：否则用户在
    管理页删掉的内置 skill 会在下次启动被重新播种，表现为「删除失败」。
    """
    defaults_dir = Path(__file__).parent.parent / "defaults" / "skills"
    if not defaults_dir.exists():
        return

    skills_dir = CONFIG_DIR / "skills"
    skills_dir.mkdir(parents=True, exist_ok=True)
    tombstones = _load_skill_tombstones(skills_dir)

    for src in defaults_dir.iterdir():
        if not src.is_dir():
            continue
        if src.name in tombstones:
            # 用户明确删除了这个内置 skill：不播种、不同步
            continue
        dst = skills_dir / src.name
        # 用户主动符号链接的 skill：完全跳过（即使是断链也不动它）
        if dst.is_symlink():
            continue
        if not dst.exists():
            try:
                shutil.copytree(src, dst)
            except PermissionError:
                # macOS extended attributes may block copytree; fallback to manual copy
                dst.mkdir(parents=True, exist_ok=True)
                for f in src.rglob("*"):
                    rel = f.relative_to(src)
                    target = dst / rel
                    if f.is_dir():
                        target.mkdir(parents=True, exist_ok=True)
                    else:
                        target.parent.mkdir(parents=True, exist_ok=True)
                        shutil.copy2(f, target)
        else:
            # 目标已存在：整树增量同步。
            _sync_skill_tree(src, dst)


def _load_skill_tombstones(skills_dir: Path) -> set[str]:
    """读取用户删除内置 skill 的 tombstone 集合（`.disabled/<name>`）。"""
    try:
        from ethan.core.skill_state import tombstoned_names
    except Exception:
        return set()
    return tombstoned_names(skills_dir)


def _sync_skill_tree(src: Path, dst: Path) -> None:
    """把源技能目录 src 整树增量同步到已存在的目标 dst（只增不删）。

    遍历 src 下所有文件，源比目标新（或目标缺失）就覆盖，覆盖 SKILL.md / references /
    scripts / themes / assets 等全部子路径。不删除用户在 dst 里新增的文件；用户改过的
    文件若源更新会被覆盖——内置默认技能本就随镜像走，用户要定制应走符号链接或私有 profile。
    软链保留：dst 下软链的单个文件、以及软链的中间目录（如把整个 scripts/ 指向开发挂载）
    都跳过——不穿透软链覆盖用户的开发副本。
    空目录也同步创建（源技能可能 ship 了脚本依赖的空目录，如 output/、cache/）。
    """
    for src_path in src.rglob("*"):
        rel = src_path.relative_to(src)
        dst_path = dst / rel
        # 目标自身是软链、或某个中间父目录是软链 → 跳过，保留用户挂载的开发副本
        if dst_path.is_symlink() or _ancestor_is_symlink(dst, dst_path):
            continue
        if src_path.is_dir():
            dst_path.mkdir(parents=True, exist_ok=True)  # 含空目录
            continue
        if not src_path.is_file():
            continue  # 跳过 socket/fifo 等特殊文件
        if not dst_path.exists() or src_path.stat().st_mtime > dst_path.stat().st_mtime:
            dst_path.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(str(src_path), str(dst_path))


def _ancestor_is_symlink(root: Path, target: Path) -> bool:
    """target 与 root 之间的任一中间父目录是否为软链（不含 root 自身）。"""
    parent = target.parent
    while parent != root:
        if parent.is_symlink():
            return True
        parent = parent.parent
    return False


# 预初始化的 scene 目录；work=团队管理，life=创业/个人项目（与 work 隔离）。
# 其他 scene（health/study/finance/social）按需惰性创建，首次写入时自动建。
PRESET_SCENES = ("work", "life")


def scene_dir(scene: str) -> Path:
    """返回某 scene 的根目录（~/.ethan/{scene}/）。不保证已存在。"""
    return CONFIG_DIR / scene


def _init_scene_dirs() -> None:
    """初始化 work + life 两套 scene 目录。

    work: 释放 team.yaml（team-manager 技能）+ timelines.yaml（task-and-schedule-manager 技能）模板。
    life: 建目录 + 空 timelines.yaml（创业/个人项目，与 work 隔离）。
    已存在的文件不覆盖（保护用户已修改的配置）。
    """
    import shutil

    team_templates_dir = Path(__file__).parent.parent / "defaults" / "skills" / "team-manager" / "templates"
    schedule_templates_dir = Path(__file__).parent.parent / "defaults" / "skills" / "task-and-schedule-manager" / "templates"

    # work 目录（向后兼容：原 _init_work_dir 逻辑）
    work_dir = scene_dir("work")
    work_dir.mkdir(parents=True, exist_ok=True)
    # team.yaml 来自 team-manager
    if team_templates_dir.exists():
        src = team_templates_dir / "team.yaml.example"
        dst = work_dir / "team.yaml"
        if src.exists() and not dst.exists():
            shutil.copy2(str(src), str(dst))
    # timelines.yaml 来自 task-and-schedule-manager
    if schedule_templates_dir.exists():
        src = schedule_templates_dir / "timelines.yaml.example"
        dst = work_dir / "timelines.yaml"
        if src.exists() and not dst.exists():
            shutil.copy2(str(src), str(dst))

    # life 目录：创业项目/个人事项，与工作隔离
    life_dir = scene_dir("life")
    life_dir.mkdir(parents=True, exist_ok=True)
    life_timelines = life_dir / "timelines.yaml"
    if not life_timelines.exists():
        life_timelines.write_text("timelines: []\n", encoding="utf-8")


def load_config() -> Config:
    import yaml
    CONFIG_DIR.mkdir(parents=True, exist_ok=True)

    if not CONFIG_FILE.exists():
        raw = _default_config()
        _write_raw(raw)
    else:
        with open(CONFIG_FILE) as f:
            raw = yaml.safe_load(f) or {}

    _apply_env_overrides(raw)
    config = Config.model_validate(raw)
    # 初始化 diff 基线：让第一次 save_config 能正确算出变更集。
    # 不在这里设的话，首次保存的 base 是 None → 全部内容都算变更 → 退化成整体覆盖
    # （功能上能写进去，但失去了并发保护）。
    #
    # 基线必须是「盘上实际读到的内容」，不能用 `_config_to_raw(config)`：
    # 后者会省略等于默认值的字段，也不含模型之外的自定义段。用它做基线时，
    # 盘上的空值（proxy: null、trusted_dirs: []）和自定义段（如 seedance）
    # 会表现为「基线里没有、现在也没有」，被误判成需要删除。
    global _last_saved_raw
    if _last_saved_raw is None:
        _last_saved_raw = raw

    need_save = False
    if not config.network.auth_token:
        import secrets
        # 128 位随机 token（32 字符十六进制），抗暴力破解
        config.network.auth_token = secrets.token_hex(16)
        need_save = True

    # default profile 隐式存在，users 为空时不再生成 admin 条目
    if need_save:
        save_config(config)

    # 同步 UserStore 单例（首次构建或 reload 后重建），注入 default profile tokens
    from ethan.core.users import UserStore, set_user_store
    store = UserStore(config.users)
    store.set_default_tokens(
        web_token=config.network.auth_token,
        api_keys=config.network.api_keys,
    )
    set_user_store(store)

    _init_system_files(config.defaults.agent_name)
    _init_experience_dir()
    _init_default_skills()
    _init_scene_dirs()

    # 旧 users/<admin>/ 架构 → 新 profile 架构（default = 顶层）。幂等，放最后。
    try:
        from ethan.core.paths import migrate_to_profiles
        migrated = migrate_to_profiles(config)
        if migrated:
            save_config(config)
            # 重建 UserStore（config.users 变了）
            from ethan.core.users import UserStore, set_user_store
            store = UserStore(config.users)
            store.set_default_tokens(
                web_token=config.network.auth_token,
                api_keys=config.network.api_keys,
            )
            set_user_store(store)
    except Exception as e:  # 迁移失败不应阻断启动
        import sys
        print(f"[multiuser] migration skipped: {e}", file=sys.stderr)

    return config


# 进程内串行化：同一进程里多个请求同时保存时排队。
# 用 RLock 而非 Lock：`load_config()` 在某些路径下会回调 `save_config()`
# （补写 auth_token），二者都在锁内 → 非可重入锁会自死锁。
_SAVE_LOCK = threading.RLock()


@contextlib.contextmanager
def _config_file_lock():
    """跨进程排他锁（fcntl.flock）。

    为什么需要：`ethan serve` 持有内存里的配置对象，UI 每次改设置都会把**整份**
    对象写回文件。如果同时还有别的进程（另一个 worktree 的服务、CLI 命令、
    用户手动编辑）也在改，后写的会把先写的整体覆盖——实测踩到 `tts.backend`
    刚设好就被回滚成默认值。

    flock 在 macOS/Linux 上可靠。Windows 没有 fcntl，降级为不加锁（仍然有
    进程内锁 + 原子写兜底，比原来好）。
    """
    lock_path = CONFIG_DIR / ".config.lock"
    CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    try:
        import fcntl
    except ImportError:  # pragma: no cover - Windows
        yield
        return

    # 用线程局部计数实现同线程重入：同一线程嵌套获取时不再重复 flock
    # （有些平台对同一进程重复 flock 会阻塞），也避免提前释放外层持有的锁。
    depth = getattr(_lock_state, "depth", 0)
    if depth > 0:
        _lock_state.depth = depth + 1
        try:
            yield
        finally:
            _lock_state.depth -= 1
        return

    fh = open(lock_path, "w")
    try:
        fcntl.flock(fh.fileno(), fcntl.LOCK_EX)
        _lock_state.depth = 1
        try:
            yield
        finally:
            _lock_state.depth = 0
            fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
    finally:
        fh.close()


# 这些嵌套模型的字段需要「逐字段」判默认值，不能整体被 exclude_defaults 省略。
#
# pydantic 的坑：`model_dump(exclude_defaults=True)` 对**嵌套 BaseModel** 只看
# 「这个子模型对象是否等于它自己的默认构造」，而不是逐字段比较。于是
# `KernelSelectionConfig()`（全默认）会被整体省掉——即使我们刚把
# `kernel.default` 从 "" 改成 "dsh"，因为改动后的对象仍被判定为"与默认不同"…
# 实测反而相反：整个 kernel 段连同改动一起消失，导致「切换内核成功但没写盘」。
#
# 所以对这些段：明确把它们 dump 出来（不过滤默认值），让下游按字段判断。
# 点分路径。注意 kernel 在 defaults 下面，不是顶层。
_FORCE_INCLUDE_SECTIONS = ("defaults.kernel",)


def _config_to_raw(config: Config) -> dict:
    """Config 对象 → 可写入 YAML 的 dict。

    处理三件事：
      1. exclude_defaults 去掉等默认值的字段（减小文件体积）
      2. providers 的 type 必须显式持久化
      3. 少数嵌套段（kernel）强制逐字段输出——否则整段被误省略
    """
    data = config.model_dump(exclude_defaults=True, exclude_none=True)

    # 强制包含的段：逐字段与默认值比较，只留下真的改过的叶子。
    #
    # 不能用 `sub.model_dump(exclude_defaults=True)`：pydantic 对嵌套模型的
    # exclude_defaults 行为不可靠（实测 `kernel.default="dsh"` 也被省掉）。
    # 所以自己拿一个默认实例做基准，逐字段比。
    for section in _FORCE_INCLUDE_SECTIONS:
        # 按点分路径取，与 EDITABLE_FIELDS 的写法保持一致
        sub = config
        for part in section.split("."):
            sub = getattr(sub, part, None)
            if sub is None:
                break
        if sub is None:
            continue
        try:
            base = type(sub)()
        except Exception:
            base = None
        changed: dict = {}
        for field_name in type(sub).model_fields:
            val = getattr(sub, field_name, None)
            if base is not None and val == getattr(base, field_name, None):
                continue
            if val is None or val == "" or val == {} or val == []:
                continue
            changed[field_name] = val
        if changed:
            # 按点分路径写回（只支持两级，够用且不引入通用 setter）
            parts = section.split(".")
            if len(parts) == 1:
                data[parts[0]] = changed
            else:
                node = data.setdefault(parts[0], {})
                if isinstance(node, dict):
                    node[parts[1]] = changed

    # exclude_defaults 会去掉等于默认值的字段（比如 type="openai_compat"），
    # 但 providers 的 type 必须显式持久化，所以强制写回。
    if "providers" in data:
        for k, p in config.providers.items():
            if k in data["providers"]:
                data["providers"][k]["type"] = p.type
    return data


def save_config(config: Config) -> None:
    """保存配置。

    语义是「让文件反映传入的 config」，但**不会盲目覆盖别人的并发改动**：
    在锁内先重新读盘，算出「盘上比传入对象更新的字段」，把它们保留下来。

    为什么不能直接覆盖：`ethan serve` 持有内存单例，UI 每次改设置都把整份对象
    写回文件。若另一进程（另一个 worktree 的服务、CLI、或用户手改）在此期间
    改了别的字段，整体覆盖会把它抹掉——实测踩到 `tts.backend` 刚设好就被回滚。
    """
    global _config, _last_saved_raw

    CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    data = _config_to_raw(config)
    # 基线必须是「上一次成功落盘的内容」，**不能是 `_config` 单例**。
    #
    # 为什么：绝大多数调用方的写法是
    #     cfg = get_config(); cfg.models = [...]; save_config(cfg)
    # 此时 `_config` 和 `cfg` 是同一个对象，基线已含本次改动 → 变更集恒为空
    # → 什么都写不进去。实测踩到：模型删不掉、加不上、切内核也不生效。
    #
    # 改用「上次落盘快照」：只有真正与上次不同的字段才算本次变更，
    # 既能正确写入，又能保住并发方的其它改动。
    base = _last_saved_raw
    with _SAVE_LOCK, _config_file_lock():
        try:
            # 注意：这里**不能**用 load_config()——它会补写 auth_token 并反向
            # 调用 save_config，形成无限递归。用无副作用的裸读。
            on_disk = _read_raw_file()
            delta = _diff_against_base(base, data)
            data = _apply_delta(on_disk, delta) if on_disk else data
        except Exception:
            # 读盘失败就用传入的（宁可覆盖也不要写不进去）
            logger.debug("save_config 合并读盘失败，直接写入", exc_info=True)
        _write_raw(data)
        # 记住本次落盘内容，作为下一次 save 的基线
        _last_saved_raw = data
        # 内存单例同步成刚写的内容，避免后续读到过期状态。
        # 同样用裸读 + 重新校验，不调 load_config 以免触发上面的递归。
        if _config is not None:
            try:
                _config = Config.model_validate(_read_raw_file())
            except Exception:
                pass


class _Removed:
    """delta 里的删除标记：把盘上对应的键移除，而不是写入空值。

    不能用 None / "" / {} 代替——它们是合法的配置值，写进文件后重新加载会校验失败。
    """

    __slots__ = ()

    def __repr__(self) -> str:  # 调试时可读
        return "<removed>"


_REMOVED = _Removed()


def _diff_against_base(base: dict | None, incoming: dict, _prefix: tuple = ()) -> dict:
    """算出 incoming 相对 base 的**变更集**（浅层递归）。

    这是合并的关键：只有在 base 基础上**真的变了**的叶子，才算「我要写的东西」，
    其余一律不动。这样基于过期快照的保存就不会把别人的改动顶回去。

    规则：
      · 两边都是 dict → 递归求变更；子树无变更则不出现
      · 值相同 → 不出现
      · 其余（含 base 里没有的 key、数组整体变化）→ 取 incoming
    """
    if not isinstance(incoming, dict):
        return incoming
    if not isinstance(base, dict):
        return incoming

    delta: dict = {}
    for key, val in incoming.items():
        old = base.get(key)
        if isinstance(val, dict) and isinstance(old, dict):
            sub = _diff_against_base(old, val, (*_prefix, key))
            if sub:
                delta[key] = sub
        elif val != old:
            delta[key] = val
    # 基线里有、incoming 里没有的 key，可能是字段被改回了默认值。
    # `_config_to_raw` 用 exclude_defaults 省略默认值，所以「清空」在这里表现为
    # key 消失而不是值变空。只遍历 incoming 的话，这次修改永远进不了 delta，
    # 盘上会一直留着旧值（表现为「移除插件后仍显示已启用」）。
    #
    # 「key 不存在」本身不足以说明用户改过它，必须比较基线值与模型默认值：
    #   · 基线值 == 默认值：用户从未改过，盘上保留与否都不影响行为，不动它
    #   · 基线值 != 默认值：说明用户把它改回了默认值，需要从盘上删除
    # 模型之外的内容（自定义段、空值占位）没有默认值可比，一律保留。
    for key, old in base.items():
        if key in incoming:
            continue
        path = (*_prefix, key)
        if not _is_managed(path):
            continue  # 模型外的内容，不归这次保存管
        if _equals_default(old, path):
            continue  # 一直是默认值，不是本次修改
        if _is_wildcard_entry(path):
            delta[key] = _REMOVED  # 任意键字段下的条目整体删除，不展开到内部字段
        elif isinstance(old, dict) and old:
            # 只删到叶子：整段标记删除会连带清掉同一层里其它未改动的配置。
            delta[key] = _removal_tree(old, path)
        else:
            delta[key] = _REMOVED
    return delta


def _equals_default(value, path: tuple) -> bool:
    """盘上的值是否「全是默认值」。

    盘上的值是 YAML 读出来的普通字典/列表，而模型的默认值可能是嵌套模型对象，
    两者不能直接用 == 比较。这里把盘上的值按模型校验后再序列化：
    序列化会省略等于默认值的字段，所以结果为空就说明它全是默认值。

    模型外的字段、以及任意键字段下的条目没有默认值可比，返回 False。
    """
    from typing import get_args, get_origin

    from pydantic import BaseModel

    model = Config
    for depth, name in enumerate(path):
        if name is _ANY_KEY:
            continue  # 通配符那一层：条目名由用户命名，直接进入条目内部
        info = model.model_fields.get(name)
        if info is None:
            return False  # 任意键字段下的条目，没有各自的默认值
        annotation = info.annotation
        if get_origin(annotation) is dict:
            if depth == len(path) - 1:
                return value == info.get_default(call_default_factory=True)
            inner = get_args(annotation)[1]
            if not (isinstance(inner, type) and issubclass(inner, BaseModel)):
                # 条目内部不是模型（如 task_rules 的值是 str），没有默认值可比。
                # 不能把 str 当成模型继续取 model_fields，否则这里会抛异常，
                # save_config 捕获后退化为整体覆盖，会清掉自定义段和空值。
                return False
            model = inner  # 进入条目内部的模型
            continue
        if depth == len(path) - 1:
            if not (isinstance(annotation, type) and issubclass(annotation, BaseModel)):
                # 普通字段：直接与字段自己的默认值比较。
                return value == info.get_default(call_default_factory=True)
            # 嵌套模型：盘上是普通字典，默认值是模型对象，不能直接比较。
            # 按模型校验后序列化，序列化会省略等于默认值的字段，结果为空即全是默认值。
            try:
                validated = annotation.model_validate(value)
            except Exception:
                return False  # 盘上的值不合法，交给后续流程按修改处理
            return not _config_to_raw_partial(validated)
        if not (isinstance(annotation, type) and issubclass(annotation, BaseModel)):
            return False
        model = annotation
    return False


def _config_to_raw_partial(model: BaseModel) -> dict:
    """把单个嵌套配置模型序列化，语义与 _config_to_raw 对该段的处理一致。"""
    return model.model_dump(exclude_defaults=True, exclude_none=True)


_ANY_KEY = object()  # 受管路径里的通配符：匹配任意一个键名


def _is_managed(path: tuple) -> bool:
    """判断一个字段路径是否由配置模型管理。

    普通字段按精确路径匹配；任意键字段（如 providers、task_rules）下的条目名
    由用户命名，在受管路径里登记为通配符，匹配时可以对应任意一个键名。
    """
    if path in _managed_paths():
        return True
    return any(
        len(pattern) == len(path)
        and all(p is _ANY_KEY or p == a for p, a in zip(pattern, path))
        for pattern in _managed_paths()
    )


@functools.lru_cache(maxsize=1)
def _managed_paths() -> frozenset[tuple]:
    """配置模型声明的全部字段路径（含嵌套），用于判断某个键是否由模型管理。"""
    from typing import get_args, get_origin

    from pydantic import BaseModel

    def collect(model, prefix):
        paths = set()
        for name, info in model.model_fields.items():
            annotation = info.annotation
            path = (*prefix, name)
            paths.add(path)
            if get_origin(annotation) is dict:
                # 任意键字段：其下的键由用户命名，无法预先枚举，登记为通配。
                paths.add((*path, _ANY_KEY))
                # 条目内部若也是模型（如 providers.<name>.api_key），其字段是模型定义好的，
                # 同样登记为受管，这样条目内部字段的删除和改回默认值才能被识别。
                inner = get_args(annotation)[1]
                if isinstance(inner, type) and issubclass(inner, BaseModel):
                    paths |= collect(inner, (*path, _ANY_KEY))
            elif isinstance(annotation, type) and issubclass(annotation, BaseModel):
                paths |= collect(annotation, path)
        return paths

    return frozenset(collect(Config, ()))


def _removal_tree(node: dict, prefix: tuple) -> dict:
    """把一段基线内容变成「每个叶子都是删除标记」的嵌套 dict。"""
    tree: dict = {}
    for key, val in node.items():
        path = (*prefix, key)
        if not _is_managed(path) or _equals_default(val, path):
            continue  # 模型外的内容、以及一直是默认值的字段，都不删
        if _is_wildcard_entry(path):
            tree[key] = _REMOVED  # 任意键字段下的条目整体删除，不展开到内部字段
        else:
            tree[key] = _removal_tree(val, path) if isinstance(val, dict) and val else _REMOVED
    return tree


def _is_wildcard_entry(path: tuple) -> bool:
    """该路径是否是任意键字段下的直接条目（如 providers.b、task_rules.coding）。"""
    return len(path) >= 2 and (*path[:-1], _ANY_KEY) in _managed_paths()


def _apply_delta(on_disk: dict, delta: dict) -> dict:
    """把变更集叠加到盘上内容，返回最终要写的数据。"""
    if not isinstance(on_disk, dict):
        return delta
    merged = dict(on_disk)
    for key, val in delta.items():
        if val is _REMOVED:
            merged.pop(key, None)
        elif isinstance(val, dict):
            current = merged.get(key)
            if not isinstance(current, dict):
                # 盘上没有这一段（或已被外部改成非 dict）：其中的删除是空操作。
                # 不能把删除树原样赋值，否则内部标记会被写进 YAML 导致文件无法读取。
                current = {}
            applied = _apply_delta(current, val)
            if not applied and key not in merged:
                continue  # 整段都是删除且盘上本来就没有，不必创建空容器
            merged[key] = applied
        else:
            merged[key] = val
    # 删完叶子后可能留下空容器（如 `web_fetch: {}`）。它们不承载任何配置，
    # 留着会让「同样的状态」在两次保存间产生不同的文件内容。
    # 只清理本次 delta 触碰到的键，不动用户配置里原本就有的空容器。
    return {key: val for key, val in merged.items()
            if not (isinstance(val, dict) and not val
                    and key in delta and isinstance(delta[key], dict))}


def update_config(mutator) -> Config:
    """**推荐的配置修改入口**：加锁 → 重新读盘 → 应用变更 → 写回 → 刷新单例。

    与 `save_config` 的区别：save_config 用的是调用方手里那份**可能过期**的对象，
    会把别人的并发改动覆盖掉。这里在锁内重新 `load_config()`，只把你的变更叠上去。

    用法：
        update_config(lambda c: setattr(c.tools.web_fetch, "backend", "deepseek"))

    mutator 返回 None 表示原地修改；返回 Config 则用返回值。
    """
    global _config
    with _SAVE_LOCK, _config_file_lock():
        # 用无副作用裸读 + 校验拿到盘上最新内容，**不调 load_config**：
        # 后者会补写 auth_token 并回调 save_config，在持锁状态下会引起递归写盘。
        raw = _read_raw_file()
        if raw:
            fresh = Config.model_validate(raw)
        else:
            fresh = _config or Config()

        result = mutator(fresh)
        cfg = result if isinstance(result, Config) else fresh
        _write_raw(_config_to_raw(cfg))
        _config = cfg
        return cfg


BACKUP_DIR = CONFIG_DIR / "backup"
BACKUP_KEEP = 30  # backup 目录最多保留的备份份数（超出删最旧的）


def _backup_config() -> None:
    """写 config 前按时间戳备份现有 config.yaml 到 CONFIG_DIR/backup/。

    - 文件名：config.yaml.YYYYMMDD-HHMMSS.bak（同秒内多次写入会覆盖同名备份，可接受）
    - 备份失败只打 warning，绝不阻断正常写入
    - 超过 BACKUP_KEEP 份时删最旧的
    """
    import shutil
    import time

    if not CONFIG_FILE.exists():
        return
    try:
        BACKUP_DIR.mkdir(parents=True, exist_ok=True)
        ts = time.strftime("%Y%m%d-%H%M%S")
        dst = BACKUP_DIR / f"{CONFIG_FILE.name}.{ts}.bak"
        shutil.copy2(str(CONFIG_FILE), str(dst))
        # 清理超量的旧备份（按文件名时间戳排序，删最旧）
        backups = sorted(BACKUP_DIR.glob(f"{CONFIG_FILE.name}.*.bak"))
        for old in backups[:-BACKUP_KEEP]:
            old.unlink(missing_ok=True)
    except Exception as e:  # noqa: BLE001 备份失败不阻断写入
        import sys
        print(f"[config] backup failed (ignored): {e}", file=sys.stderr)



def _read_raw_file() -> dict:
    """只读磁盘上的 config.yaml，**不做任何 bootstrap**（不补 auth_token、不写盘）。

    这个函数存在的唯一理由：`save_config` 需要知道「盘上现在是什么」，但
    绝对不能调用 `load_config()`——后者在缺少 auth_token 时会反向调用
    `save_config` 补写，于是形成 `save_config → load_config → save_config`
    的无限递归（实测：全新配置下保存一次就卡死）。

    所以读盘这件事必须有一个无副作用的入口。
    """
    import yaml

    if not CONFIG_FILE.exists():
        return {}
    try:
        with open(CONFIG_FILE) as f:
            return yaml.safe_load(f) or {}
    except Exception:
        logger.debug("读取 config.yaml 失败", exc_info=True)
        return {}

def _write_raw(data: dict) -> None:
    """原子写：先写临时文件再 rename。

    为什么不能直接 `open(CONFIG_FILE, "w")`：那样在写入过程中配置文件是**半截**的，
    另一个进程（或用户在编辑器里）恰好读到就会拿到不完整 YAML。实测踩到过
    「配置莫名丢字段」，排查下来就是写入过程中被读到。

    rename 在同一文件系统内是原子的：读者要么看到旧版本、要么看到新版本，
    不会看到中间态。
    """
    import os
    import tempfile

    import yaml

    _backup_config()
    CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=str(CONFIG_DIR), prefix=".config.yaml.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w") as f:
            yaml.dump(data, f, allow_unicode=True, default_flow_style=False, sort_keys=False)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, CONFIG_FILE)
    except Exception:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def _apply_env_overrides(raw: dict) -> None:
    """环境变量作为 config.yaml 的兜底，不覆盖显式配置。

    设计原则：用户在 config.yaml 里显式写的 provider 字段优先；环境变量仅在
    config.yaml 没配该字段时填充。这样用户在 config.yaml 配了 api_key/base_url 后，
    即使 shell 里残留了 ANTHROPIC_BASE_URL 等环境变量（常见于同时用 Claude Code 的机器）
    也不会被篡改。
    """
    from dotenv import load_dotenv
    load_dotenv()

    providers = raw.setdefault("providers", {})

    mapping = {
        "anthropic":    ("ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_API_KEY", "ANTHROPIC_BASE_URL", "anthropic"),
        "openai_compat": ("OPENAI_API_KEY", None, "OPENAI_BASE_URL", "openai_compat"),
        "glm":           ("GLM_API_KEY", "ZHIPU_API_KEY", None, "anthropic"),
    }
    for key, (env_key1, env_key2, env_base, default_type) in mapping.items():
        has_env = (env_key1 and os.environ.get(env_key1)) or \
                 (env_key2 and os.environ.get(env_key2)) or \
                 (env_base and os.environ.get(env_base))

        if key not in providers and not has_env:
            continue

        p = providers.setdefault(key, {})
        if "type" not in p:
            p["type"] = default_type
        token = os.environ.get(env_key1, "") if env_key1 else ""
        fallback = os.environ.get(env_key2, "") if env_key2 else ""
        if (token or fallback) and not p.get("api_key"):
            p["api_key"] = token or fallback
        base = os.environ.get(env_base, "") if env_base else ""
        if base and not p.get("base_url"):
            p["base_url"] = base
    # glm 兼容层需关闭 cache_control（BigModel 不支持）
    if "glm" in providers and not providers["glm"].get("base_url"):
        providers["glm"]["base_url"] = "https://open.bigmodel.cn/api/anthropic"
        providers["glm"]["disable_prompt_cache"] = True

    # SearXNG web_search 后端（可选）：docker-compose 常用环境变量配置，免得手改 config.yaml。
    # 只在 config.yaml 未显式配置时填充；SEARXNG_BASE_URL 存在即视为想用 searxng，自动切 provider。
    tools = raw.setdefault("tools", {})
    ws = tools.setdefault("web_search", {})
    searxng_url = os.environ.get("SEARXNG_BASE_URL", "")
    if searxng_url and not ws.get("base_url"):
        ws["base_url"] = searxng_url
        if not ws.get("provider"):
            ws["provider"] = "searxng"

    # 代理：环境变量 ETHAN_PROXY 覆盖
    proxy_env = os.environ.get("ETHAN_PROXY", "")
    if proxy_env:
        raw.setdefault("network", {})["proxy"] = proxy_env

    # DIDA（滴答清单）插件开关：DIDA_ENABLED=true 时启用 dida_* 工具。
    # docker 场景通过环境变量控制，无需手动进容器执行 install。
    dida_env = os.environ.get("DIDA_ENABLED", "")
    if dida_env and dida_env.lower() in ("1", "true", "yes", "on"):
        dcfg = tools.setdefault("dida", {})
        dcfg["enabled"] = True

    # Web UI 登录 token：环境变量 ETHAN_AUTH_TOKEN 覆盖
    # （否则 load_config 会用 secrets.token_hex(6) 随机生成一个写进 config.yaml）
    auth_env = os.environ.get("ETHAN_AUTH_TOKEN", "")
    if auth_env:
        raw.setdefault("network", {})["auth_token"] = auth_env

    # ethan serve 监听地址：ETHAN_SERVER_HOST / ETHAN_SERVER_PORT 覆盖（与上面的
    # ETHAN_PROXY / ETHAN_AUTH_TOKEN 同语义，env 赢过 config.yaml）。
    # 不能做成"config 优先"：config.yaml 首次生成时就会写入默认的 0.0.0.0:8900，
    # 那样 docker/脚本设了环境变量也永远不生效。
    server_raw = raw.setdefault("server", {})
    host_env = os.environ.get("ETHAN_SERVER_HOST", "")
    if host_env:
        server_raw["host"] = host_env
    port_env = os.environ.get("ETHAN_SERVER_PORT", "")
    if port_env:
        try:
            server_raw["port"] = int(port_env)
        except ValueError:
            pass  # 非法端口忽略，交给 pydantic 默认值


# ── 单例 ────────────────────────────────────────────────────────

_config: Optional[Config] = None


def get_config() -> Config:
    global _config
    if _config is None:
        _config = load_config()
    return _config


def reload_config() -> Config:
    global _config
    _config = load_config()
    return _config
