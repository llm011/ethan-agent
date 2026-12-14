package com.ethan.agent.shared.viewmodel

import androidx.lifecycle.ViewModel
import androidx.lifecycle.viewModelScope
import com.ethan.agent.core.model.AgentSettings
import com.ethan.agent.core.model.ApiKeyCreated
import com.ethan.agent.core.model.ApiKeyInfo
import com.ethan.agent.core.model.ChannelInfo
import com.ethan.agent.core.model.FastRuleOptionsResponse
import com.ethan.agent.core.model.KernelSelectRequest
import com.ethan.agent.core.model.KernelsResponse
import com.ethan.agent.core.model.VoiceBackendsResponse
import com.ethan.agent.core.model.VoiceSelectRequest
import com.ethan.agent.core.model.FastRulesPatch
import com.ethan.agent.core.model.FastRulesResponse
import com.ethan.agent.core.model.KnowledgeValidateRequest
import com.ethan.agent.core.model.LarkDepsStatus
import com.ethan.agent.core.model.ModelEntry
import com.ethan.agent.core.model.ProviderConfig
import com.ethan.agent.core.model.SystemPromptPreview
import com.ethan.agent.core.model.SystemSettings
import com.ethan.agent.core.model.ToolTiersResponse
import com.ethan.agent.core.model.UserIdentity
import com.ethan.agent.shared.EthanRepository
import com.ethan.agent.shared.ServerProfilesManager
import kotlinx.coroutines.Job
import kotlinx.coroutines.async
import kotlinx.coroutines.coroutineScope
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.flow.first
import kotlinx.coroutines.flow.update
import kotlinx.coroutines.launch

enum class SettingsTab {
    General, Connection, Providers, Channels, Identity, Soul, Tools, Heartbeat, Profile, PromptPreview, ApiKeys,
    FastRules, ToolTiers, Kernel, Voice,
}

data class SettingsUiState(
    val tab: SettingsTab = SettingsTab.General,
    /** 多内核：可用内核列表与当前默认（null = 还没加载） */
    val kernels: KernelsResponse? = null,
    /** 语音后端：TTS/ASR 可用性与当前选择 */
    val voiceBackends: VoiceBackendsResponse? = null,
    /** 内核/语音操作进行中（切 Tab 时用来禁用按钮防重复提交） */
    val kernelBusy: String = "",
    val serverUrl: String = "",
    val authToken: String = "",
    val serverVersion: String? = null,
    val agentSettings: AgentSettings? = null,
    val providers: Map<String, ProviderConfig> = emptyMap(),
    /** 可选模型列表 —— 通用 tab 的「默认模型 / 轻量模型」下拉框用（与对话页同源）。 */
    val models: List<ModelEntry> = emptyList(),
    val systemSettings: SystemSettings? = null,
    val profile: String = "",
    /** 用户身份（显示名 / 头像），画像 tab 顶部编辑，与气泡共用后端数据 */
    val userIdentity: UserIdentity = UserIdentity(),
    /** 身份保存结果提示（上传头像 / 改名字），UI 消费后清空 */
    val identityToast: String? = null,
    /** 身份操作进行中（上传头像），用来禁用按钮防重复提交 */
    val identityBusy: Boolean = false,
    val channels: List<ChannelInfo> = emptyList(),
    val apiKeys: List<ApiKeyInfo> = emptyList(),
    val promptPreview: SystemPromptPreview? = null,
    val newApiKey: ApiKeyCreated? = null,
    val isLoading: Boolean = false,
    val saved: Boolean = false,
    val error: String? = null,
    /** 连接保存结果 Toast（成功/失败消息），UI 消费后清空 */
    val connectionToast: String? = null,
    // Fast Rules
    val fastRules: FastRulesResponse? = null,
    val fastRuleOptions: FastRuleOptionsResponse? = null,
    // Tool Tiers
    val toolTiers: ToolTiersResponse? = null,
    // Lark Deps
    val larkDepsStatus: LarkDepsStatus? = null,
    // Knowledge Validate
    val knowledgeValidating: Boolean = false,
    val knowledgeValidateResult: String? = null,
    // Theme
    val themeId: String = "system",
    // App lock (biometric)
    val appLockEnabled: Boolean = false,
    // Cache
    val cacheCleared: Boolean = false,
)

class SettingsViewModel(
    private val repository: EthanRepository,
    private val profilesManager: ServerProfilesManager,
) : ViewModel() {
    private val _state = MutableStateFlow(SettingsUiState())
    val state: StateFlow<SettingsUiState> = _state.asStateFlow()

    private var larkPollJob: Job? = null

    init {
        viewModelScope.launch {
            repository.config.collect { config ->
                _state.update {
                    it.copy(
                        serverUrl = config.serverUrl,
                        // authToken 不预填：字段为空表示"不修改"，填入新值才触发重新认证，
                        // 避免纯 URL 改动被误判为重新登录（旧 token 打到新服务器会 401）
                        themeId = config.themeId,
                        appLockEnabled = config.appLockEnabled,
                    )
                }
            }
        }
        load()
    }

    fun setTab(tab: SettingsTab) {
        _state.update { it.copy(tab = tab) }
        when (tab) {
            SettingsTab.ApiKeys -> if (_state.value.apiKeys.isEmpty()) loadApiKeys()
            SettingsTab.FastRules -> if (_state.value.fastRules == null) loadFastRules()
            SettingsTab.ToolTiers -> if (_state.value.toolTiers == null) loadToolTiers()
            SettingsTab.Channels -> loadLarkDepsStatus()
            SettingsTab.Kernel -> if (_state.value.kernels == null) loadKernels()
            SettingsTab.Voice -> if (_state.value.voiceBackends == null) loadVoiceBackends()
            else -> Unit
        }
    }

    fun load() {
        viewModelScope.launch {
            _state.update { it.copy(isLoading = true, error = null) }

            // agentSettings 和 systemSettings 用 cached flow，先秒出缓存，再后台刷新
            launch {
                try {
                    repository.cachedAgentSettings().collect { agent ->
                        _state.update { it.copy(agentSettings = agent, isLoading = false) }
                    }
                } catch (e: Exception) {
                    _state.update { it.copy(error = repository.friendlyError(e), isLoading = false) }
                }
            }
            launch {
                try {
                    repository.cachedSystemSettings().collect { system ->
                        _state.update { it.copy(systemSettings = system) }
                    }
                } catch (_: Exception) { }
            }
            // 「默认模型 / 轻量模型」下拉框的候选。与对话页同源（cachedModels），
            // 拿不到就保持空列表 —— 下拉框会显示「暂无模型」，而不是让用户对着一个
            // 只能盲敲裸 id 的输入框。
            launch {
                try {
                    repository.cachedModels().collect { models ->
                        _state.update { it.copy(models = models) }
                    }
                } catch (_: Exception) { }
            }

            // 其余设置并行请求，避免服务器不可达时串行 30s×N 的死等
            launch {
                coroutineScope {
                    val versionDef = async { runCatching { repository.checkHealth() }.getOrNull() }
                    val providersDef = async { runCatching { repository.getProviderSettings() }.getOrDefault(emptyMap()) }
                    val profileDef = async { runCatching { repository.getUserProfile() }.getOrDefault("") }
                    val identityDef = async { runCatching { repository.getUserIdentity() }.getOrNull() }
                    val channelsDef = async { runCatching { repository.getChannels() }.getOrDefault(emptyList()) }
                    // API Keys 单独加载，失败不阻塞其他设置
                    val keysDef = async { runCatching { repository.getApiKeys() }.getOrDefault(emptyList()) }

                    val version = versionDef.await()
                    val providers = providersDef.await()
                    val profile = profileDef.await()
                    val identity = identityDef.await()
                    val channels = channelsDef.await()
                    val keys = keysDef.await()

                    _state.update {
                        it.copy(
                            serverVersion = version,
                            providers = providers,
                            profile = profile,
                            // 身份拉不到就保留旧值：老版本后端的 404 不该把用户已经
                            // 看到的头像和名字抹成空（两个前端会重复出现同一份数据）。
                            userIdentity = identity ?: it.userIdentity,
                            channels = channels,
                            apiKeys = keys,
                            isLoading = false,
                        )
                    }
                }
            }
        }
    }

    fun loadApiKeys() {
        viewModelScope.launch {
            runCatching { repository.getApiKeys() }
                .onSuccess { keys -> _state.update { it.copy(apiKeys = keys) } }
                .onFailure { e -> _state.update { it.copy(error = repository.friendlyError(e)) } }
        }
    }

    fun loadFastRules() {
        viewModelScope.launch {
            runCatching {
                val rules = repository.getFastRules()
                val options = repository.getFastRuleOptions()
                _state.update { it.copy(fastRules = rules, fastRuleOptions = options) }
            }.onFailure { e ->
                _state.update { it.copy(error = repository.friendlyError(e)) }
            }
        }
    }

    fun updateFastRules(patch: FastRulesPatch) {
        viewModelScope.launch {
            runCatching { repository.updateFastRules(patch) }
                .onSuccess { loadFastRules() }
                .onFailure { e -> _state.update { it.copy(error = repository.friendlyError(e)) } }
        }
    }

    fun loadToolTiers() {
        viewModelScope.launch {
            runCatching { repository.getToolTiers() }
                .onSuccess { tiers -> _state.update { it.copy(toolTiers = tiers) } }
                .onFailure { e -> _state.update { it.copy(error = repository.friendlyError(e)) } }
        }
    }

    // ── AI 内核 ──────────────────────────────────────────────────────────

    fun loadKernels() {
        viewModelScope.launch {
            runCatching { repository.getKernels() }
                .onSuccess { data -> _state.update { it.copy(kernels = data) } }
                .onFailure { e -> _state.update { it.copy(error = repository.friendlyError(e)) } }
        }
    }

    /**
     * 切换内核。
     *
     * 后端会先确保依赖就绪再写配置；装不上返回 409 且配置不变。
     * 所以失败时只需把原因显示出来，不用担心留下脏状态。
     */
    fun selectKernel(kind: String) {
        viewModelScope.launch {
            _state.update { it.copy(kernelBusy = kind, error = null) }
            runCatching { repository.selectKernel(KernelSelectRequest(kind = kind)) }
                .onSuccess { loadKernels() }
                .onFailure { e ->
                    _state.update { it.copy(error = repository.friendlyError(e), kernelBusy = "") }
                }
            _state.update { it.copy(kernelBusy = "") }
        }
    }

    // ── 语音后端 ─────────────────────────────────────────────────────────

    fun loadVoiceBackends() {
        viewModelScope.launch {
            runCatching { repository.getVoiceBackends() }
                .onSuccess { data -> _state.update { it.copy(voiceBackends = data) } }
                .onFailure { e -> _state.update { it.copy(error = repository.friendlyError(e)) } }
        }
    }

    fun selectVoiceBackend(tts: String = "", asr: String = "") {
        viewModelScope.launch {
            _state.update { it.copy(kernelBusy = if (tts.isNotEmpty()) "tts" else "asr", error = null) }
            runCatching { repository.selectVoiceBackend(VoiceSelectRequest(tts = tts, asr = asr)) }
                .onSuccess { loadVoiceBackends() }
                .onFailure { e ->
                    _state.update { it.copy(error = repository.friendlyError(e), kernelBusy = "") }
                }
            _state.update { it.copy(kernelBusy = "") }
        }
    }

    fun loadLarkDepsStatus() {
        viewModelScope.launch {
            runCatching { repository.getLarkDepsStatus() }
                .onSuccess { status ->
                    _state.update { it.copy(larkDepsStatus = status) }
                    if (status.installing) startLarkDepsPolling()
                }
                .onFailure { /* silent — Lark may not be configured */ }
        }
    }

    fun installLarkDeps() {
        viewModelScope.launch {
            runCatching { repository.installLarkDeps() }
                .onSuccess {
                    _state.update { it.copy(larkDepsStatus = it.larkDepsStatus?.copy(installing = true)) }
                    startLarkDepsPolling()
                }
                .onFailure { e -> _state.update { it.copy(error = repository.friendlyError(e)) } }
        }
    }

    private fun startLarkDepsPolling() {
        larkPollJob?.cancel()
        larkPollJob = viewModelScope.launch {
            while (true) {
                delay(2_000)
                val status = runCatching { repository.getLarkDepsStatus() }.getOrNull() ?: break
                _state.update { it.copy(larkDepsStatus = status) }
                if (!status.installing) break
            }
            larkPollJob = null
        }
    }

    fun validateKnowledge(request: KnowledgeValidateRequest) {
        viewModelScope.launch {
            _state.update { it.copy(knowledgeValidating = true, knowledgeValidateResult = null) }
            runCatching { repository.validateKnowledgeBackend(request) }
                .onSuccess { resp ->
                    val msg = if (resp.ok) "连接成功：${resp.message}" else "失败：${resp.message}"
                    _state.update { it.copy(knowledgeValidateResult = msg) }
                }
                .onFailure { e ->
                    _state.update { it.copy(knowledgeValidateResult = "错误：${repository.friendlyError(e)}") }
                }
            _state.update { it.copy(knowledgeValidating = false) }
        }
    }

    fun clearKnowledgeValidateResult() {
        _state.update { it.copy(knowledgeValidateResult = null) }
    }

    fun setTheme(themeId: String) {
        // 只更新本地 UI 态（settings 页里的 ✓）+ 持久化；全局主题由 config flow 驱动，
        // MainActivity 观察 config.themeId 应用到 EthanTheme，单向数据流不再直写全局可变状态。
        _state.update { it.copy(themeId = themeId) }
        viewModelScope.launch { runCatching { repository.setThemeId(themeId) } }
    }

    fun setAppLockEnabled(enabled: Boolean) {
        _state.update { it.copy(appLockEnabled = enabled) }
        viewModelScope.launch { runCatching { repository.setAppLockEnabled(enabled) } }
    }

    fun clearCache() {
        viewModelScope.launch {
            runCatching { repository.clearLocalCache() }
                .onSuccess { _state.update { it.copy(cacheCleared = true) } }
                .onFailure { e -> _state.update { it.copy(error = repository.friendlyError(e)) } }
        }
    }

    fun clearCacheCleared() { _state.update { it.copy(cacheCleared = false) } }

    fun onServerUrlChange(url: String) {
        _state.update { it.copy(serverUrl = url) }
    }

    fun onAuthTokenChange(token: String) {
        _state.update { it.copy(authToken = token) }
    }

    /** 测试并保存连接：保存服务器地址，若 token 非空则重新认证。结果只走 connectionToast。 */
    fun saveServerUrl() {
        viewModelScope.launch {
            val url = _state.value.serverUrl
            val newToken = _state.value.authToken
            // 先记下生效中的旧地址：本方法沿用「先落 URL 再认证」的顺序，
            // 认证失败时必须把 url + 内存 cache 回滚，否则实际请求已指向新地址，
            // 而 profiles/抽屉仍显示旧连接，造成两处状态漂移。
            val previousUrl = repository.config.first().serverUrl
            try {
                repository.saveServerUrl(url)
                var authenticated = false
                if (newToken.isNotBlank()) {
                    val result = repository.login(newToken)
                    if (result.isFailure) {
                        throw result.exceptionOrNull() ?: RuntimeException("认证失败")
                    }
                    authenticated = true
                }
                // 设置页旧入口保存的连接同步进多 Server 列表（token 留空=不修改，保留原 token）
                runCatching {
                    profilesManager.recordConnection(
                        rawUrl = _state.value.serverUrl,
                        token = newToken,
                    )
                }
                val version = repository.checkHealth()
                val msg = when {
                    version != null && authenticated -> "认证成功（v$version）"
                    version != null -> "连接成功（v$version）"
                    authenticated -> "认证成功"
                    else -> "已保存服务器地址"
                }
                // 连接流程只走 connectionToast，不写 error（避免与 ErrorSnackbar 重复）；
                // 同时清掉残留 error，避免旧失败弹窗在成功后再次出现
                _state.update { it.copy(saved = true, serverVersion = version, connectionToast = msg, error = null) }
            } catch (e: Exception) {
                // 认证/保存失败：回滚 URL（含同步内存 cache），保持与 profiles/抽屉一致。
                // 不动 token：只有 login 成功才会写新 token，失败时原 token 仍在。
                if (previousUrl.isNotBlank() && previousUrl != url.trim()) {
                    runCatching { repository.saveServerUrl(previousUrl) }
                }
                // 失败也只走 connectionToast，不写 error，避免重复通知
                _state.update { it.copy(connectionToast = "保存失败：${repository.friendlyError(e)}") }
            }
        }
    }

    fun clearConnectionToast() {
        _state.update { it.copy(connectionToast = null) }
    }

    fun updateAgent(patch: AgentSettings) {
        _state.update { it.copy(agentSettings = patch) }
    }

    fun saveAgent() {
        val settings = _state.value.agentSettings ?: return
        viewModelScope.launch {
            try {
                repository.updateAgentSettings(settings)
                _state.update { it.copy(saved = true) }
            } catch (e: Exception) {
                _state.update { it.copy(error = repository.friendlyError(e)) }
            }
        }
    }

    fun updateProvider(name: String, config: ProviderConfig) {
        _state.update {
            it.copy(providers = it.providers.toMutableMap().apply { put(name, config) })
        }
    }

    fun saveProviders() {
        viewModelScope.launch {
            try {
                repository.updateProviderSettings(_state.value.providers)
                _state.update { it.copy(saved = true) }
            } catch (e: Exception) {
                _state.update { it.copy(error = repository.friendlyError(e)) }
            }
        }
    }

    fun updateSystem(patch: SystemSettings) {
        _state.update { it.copy(systemSettings = patch) }
    }

    fun saveSystem() {
        val settings = _state.value.systemSettings ?: return
        viewModelScope.launch {
            try {
                repository.updateSystemSettings(settings)
                _state.update { it.copy(saved = true) }
            } catch (e: Exception) {
                _state.update { it.copy(error = repository.friendlyError(e)) }
            }
        }
    }

    fun onProfileChange(content: String) {
        _state.update { it.copy(profile = content) }
    }

    fun saveProfile() {
        viewModelScope.launch {
            try {
                repository.updateUserProfile(_state.value.profile)
                _state.update { it.copy(saved = true) }
            } catch (e: Exception) {
                _state.update { it.copy(error = repository.friendlyError(e)) }
            }
        }
    }

    // ── 用户身份（显示名 / 头像） ──────────────────────────────────────────

    fun clearIdentityToast() {
        _state.update { it.copy(identityToast = null) }
    }

    /**
     * 保存显示名。
     *
     * 空串是「清空」的合法语义（后端会删掉画像里的锚点），所以这里不拦空值 ——
     * 用户清空输入框再保存，就该回到「只显示头像 / 图标」的状态。
     */
    fun saveUserName(name: String) {
        val trimmed = name.trim()
        if (trimmed.length > 64) {
            _state.update { it.copy(identityToast = "名字最多 64 个字符") }
            return
        }
        viewModelScope.launch {
            try {
                val saved = repository.setUserName(trimmed)
                _state.update { st ->
                    st.copy(
                        userIdentity = saved.copy(
                            // 名字由后端从画像文档里读回来；后端若是老版本只回 content，
                            // 就用本地输入兜底，避免「改完名字却显示空的」。
                            displayName = saved.displayName.ifBlank { trimmed },
                            // 名字接口不回头像，头像沿用当前值，别被空串抹掉
                            avatarUrl = saved.avatarUrl.ifBlank { st.userIdentity.avatarUrl },
                        ),
                        identityToast = if (trimmed.isEmpty()) "已清空名字" else "名字已保存",
                    )
                }
            } catch (e: Exception) {
                _state.update { it.copy(identityToast = repository.friendlyError(e)) }
            }
        }
    }

    fun uploadAvatar(bytes: ByteArray, fileName: String, mimeType: String) {
        viewModelScope.launch {
            _state.update { it.copy(identityBusy = true) }
            try {
                val url = repository.uploadAvatar(bytes, fileName, mimeType)
                _state.update { st ->
                    st.copy(
                        userIdentity = st.userIdentity.copy(avatarUrl = url),
                        identityToast = "头像已更新",
                        identityBusy = false,
                    )
                }
            } catch (e: Exception) {
                _state.update { it.copy(identityToast = repository.friendlyError(e), identityBusy = false) }
            }
        }
    }

    fun clearAvatar() {
        viewModelScope.launch {
            _state.update { it.copy(identityBusy = true) }
            try {
                repository.clearUserAvatar()
                _state.update { st ->
                    st.copy(
                        userIdentity = st.userIdentity.copy(avatarUrl = ""),
                        identityToast = "已恢复默认头像",
                        identityBusy = false,
                    )
                }
            } catch (e: Exception) {
                _state.update { it.copy(identityToast = repository.friendlyError(e), identityBusy = false) }
            }
        }
    }

    fun updateChannel(channelId: String, key: String, value: String) {
        val channels = _state.value.channels.map { ch ->
            if (ch.id == channelId) ch.copy(config = ch.config.toMutableMap().apply { put(key, value) })
            else ch
        }
        _state.update { it.copy(channels = channels) }
    }

    fun saveChannel(channelId: String) {
        val channel = _state.value.channels.find { it.id == channelId } ?: return
        viewModelScope.launch {
            try {
                repository.patchChannel(channelId, channel.config)
                _state.update { it.copy(saved = true) }
            } catch (e: Exception) {
                _state.update { it.copy(error = repository.friendlyError(e)) }
            }
        }
    }

    fun loadPromptPreview() {
        viewModelScope.launch {
            try {
                val preview = repository.getSystemPromptPreview()
                _state.update { it.copy(promptPreview = preview) }
            } catch (e: Exception) {
                _state.update { it.copy(error = repository.friendlyError(e)) }
            }
        }
    }

    fun createApiKey(name: String) {
        viewModelScope.launch {
            try {
                val created = repository.createApiKey(name)
                _state.update { it.copy(newApiKey = created, apiKeys = repository.getApiKeys()) }
            } catch (e: Exception) {
                _state.update { it.copy(error = repository.friendlyError(e)) }
            }
        }
    }

    fun dismissNewApiKey() {
        _state.update { it.copy(newApiKey = null) }
    }

    fun deleteApiKey(id: String) {
        viewModelScope.launch {
            try {
                repository.deleteApiKey(id)
                _state.update { it.copy(apiKeys = repository.getApiKeys()) }
            } catch (e: Exception) {
                _state.update { it.copy(error = repository.friendlyError(e)) }
            }
        }
    }

    fun clearSaved() { _state.update { it.copy(saved = false) } }
    fun clearError() { _state.update { it.copy(error = null) } }
}
