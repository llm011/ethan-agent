package com.ethan.agent.ui.components

import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.clickable
import androidx.compose.foundation.horizontalScroll
import androidx.compose.foundation.interaction.MutableInteractionSource
import androidx.compose.foundation.BorderStroke
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.RowScope
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.statusBarsPadding
import androidx.compose.foundation.layout.width

import androidx.compose.foundation.gestures.detectTapGestures
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.verticalScroll
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.automirrored.filled.ArrowBack
import androidx.compose.material.icons.filled.ContentCopy
import androidx.compose.material.icons.filled.ExpandMore
import androidx.compose.material3.Button
import androidx.compose.material3.Card
import androidx.compose.material3.CardDefaults
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.CircularProgressIndicator
import androidx.compose.material3.HorizontalDivider
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.SnackbarHost
import androidx.compose.material3.SnackbarHostState
import androidx.compose.material3.Surface
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.foundation.layout.heightIn
import androidx.compose.animation.core.FastOutSlowInEasing
import androidx.compose.animation.core.RepeatMode
import androidx.compose.animation.core.StartOffset
import androidx.compose.animation.core.animateFloat
import androidx.compose.animation.core.infiniteRepeatable
import androidx.compose.animation.core.rememberInfiniteTransition
import androidx.compose.animation.core.tween
import androidx.compose.animation.animateContentSize
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.key
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.draw.alpha
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.platform.LocalClipboardManager
import androidx.compose.ui.text.AnnotatedString
import androidx.compose.ui.Modifier
import androidx.compose.ui.input.pointer.pointerInput
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.Dp
import androidx.compose.ui.unit.dp
import com.ethan.agent.core.model.ToolStep
import com.ethan.agent.core.model.formatToolEndedAt

@Composable
fun LoadingBox(modifier: Modifier = Modifier) {
    Box(modifier.fillMaxSize(), contentAlignment = Alignment.Center) {
        CircularProgressIndicator()
    }
}

/**
 * 「正在生成」的三点跳动指示器（对齐 Web `message-bubble.tsx` 的 animate-bounce 三点）。
 *
 * 为什么不是 [CircularProgressIndicator]：转圈表达的是「这个控件在忙」，放在聊天气泡里
 * 更像加载失败；三个错峰呼吸的点才读作「对方正在打字」。两处都保留：首次等待用转圈 +
 * 文案，气泡里的持续态用这个。
 *
 * 颜色由调用方传入 —— 组件不应该假设背景，否则深色气泡上的点会看不见。
 * 三个点共享一个 `rememberInfiniteTransition`，只错开启动相位（`StartOffset`），
 * 比开三个独立动画更好预测，也不会因为各自漂移而看起来乱。
 */
@Composable
fun TypingDots(
    color: Color,
    modifier: Modifier = Modifier,
    dotSize: Dp = 4.dp,
    gap: Dp = 3.dp,
) {
    val transition = rememberInfiniteTransition(label = "typing-dots")
    Row(
        modifier = modifier,
        horizontalArrangement = Arrangement.spacedBy(gap),
        verticalAlignment = Alignment.CenterVertically,
    ) {
        repeat(3) { index ->
            val alpha by transition.animateFloat(
                // 0.25 是「熄灭」的下限而不是 0：完全不透明的消失会让气泡看起来像空了。
                initialValue = 0.25f,
                targetValue = 1f,
                animationSpec = infiniteRepeatable(
                    animation = tween(durationMillis = 450, easing = FastOutSlowInEasing),
                    repeatMode = RepeatMode.Reverse,
                    initialStartOffset = StartOffset(index * 150),
                ),
                label = "typing-dot-$index",
            )
            Box(
                modifier = Modifier
                    .size(dotSize)
                    .alpha(alpha)
                    .clip(CircleShape)
                    .background(color),
            )
        }
    }
}

@Composable
fun ErrorSnackbar(
    error: String?,
    onDismiss: () -> Unit,
    snackbarHostState: SnackbarHostState,
) {
    LaunchedEffect(error) {
        if (error != null) {
            snackbarHostState.showSnackbar(error)
            onDismiss()
        }
    }
}

@Composable
fun SnackbarContainer(snackbarHostState: SnackbarHostState) {
    SnackbarHost(hostState = snackbarHostState)
}

/**
 * 通用顶栏：标题居中，左侧返回按钮，右侧可选操作按钮。
 *
 * 采用 Gmail 的 edge-to-edge 做法（见 PRD 1.2 C）：
 * - 背景色**铺到状态栏底下**（顶栏是一条通栏色带，不是浮在内容上方的小条）
 * - 内容靠 `statusBarsPadding()` 下移到状态栏之下 —— 注意这让开的是**内容**，
 *   不是顶栏本身；顶栏容器仍然覆盖状态栏区域，所以不会出现「独立色带」。
 * - 行高 52dp（比 M3 默认 64dp 紧凑，但仍 ≥48dp 触控标准）
 *
 * 底色用 `surface`（与页面内容同色，切主题时自动跟随），
 * 不额外加分隔线 —— 靠色阶与留白区分，避免满屏发丝线。
 */
@Composable
fun EthanTopBar(
    title: String,
    subtitle: String? = null,
    onBack: (() -> Unit)? = null,
    actions: @Composable RowScope.() -> Unit = {},
) {
    Surface(
        modifier = Modifier.fillMaxWidth(),
        color = MaterialTheme.colorScheme.surface,
    ) {
        Box(
            modifier = Modifier
                .fillMaxWidth()
                .statusBarsPadding()
                .height(52.dp)
                .padding(horizontal = 4.dp),
        ) {
            // 左侧返回
            if (onBack != null) {
                IconButton(
                    onClick = onBack,
                    modifier = Modifier.align(Alignment.CenterStart),
                ) {
                    Icon(
                        Icons.AutoMirrored.Filled.ArrowBack,
                        contentDescription = "返回",
                        tint = MaterialTheme.colorScheme.onSurface,
                    )
                }
            }
            // 中间标题
            Column(
                modifier = Modifier.align(Alignment.Center),
                horizontalAlignment = Alignment.CenterHorizontally,
            ) {
                Text(
                    text = title,
                    style = MaterialTheme.typography.titleMedium.copy(fontWeight = FontWeight.SemiBold),
                    color = MaterialTheme.colorScheme.onSurface,
                    maxLines = 1,
                    overflow = TextOverflow.Ellipsis,
                )
                if (subtitle != null) {
                    Text(
                        text = subtitle,
                        style = MaterialTheme.typography.labelSmall,
                        color = MaterialTheme.colorScheme.onSurfaceVariant,
                        maxLines = 1,
                        overflow = TextOverflow.Ellipsis,
                    )
                }
            }
            // 右侧操作按钮
            Row(
                modifier = Modifier.align(Alignment.CenterEnd),
                content = actions,
            )
        }
    }
}

/**
 * 通用可横滑 Tab 栏（下划线指示器风格）：
 * - 单行不换行，文字超长省略
 * - 超出屏宽时可手势横向滚动
 * - 选中项有底部圆角指示条
 * - 支持可选副标题（双行模式）
 * - 可选「双击 tab」回调（见 [onTabDoubleTap]）
 *
 * @param onTabDoubleTap 双击某个 tab 时触发（记忆页用它回到列表顶部）。
 *   为 null 时**完全走原来的 clickable** —— 不会引入双击等待的 ~300ms 延迟，
 *   所以 Schedule/Settings 这些不传的调用方行为零变化。
 *   传入后单击切换要等双击窗口过去才生效（与 Web 端的 300ms 口径一致）。
 */
@Composable
fun <T> EthanScrollableTabBar(
    tabs: List<T>,
    selectedTab: T,
    onTabSelected: (T) -> Unit,
    labelOf: (T) -> String,
    modifier: Modifier = Modifier,
    subtitleOf: ((T) -> String)? = null,
    horizontalPadding: androidx.compose.ui.unit.Dp = 12.dp,
    /** 右侧常驻操作（如「事实」tab 收起搜索框后露出的放大镜）。tab 多时会被挤出去滚走。 */
    action: (@Composable () -> Unit)? = null,
    onTabDoubleTap: ((T) -> Unit)? = null,
) {
    val scrollState = rememberScrollState()
    Row(
        modifier = modifier.fillMaxWidth(),
        verticalAlignment = Alignment.CenterVertically,
    ) {
        Row(
            modifier = Modifier
                .weight(1f)
                .horizontalScroll(scrollState)
                .padding(horizontal = horizontalPadding),
            horizontalArrangement = Arrangement.spacedBy(0.dp),
        ) {
            tabs.forEach { tab ->
                val selected = tab == selectedTab
                val hasSubtitle = subtitleOf != null
                // 只有需要双击语义时才走 detectTapGestures：它会为了等第二次点击
                // 把单击推迟 ~300ms，不能强加给不需要的页面（Schedule/Settings）。
                val tapModifier = if (onTabDoubleTap != null) {
                    Modifier.pointerInput(tab) {
                        detectTapGestures(
                            onTap = { onTabSelected(tab) },
                            // 双击：先切过去再回顶，避免「单击切换 + 双击切换两次」
                            onDoubleTap = {
                                onTabSelected(tab)
                                onTabDoubleTap(tab)
                            },
                        )
                    }
                } else {
                    Modifier.clickable(
                        indication = null,
                        interactionSource = remember { MutableInteractionSource() },
                    ) { onTabSelected(tab) }
                }
                Column(
                    horizontalAlignment = Alignment.CenterHorizontally,
                    modifier = tapModifier
                        .padding(
                            horizontal = if (hasSubtitle) 16.dp else 12.dp,
                            vertical = if (hasSubtitle) 10.dp else 8.dp,
                        ),
                ) {
                    Text(
                        text = labelOf(tab),
                        style = MaterialTheme.typography.bodyMedium.copy(
                            fontWeight = if (selected) FontWeight.Bold else FontWeight.Normal,
                        ),
                        color = if (selected) MaterialTheme.colorScheme.primary
                            else MaterialTheme.colorScheme.onSurfaceVariant,
                        maxLines = 1,
                        overflow = TextOverflow.Ellipsis,
                    )
                    if (hasSubtitle) {
                        Text(
                            text = subtitleOf!!(tab),
                            style = MaterialTheme.typography.labelSmall,
                            color = if (selected) MaterialTheme.colorScheme.primary.copy(alpha = 0.8f)
                                else MaterialTheme.colorScheme.onSurfaceVariant.copy(alpha = 0.6f),
                            maxLines = 1,
                            overflow = TextOverflow.Ellipsis,
                        )
                        Spacer(Modifier.height(6.dp))
                    } else {
                        Spacer(Modifier.height(4.dp))
                    }
                    Surface(
                        modifier = Modifier.size(
                            width = if (hasSubtitle) 32.dp else 24.dp,
                            height = 3.dp,
                        ),
                        shape = RoundedCornerShape(2.dp),
                        color = if (selected) MaterialTheme.colorScheme.primary else Color.Transparent,
                    ) {}
                }
            }
        }
        action?.invoke()
    }
}

@Composable
fun ToolTimeline(steps: List<ToolStep>, modifier: Modifier = Modifier, isStreaming: Boolean = false) {
    if (steps.isEmpty()) return

    // 防御：非 streaming 消息中残留的 running/start 步骤视为 cancelled
    // （中止/断流时后端已尽量标记，这里兜底避免 spinner 永久残留）
    val effectiveSteps = if (isStreaming) {
        steps
    } else {
        remember(steps) { steps.map { it.asTerminal() } }
    }

    val totalDuration = effectiveSteps.mapNotNull { it.durationMs }.sum()
    val hasAnyError = effectiveSteps.any { it.state == "error" }
    val hasAnyCancelled = effectiveSteps.any { it.state == "cancelled" }
    val allDone = effectiveSteps.all { it.state != "running" && it.state != "start" }

    // 流式生成中默认展开以便实时查看进度；历史消息或回复完成后默认收起，
    // 避免多步工具日志在对话流里占满屏幕。
    // 这里只跟踪 isStreaming（整个回复周期是否结束），不跟踪 allDone ——
    // 多轮工具调用时 allDone 会在步骤间隙反复翻转导致闪跳，而 isStreaming 只在
    // 整轮回复真正结束时才从 true 变成 false。
    var expanded by remember { mutableStateOf(isStreaming) }
    var prevStreaming by remember { mutableStateOf(isStreaming) }
    LaunchedEffect(isStreaming) {
        if (prevStreaming != isStreaming) {
            prevStreaming = isStreaming
            expanded = isStreaming
        }
    }

    // 整体带边框的日志卡片
    Surface(
        modifier = modifier.fillMaxWidth(),
        shape = MaterialTheme.shapes.small,
        color = MaterialTheme.colorScheme.surfaceVariant.copy(alpha = 0.5f),
        border = androidx.compose.foundation.BorderStroke(1.dp, MaterialTheme.colorScheme.outlineVariant.copy(alpha = 0.5f)),
    ) {
        Column(modifier = Modifier.padding(horizontal = 10.dp, vertical = 8.dp)) {
            // 顶部汇总标题栏（可折叠整个块）
            Row(
                modifier = Modifier
                    .fillMaxWidth()
                    .clickable { expanded = !expanded },
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.spacedBy(4.dp),
            ) {
                Text(
                    if (expanded) "▼" else "▶",
                    style = MaterialTheme.typography.bodySmall,
                    color = MaterialTheme.colorScheme.onSurfaceVariant,
                )
                Text(
                    if (allDone) {
                        when {
                            hasAnyError -> "执行完成（有错误）"
                            hasAnyCancelled -> "已中止（部分步骤取消）"
                            else -> "执行完成"
                        }
                    } else {
                        "正在执行自动化操作"
                    },
                    style = MaterialTheme.typography.bodyMedium.copy(fontWeight = FontWeight.Medium),
                )
                Text(
                    "[${effectiveSteps.size}步]",
                    style = MaterialTheme.typography.bodySmall,
                    color = MaterialTheme.colorScheme.onSurfaceVariant,
                )
                if (totalDuration > 0) {
                    Text(
                        "[耗时 ${"%.1f".format(totalDuration / 1000.0)}s]",
                        style = MaterialTheme.typography.bodySmall,
                        color = MaterialTheme.colorScheme.onSurfaceVariant,
                    )
                }
                Spacer(Modifier.weight(1f))
                if (!allDone) {
                    CircularProgressIndicator(
                        modifier = Modifier.size(14.dp),
                        strokeWidth = 2.dp,
                    )
                }
            }

            // animateContentSize：折叠/展开只跟约束走，不碰 LazyColumn 的滚动位置
            // （与 ChatScreen 的长消息折叠同一做法）。折叠是用户手动触发的偶发操作，
            // 不需要动画期间的高度突变感。
            Column(modifier = Modifier.animateContentSize()) {
                if (expanded) {
                    Spacer(Modifier.height(4.dp))
                    Column(verticalArrangement = Arrangement.spacedBy(1.dp)) {
                        // key 用 tool_call_id（唯一）：每个 SSE 事件都会用 .toList() 重建
                        // 一个新 List，没有 key 时 slot 身份漂移会让 ToolStepRow 里
                        // remember 的 subExpanded 被重置，展开中的子步骤会被弹回去。
                        effectiveSteps.forEachIndexed { index, step ->
                            key(step.id ?: "step-$index") {
                                ToolStepRow(step, indent = 0)
                            }
                        }
                        TextButton(
                            onClick = { expanded = false },
                            modifier = Modifier.fillMaxWidth(),
                        ) {
                            Text("收起 ↑")
                        }
                    }
                }
            }
        }
    }
}

/** 非终态（running/start）视为 cancelled：用于非 streaming 消息的防御性渲染。 */
private fun ToolStep.asTerminal(): ToolStep {
    val newState = if (state == "running" || state == "start") "cancelled" else state
    val newSubs = subSteps?.map { sub ->
        if (sub.state == "running" || sub.state == "start") sub.copy(state = "cancelled") else sub
    }
    return if (newState != state || newSubs !== subSteps) copy(state = newState, subSteps = newSubs) else this
}

/** 对齐 web formatDuration：<1000ms 显示 "Nms"，否则显示一位小数秒（如 1.2s）。 */
private fun formatMs(ms: Long): String =
    if (ms < 1000) "${ms}ms" else String.format("%.1fs", ms / 1000.0)

@Composable
private fun ToolStepRow(step: ToolStep, indent: Int) {
    val isDone = step.state == "done" || step.state == "completed"
    val isError = step.state == "error"
    val isCancelled = step.state == "cancelled"
    val isRunning = step.state == "running"
    val isInFlight = isRunning || step.state == "start"
    val endedAt = remember(step.endedAt, isInFlight) {
        if (isInFlight) null else formatToolEndedAt(step.endedAt)
    }
    val statusColor = when {
        isError -> StatusError
        isDone -> StatusSuccess
        isCancelled -> MaterialTheme.colorScheme.onSurfaceVariant.copy(alpha = 0.6f)
        else -> MaterialTheme.colorScheme.onSurfaceVariant
    }
    val statusMark = when {
        isDone -> "✓"
        isError -> "✗"
        isRunning -> "⟳"
        isCancelled -> "⊘"
        else -> "○"
    }
    val hasSubSteps = !step.subSteps.isNullOrEmpty()
    var subExpanded by remember { mutableStateOf(true) }

    Column(modifier = Modifier.fillMaxWidth()) {
        // 点击行展开执行详情（对齐 Web detailOpen）：完整参数全文 + 思考 + 结果详情。
        // 运行中也允许展开——args 从 start 起就有，此时点开是为了看完整命令。
        val hasDetailContent = !step.thought.isNullOrBlank() || !step.resultDetail.isNullOrBlank() || endedAt != null
        val expandable = step.args.isNotBlank() || (!isRunning && hasDetailContent)
        var detailOpen by remember { mutableStateOf(false) }
        val toggleDetail: () -> Unit = { detailOpen = !detailOpen }

        // 步骤主行：[✓ tool_name] 耗时 ✓
        Row(
            modifier = Modifier
                .fillMaxWidth()
                .padding(start = (indent * 12).dp)
                .then(if (expandable) Modifier.clickable(onClick = toggleDetail) else Modifier),
            verticalAlignment = Alignment.CenterVertically,
        ) {
            // 子步骤折叠标记（仅当有subSteps时显示）
            if (hasSubSteps) {
                Text(
                    if (subExpanded) "▼" else "▶",
                    style = MaterialTheme.typography.bodySmall,
                    color = MaterialTheme.colorScheme.onSurfaceVariant,
                    modifier = Modifier
                        .clickable { subExpanded = !subExpanded }
                        .padding(end = 2.dp),
                )
            }

            // [✓ tool_name] 状态标记 + 工具名
            // weight(1f) 独占剩余宽度：工具名（多在 13~20 字符）基本能展示全，
            // 耗时和状态图标靠右对齐；原来 name/spacer 各 weight(1f) 只给名字一半宽度，
            // skill_run 这类名字都被截成 skill_r…
            Text(
                "[$statusMark ${step.tool}]",
                style = MaterialTheme.typography.bodySmall.copy(
                    fontFamily = FontFamily.Monospace,
                ),
                color = statusColor,
                maxLines = 1,
                overflow = TextOverflow.Ellipsis,
                modifier = Modifier.weight(1f),
            )

            // 双耗时 + 完成时刻：✨模型生成耗时（start 即有）+ 🕐工具执行耗时（done 后显示）+ 完成时刻（done 后显示）
            Row(horizontalArrangement = Arrangement.spacedBy(4.dp), verticalAlignment = Alignment.CenterVertically) {
                val genMs = step.genMs
                if (genMs != null) {
                    Text(
                        "✨${formatMs(genMs)}",
                        style = MaterialTheme.typography.bodySmall,
                        fontFamily = FontFamily.Monospace,
                        color = MaterialTheme.colorScheme.onSurfaceVariant.copy(alpha = 0.7f),
                    )
                }
                val durationMs = step.durationMs
                if (durationMs != null && !isInFlight) {
                    Text(
                        "🕐${formatMs(durationMs)}",
                        style = MaterialTheme.typography.bodySmall,
                        fontFamily = FontFamily.Monospace,
                        color = MaterialTheme.colorScheme.onSurfaceVariant.copy(alpha = 0.7f),
                    )
                }
                if (endedAt != null) {
                    Text(
                        endedAt.label,
                        style = MaterialTheme.typography.bodySmall,
                        fontFamily = FontFamily.Monospace,
                        color = MaterialTheme.colorScheme.onSurfaceVariant.copy(alpha = 0.7f),
                    )
                }
            }
            Spacer(Modifier.width(4.dp))
            // 右侧状态图标
            Text(
                statusMark,
                style = MaterialTheme.typography.bodySmall,
                color = statusColor,
                fontWeight = FontWeight.Bold,
            )
            // 可展开时给个入口提示（对齐 Web 的「详情」按钮）
            if (expandable) {
                Text(
                    if (detailOpen) "收起 ▾" else "详情 ▸",
                    style = MaterialTheme.typography.labelSmall,
                    color = MaterialTheme.colorScheme.onSurfaceVariant.copy(alpha = 0.55f),
                    modifier = Modifier.padding(start = 6.dp),
                )
            }
        }

        // 参数摘要（args第一行，缩进显示；点击同主行，展开看完整参数）
        val argsLine = step.args.lines().firstOrNull { it.isNotBlank() }
        if (!argsLine.isNullOrBlank()) {
            Text(
                argsLine,
                style = MaterialTheme.typography.bodySmall.copy(
                    fontFamily = FontFamily.Monospace,
                ),
                color = MaterialTheme.colorScheme.onSurfaceVariant.copy(alpha = 0.75f),
                maxLines = 1,
                overflow = TextOverflow.Ellipsis,
                modifier = Modifier
                    .fillMaxWidth()
                    .then(if (expandable) Modifier.clickable(onClick = toggleDetail) else Modifier)
                    .padding(start = (indent * 12 + 16).dp),
            )
        }

        // intent 描述（如果有且不是和args重复）
        step.intent?.takeIf { it.isNotBlank() && it != step.args }?.let { intentText ->
            Text(
                intentText,
                style = MaterialTheme.typography.bodySmall,
                color = MaterialTheme.colorScheme.onSurfaceVariant.copy(alpha = 0.6f),
                maxLines = 1,
                overflow = TextOverflow.Ellipsis,
                modifier = Modifier
                    .fillMaxWidth()
                    .padding(start = (indent * 12 + 16).dp),
            )
        }

        // 结果预览（对齐 Web tool-timeline.tsx 与 iOS _ToolTimeline 的 result_preview）。
        // 只在步骤跑完后显示：运行中后端给的就是空串（stream_collector 在 start 时
        // 把 result_preview 置为 ""），此时硬渲染也没内容。补上这一行后，
        // 「运行中一行 / 跑完突然一堆」的信息落差就没了——每一步结束即出结果。
        // 与 Web 一致：只有 running 态不显示（`start` 是 Android 侧的前置态，等同 running）；
        // 详情展开时也不显示（Web 同款行为，展开卡片里已有完整结果）
        step.resultPreview?.takeIf { it.isNotBlank() && !isRunning && step.state != "start" && !detailOpen }?.let { preview ->
            Text(
                preview,
                style = MaterialTheme.typography.bodySmall.copy(
                    fontFamily = FontFamily.Monospace,
                ),
                color = MaterialTheme.colorScheme.onSurfaceVariant.copy(alpha = 0.6f),
                maxLines = 2,
                overflow = TextOverflow.Ellipsis,
                softWrap = true,
                modifier = Modifier
                    .fillMaxWidth()
                    .padding(start = (indent * 12 + 16).dp),
            )
        }

        // 展开的执行详情卡片（对齐 Web detailOpen 卡片）：完整参数 + 思考 + 结果详情
        if (detailOpen && expandable) {
            Column(
                modifier = Modifier
                    .fillMaxWidth()
                    .padding(start = (indent * 12 + 16).dp, top = 4.dp)
                    .clip(RoundedCornerShape(6.dp))
                    .background(MaterialTheme.colorScheme.onSurface.copy(alpha = 0.04f))
                    .padding(horizontal = 8.dp, vertical = 6.dp),
                verticalArrangement = Arrangement.spacedBy(4.dp),
            ) {
                if (endedAt != null) {
                    ToolDetailSection("完成于", endedAt.full)
                }
                if (step.args.isNotBlank()) {
                    ToolDetailSection("参数", step.args)
                }
                step.thought?.takeIf { it.isNotBlank() }?.let {
                    ToolDetailSection("思考", it)
                }
                step.resultDetail?.takeIf { it.isNotBlank() }?.let {
                    ToolDetailSection("结果", it)
                }
                TextButton(
                    onClick = { detailOpen = false },
                    modifier = Modifier.fillMaxWidth(),
                ) {
                    Text("收起 ↑")
                }
            }
        }

        // 子步骤（递归渲染，缩进+前缀>）
        if (hasSubSteps && subExpanded) {
            step.subSteps!!.forEachIndexed { subIndex, sub ->
                // SubToolStep 没有 id 字段，用 tool + 序号做 key
                key("${sub.tool}-$subIndex") {
                    SubToolStepRow(sub, indent = indent + 1)
                }
            }
        }
    }
}

/** 详情卡片里的一个小节：灰色小标签 + 全文（超长限高滚动，避免撑爆气泡）。 */
@Composable
private fun ToolDetailSection(label: String, text: String) {
    Text(
        label,
        style = MaterialTheme.typography.labelSmall,
        color = MaterialTheme.colorScheme.onSurfaceVariant.copy(alpha = 0.55f),
    )
    Text(
        text,
        style = MaterialTheme.typography.bodySmall.copy(
            fontFamily = FontFamily.Monospace,
        ),
        color = MaterialTheme.colorScheme.onSurface.copy(alpha = 0.75f),
        softWrap = true,
        modifier = Modifier
            .heightIn(max = 200.dp)
            .verticalScroll(rememberScrollState()),
    )
}

@Composable
private fun SubToolStepRow(sub: com.ethan.agent.core.model.SubToolStep, indent: Int) {
    val isDone = sub.state == "done" || sub.state == "completed"
    val isError = sub.state == "error"
    val isCancelled = sub.state == "cancelled"
    val statusColor = when {
        isError -> StatusError
        isDone -> StatusSuccess
        isCancelled -> MaterialTheme.colorScheme.onSurfaceVariant.copy(alpha = 0.6f)
        else -> MaterialTheme.colorScheme.onSurfaceVariant
    }
    val statusMark = when {
        isDone -> "✓"
        isError -> "✗"
        isCancelled -> "⊘"
        else -> "○"
    }

    Row(
        modifier = Modifier
            .fillMaxWidth()
            .padding(start = (indent * 12).dp),
        verticalAlignment = Alignment.CenterVertically,
    ) {
        // > 前缀表示子步骤
        Text(
            ">",
            style = MaterialTheme.typography.bodySmall,
            fontFamily = FontFamily.Monospace,
            color = MaterialTheme.colorScheme.onSurfaceVariant.copy(alpha = 0.6f),
        )
        Spacer(Modifier.width(4.dp))
        Text(
            sub.tool,
            style = MaterialTheme.typography.bodySmall.copy(
                fontFamily = FontFamily.Monospace,
            ),
            color = MaterialTheme.colorScheme.onSurface.copy(alpha = 0.85f),
            maxLines = 1,
            overflow = TextOverflow.Ellipsis,
            // 同主步骤：名字独占剩余宽度，耗时/状态靠右
            modifier = Modifier.weight(1f),
        )
        if (sub.durationMs != null) {
            Spacer(Modifier.width(8.dp))
            Text(
                "${sub.durationMs}ms",
                style = MaterialTheme.typography.bodySmall,
                fontFamily = FontFamily.Monospace,
                color = MaterialTheme.colorScheme.onSurfaceVariant.copy(alpha = 0.6f),
            )
        }
        Text(
            statusMark,
            style = MaterialTheme.typography.bodySmall,
            color = statusColor,
            fontWeight = FontWeight.Bold,
        )
    }

    // 子步骤参数
    val subArgsLine = sub.args.lines().firstOrNull { it.isNotBlank() }
    if (!subArgsLine.isNullOrBlank()) {
        Text(
            subArgsLine,
            style = MaterialTheme.typography.bodySmall.copy(
                fontFamily = FontFamily.Monospace,
            ),
            color = MaterialTheme.colorScheme.onSurfaceVariant.copy(alpha = 0.65f),
            maxLines = 1,
            overflow = TextOverflow.Ellipsis,
            modifier = Modifier
                .fillMaxWidth()
                .padding(start = (indent * 12 + 16).dp),
        )
    }

    // 子步骤结果预览（与主步骤同一口径，对齐 Web tool-timeline.tsx:581-585）
    val subRunning = sub.state == "running" || sub.state == "start"
    sub.resultPreview?.takeIf { it.isNotBlank() && !subRunning }?.let { preview ->
        Text(
            preview,
            style = MaterialTheme.typography.bodySmall.copy(
                fontFamily = FontFamily.Monospace,
            ),
            color = MaterialTheme.colorScheme.onSurfaceVariant.copy(alpha = 0.55f),
            maxLines = 2,
            overflow = TextOverflow.Ellipsis,
            softWrap = true,
            modifier = Modifier
                .fillMaxWidth()
                .padding(start = (indent * 12 + 16).dp),
        )
    }
}

@Composable
fun SourceBadge(source: String?) {
    if (source.isNullOrBlank()) return
    val label = when (source) {
        "web" -> "Web"
        "lark" -> "飞书"
        "repl" -> "REPL"
        "heartbeat" -> "心跳"
        else -> source
    }
    Text(label, style = MaterialTheme.typography.labelSmall, color = MaterialTheme.colorScheme.primary)
}

/**
 * 主按钮。
 *
 * 用真正的 M3 [Button]（而不是 Surface + Box 手搓）—— 这样才有涟漪、state layer、
 * disabled 语义和正确的无障碍角色。只覆盖尺寸与圆角。
 */
@Composable
fun EthanPrimaryButton(
    text: String,
    onClick: () -> Unit,
    modifier: Modifier = Modifier,
    enabled: Boolean = true,
) {
    Button(
        onClick = onClick,
        modifier = modifier.heightIn(min = 40.dp),
        enabled = enabled,
        shape = MaterialTheme.shapes.large,
    ) {
        Text(text, style = MaterialTheme.typography.labelLarge)
    }
}

/** 次按钮：M3 [OutlinedButton]，描边用 outline（而非主色淡化），避免满屏彩色线条。 */
@Composable
fun EthanSecondaryButton(
    text: String,
    onClick: () -> Unit,
    modifier: Modifier = Modifier,
    enabled: Boolean = true,
) {
    OutlinedButton(
        onClick = onClick,
        modifier = modifier.heightIn(min = 40.dp),
        enabled = enabled,
        shape = MaterialTheme.shapes.large,
        border = BorderStroke(1.dp, MaterialTheme.colorScheme.outline),
    ) {
        Text(text, style = MaterialTheme.typography.labelLarge)
    }
}
