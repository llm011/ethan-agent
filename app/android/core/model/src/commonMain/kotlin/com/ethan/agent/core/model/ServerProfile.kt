package com.ethan.agent.core.model

import kotlinx.serialization.Serializable
import kotlinx.serialization.json.Json
import kotlin.random.Random

/** ServerProfile 列表专用 JSON：忽略未知字段，兼容后续加字段。 */
val ServerProfilesJson: Json = Json {
    ignoreUnknownKeys = true
    encodeDefaults = true
}

/**
 * 一个可切换的 Ethan Server 连接。
 *
 * 对齐 Web/Desktop `packages/shared/src/lib/server-profiles.ts` 的
 * `ServerProfile { id, name, url, token }`：Android 端用同一份字段与归一化口径，
 * 保证两端存的连接语义一致（url 永远是 origin，不含 /api、末尾斜杠）。
 */
@Serializable
data class ServerProfile(
    val id: String,
    val name: String,
    val url: String,
    val token: String = "",
)

/**
 * Server 连接列表的纯逻辑（无 Android/DataStore 依赖，可直接 commonTest）。
 *
 * 存储/迁移由 `AppConfigStore` + `ServerProfilesManager` 负责；这里只放
 * 归一化、命名、增删改与首次种子，行为与 TS 版 server-profiles.ts 对齐。
 */
object ServerProfiles {

    /** 生成新 profile id：`srv_<随机>`，与桌面端 `srv_<时间36进制>` 同前缀。 */
    fun newId(): String = "srv_" + Random.Default.nextLong().toString(36)

    /**
     * 名称缺省时用 host（如 `192.168.1.100:8900`），解析失败回退「默认服务」。
     * 对齐 TS `deriveServerName`。
     */
    fun deriveName(url: String): String {
        val normalized = ServerUrlUtils.normalize(url) ?: return "默认服务"
        return normalized.removePrefix("http://").removePrefix("https://")
    }

    /**
     * 首次启动 / 旧版单连接升级：没有 profiles 存储时，用现有 serverUrl+token
     * 种出一条 id="default" 的连接。对齐 TS `loadServerProfiles` 的种子分支。
     */
    fun seedDefault(fallbackUrl: String, fallbackToken: String = ""): List<ServerProfile> {
        val normUrl = ServerUrlUtils.normalize(fallbackUrl) ?: return emptyList()
        return listOf(
            ServerProfile(
                id = "default",
                name = deriveName(normUrl),
                url = normUrl,
                token = fallbackToken,
            ),
        )
    }

    /**
     * 解析持久化的 JSON 列表；整体不是合法数组时返回 null 让调用方走种子。
     * 逐条解析：单条脏数据（缺字段等）跳过而不是拖垮整份列表，与 TS 版
     * `parsed.filter(...)` 的容错口径一致。
     */
    fun parseOrNull(raw: String?): List<ServerProfile>? {
        if (raw.isNullOrBlank()) return null
        val array = runCatching {
            ServerProfilesJson.parseToJsonElement(raw) as? kotlinx.serialization.json.JsonArray
        }.getOrNull() ?: return null
        val list = array.mapNotNull { element ->
            runCatching { ServerProfilesJson.decodeFromJsonElement(ServerProfile.serializer(), element) }
                .getOrNull()
        }.filter { it.id.isNotBlank() && it.url.isNotBlank() }
        return list.takeIf { it.isNotEmpty() }
    }

    /**
     * upsert：按 id 命中则整体替换（编辑），否则追加（新建）。
     * name 空白时回退 host 名；url 归一化。归一化失败抛 IllegalArgumentException，
     * 由 UI 转成「请输入有效的 Server 地址」。
     */
    fun upsert(profiles: List<ServerProfile>, profile: ServerProfile): List<ServerProfile> {
        val normalizedUrl = ServerUrlUtils.normalize(profile.url)
            ?: throw IllegalArgumentException("无效的服务器地址，请填写如 http://192.168.1.100:8900")
        val normalized = profile.copy(
            name = profile.name.trim().ifBlank { deriveName(normalizedUrl) },
            url = normalizedUrl,
        )
        val idx = profiles.indexOfFirst { it.id == normalized.id }
        return if (idx >= 0) profiles.mapIndexed { i, p -> if (i == idx) normalized else p }
        else profiles + normalized
    }

    /** 删除指定连接；返回新列表（可能为空）。 */
    fun remove(profiles: List<ServerProfile>, id: String): List<ServerProfile> =
        profiles.filterNot { it.id == id }

    /** 当前生效连接：优先 activeId，找不到回退第一条。 */
    fun active(profiles: List<ServerProfile>, activeId: String?): ServerProfile? {
        if (profiles.isEmpty()) return null
        return profiles.firstOrNull { it.id == activeId } ?: profiles.first()
    }
}
