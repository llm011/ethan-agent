package com.ethan.agent.ui.servers

import android.content.Context
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.imePadding
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.Add
import androidx.compose.material.icons.filled.Check
import androidx.compose.material.icons.filled.Delete
import androidx.compose.material.icons.filled.Dns
import androidx.compose.material.icons.filled.Edit
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.CircularProgressIndicator
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.ModalBottomSheet
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.SnackbarHostState
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.material3.rememberModalBottomSheetState
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.remember
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.text.input.PasswordVisualTransformation
import androidx.compose.ui.unit.dp
import com.ethan.agent.core.model.ServerProfile
import com.ethan.agent.shared.viewmodel.ServerFormState
import com.ethan.agent.shared.viewmodel.ServerProfilesUiState
import com.ethan.agent.ui.components.EthanGroup
import com.ethan.agent.ui.components.EthanListRow
import com.ethan.agent.ui.components.EthanPrimaryButton
import com.ethan.agent.ui.components.EthanScaffold
import com.ethan.agent.ui.components.EthanTopBar
import com.ethan.agent.ui.components.LoadingBox
import com.ethan.agent.ui.components.SnackbarContainer

/**
 * 多 Server 连接管理页 —— 对标桌面/Web 侧栏的 ServerSwitcher：
 * 列表展示当前连接、切换、编辑、删除、新建（名称/地址/Token，先验证再保存）。
 */
@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun ServersScreen(
    state: ServerProfilesUiState,
    onBack: () -> Unit,
    onCreate: () -> Unit,
    onEdit: (ServerProfile) -> Unit,
    onSelect: (ServerProfile) -> Unit,
    onRequestDelete: (String) -> Unit,
    onCancelDelete: () -> Unit,
    onConfirmDelete: () -> Unit,
    onNameChange: (String) -> Unit,
    onUrlChange: (String) -> Unit,
    onTokenChange: (String) -> Unit,
    onDismissForm: () -> Unit,
    onSubmitForm: () -> Unit,
    onClearMessage: () -> Unit,
) {
    val context = LocalContext.current
    val snackbar = remember { SnackbarHostState() }

    // 切换/新建当前连接成功后，VM 递增 switchNonce：重启进程，
    // 让 AuthViewModel 用新 token 重新认证、所有 ViewModel/SSE/内存状态彻底回到新 Server
    // （recreate 清不掉 Activity 级 ViewModelStore；对标桌面端 Tauri relaunch / Web reload）。
    LaunchedEffect(state.switchNonce) {
        if (state.switchNonce > 0) {
            restartApp(context)
        }
    }

    LaunchedEffect(state.message) {
        state.message?.let {
            snackbar.showSnackbar(it)
            onClearMessage()
        }
    }

    EthanScaffold(
        topBar = {
            EthanTopBar(
                title = "Server 连接",
                subtitle = "管理多个 Ethan 服务，点击即可切换",
                onBack = onBack,
                actions = {
                    IconButton(onClick = onCreate) {
                        Icon(Icons.Default.Add, contentDescription = "新建连接")
                    }
                },
            )
        },
        snackbarHost = { SnackbarContainer(snackbar) },
    ) { padding ->
        if (state.loading) {
            LoadingBox()
            return@EthanScaffold
        }

        Column(
            modifier = Modifier
                .fillMaxSize()
                .padding(padding)
                .verticalScroll(rememberScrollState())
                .padding(horizontal = 12.dp, vertical = 8.dp),
            verticalArrangement = Arrangement.spacedBy(10.dp),
        ) {
            EthanGroup {
                state.profiles.forEachIndexed { index, profile ->
                    if (index > 0) {
                        androidx.compose.material3.HorizontalDivider(
                            modifier = Modifier.padding(horizontal = 12.dp),
                            color = MaterialTheme.colorScheme.outlineVariant,
                            thickness = 1.dp,
                        )
                    }
                    val isCurrent = profile.id == state.activeId
                    ServerProfileRow(
                        profile = profile,
                        isCurrent = isCurrent,
                        canDelete = !isCurrent && state.profiles.size > 1,
                        onSelect = { onSelect(profile) },
                        onEdit = { onEdit(profile) },
                        onDelete = { onRequestDelete(profile.id) },
                    )
                }
            }

            EthanPrimaryButton(
                text = "新建 Server 连接",
                onClick = onCreate,
                modifier = Modifier.fillMaxWidth(),
            )

            Text(
                text = "切换连接后会清空本机缓存与会话草稿并重新认证；连接需先通过 Token 校验。",
                style = MaterialTheme.typography.bodySmall,
                color = MaterialTheme.colorScheme.onSurfaceVariant,
                modifier = Modifier.padding(horizontal = 4.dp),
            )
            Spacer(Modifier.height(16.dp))
        }
    }

    if (state.form.show) {
        ServerFormSheet(
            form = state.form,
            onNameChange = onNameChange,
            onUrlChange = onUrlChange,
            onTokenChange = onTokenChange,
            onDismiss = onDismissForm,
            onSubmit = onSubmitForm,
        )
    }

    state.pendingDeleteId?.let { id ->
        val target = state.profiles.firstOrNull { it.id == id }
        AlertDialog(
            onDismissRequest = onCancelDelete,
            title = { Text("删除连接？") },
            text = { Text("将删除「${target?.name ?: "该连接"}」的本地保存信息，不影响远端服务。") },
            confirmButton = {
                TextButton(onClick = onConfirmDelete) {
                    Text("删除", color = MaterialTheme.colorScheme.error)
                }
            },
            dismissButton = {
                TextButton(onClick = onCancelDelete) { Text("取消") }
            },
        )
    }
}

@Composable
private fun ServerProfileRow(
    profile: ServerProfile,
    isCurrent: Boolean,
    canDelete: Boolean,
    onSelect: () -> Unit,
    onEdit: () -> Unit,
    onDelete: () -> Unit,
) {
    EthanListRow(
        title = profile.name,
        subtitle = profile.url,
        icon = Icons.Default.Dns,
        onClick = onSelect,
        trailing = {
            if (isCurrent) {
                Icon(
                    Icons.Default.Check,
                    contentDescription = "当前连接",
                    tint = MaterialTheme.colorScheme.primary,
                    modifier = Modifier.size(18.dp),
                )
                Spacer(Modifier.width(4.dp))
            }
            IconButton(onClick = onEdit, modifier = Modifier.size(36.dp)) {
                Icon(
                    Icons.Default.Edit,
                    contentDescription = "编辑 ${profile.name}",
                    modifier = Modifier.size(17.dp),
                    tint = MaterialTheme.colorScheme.onSurfaceVariant,
                )
            }
            if (canDelete) {
                IconButton(onClick = onDelete, modifier = Modifier.size(36.dp)) {
                    Icon(
                        Icons.Default.Delete,
                        contentDescription = "删除 ${profile.name}",
                        modifier = Modifier.size(17.dp),
                        tint = MaterialTheme.colorScheme.onSurfaceVariant,
                    )
                }
            }
        },
    )
}

@OptIn(ExperimentalMaterial3Api::class)
@Composable
private fun ServerFormSheet(
    form: ServerFormState,
    onNameChange: (String) -> Unit,
    onUrlChange: (String) -> Unit,
    onTokenChange: (String) -> Unit,
    onDismiss: () -> Unit,
    onSubmit: () -> Unit,
) {
    val sheetState = rememberModalBottomSheetState(skipPartiallyExpanded = true)
    ModalBottomSheet(onDismissRequest = onDismiss, sheetState = sheetState) {
        Column(
            Modifier
                .fillMaxWidth()
                .padding(horizontal = 16.dp)
                .padding(bottom = 32.dp)
                .imePadding(),
            verticalArrangement = Arrangement.spacedBy(12.dp),
        ) {
            Text(
                text = if (form.editingId == null) "新建 Server 连接" else "编辑 Server 连接",
                style = MaterialTheme.typography.titleLarge,
            )
            Text(
                text = if (form.editingId == null) {
                    "验证通过后将保存并切换到新 Server。"
                } else {
                    "验证通过后保存；若修改的是当前连接，App 会自动重启并重新认证。"
                },
                style = MaterialTheme.typography.bodySmall,
                color = MaterialTheme.colorScheme.onSurfaceVariant,
            )

            OutlinedTextField(
                value = form.name,
                onValueChange = onNameChange,
                label = { Text("名称（可选）") },
                placeholder = { Text("例如：公司服务器、本机测试") },
                modifier = Modifier.fillMaxWidth(),
                singleLine = true,
            )
            OutlinedTextField(
                value = form.url,
                onValueChange = onUrlChange,
                label = { Text("Server 地址") },
                placeholder = { Text("http://192.168.1.100:8900") },
                modifier = Modifier.fillMaxWidth(),
                singleLine = true,
                keyboardOptions = androidx.compose.foundation.text.KeyboardOptions(
                    keyboardType = androidx.compose.ui.text.input.KeyboardType.Uri,
                ),
            )
            OutlinedTextField(
                value = form.token,
                onValueChange = onTokenChange,
                label = { Text("Access Token") },
                placeholder = { Text("填写认证 Token") },
                modifier = Modifier.fillMaxWidth(),
                singleLine = true,
                visualTransformation = PasswordVisualTransformation(),
            )

            val formError = form.error
            if (formError != null) {
                Text(
                    text = formError,
                    style = MaterialTheme.typography.bodySmall,
                    color = MaterialTheme.colorScheme.error,
                )
            }

            Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                TextButton(
                    onClick = onDismiss,
                    enabled = !form.verifying,
                    modifier = Modifier.weight(1f),
                ) { Text("取消") }
                androidx.compose.material3.Button(
                    onClick = onSubmit,
                    enabled = !form.verifying && form.url.isNotBlank(),
                    modifier = Modifier.weight(2f).heightIn(min = 40.dp),
                    shape = MaterialTheme.shapes.large,
                ) {
                    if (form.verifying) {
                        CircularProgressIndicator(
                            modifier = Modifier.size(16.dp),
                            strokeWidth = 2.dp,
                            color = MaterialTheme.colorScheme.onPrimary,
                        )
                        Spacer(Modifier.width(8.dp))
                        Text("验证中…")
                    } else {
                        Text(if (form.editingId == null) "连接并切换" else "保存")
                    }
                }
            }
        }
    }
}

/**
 * 重启整个进程到启动 Activity。切换 Server 后调用：DataStore/内存缓存已指向新连接，
 * 进程重建后所有单例 Ktor client、ViewModel、SSE 都从零初始化，不会残留旧 Server 状态。
 */
private fun restartApp(context: Context) {
    val launchIntent = context.packageManager.getLaunchIntentForPackage(context.packageName)
    if (launchIntent != null) {
        launchIntent.addFlags(
            android.content.Intent.FLAG_ACTIVITY_NEW_TASK or
                android.content.Intent.FLAG_ACTIVITY_CLEAR_TASK or
                android.content.Intent.FLAG_ACTIVITY_CLEAR_TOP,
        )
        context.startActivity(launchIntent)
    }
    android.os.Process.killProcess(android.os.Process.myPid())
    kotlin.system.exitProcess(0)
}
