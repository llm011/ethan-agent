package com.ethan.agent.shared.viewmodel

import androidx.lifecycle.ViewModel
import androidx.lifecycle.viewModelScope
import com.ethan.agent.core.model.ServerProfile
import com.ethan.agent.core.model.ServerProfiles
import com.ethan.agent.core.network.ConnectionVerifyResult
import com.ethan.agent.shared.ServerProfilesManager
import kotlinx.coroutines.Job
import kotlinx.coroutines.NonCancellable
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.withContext
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.flow.update
import kotlinx.coroutines.launch

/** 新建/编辑表单状态；editingId 为空表示新建。 */
data class ServerFormState(
    val editingId: String? = null,
    val name: String = "",
    val url: String = "",
    val token: String = "",
    val show: Boolean = false,
    val verifying: Boolean = false,
    val error: String? = null,
)

data class ServerProfilesUiState(
    val loading: Boolean = true,
    val profiles: List<ServerProfile> = emptyList(),
    val activeId: String = "",
    val form: ServerFormState = ServerFormState(),
    /** 删除确认对话框指向的 profile id。 */
    val pendingDeleteId: String? = null,
    /** 一次性提示（保存/切换结果），UI 消费后调 clearMessage。 */
    val message: String? = null,
    /** 切换完成事件：UI 观察到后重建 Activity（对标桌面 relaunch）。 */
    val switchNonce: Int = 0,
)

class ServerProfilesViewModel(
    private val manager: ServerProfilesManager,
) : ViewModel() {

    private val _state = MutableStateFlow(ServerProfilesUiState())
    val state: StateFlow<ServerProfilesUiState> = _state.asStateFlow()

    /** 进行中的提交（验证+切换）；关闭表单时取消，避免「用户已取消但验证回来仍切换」。 */
    private var submitJob: Job? = null

    init {
        viewModelScope.launch {
            val list = manager.ensureLoaded()
            _state.update {
                it.copy(
                    loading = false,
                    profiles = list,
                    activeId = manager.activeId.value,
                )
            }
        }
    }

    fun openCreate() {
        _state.update { it.copy(form = ServerFormState(show = true)) }
    }

    fun openEdit(profile: ServerProfile) {
        _state.update {
            it.copy(
                form = ServerFormState(
                    editingId = profile.id,
                    name = profile.name,
                    url = profile.url,
                    token = profile.token,
                    show = true,
                ),
            )
        }
    }

    fun dismissForm() {
        // 验证中关闭表单 = 用户放弃这次提交：取消协程，验证返回后不得再保存/切换/重启
        submitJob?.cancel()
        submitJob = null
        _state.update { it.copy(form = ServerFormState()) }
    }

    fun updateName(value: String) = _state.update { it.copy(form = it.form.copy(name = value, error = null)) }
    fun updateUrl(value: String) = _state.update { it.copy(form = it.form.copy(url = value, error = null)) }
    fun updateToken(value: String) = _state.update { it.copy(form = it.form.copy(token = value, error = null)) }

    fun requestDelete(id: String) {
        _state.update { it.copy(pendingDeleteId = id) }
    }

    fun cancelDelete() {
        _state.update { it.copy(pendingDeleteId = null) }
    }

    fun confirmDelete() {
        val id = _state.value.pendingDeleteId ?: return
        viewModelScope.launch {
            val next = manager.remove(id)
            _state.update {
                it.copy(
                    pendingDeleteId = null,
                    profiles = next,
                    activeId = manager.activeId.value,
                    message = if (id == _state.value.activeId) "已删除并切换到其他 Server" else "已删除连接",
                )
            }
        }
    }

    fun clearMessage() = _state.update { it.copy(message = null) }

    /**
     * 表单提交：先验证连接（对齐桌面「验证通过后才保存」），通过后：
     * - 新建：保存并切换（发 switchNonce，UI 重建 Activity）；
     * - 编辑非当前连接：只保存；
     * - 编辑当前连接且 url/token 变化：保存并切换/重建；仅改名：只保存不重启。
     */
    fun submit() {
        val form = _state.value.form
        if (form.verifying) return
        if (form.url.isBlank()) {
            _state.update { it.copy(form = it.form.copy(error = "请输入 Server 地址")) }
            return
        }
        submitJob?.cancel()
        submitJob = viewModelScope.launch {
            _state.update { it.copy(form = it.form.copy(verifying = true, error = null)) }
            val result = manager.verify(form.url, form.token)
            if (result is ConnectionVerifyResult.Failed) {
                _state.update { it.copy(form = it.form.copy(verifying = false, error = result.message)) }
                return@launch
            }

            val editing = form.editingId?.let { id ->
                _state.value.profiles.firstOrNull { it.id == id }
            }
            val id = form.editingId ?: ServerProfiles.newId()
            val candidate = ServerProfile(
                id = id,
                name = form.name,
                url = form.url,
                token = form.token,
            )
            val normalized = try {
                // 先归一化拿规范 url（upsert 内部也会做，这里用于与旧值比较）
                candidate.copy(
                    url = com.ethan.agent.core.model.ServerUrlUtils.normalize(candidate.url)
                        ?: candidate.url,
                    name = candidate.name.trim().ifBlank { ServerProfiles.deriveName(candidate.url) },
                )
            } catch (_: Exception) {
                candidate
            }

            val isActive = id == _state.value.activeId
            val connChanged = editing == null || editing.url != normalized.url || editing.token != normalized.token

            // 验证已通过：落盘/切换是一组不能被「关闭表单」打断的原子动作，
            // 否则可能只写了 profiles 没切 active（或反过来）。
            withContext(NonCancellable) {
                if (editing == null || (isActive && connChanged)) {
                    // 新建 / 当前连接参数变化：保存并切换，然后让 UI 重建（对标桌面 relaunch）
                    manager.switchTo(normalized)
                    _state.update {
                        it.copy(
                            form = ServerFormState(),
                            profiles = manager.profiles.value,
                            activeId = manager.activeId.value,
                            switchNonce = it.switchNonce + 1,
                        )
                    }
                } else {
                    // 编辑非当前连接，或只改当前连接的名称：只保存，不动活动连接
                    manager.upsert(normalized)
                    _state.update {
                        it.copy(
                            form = ServerFormState(),
                            profiles = manager.profiles.value,
                            activeId = manager.activeId.value,
                            message = if (isActive) "已保存" else "已保存连接",
                        )
                    }
                }
            }
        }
    }

    /**
     * 列表里点选某条连接直接切换（与桌面 ServerSwitcher.handleSelect 同口径：
     * 连接在新建/编辑时已验证过）。切换后 UI 重建，AuthViewModel 会用新 token
     * 重新认证；失败则落到登录页。
     */
    fun select(profile: ServerProfile) {
        if (profile.id == _state.value.activeId) return
        viewModelScope.launch {
            manager.switchTo(profile)
            _state.update {
                it.copy(
                    profiles = manager.profiles.value,
                    activeId = manager.activeId.value,
                    switchNonce = it.switchNonce + 1,
                )
            }
        }
    }
}
