package com.ethan.agent.shared

import com.ethan.agent.core.datastore.AppConfigStore
import com.ethan.agent.core.model.ServerProfile
import com.ethan.agent.core.model.ServerProfiles
import com.ethan.agent.core.model.ServerProfilesJson
import com.ethan.agent.core.network.ConnectionVerifier
import com.ethan.agent.core.network.ConnectionVerifyResult
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.flow.first

/** 连接验证结果，文案与 Web `verifyServerConnection` 对齐。 */
typealias ServerVerifyResult = ConnectionVerifyResult

/**
 * 多 Server 连接的持久化 / 迁移 / 验证 / 切换。
 *
 * 对齐 Web/Desktop 的 `packages/shared/src/lib/server-profiles.ts`：
 * - profiles 存 DataStore（JSON），首次使用时从旧的单 server_url + auth_token 种子；
 * - 切换时同步 [ServerUrlCache]/[AuthTokenCache]（Ktor 单例每请求实时读），
 *   并清空不按 Server 隔离的本地文件缓存与草稿（Web 侧清 ethan_cache/ethan_session）。
 *
 * 切换后调用方通常会重启 Activity/进程（对标桌面端 Tauri relaunch），
 * 让所有 ViewModel/长连接彻底回到新 Server；即使不重启，HTTP 层也已立即指向新地址，
 * SSE 由 ChatViewModel 的前台探活/401 恢复逻辑重连。
 */
class ServerProfilesManager(
    private val configStore: AppConfigStore,
    private val serverUrlCache: ServerUrlCache,
    private val authTokenCache: AuthTokenCache,
    private val localCache: LocalCache,
) {
    private val _profiles = MutableStateFlow<List<ServerProfile>>(emptyList())
    val profiles: StateFlow<List<ServerProfile>> = _profiles.asStateFlow()

    private val _activeId = MutableStateFlow("")
    val activeId: StateFlow<String> = _activeId.asStateFlow()

    private var initialized = false

    /**
     * 加载 profiles；首次（无 JSON）时用现有单连接种子并落盘。
     * 在 ViewModel init 里调用；重复调用幂等。
     */
    suspend fun ensureLoaded(): List<ServerProfile> {
        if (initialized) return _profiles.value
        val raw = configStore.serverProfilesJson()
        val parsed = ServerProfiles.parseOrNull(raw)
        val list: List<ServerProfile> = if (parsed != null) {
            parsed
        } else {
            // 迁移：旧版本只有 server_url / auth_token
            val cfg = configStore.config.first()
            ServerProfiles.seedDefault(cfg.serverUrl, cfg.authToken)
        }
        if (list.isNotEmpty()) {
            if (raw == null) persist(list)
            val active = configStore.activeServerId()
                ?.takeIf { id -> list.any { it.id == id } }
                ?: list.first().id
            configStore.saveActiveServerId(active)
            _activeId.value = active
        }
        _profiles.value = list
        initialized = true
        return list
    }

    fun activeProfile(): ServerProfile? =
        ServerProfiles.active(_profiles.value, _activeId.value.ifBlank { null })

    private suspend fun persist(list: List<ServerProfile>) {
        configStore.saveServerProfilesJson(ServerProfilesJson.encodeToString(list))
    }

    /** 新建或编辑（按 id upsert）。返回更新后的列表。 */
    suspend fun upsert(profile: ServerProfile): List<ServerProfile> {
        val current = ensureLoaded()
        val next = ServerProfiles.upsert(current, profile)
        persist(next)
        _profiles.value = next
        return next
    }

    suspend fun remove(id: String): List<ServerProfile> {
        val next = ServerProfiles.remove(ensureLoaded(), id)
        persist(next)
        _profiles.value = next
        if (_activeId.value == id) {
            val fallback = next.firstOrNull()
            if (fallback != null) {
                applyActive(fallback, clearCaches = false)
            } else {
                _activeId.value = ""
                configStore.saveActiveServerId("")
            }
        }
        return next
    }

    /**
     * 切换到指定连接：upsert（防止传入的是列表外对象）+ 写 active id/url/token +
     * 清 Server 级本地缓存。调用方应在切换前先 [verify]。
     */
    suspend fun switchTo(profile: ServerProfile): ServerProfile {
        val list = upsert(profile)
        val saved = list.first { it.id == profile.id }
        applyActive(saved, clearCaches = true)
        return saved
    }

    private suspend fun applyActive(profile: ServerProfile, clearCaches: Boolean) {
        _activeId.value = profile.id
        configStore.saveActiveServerId(profile.id)
        // 先同步内存缓存，保证切换后立刻发出的请求命中新地址/token
        serverUrlCache.set(profile.url)
        authTokenCache.set(profile.token)
        configStore.saveServerUrl(profile.url)
        // 旧身份属于上一个 Server，必须清掉；新身份在重启/重新认证后由 login 回填。
        if (profile.token.isBlank()) {
            configStore.clearAuth()
        } else {
            configStore.saveAuth(profile.token, null, null, false)
        }
        if (clearCaches) {
            localCache.clear()
            configStore.clearDrafts()
        }
    }

    /**
     * 验证候选连接（不改动当前生效配置）。委托 network 层的一次性 8s client，
     * 对齐 Web verifyServerConnection 的超时与中文错误映射。
     */
    suspend fun verify(url: String, token: String): ServerVerifyResult =
        ConnectionVerifier.verify(url, token)

    /**
     * 登录页 / 设置页旧入口直接写了 serverUrl+token 后，把这次连接同步进 profiles：
     * 同 url 命中已有条目就更新它，否则更新当前 active 条目（没有则新建），
     * 并把它设为 active。保证抽屉 / 管理页与实际生效配置不漂移。
     *
     * 若归一化后的 URL 与切换前的 active 连接不同，同样清空不按 Server 隔离的
     * LocalCache 与会话草稿（含 draft_@new 哨兵），对齐 [switchTo]，避免旧 Server
     * 的 SWR 缓存/未发送草稿串到新连接。同 URL 仅换 token 时不清（缓存仍有效）。
     * 不负责重启：调用方自己决定认证与刷新。
     */
    suspend fun recordConnection(rawUrl: String, token: String): ServerProfile {
        val list = ensureLoaded()
        val norm = com.ethan.agent.core.model.ServerUrlUtils.normalize(rawUrl) ?: rawUrl.trimEnd('/')
        val previousActive = ServerProfiles.active(list, _activeId.value.ifBlank { null })
        val urlChanged = previousActive != null && previousActive.url != norm
        val existing = list.firstOrNull { it.url == norm }
            ?: list.firstOrNull { it.id == _activeId.value }
            ?: list.firstOrNull()
        // token 传空表示「不修改」（设置页 token 留空即此语义），保留已有 token
        val effectiveToken = token.ifBlank { existing?.token ?: "" }
        val profile = if (existing != null) {
            existing.copy(url = norm, token = effectiveToken)
        } else {
            ServerProfile(
                id = ServerProfiles.newId(),
                name = ServerProfiles.deriveName(norm),
                url = norm,
                token = effectiveToken,
            )
        }
        val next = upsert(profile)
        _activeId.value = profile.id
        configStore.saveActiveServerId(profile.id)
        _profiles.value = next
        if (urlChanged) {
            localCache.clear()
            configStore.clearDrafts()
        }
        return profile
    }
}
