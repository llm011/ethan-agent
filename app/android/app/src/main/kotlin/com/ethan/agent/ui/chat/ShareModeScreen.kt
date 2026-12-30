package com.ethan.agent.ui.chat

import android.content.ContentValues
import android.content.Context
import android.content.Intent
import android.graphics.Bitmap
import android.os.Build
import android.os.Environment
import android.provider.MediaStore
import android.widget.Toast
import androidx.activity.compose.BackHandler
import androidx.compose.animation.AnimatedVisibility
import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.clickable
import androidx.compose.foundation.horizontalScroll
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.statusBarsPadding
import androidx.compose.foundation.layout.navigationBarsPadding
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.verticalScroll
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.Check
import androidx.compose.material.icons.filled.Close
import androidx.compose.material.icons.filled.Download
import androidx.compose.material.icons.filled.Edit
import androidx.compose.material.icons.filled.ExpandLess
import androidx.compose.material.icons.filled.ExpandMore
import androidx.compose.material.icons.filled.Share
import androidx.compose.material3.Button
import androidx.compose.material3.Checkbox
import androidx.compose.material3.CircularProgressIndicator
import androidx.compose.material3.FilterChip
import androidx.compose.material3.HorizontalDivider
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Surface
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.material3.lightColorScheme
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateMapOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.core.content.FileProvider
import com.ethan.agent.shared.UiMessage
import com.ethan.agent.ui.components.SimpleMarkdown
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import java.io.File
import java.io.FileOutputStream
import java.text.SimpleDateFormat
import java.util.Date
import java.util.Locale

private enum class ShareWidthPreset(val label: String, val pxWidth: Int) {
    COMPACT("紧凑", 720),
    STANDARD("标准", 960),
    WIDE("宽", 1200),
}

private fun formatShareTime(tsSeconds: Long?): String {
    if (tsSeconds == null || tsSeconds <= 0L) return ""
    val sdf = SimpleDateFormat("yyyy-MM-dd HH:mm", Locale.getDefault())
    return sdf.format(Date(tsSeconds * 1000))
}

private fun formatShareDuration(ms: Long): String {
    return when {
        ms < 1000 -> "${ms}ms"
        ms < 60_000 -> String.format(Locale.US, "%.1fs", ms / 1000.0)
        else -> "${ms / 60_000}m${(ms % 60_000) / 1000}s"
    }
}

private fun snippetText(text: String, maxLen: Int = 60): String =
    stripMarkdownForSnippet(text, maxLen)

private val ShareCardLightScheme = lightColorScheme(
    primary = Color(0xFF0969DA),
    onPrimary = Color.White,
    background = Color.White,
    onBackground = Color(0xFF1F2328),
    surface = Color.White,
    onSurface = Color(0xFF1F2328),
    surfaceVariant = Color(0xFFF6F8FA),
    onSurfaceVariant = Color(0xFF57606A),
    outline = Color(0xFFD0D7DE),
    outlineVariant = Color(0xFFE5E7EB),
)

/**
 * 默认选中「最新一轮问答」：种子是 defaultSelectedIndex（无效则取最后一条 valid），
 * 种子是 user 就带上紧随其后的 assistant，种子是 assistant 就带上紧邻的前一条 user。
 */
private fun computeDefaultShareSelection(
    messages: List<UiMessage>,
    validIndices: List<Int>,
    defaultSelectedIndex: Int,
): Set<Int> {
    val seed = if (defaultSelectedIndex in validIndices) {
        defaultSelectedIndex
    } else {
        validIndices.lastOrNull() ?: return emptySet()
    }
    val result = linkedSetOf(seed)
    when (messages[seed].role) {
        // 只在同一轮里找配对：遇到下一条 user（下一轮开始）就停，避免跨轮错配
        "user" -> validIndices
            .filter { it > seed }
            .takeWhile { messages[it].role != "user" }
            .firstOrNull { messages[it].role == "assistant" }
            ?.let { result += it }
        "assistant" -> validIndices
            .filter { it < seed }
            .reversed()
            .takeWhile { messages[it].role != "assistant" }
            .firstOrNull { messages[it].role == "user" }
            ?.let { result += it }
    }
    return result
}

@Composable
fun ShareModeScreen(
    messages: List<UiMessage>,
    defaultSelectedIndex: Int,
    onClose: () -> Unit,
) {
    val context = LocalContext.current
    val scope = rememberCoroutineScope()

    val validIndices = remember(messages) {
        messages.indices.filter { i ->
            val m = messages[i]
            !m.isStreaming && (m.content.isNotBlank() || m.cards.isNotEmpty())
        }
    }

    // 用户手动改过选择后以手动为准（null = 跟随默认选择）。默认选择随 messages
    // 变化重新计算：生成中点分享时种子只能落在 user 消息，等 assistant 回复完成
    // 变成 valid 后才会自动把最新回复也带上。
    var userSelection by remember { mutableStateOf<Set<Int>?>(null) }
    val defaultSelection = remember(messages, defaultSelectedIndex) {
        computeDefaultShareSelection(messages, validIndices, defaultSelectedIndex)
    }
    val selectedIndices = userSelection ?: defaultSelection

    var includeMeta by remember { mutableStateOf(true) }
    var includeStats by remember { mutableStateOf(true) }
    var includeCards by remember { mutableStateOf(true) }
    var cardsOnly by remember { mutableStateOf(false) }
    var widthPreset by remember { mutableStateOf(ShareWidthPreset.STANDARD) }
    var showSelector by remember { mutableStateOf(false) }
    var editingIndex by remember { mutableStateOf<Int?>(null) }
    val editedContents = remember { mutableStateMapOf<Int, String>() }
    var exporting by remember { mutableStateOf(false) }

    val selectedMessages = remember(messages, selectedIndices) {
        validIndices.filter { it in selectedIndices }.map { it to messages[it] }
    }
    val hasCards = remember(selectedMessages) {
        selectedMessages.any { (_, m) -> m.cards.isNotEmpty() }
    }
    if (!hasCards && cardsOnly) {
        cardsOnly = false
    }

    BackHandler { onClose() }

    Surface(
        modifier = Modifier.fillMaxSize(),
        color = MaterialTheme.colorScheme.background,
    ) {
        Column(
            modifier = Modifier
                .fillMaxSize()
                .statusBarsPadding()
                .navigationBarsPadding(),
        ) {
            // 顶部栏
            Row(
                modifier = Modifier
                    .fillMaxWidth()
                    .padding(horizontal = 8.dp, vertical = 6.dp),
                verticalAlignment = Alignment.CenterVertically,
            ) {
                IconButton(onClick = onClose) {
                    Icon(Icons.Default.Close, contentDescription = "关闭")
                }
                Icon(
                    Icons.Default.Share,
                    contentDescription = null,
                    modifier = Modifier.size(18.dp),
                    tint = MaterialTheme.colorScheme.primary,
                )
                Spacer(Modifier.width(6.dp))
                Text(
                    "分享对话",
                    style = MaterialTheme.typography.titleMedium,
                    fontWeight = FontWeight.SemiBold,
                    modifier = Modifier.weight(1f),
                )
                TextButton(onClick = { showSelector = !showSelector }) {
                    Text("已选 ${selectedIndices.size}/${validIndices.size}")
                    Icon(
                        if (showSelector) Icons.Default.ExpandLess else Icons.Default.ExpandMore,
                        contentDescription = null,
                        modifier = Modifier.size(18.dp),
                    )
                }
            }

            HorizontalDivider()

            // 可折叠的消息选择器
            AnimatedVisibility(visible = showSelector) {
                Column(
                    modifier = Modifier
                        .fillMaxWidth()
                        .background(MaterialTheme.colorScheme.surfaceVariant.copy(alpha = 0.35f))
                        .padding(horizontal = 12.dp, vertical = 8.dp),
                ) {
                    Row(
                        modifier = Modifier.fillMaxWidth(),
                        horizontalArrangement = Arrangement.SpaceBetween,
                        verticalAlignment = Alignment.CenterVertically,
                    ) {
                        Text(
                            "选择要分享的消息",
                            style = MaterialTheme.typography.labelMedium,
                            color = MaterialTheme.colorScheme.onSurfaceVariant,
                        )
                        Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                            TextButton(onClick = { userSelection = validIndices.toSet() }) {
                                Text("全选")
                            }
                            TextButton(onClick = { userSelection = emptySet() }) {
                                Text("清空")
                            }
                        }
                    }
                    Column(
                        modifier = Modifier
                            .fillMaxWidth()
                            .height(180.dp)
                            .verticalScroll(rememberScrollState()),
                    ) {
                        validIndices.forEach { idx ->
                            val msg = messages[idx]
                            val checked = idx in selectedIndices
                            Row(
                                modifier = Modifier
                                    .fillMaxWidth()
                                    .clip(RoundedCornerShape(8.dp))
                                    .clickable {
                                        userSelection = if (checked) {
                                            selectedIndices - idx
                                        } else {
                                            selectedIndices + idx
                                        }
                                    }
                                    .padding(vertical = 2.dp),
                                verticalAlignment = Alignment.CenterVertically,
                            ) {
                                Checkbox(
                                    checked = checked,
                                    onCheckedChange = { isChecked ->
                                        userSelection = if (isChecked) {
                                            selectedIndices + idx
                                        } else {
                                            selectedIndices - idx
                                        }
                                    },
                                )
                                Text(
                                    text = if (msg.role == "user") "你" else "Ethan",
                                    style = MaterialTheme.typography.labelSmall,
                                    fontWeight = FontWeight.Bold,
                                    color = if (msg.role == "user") Color(0xFF0969DA) else MaterialTheme.colorScheme.onSurface,
                                    modifier = Modifier.width(44.dp),
                                )
                                Text(
                                    text = snippetText(editedContents[idx] ?: msg.content),
                                    style = MaterialTheme.typography.bodySmall,
                                    maxLines = 1,
                                    overflow = TextOverflow.Ellipsis,
                                    modifier = Modifier.weight(1f),
                                )
                            }
                        }
                    }
                }
            }

            // 选项栏
            Row(
                modifier = Modifier
                    .fillMaxWidth()
                    .horizontalScroll(rememberScrollState())
                    .padding(horizontal = 12.dp, vertical = 6.dp),
                horizontalArrangement = Arrangement.spacedBy(8.dp),
                verticalAlignment = Alignment.CenterVertically,
            ) {
                FilterChip(
                    selected = includeMeta,
                    enabled = !cardsOnly,
                    onClick = { includeMeta = !includeMeta },
                    label = { Text("角色与时间") },
                )
                FilterChip(
                    selected = includeStats,
                    enabled = !cardsOnly,
                    onClick = { includeStats = !includeStats },
                    label = { Text("统计信息") },
                )
                if (hasCards) {
                    FilterChip(
                        selected = includeCards,
                        enabled = !cardsOnly,
                        onClick = { includeCards = !includeCards },
                        label = { Text("附件卡片") },
                    )
                    FilterChip(
                        selected = cardsOnly,
                        onClick = {
                            val next = !cardsOnly
                            cardsOnly = next
                            if (next) editingIndex = null
                        },
                        label = { Text("仅导出卡片") },
                    )
                }
                ShareWidthPreset.entries.forEach { preset ->
                    FilterChip(
                        selected = widthPreset == preset,
                        onClick = { widthPreset = preset },
                        label = { Text(preset.label) },
                    )
                }
            }

            // 预览区域
            Box(
                modifier = Modifier
                    .weight(1f)
                    .fillMaxWidth()
                    .background(Color(0xFFF3F4F6))
                    .verticalScroll(rememberScrollState())
                    .padding(16.dp),
                contentAlignment = Alignment.TopCenter,
            ) {
                if (selectedMessages.isEmpty()) {
                    Text(
                        "请至少选择一条消息",
                        style = MaterialTheme.typography.bodyMedium,
                        color = Color(0xFF6B7280),
                        modifier = Modifier.padding(top = 48.dp),
                    )
                } else {
                    MaterialTheme(colorScheme = ShareCardLightScheme) {
                    Column(
                        modifier = Modifier
                            .fillMaxWidth()
                            .clip(RoundedCornerShape(14.dp))
                            .background(Color.White)
                            .border(1.dp, Color(0xFFE5E7EB), RoundedCornerShape(14.dp))
                            .padding(
                                horizontal = when (widthPreset) {
                                    ShareWidthPreset.COMPACT -> 16.dp
                                    ShareWidthPreset.STANDARD -> 20.dp
                                    ShareWidthPreset.WIDE -> 24.dp
                                },
                                vertical = 20.dp,
                            ),
                    ) {
                        selectedMessages.forEachIndexed { listPos, (idx, msg) ->
                            val displayContent = editedContents[idx] ?: msg.content
                            val isEditing = editingIndex == idx

                            Column(modifier = Modifier.fillMaxWidth()) {
                                if (includeMeta || !cardsOnly) {
                                    Row(
                                        modifier = Modifier.fillMaxWidth(),
                                        verticalAlignment = Alignment.CenterVertically,
                                    ) {
                                        if (includeMeta) {
                                            val isUser = msg.role == "user"
                                            Box(
                                                modifier = Modifier
                                                    .clip(RoundedCornerShape(6.dp))
                                                    .background(if (isUser) Color(0xFFDDF4FF) else Color(0xFFEAEEF2))
                                                    .padding(horizontal = 8.dp, vertical = 2.dp),
                                            ) {
                                                Text(
                                                    text = if (isUser) "你" else "Ethan",
                                                    fontSize = 11.sp,
                                                    fontWeight = FontWeight.SemiBold,
                                                    color = if (isUser) Color(0xFF0969DA) else Color(0xFF1F2328),
                                                )
                                            }
                                            val timeStr = formatShareTime(msg.createdAt)
                                            if (timeStr.isNotEmpty()) {
                                                Spacer(Modifier.width(8.dp))
                                                Text(
                                                    text = timeStr,
                                                    fontSize = 11.sp,
                                                    color = Color(0xFF8B949E),
                                                )
                                            }
                                        }
                                        Spacer(Modifier.weight(1f))
                                        if (!cardsOnly) {
                                            IconButton(
                                                onClick = { editingIndex = if (isEditing) null else idx },
                                                modifier = Modifier.size(28.dp),
                                            ) {
                                                Icon(
                                                    if (isEditing) Icons.Default.Check else Icons.Default.Edit,
                                                    contentDescription = if (isEditing) "完成编辑" else "编辑内容",
                                                    tint = Color(0xFF6B7280),
                                                    modifier = Modifier.size(15.dp),
                                                )
                                            }
                                        }
                                    }
                                    Spacer(Modifier.height(6.dp))
                                }

                                if (!cardsOnly) {
                                    if (isEditing) {
                                        OutlinedTextField(
                                            value = displayContent,
                                            onValueChange = { editedContents[idx] = it },
                                            modifier = Modifier.fillMaxWidth(),
                                            textStyle = MaterialTheme.typography.bodyMedium,
                                        )
                                    } else if (displayContent.isNotBlank()) {
                                        if (msg.role == "user") {
                                            Text(
                                                text = displayContent,
                                                fontSize = 14.sp,
                                                lineHeight = 22.sp,
                                                color = Color(0xFF1F2328),
                                            )
                                        } else {
                                            SimpleMarkdown(
                                                text = displayContent,
                                                textColor = Color(0xFF1F2328),
                                                linkColor = Color(0xFF0969DA),
                                                relaxedLeading = true,
                                                modifier = Modifier.fillMaxWidth(),
                                            )
                                        }
                                    }
                                }

                                if (includeCards && msg.cards.isNotEmpty()) {
                                    Spacer(Modifier.height(8.dp))
                                    msg.cards.forEach { card ->
                                        Row(
                                            modifier = Modifier
                                                .fillMaxWidth()
                                                .padding(vertical = 2.dp)
                                                .clip(RoundedCornerShape(8.dp))
                                                .background(Color(0xFFF6F8FA))
                                                .border(1.dp, Color(0xFFE5E7EB), RoundedCornerShape(8.dp))
                                                .padding(horizontal = 10.dp, vertical = 8.dp),
                                            verticalAlignment = Alignment.CenterVertically,
                                        ) {
                                            Text(
                                                text = card.title?.takeIf { it.isNotBlank() } ?: card.filename.ifBlank { card.path.ifBlank { "附件" } },
                                                fontSize = 12.sp,
                                                fontWeight = FontWeight.Medium,
                                                color = Color(0xFF1F2328),
                                            )
                                        }
                                    }
                                }

                                if (includeStats && msg.role == "assistant" && !cardsOnly) {
                                    val statChips = buildList {
                                        // UiMessage 没有模型字段；不要从仅含 token 计数的 Usage 推断模型。
                                        val totalTokens = (msg.usage?.input ?: 0) + (msg.usage?.output ?: 0)
                                        if (totalTokens > 0) add("$totalTokens tokens")
                                        msg.ttfbMs?.let { add("首字 ${formatShareDuration(it)}") }
                                        msg.totalDurationMs?.let { add("总计 ${formatShareDuration(it)}") }
                                    }
                                    if (statChips.isNotEmpty()) {
                                        Spacer(Modifier.height(8.dp))
                                        Row(
                                            modifier = Modifier.horizontalScroll(rememberScrollState()),
                                            horizontalArrangement = Arrangement.spacedBy(6.dp),
                                        ) {
                                            statChips.forEach { chip ->
                                                Box(
                                                    modifier = Modifier
                                                        .clip(RoundedCornerShape(4.dp))
                                                        .background(Color(0xFFF1F3F5))
                                                        .padding(horizontal = 6.dp, vertical = 2.dp),
                                                ) {
                                                    Text(
                                                        text = chip,
                                                        fontSize = 10.sp,
                                                        color = Color(0xFF57606A),
                                                    )
                                                }
                                            }
                                        }
                                    }
                                }
                            }

                            if (listPos < selectedMessages.lastIndex) {
                                HorizontalDivider(
                                    modifier = Modifier.padding(vertical = 14.dp),
                                    color = Color(0xFFEAEEF2),
                                )
                            }
                        }

                        Spacer(Modifier.height(16.dp))
                        HorizontalDivider(color = Color(0xFFEAEEF2))
                        Spacer(Modifier.height(12.dp))
                        Row(
                            modifier = Modifier.fillMaxWidth(),
                            horizontalArrangement = Arrangement.SpaceBetween,
                            verticalAlignment = Alignment.CenterVertically,
                        ) {
                            Text(
                                text = "Ethan",
                                fontSize = 15.sp,
                                fontWeight = FontWeight.Bold,
                                color = Color(0xFF1F2328),
                            )
                            Text(
                                text = SimpleDateFormat("yyyy-MM-dd HH:mm", Locale.getDefault()).format(Date()),
                                fontSize = 11.sp,
                                color = Color(0xFF8B949E),
                            )
                        }
                    }
                    }
                }
            }

            // 底部操作栏
            HorizontalDivider()
            Row(
                modifier = Modifier
                    .fillMaxWidth()
                    .padding(horizontal = 16.dp, vertical = 10.dp),
                horizontalArrangement = Arrangement.spacedBy(12.dp),
            ) {
                OutlinedButton(
                    onClick = {
                        if (selectedMessages.isEmpty() || exporting) return@OutlinedButton
                        exporting = true
                        scope.launch {
                            val ok = withContext(Dispatchers.IO) {
                                try {
                                    val bmp = renderMarkdownShareBitmap(
                                        messages = selectedMessages.map { (idx, m) ->
                                            m.copy(content = editedContents[idx] ?: m.content)
                                        },
                                        widthPx = widthPreset.pxWidth,
                                        includeMeta = includeMeta,
                                        includeStats = includeStats,
                                        includeCards = includeCards,
                                        cardsOnly = cardsOnly,
                                    )
                                    try {
                                        saveBitmapToGallery(context, bmp)
                                    } finally {
                                        bmp.recycle()
                                    }
                                } catch (_: OutOfMemoryError) {
                                    false
                                } catch (_: IllegalArgumentException) {
                                    false
                                }
                            }
                            exporting = false
                            Toast.makeText(
                                context,
                                if (ok) "已保存到相册 Pictures/Ethan" else "保存失败，请重试",
                                Toast.LENGTH_SHORT,
                            ).show()
                        }
                    },
                    enabled = selectedMessages.isNotEmpty() && !exporting,
                    modifier = Modifier.weight(1f),
                ) {
                    Icon(Icons.Default.Download, contentDescription = null, modifier = Modifier.size(18.dp))
                    Spacer(Modifier.width(6.dp))
                    Text("保存图片")
                }

                Button(
                    onClick = {
                        if (selectedMessages.isEmpty() || exporting) return@Button
                        exporting = true
                        scope.launch {
                            val file = withContext(Dispatchers.IO) {
                                try {
                                    val bmp = renderMarkdownShareBitmap(
                                        messages = selectedMessages.map { (idx, m) ->
                                            m.copy(content = editedContents[idx] ?: m.content)
                                        },
                                        widthPx = widthPreset.pxWidth,
                                        includeMeta = includeMeta,
                                        includeStats = includeStats,
                                        includeCards = includeCards,
                                        cardsOnly = cardsOnly,
                                    )
                                    try {
                                        saveBitmapToCache(context, bmp)
                                    } finally {
                                        bmp.recycle()
                                    }
                                } catch (_: OutOfMemoryError) {
                                    null
                                } catch (_: IllegalArgumentException) {
                                    null
                                }
                            }
                            exporting = false
                            if (file != null) {
                                val uri = FileProvider.getUriForFile(
                                    context,
                                    "${context.packageName}.fileprovider",
                                    file,
                                )
                                val intent = Intent(Intent.ACTION_SEND).apply {
                                    type = "image/png"
                                    putExtra(Intent.EXTRA_STREAM, uri)
                                    addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION)
                                }
                                context.startActivity(Intent.createChooser(intent, "分享对话长图"))
                            } else {
                                Toast.makeText(context, "生成分享图片失败", Toast.LENGTH_SHORT).show()
                            }
                        }
                    },
                    enabled = selectedMessages.isNotEmpty() && !exporting,
                    modifier = Modifier.weight(1f),
                ) {
                    if (exporting) {
                        CircularProgressIndicator(
                            modifier = Modifier.size(16.dp),
                            strokeWidth = 2.dp,
                            color = MaterialTheme.colorScheme.onPrimary,
                        )
                    } else {
                        Icon(Icons.Default.Share, contentDescription = null, modifier = Modifier.size(18.dp))
                    }
                    Spacer(Modifier.width(6.dp))
                    Text("分享图片")
                }
            }
        }
    }
}

private fun saveBitmapToCache(context: Context, bitmap: Bitmap): File? {
    return try {
        val dir = File(context.cacheDir, "share").apply { mkdirs() }
        val file = File(dir, "ethan-share-${System.currentTimeMillis()}.png")
        FileOutputStream(file).use { out ->
            bitmap.compress(Bitmap.CompressFormat.PNG, 100, out)
        }
        file
    } catch (_: Exception) {
        null
    }
}

private fun saveBitmapToGallery(context: Context, bitmap: Bitmap): Boolean {
    return try {
        val filename = "ethan-share-${System.currentTimeMillis()}.png"
        val values = ContentValues().apply {
            put(MediaStore.Images.Media.DISPLAY_NAME, filename)
            put(MediaStore.Images.Media.MIME_TYPE, "image/png")
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q) {
                put(MediaStore.Images.Media.RELATIVE_PATH, "${Environment.DIRECTORY_PICTURES}/Ethan")
                put(MediaStore.Images.Media.IS_PENDING, 1)
            }
        }
        val resolver = context.contentResolver
        val uri = resolver.insert(MediaStore.Images.Media.EXTERNAL_CONTENT_URI, values) ?: return false
        resolver.openOutputStream(uri)?.use { out ->
            bitmap.compress(Bitmap.CompressFormat.PNG, 100, out)
        } ?: return false
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q) {
            values.clear()
            values.put(MediaStore.Images.Media.IS_PENDING, 0)
            resolver.update(uri, values, null, null)
        }
        true
    } catch (_: Exception) {
        false
    }
}
