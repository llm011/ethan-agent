package com.ethan.agent.core.model

import kotlinx.serialization.SerialName
import kotlinx.serialization.Serializable
import kotlinx.serialization.json.JsonElement

@Serializable
data class AuthRequest(val token: String)

@Serializable
data class AuthResponse(
    val ok: Boolean = false,
    @SerialName("user_id") val userId: String? = null,
    @SerialName("user_name") val userName: String? = null,
    @SerialName("is_admin") val isAdmin: Boolean = false,
)

@Serializable
data class HealthResponse(val version: String? = null)

@Serializable
data class ModelEntry(
    val id: String,
    val provider: String,
    val description: String = "",
    val alias: List<String> = emptyList(),
)

/**
 * 模型的唯一选择键 `provider/id`（id 本身可能再含 "/"，如聚合网关的
 * `trae/glm-5.3-flash`，此时键为 `trae/trae/glm-5.3-flash`）。
 *
 * 不同 provider 可能提供同名 model，纯 id 作键会撞车，因此会话 model、默认模型
 * 等一律以复合键为准。与 web/desktop 的 `fullIdOf` 保持一致。
 */
val ModelEntry.fullId: String
    get() = if (provider.isBlank()) id else "$provider/$id"

/**
 * 把一个 model 引用解析成**候选模型集合**，按优先级依次尝试：
 *  1. 精确复合键 `provider/id`（id 本身可再含 "/"）；
 *  2. 复合写法但 provider 前缀对不上：按第一个 "/" 拆出 provider + 整段 id 再匹配；
 *  3. 旧格式：整段当纯 id / alias 匹配（含「id 本身带 "/"」的情况，如
 *     `trae/glm-5.3-flash` 这种聚合网关模型在 #308 之前就是以裸 id 存的）。
 *
 * 命中 >1 个即歧义（多个 provider 同名）——不能猜，静默切到另一个 provider 可能涉及
 * 计费/隐私，交由上层提示用户显式选择。resolveModel / isAmbiguous / 候选列举都基于
 * 同一个集合，保证判定与展示不会打架。
 */
fun List<ModelEntry>.modelCandidates(ref: String?): List<ModelEntry> {
    if (ref.isNullOrBlank()) return emptyList()
    firstOrNull { it.fullId == ref }?.let { return listOf(it) }
    if ("/" in ref) {
        val provider = ref.substringBefore("/")
        val id = ref.substringAfter("/")
        firstOrNull { it.provider == provider && it.id == id }?.let { return listOf(it) }
    }
    return hitsOf(ref)
}

/** 按纯 id / alias 命中的模型。 */
private fun List<ModelEntry>.hitsOf(ref: String): List<ModelEntry> =
    filter { it.id == ref || ref in it.alias }

/**
 * 解析任意 model 引用到列表里的唯一模型。兼容复合键 `provider/id`、纯 id、alias；
 * 命中多个同名模型时返回 null（歧义，交由上层提示用户显式选择）。
 */
fun List<ModelEntry>.resolveModel(ref: String?): ModelEntry? = modelCandidates(ref).singleOrNull()

/** 引用命中多个同名模型（歧义，需要用户显式选择）。 */
fun List<ModelEntry>.isAmbiguous(ref: String?): Boolean = modelCandidates(ref).size > 1

/**
 * 歧义 ref 的同名候选模型，供 UI 列「一键候选」让用户显式指定 provider；
 * 非歧义时返回空列表。与 web 端 `chat-input.tsx` 的
 * `models.filter(m => m.id === selectedModel)` 同语义。
 */
fun List<ModelEntry>.ambiguousCandidates(ref: String?): List<ModelEntry> =
    if (isAmbiguous(ref)) modelCandidates(ref) else emptyList()

@Serializable
data class ModelsResponse(val models: List<ModelEntry> = emptyList())

@Serializable
data class ModeEntry(
    val key: String,
    val label: String,
    val icon: String = "",
    val accent: String = "",
    val blurb: String = "",
)

@Serializable
data class ModesResponse(val modes: List<ModeEntry> = emptyList())

@Serializable
data class SessionInfo(
    val id: String,
    val title: String,
    val model: String,
    @SerialName("created_at") @Serializable(with = EpochSecondsSerializer::class) val createdAt: Long = 0,
    @SerialName("updated_at") @Serializable(with = EpochSecondsSerializer::class) val updatedAt: Long = 0,
    val snippet: String? = null,
    val source: String? = null,
    val mode: String? = null,
    /** 置顶时间戳（epoch 秒）；0/null 表示未置顶 */
    @SerialName("pinned_at") @Serializable(with = EpochSecondsSerializer::class) val pinnedAt: Long = 0,
    /**
     * 未读水位（epoch 秒，服务端 `last_read_at`）：`updatedAt > lastReadAt` 即有未读。
     *
     * 用可空类型是为了区分「服务端明确返回 0（没读过，算未读）」与「旧后端根本不返回
     * 这个字段（null → 视为已读，不误报满屏红点）」——用 0 兜底会把旧后端全都点亮。
     */
    @SerialName("last_read_at") @Serializable(with = NullableEpochSecondsSerializer::class) val lastReadAt: Long? = null,
)

@Serializable
data class SessionsResponse(val sessions: List<SessionInfo> = emptyList())

@Serializable
data class PinnedSessionsResponse(val sessions: List<SessionInfo> = emptyList())

@Serializable
data class CreateSessionResponse(
    val id: String,
    val title: String,
    val model: String,
    val mode: String? = null,
)

@Serializable
data class Quote(
    val role: String,
    val content: String,
)

@Serializable
data class Usage(
    val input: Int = 0,
    val output: Int = 0,
    val cache: Int = 0,
)

@Serializable
data class SubToolStep(
    val tool: String,
    val args: String = "",
    val state: String = "",
    @SerialName("duration_ms") val durationMs: Long? = null,
    @SerialName("result_preview") val resultPreview: String? = null,
)

@Serializable
data class ToolStep(
    val tool: String,
    val args: String = "",
    val state: String = "",
    @SerialName("duration_ms") val durationMs: Long? = null,
    @SerialName("gen_ms") val genMs: Long? = null,
    /** 工具执行完成时刻（epoch 秒）。done/error 后才有，历史消息无此字段时为 null */
    @SerialName("ended_at") @Serializable(with = NullableEpochSecondsSerializer::class) val endedAt: Long? = null,
    @SerialName("result_preview") val resultPreview: String? = null,
    @SerialName("result_detail") val resultDetail: String? = null,
    val thought: String? = null,
    val intent: String? = null,
    val id: String? = null,
    @SerialName("sub_steps") val subSteps: List<SubToolStep>? = null,
)

@Serializable
data class FileCard(
    val type: String = "file",
    val filename: String = "",
    val title: String? = null,
    val path: String = "",
    @SerialName("size_kb") val sizeKb: Float? = null,
    val kind: String = "",
    @SerialName("project_dir") val projectDir: String? = null,
    @SerialName("page_count") val pageCount: Int? = null,
)

/**
 * 只保留文件卡片（`type == "file"`）。
 *
 * 服务端 `cards` 是混合类型数组：文件卡片 `file`、搜索结果 `search_result`、图片 `image`。
 * 移动端只实现了文件卡片渲染；若不过滤，web_search 下发的 `search_result`（title/url/
 * snippet）会被反序列化成 `path` 为空的 [FileCard]，在气泡里显示成一堆点不开的「文件」，
 * 点击申请文件授权必然失败（报「文件授权获取失败」）。
 */
fun List<FileCard>?.fileCardsOnly(): List<FileCard> = this?.filter { it.type == "file" } ?: emptyList()

@Serializable
data class Message(
    val role: String,
    val content: String,
    @SerialName("created_at") @Serializable(with = NullableEpochSecondsSerializer::class) val createdAt: Long? = null,
    val quote: Quote? = null,
    val usage: Usage? = null,
    @SerialName("tool_steps") val toolSteps: List<ToolStep>? = null,
    val images: List<MessageImage>? = null,
    val cards: List<FileCard>? = null,
    /**
     * 服务端消息状态：`completed`（默认）/ `running`（生成中的进度占位行）/
     * `interrupted` / `stopped` —— 与服务端 `Message.status` 的词汇表一致
     * （`ethan/providers/base.py`：running | completed | interrupted | stopped）。
     * 「切进生成中的会话」场景下，最后一条 assistant 消息可能是 running —— 历史快照
     * 里它带着半截正文/工具步骤，界面要把它当成「还在写」的气泡而不是已完成的消息。
     */
    val status: String = "completed",
)

@Serializable
data class SessionDetail(
    val id: String,
    val title: String,
    val model: String,
    val source: String? = null,
    val mode: String? = null,
    val messages: List<Message> = emptyList(),
    /**
     * 该会话是否有一轮生成还在服务端跑着（`GET /sessions/{id}` 的 active_run）。
     *
     * 切进「正在生成中」的会话时，前端据此立即呈现进行中状态并接回流式输出 ——
     * 不看这个字段的话，本地没有任何「还在生成」的信号，界面静得像什么都没发生。
     * 旧后端不返回该字段 → false（按「没有活跃 run」兜底，与桌面端 `detail.active_run` 同语义）。
     */
    @SerialName("active_run") val activeRun: Boolean = false,
    /**
     * 外部内核自己的会话 id（DSH 的 `session-xxx` / Claude 的 UUID）。
     * 用户拿它去命令行定位这条对话，所以要在标题下展示 + 可复制。原生内核为空。
     */
    @SerialName("kernel_session_id") val kernelSessionId: String = "",
    /** 产生上面那个 id 的内核名（dsh / claude_code / pi …） */
    @SerialName("kernel_kind") val kernelKind: String = "",
)

@Serializable
data class RenameSessionRequest(val title: String)

@Serializable
data class MessageImage(
    val data: String? = null,        // base64 raw（无 data: 前缀），发送给后端时用
    @SerialName("media_type") val mediaType: String? = null,
    val url: String? = null,         // 后端历史消息返回的相对路径，如 "assets/images/session_id/xxx.png"
)

@Serializable
data class ChatMessage(
    val role: String,
    val content: String,
    @SerialName("created_at") @Serializable(with = NullableEpochSecondsSerializer::class) val createdAt: Long? = null,
    val images: List<MessageImage>? = null,
)

@Serializable
data class ChatRequest(
    val messages: List<ChatMessage>,
    val model: String? = null,
    val stream: Boolean = true,
    @SerialName("session_id") val sessionId: String? = null,
    val quote: Quote? = null,
    val mode: String? = null,
    @SerialName("auto_consent") val autoConsent: Boolean = false,
)

@Serializable
data class ConsentRequest(val allowed: Boolean)

@Serializable
data class CompactResponse(val ok: Boolean = false, val summary: String = "")

@Serializable
data class UploadResponse(val path: String, val filename: String)

@Serializable
data class AgentSettings(
    val workspace: String = "",
    @SerialName("agent_name") val agentName: String = "",
    val language: String = "zh",
    @SerialName("default_model") val defaultModel: String = "",
    @SerialName("lite_model") val liteModel: String = "",
    @SerialName("heartbeat_enabled") val heartbeatEnabled: Boolean = false,
    @SerialName("heartbeat_interval_minutes") val heartbeatIntervalMinutes: Int = 30,
    val proxy: String = "",
    @SerialName("max_tokens") val maxTokens: Int = 8192,
    @SerialName("max_tool_iterations") val maxToolIterations: Int = 20,
    @SerialName("fast_keywords") val fastKeywords: List<String> = emptyList(),
    @SerialName("fast_max_length") val fastMaxLength: Int = 0,
    @SerialName("fast_skill_triggers") val fastSkillTriggers: List<String> = emptyList(),
)

@Serializable
data class ProviderConfig(
    @SerialName("api_key") val apiKey: String = "",
    @SerialName("base_url") val baseUrl: String? = null,
)

@Serializable
data class SystemSettings(
    val identity: String = "",
    val soul: String = "",
    val agent: String = "",
    val tools: String = "",
    val heartbeat: String = "",
)

@Serializable
data class ProfileResponse(
    val content: String = "",
    /** 画像文档里的显示名（`- 显示名：…`），未设置时为空串 */
    val displayName: String = "",
    /** 头像相对路径（`assets/images/_profile/img_avatar.png`），未设置时为空串 */
    val avatarUrl: String = "",
)

@Serializable
data class ProfileRequest(val content: String)

/**
 * 用户身份（显示名 + 头像），气泡和设置页共用。
 *
 * 与 [ProfileResponse] 分开：画像文档可能很长（几 KB），全量拉进来只为拿一个名字
 * 太浪费，接口也只返回身份三件套。
 */
@Serializable
data class UserIdentity(
    val userId: String = "",
    val displayName: String = "",
    val avatarUrl: String = "",
)

/** 设置显示名（`PATCH /user/name`） */
@Serializable
data class UserNameRequest(val displayName: String)

/** 清除头像（`PATCH /user/avatar`，只允许清空，改头像走上传） */
@Serializable
data class UserAvatarRequest(val avatarUrl: String = "")

/** 上传头像的返回（`PUT /user/avatar`） */
@Serializable
data class UserAvatarResponse(val avatarUrl: String = "")

@Serializable
data class Fact(
    /**
     * memories 表的 `id`。
     *
     * 后端 `_record_to_fact` 一直在返回它，但这里以前没声明，字段被静默丢弃 ——
     * 于是修改/删除只能退化成「传数组下标」，而后端 `PATCH /memory/facts/{id}`
     * 是按 `id` 精确查找（`store.update_memory(fact_id, ...)`）。下标和 id 一旦
     * 错位（列表过滤掉了 superseded、或期间有新记忆写入）就会改到别的记录上。
     * 默认空串是为了兼容老缓存里没有这个字段的 JSON。
     */
    val id: String = "",
    val content: String,
    val confidence: Double = 0.0,
    val category: String = "",
    val source: String = "",
    @SerialName("created_at") @Serializable(with = EpochSecondsSerializer::class) val createdAt: Long = 0,
    @SerialName("last_accessed") @Serializable(with = EpochSecondsSerializer::class) val lastAccessed: Long = 0,
    val superseded: Boolean = false,
)

@Serializable
data class FactsResponse(
    val facts: List<Fact> = emptyList(),
    /** 过滤后的总条数（供分页判断「还有没有下一页」）。老后端不返回时按页大小兜底。 */
    val total: Int = 0,
    val limit: Int = 0,
    val offset: Int = 0,
)

@Serializable
data class FactUpdateRequest(val content: String)

@Deprecated("episodes endpoint is retired on the backend; kept for UI compatibility")
@Serializable
data class Episode(
    @SerialName("session_id") val sessionId: String,
    val summary: String = "",
    @Serializable(with = EpochSecondsSerializer::class) val timestamp: Long = 0,
    @SerialName("turn_count") val turnCount: Int = 0,
    val keywords: List<String> = emptyList(),
    val model: String = "",
)

@Deprecated("episodes endpoint is retired on the backend; kept for UI compatibility")
@Serializable
data class EpisodesResponse(val episodes: List<Episode> = emptyList())

@Serializable
data class Procedure(
    val id: String,
    val rule: String,
    val context: String = "",
    @SerialName("hit_count") val hitCount: Int = 0,
    @SerialName("created_at") @Serializable(with = EpochSecondsSerializer::class) val createdAt: Long = 0,
)

/**
 * 流程列表响应。
 *
 * 后端**刻意不分页**：`id` 是 enumerate 出来的位置下标，删除后整体前移，
 * offset 分页会让客户端拿陈旧下标去改另一条准则；且准则被整份注入 system prompt，
 * 语义上就该短。所以这里只有 [total]，没有 limit/offset。
 */
@Serializable
data class ProceduresResponse(
    val procedures: List<Procedure> = emptyList(),
    val total: Int = 0,
)

/** 改写一条准则。`rule` 是新的正文；后端按位置下标寻址（`Procedure` 无独立 id）。 */
@Serializable
data class ProcedureUpdateRequest(
    val rule: String,
    val context: String? = null,
)

@Serializable
data class ScheduleJob(
    val id: String,
    @SerialName("title") val name: String,
    @SerialName("next_run_time") val nextRunTime: String? = null,
    val trigger: String = "",
    val status: String = "active",
    val prompt: String = "",
    @SerialName("session_id") val sessionId: String = "",
    val category: String = "",
    val scene: String = "",
)

@Serializable
data class ScheduleResponse(val jobs: List<ScheduleJob> = emptyList())

@Serializable
data class SchedulePatchRequest(
    val state: String? = null,
    val title: String? = null,
    val prompt: String? = null,
)

@Serializable
data class KnowledgeItem(
    val source: String,
    val title: String,
    val content: String? = null,
    val tags: List<String>? = null,
    val score: Double? = null,
)

@Serializable
data class KnowledgeListResponse(val items: List<KnowledgeItem> = emptyList())

@Serializable
data class KnowledgeSearchResponse(val results: List<KnowledgeItem> = emptyList())

@Serializable
data class KnowledgeCreateRequest(
    val title: String,
    val content: String,
    val tags: List<String> = emptyList(),
    @SerialName("created_at") @Serializable(with = NullableEpochSecondsSerializer::class) val createdAt: Long? = null,
)

@Serializable
data class KnowledgeUpdateRequest(
    val title: String,
    val content: String,
    val tags: List<String> = emptyList(),
)

@Serializable
data class SkillInfo(
    val name: String,
    val description: String = "",
    val trigger: List<String> = emptyList(),
    val content: String = "",
)

@Serializable
data class SkillsResponse(val skills: List<SkillInfo> = emptyList())

@Serializable
data class SaveSkillResponse(val name: String)

@Serializable
data class PollData(
    val sessions: List<SessionInfo> = emptyList(),
    /**
     * 当前有活跃生成 run 的会话 id 列表（`GET /poll` 的 active_sessions）。
     *
     * 会话列表用它画「生成中」指示器（对齐桌面端 Sidebar 的 Loader2 转圈）。
     * 旧后端不返回该字段 → 空集合，列表不显示任何进行中标识。
     */
    @SerialName("active_sessions") val activeSessions: List<String> = emptyList(),
)

@Serializable
data class OnboardingStatus(
    @SerialName("first_time") val firstTime: Boolean = false,
    val message: String = "",
)

@Serializable
data class OnboardingCompleteRequest(
    @SerialName("agent_name") val agentName: String,
    @SerialName("user_info") val userInfo: String,
)

@Serializable
data class OnboardingCompleteResponse(
    val ok: Boolean = false,
    @SerialName("agent_name") val agentName: String = "",
)

@Serializable
data class ChannelInfo(
    val id: String,
    val name: String,
    val enabled: Boolean = false,
    val config: Map<String, String> = emptyMap(),
)

@Serializable
data class ChannelsResponse(val channels: List<ChannelInfo> = emptyList())

@Serializable
data class ChannelPatchRequest(
    @SerialName("channel_id") val channelId: String,
    val config: Map<String, String>,
)

@Serializable
data class DocMeta(
    val slug: String,
    val title: String,
    val filename: String = "",
)

@Serializable
data class DocsListResponse(val docs: List<DocMeta> = emptyList())

@Serializable
data class DocContent(val slug: String, val content: String)

@Serializable
data class ApiKeyInfo(
    val id: String,
    val name: String,
    @SerialName("key_preview") val keyPreview: String = "",
    @SerialName("created_at") @Serializable(with = EpochSecondsSerializer::class) val createdAt: Long = 0,
    @SerialName("last_used_at") @Serializable(with = NullableEpochSecondsSerializer::class) val lastUsedAt: Long? = null,
)

@Serializable
data class ApiKeyCreated(
    val id: String,
    val name: String,
    @SerialName("key_preview") val keyPreview: String = "",
    @SerialName("created_at") @Serializable(with = EpochSecondsSerializer::class) val createdAt: Long = 0,
    @SerialName("last_used_at") @Serializable(with = NullableEpochSecondsSerializer::class) val lastUsedAt: Long? = null,
    val key: String = "",
)

@Serializable
data class ApiKeysResponse(val keys: List<ApiKeyInfo> = emptyList())

@Serializable
data class ApiKeyCreateRequest(val name: String)

@Serializable
data class LogsResponse(val content: String = "")

@Serializable
data class ToolSchema(
    val name: String,
    val description: String = "",
    val parameters: Map<String, JsonElement> = emptyMap(),
    @SerialName("fast_path") val fastPath: Boolean = false,
)

@Serializable
data class SystemPromptPreview(
    @SerialName("system_prompt") val systemPrompt: String = "",
    val tools: List<ToolSchema> = emptyList(),
    @SerialName("approx_tokens") val approxTokens: Int = 0,
    @SerialName("approx_tools_tokens") val approxToolsTokens: Int = 0,
    @SerialName("tool_count") val toolCount: Int = 0,
    @SerialName("approx_total_tokens") val approxTotalTokens: Int = 0,
    val chars: Int = 0,
)

@Serializable
data class DiscoverModelsRequest(val provider: String)

@Serializable
data class DiscoverModelsResponse(
    val ok: Boolean = false,
    val models: List<ModelEntry> = emptyList(),
    val error: String? = null,
    val url: String? = null,
)

@Serializable
data class OkResponse(val ok: Boolean = false, val error: String? = null)

/** SSE stream event from POST /api/chat */
@Serializable
data class ChatStreamEvent(
    val content: String? = null,
    val done: Boolean? = null,
    val error: String? = null,
    val model: String? = null,
    val usage: Usage? = null,
    val tool: String? = null,
    val args: String? = null,
    val state: String? = null,
    val id: String? = null,
    @SerialName("duration_ms") val durationMs: Long? = null,
    @SerialName("gen_ms") val genMs: Long? = null,
    /** 工具执行完成时刻（epoch 秒）。done/error 事件下发 */
    @SerialName("ended_at") @Serializable(with = NullableEpochSecondsSerializer::class) val endedAt: Long? = null,
    @SerialName("result_preview") val resultPreview: String? = null,
    @SerialName("result_detail") val resultDetail: String? = null,
    @SerialName("sub_steps") val subSteps: List<SubToolStep>? = null,
    val thought: String? = null,
    val intent: String? = null,
    @SerialName("consent_request") val consentRequest: Boolean? = null,
    /** 外部内核自己的 session id（DSH 的 session-xxx / Claude 的 UUID），随 done 下发 */
    @SerialName("kernel_session_id") val kernelSessionId: String? = null,
    /** 产生上面那个 id 的内核名（dsh / claude_code / pi …） */
    @SerialName("kernel_kind") val kernelKind: String? = null,
    @SerialName("ask_user_request") val askUserRequest: Boolean? = null,
    @SerialName("wait_for_user_request") val waitForUserRequest: Boolean? = null,
    @SerialName("request_id") val requestId: String? = null,
    val description: String? = null,
    val detail: String? = null,
    // ask_user 事件负载
    val question: String? = null,
    val options: List<AskUserOption>? = null,
    val default: String? = null,
    val timeout: Int? = null,
    // wait_for_user 事件负载
    val prompt: String? = null,
    @SerialName("input_type") val inputType: String? = null,
    val placeholder: String? = null,
    @SerialName("confirm_label") val confirmLabel: String? = null,
    @SerialName("cancel_label") val cancelLabel: String? = null,
    // file cards 事件负载
    val cards: List<FileCard>? = null,
    // 流式等待状态事件（对齐 web use-chat-stream.ts）
    val thinking: Boolean? = null,
    @SerialName("bg_polling") val bgPolling: Boolean? = null,
    @SerialName("background_polling") val backgroundPolling: Boolean? = null,
    @SerialName("polling_message") val pollingMessage: String? = null,
    val heartbeat: Boolean? = null,
    val elapsed: Long? = null,
    // 服务端检测到 auto_consent 来自公网、被安全约束降级为逐项弹窗时下发
    @SerialName("auto_consent_degraded") val autoConsentDegraded: Boolean? = null,
)

@Serializable
data class ConsentInfo(
    val requestId: String,
    val tool: String,
    val description: String,
    val detail: String? = null,
)

@Serializable
data class AskUserOption(
    val label: String = "",
    val value: String = "",
)

/** ask_user 弹卡片：问题 + 选项 + 倒计时（超时走 default） */
@Serializable
data class AskUserInfo(
    val requestId: String,
    val question: String,
    val options: List<AskUserOption> = emptyList(),
    val default: String = "",
    val timeout: Int = 20,
)

/** wait_for_user 弹卡片：等待用户确认/输入（confirm / text 两种形态） */
@Serializable
data class WaitForUserInfo(
    val requestId: String,
    val prompt: String,
    val inputType: String = "confirm", // confirm | text
    val placeholder: String = "",
    val confirmLabel: String = "已完成",
    val cancelLabel: String = "取消",
    val timeout: Int = 300,
)

/** ask-user / wait-for-user 回传请求体：{"value": "..."} */
@Serializable
data class InteractionValueRequest(val value: String)
