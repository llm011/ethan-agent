package com.ethan.agent.ui.chat

import android.graphics.Bitmap
import android.graphics.Canvas
import android.graphics.Paint
import android.graphics.RectF
import android.graphics.Typeface
import android.text.Layout
import android.text.SpannableStringBuilder
import android.text.Spanned
import android.text.StaticLayout
import android.text.TextPaint
import android.text.style.BackgroundColorSpan
import android.text.style.ForegroundColorSpan
import android.text.style.StrikethroughSpan
import android.text.style.StyleSpan
import android.text.style.TypefaceSpan
import android.text.style.UnderlineSpan
import com.ethan.agent.shared.UiMessage
import java.text.SimpleDateFormat
import java.util.Date
import java.util.Locale

internal data class ShareMdRun(
    val text: String,
    val bold: Boolean = false,
    val italic: Boolean = false,
    val strike: Boolean = false,
    val code: Boolean = false,
    val isLink: Boolean = false,
)

internal sealed interface ShareMdBlock {
    data class Heading(val level: Int, val runs: List<ShareMdRun>) : ShareMdBlock
    data class Paragraph(val runs: List<ShareMdRun>) : ShareMdBlock
    data class BulletItem(val indent: Int, val runs: List<ShareMdRun>) : ShareMdBlock
    data class OrderedItem(val indent: Int, val number: String, val runs: List<ShareMdRun>) : ShareMdBlock
    data class Blockquote(val lines: List<List<ShareMdRun>>) : ShareMdBlock
    data class CodeBlock(val language: String, val code: String) : ShareMdBlock
    data class Table(
        val headers: List<List<ShareMdRun>>,
        val rows: List<List<List<ShareMdRun>>>,
    ) : ShareMdBlock
    data object HorizontalRule : ShareMdBlock
}

private val ATX_HEADING_RE = Regex("""^\s{0,3}(#{1,6})\s+(.*?)\s*#*\s*$""")
private val HR_RE = Regex("""^\s{0,3}([-*_])(?:\s*\1){2,}\s*$""")
private val BULLET_RE = Regex("""^(\s*)[-*+]\s+(.*)$""")
private val ORDERED_RE = Regex("""^(\s*)(\d+)\.\s+(.*)$""")
private val BLOCKQUOTE_RE = Regex("""^\s{0,3}>\s?(.*)$""")
private val FENCE_OPEN_RE = Regex("""^\s*```([a-zA-Z0-9_+-]*)\s*$""")
private val FENCE_CLOSE_RE = Regex("""^\s*```\s*$""")
private val TABLE_SEP_CELL_RE = Regex(""":?-{1,}:?""")
private val BOLD_INNER_SPACE_RE = Regex("""\*\*[ \t]*((?:[^*\n]|\*(?!\*))+?)[ \t]*\*\*""")

internal const val MAX_SHARE_BITMAP_HEIGHT_PX = 16_384
internal const val MAX_SHARE_BITMAP_PIXELS = 24_000_000L

internal fun capShareBitmapHeight(
    requestedHeight: Int,
    widthPx: Int,
    maxHeightPx: Int = MAX_SHARE_BITMAP_HEIGHT_PX,
    maxPixels: Long = MAX_SHARE_BITMAP_PIXELS,
): Pair<Int, Boolean> {
    val safeWidth = widthPx.coerceAtLeast(1)
    val byPixels = (maxPixels / safeWidth).toInt().coerceAtLeast(400)
    val maxAllowed = minOf(maxHeightPx, byPixels)
    val clamped = requestedHeight.coerceAtLeast(200).coerceAtMost(maxAllowed)
    return clamped to (requestedHeight > maxAllowed)
}

internal fun stripMarkdownForSnippet(text: String, maxLen: Int = 60): String {
    val cleaned = text
        .replace(Regex("""```[\s\S]*?```"""), " [代码] ")
        .replace(Regex("""!\[([^\]]*)]\([^)]+\)"""), "$1")
        .replace(Regex("""\[([^\]]+)]\([^)]+\)"""), "$1")
        .replace(Regex("""`([^`]+)`"""), "$1")
        .replace(Regex("""^\s{0,3}#{1,6}\s+""", RegexOption.MULTILINE), "")
        .replace(Regex("""^\s{0,3}>\s?""", RegexOption.MULTILINE), "")
        .replace(Regex("""\*\*([^\n*]+?)\*\*"""), "$1")
        .replace(Regex("""~~([^\n~]+?)~~"""), "$1")
        .replace(Regex("""(^|[^\p{L}\p{N}_])__([^\n_]+?)__(?=[^\p{L}\p{N}_]|$)"""), "$1$2")
        .replace(Regex("""(^|[^\p{L}\p{N}_])_([^\n_]+?)_(?=[^\p{L}\p{N}_]|$)"""), "$1$2")
        .replace(Regex("""(?<!\*)\*(\S[^\n*]*?\S|\S)\*(?!\*)"""), "$1")
        .replace(Regex("""\s+"""), " ")
        .trim()
    return if (cleaned.length > maxLen) cleaned.take(maxLen) + "…" else cleaned
}

private fun isTableSeparatorLine(line: String): Boolean {
    val trimmed = line.trim()
    if (!trimmed.contains('|')) return false
    val cells = trimmed.removePrefix("|").removeSuffix("|").split("|")
    return cells.isNotEmpty() && cells.all { TABLE_SEP_CELL_RE.matches(it.trim()) }
}

private fun splitTableRow(line: String): List<String> =
    line.trim().removePrefix("|").removeSuffix("|").split("|").map { it.trim() }

internal fun parseShareMarkdownBlocks(markdown: String): List<ShareMdBlock> {
    val lines = markdown.replace("\r\n", "\n").replace("\r", "\n").lines()
    val blocks = mutableListOf<ShareMdBlock>()
    val paraBuffer = mutableListOf<String>()

    fun flushParagraph() {
        if (paraBuffer.isEmpty()) return
        val joined = paraBuffer.joinToString("\n").trim()
        paraBuffer.clear()
        if (joined.isNotEmpty()) {
            blocks += ShareMdBlock.Paragraph(parseShareInlineRuns(joined))
        }
    }

    var i = 0
    while (i < lines.size) {
        val line = lines[i]

        // Fenced code block
        val fenceOpen = FENCE_OPEN_RE.matchEntire(line)
        if (fenceOpen != null) {
            flushParagraph()
            val lang = fenceOpen.groupValues[1].trim()
            val codeLines = mutableListOf<String>()
            i++
            while (i < lines.size && !FENCE_CLOSE_RE.matches(lines[i])) {
                codeLines += lines[i]
                i++
            }
            if (i < lines.size) i++ // skip closing ```
            blocks += ShareMdBlock.CodeBlock(lang, codeLines.joinToString("\n"))
            continue
        }

        // Blank line
        if (line.isBlank()) {
            flushParagraph()
            i++
            continue
        }

        // Table: header + separator + rows
        if (line.trimStart().startsWith("|") && i + 1 < lines.size && isTableSeparatorLine(lines[i + 1])) {
            flushParagraph()
            val headers = splitTableRow(line).map { parseShareInlineRuns(it) }
            i += 2
            val rows = mutableListOf<List<List<ShareMdRun>>>()
            while (i < lines.size && lines[i].trimStart().startsWith("|")) {
                rows += splitTableRow(lines[i]).map { parseShareInlineRuns(it) }
                i++
            }
            blocks += ShareMdBlock.Table(headers, rows)
            continue
        }

        // Heading
        val heading = ATX_HEADING_RE.matchEntire(line)
        if (heading != null) {
            flushParagraph()
            val level = heading.groupValues[1].length
            val content = heading.groupValues[2].trim()
            blocks += ShareMdBlock.Heading(level, parseShareInlineRuns(content))
            i++
            continue
        }

        // Horizontal rule
        if (HR_RE.matches(line)) {
            flushParagraph()
            blocks += ShareMdBlock.HorizontalRule
            i++
            continue
        }

        // Blockquote
        val quote = BLOCKQUOTE_RE.matchEntire(line)
        if (quote != null) {
            flushParagraph()
            val quoteLines = mutableListOf<List<ShareMdRun>>()
            while (i < lines.size) {
                val q = BLOCKQUOTE_RE.matchEntire(lines[i]) ?: break
                quoteLines += parseShareInlineRuns(q.groupValues[1].trim())
                i++
            }
            blocks += ShareMdBlock.Blockquote(quoteLines)
            continue
        }

        // Bullet list
        val bullet = BULLET_RE.matchEntire(line)
        if (bullet != null) {
            flushParagraph()
            val indent = bullet.groupValues[1].length / 2
            blocks += ShareMdBlock.BulletItem(indent, parseShareInlineRuns(bullet.groupValues[2].trim()))
            i++
            continue
        }

        // Ordered list
        val ordered = ORDERED_RE.matchEntire(line)
        if (ordered != null) {
            flushParagraph()
            val indent = ordered.groupValues[1].length / 2
            val num = ordered.groupValues[2]
            blocks += ShareMdBlock.OrderedItem(indent, num, parseShareInlineRuns(ordered.groupValues[3].trim()))
            i++
            continue
        }

        paraBuffer += line
        i++
    }
    flushParagraph()
    return blocks
}

private fun isWordChar(c: Char): Boolean = c.isLetterOrDigit() || c == '_'

internal fun parseShareInlineRuns(rawText: String): List<ShareMdRun> {
    val text = BOLD_INNER_SPACE_RE.replace(rawText) { m ->
        val inner = m.groupValues[1].trim()
        if (inner.isNotEmpty()) "**$inner**" else m.value
    }
    val runs = mutableListOf<ShareMdRun>()
    val plain = StringBuilder()

    fun flushPlain() {
        if (plain.isNotEmpty()) {
            runs += ShareMdRun(plain.toString())
            plain.clear()
        }
    }

    var i = 0
    while (i < text.length) {
        // Inline code: `...`
        if (text[i] == '`') {
            val end = text.indexOf('`', i + 1)
            if (end > i + 1) {
                flushPlain()
                runs += ShareMdRun(text.substring(i + 1, end), code = true)
                i = end + 1
                continue
            }
        }

        // Link: [label](url)
        if (text[i] == '[') {
            val closeBracket = text.indexOf(']', i + 1)
            if (closeBracket > i + 1 && closeBracket + 1 < text.length && text[closeBracket + 1] == '(') {
                val closeParen = text.indexOf(')', closeBracket + 2)
                if (closeParen > closeBracket + 2) {
                    flushPlain()
                    val label = text.substring(i + 1, closeBracket)
                    runs += ShareMdRun(label, isLink = true)
                    i = closeParen + 1
                    continue
                }
            }
        }

        // Bold: **...** or __...__ (word-boundary guarded for __)
        if (i + 1 < text.length && ((text[i] == '*' && text[i + 1] == '*') || (text[i] == '_' && text[i + 1] == '_'))) {
            val delim = text.substring(i, i + 2)
            val boundaryOk = delim != "__" || (i == 0 || !isWordChar(text[i - 1]))
            val end = if (boundaryOk) text.indexOf(delim, i + 2) else -1
            val endBoundaryOk = end > i + 2 && (delim != "__" || (end + 2 >= text.length || !isWordChar(text[end + 2])))
            if (endBoundaryOk) {
                flushPlain()
                runs += ShareMdRun(text.substring(i + 2, end), bold = true)
                i = end + 2
                continue
            }
        }

        // Strikethrough: ~~...~~
        if (i + 1 < text.length && text[i] == '~' && text[i + 1] == '~') {
            val end = text.indexOf("~~", i + 2)
            if (end > i + 2) {
                flushPlain()
                runs += ShareMdRun(text.substring(i + 2, end), strike = true)
                i = end + 2
                continue
            }
        }

        // Italic: *...* or _..._ (CommonMark intraword underscore guard)
        if ((text[i] == '*' || text[i] == '_') && (i + 1 >= text.length || text[i + 1] != text[i])) {
            val ch = text[i]
            val startBoundaryOk = ch != '_' || (i == 0 || !isWordChar(text[i - 1]))
            val end = if (startBoundaryOk) text.indexOf(ch, i + 1) else -1
            val endBoundaryOk = end > i + 1 &&
                text[i + 1] != ' ' &&
                text[end - 1] != ' ' &&
                (ch != '_' || (end + 1 >= text.length || !isWordChar(text[end + 1])))
            if (endBoundaryOk) {
                flushPlain()
                runs += ShareMdRun(text.substring(i + 1, end), italic = true)
                i = end + 1
                continue
            }
        }

        plain.append(text[i])
        i++
    }
    flushPlain()
    return runs
}

private fun buildSpannable(runs: List<ShareMdRun>): CharSequence {
    val sb = SpannableStringBuilder()
    runs.forEach { run ->
        val start = sb.length
        sb.append(run.text)
        val end = sb.length
        if (run.bold) sb.setSpan(StyleSpan(Typeface.BOLD), start, end, Spanned.SPAN_EXCLUSIVE_EXCLUSIVE)
        if (run.italic) sb.setSpan(StyleSpan(Typeface.ITALIC), start, end, Spanned.SPAN_EXCLUSIVE_EXCLUSIVE)
        if (run.strike) sb.setSpan(StrikethroughSpan(), start, end, Spanned.SPAN_EXCLUSIVE_EXCLUSIVE)
        if (run.code) {
            sb.setSpan(TypefaceSpan("monospace"), start, end, Spanned.SPAN_EXCLUSIVE_EXCLUSIVE)
            sb.setSpan(BackgroundColorSpan(android.graphics.Color.parseColor("#EFF1F3")), start, end, Spanned.SPAN_EXCLUSIVE_EXCLUSIVE)
            sb.setSpan(ForegroundColorSpan(android.graphics.Color.parseColor("#1F2328")), start, end, Spanned.SPAN_EXCLUSIVE_EXCLUSIVE)
        }
        if (run.isLink) {
            sb.setSpan(ForegroundColorSpan(android.graphics.Color.parseColor("#0969DA")), start, end, Spanned.SPAN_EXCLUSIVE_EXCLUSIVE)
            sb.setSpan(UnderlineSpan(), start, end, Spanned.SPAN_EXCLUSIVE_EXCLUSIVE)
        }
    }
    return sb
}

private fun makeLayout(text: CharSequence, paint: TextPaint, width: Int, lineSpacingAdd: Float = 8f): StaticLayout =
    StaticLayout.Builder.obtain(text, 0, text.length, paint, width.coerceAtLeast(40))
        .setAlignment(Layout.Alignment.ALIGN_NORMAL)
        .setLineSpacing(lineSpacingAdd, 1f)
        .build()

private interface RenderedElement {
    val height: Int
    fun draw(canvas: Canvas, x: Float, y: Float)
}

private fun prepareMarkdownElements(
    markdown: String,
    contentWidth: Int,
    bodyPaint: TextPaint,
    quotePaint: TextPaint,
    codePaint: TextPaint,
    codeHeaderPaint: TextPaint,
    tableHeaderPaint: TextPaint,
    tableCellPaint: TextPaint,
): List<RenderedElement> {
    val blocks = parseShareMarkdownBlocks(markdown)
    val elements = mutableListOf<RenderedElement>()
    val codeBgPaint = Paint(Paint.ANTI_ALIAS_FLAG).apply { color = android.graphics.Color.parseColor("#F6F8FA") }
    val borderPaint = Paint(Paint.ANTI_ALIAS_FLAG).apply {
        color = android.graphics.Color.parseColor("#D0D7DE")
        style = Paint.Style.STROKE
        strokeWidth = 2f
    }
    val quoteBarPaint = Paint(Paint.ANTI_ALIAS_FLAG).apply { color = android.graphics.Color.parseColor("#D0D7DE") }
    val hrPaint = Paint(Paint.ANTI_ALIAS_FLAG).apply {
        color = android.graphics.Color.parseColor("#EAECEF")
        strokeWidth = 2f
    }

    blocks.forEach { block ->
        when (block) {
            is ShareMdBlock.Heading -> {
                val scale = when (block.level) {
                    1 -> 1.42f
                    2 -> 1.25f
                    3 -> 1.12f
                    else -> 1.02f
                }
                val paint = TextPaint(bodyPaint).apply {
                    textSize = bodyPaint.textSize * scale
                    typeface = Typeface.create(Typeface.DEFAULT, Typeface.BOLD)
                }
                val layout = makeLayout(buildSpannable(block.runs), paint, contentWidth, 6f)
                elements += object : RenderedElement {
                    override val height = layout.height + 14
                    override fun draw(canvas: Canvas, x: Float, y: Float) {
                        canvas.save()
                        canvas.translate(x, y + 6f)
                        layout.draw(canvas)
                        canvas.restore()
                    }
                }
            }
            is ShareMdBlock.Paragraph -> {
                val layout = makeLayout(buildSpannable(block.runs), bodyPaint, contentWidth)
                elements += object : RenderedElement {
                    override val height = layout.height + 12
                    override fun draw(canvas: Canvas, x: Float, y: Float) {
                        canvas.save()
                        canvas.translate(x, y)
                        layout.draw(canvas)
                        canvas.restore()
                    }
                }
            }
            is ShareMdBlock.BulletItem -> {
                val indentPx = 28 + block.indent * 24
                val layout = makeLayout(buildSpannable(block.runs), bodyPaint, contentWidth - indentPx)
                elements += object : RenderedElement {
                    override val height = layout.height + 8
                    override fun draw(canvas: Canvas, x: Float, y: Float) {
                        canvas.drawText("•", x + indentPx - 20f, y + bodyPaint.textSize, bodyPaint)
                        canvas.save()
                        canvas.translate(x + indentPx, y)
                        layout.draw(canvas)
                        canvas.restore()
                    }
                }
            }
            is ShareMdBlock.OrderedItem -> {
                val prefix = "${block.number}."
                val indentPx = (bodyPaint.measureText(prefix).toInt() + 14).coerceAtLeast(32) + block.indent * 24
                val layout = makeLayout(buildSpannable(block.runs), bodyPaint, contentWidth - indentPx)
                elements += object : RenderedElement {
                    override val height = layout.height + 8
                    override fun draw(canvas: Canvas, x: Float, y: Float) {
                        canvas.drawText(prefix, x + block.indent * 24f, y + bodyPaint.textSize, bodyPaint)
                        canvas.save()
                        canvas.translate(x + indentPx, y)
                        layout.draw(canvas)
                        canvas.restore()
                    }
                }
            }
            is ShareMdBlock.Blockquote -> {
                val layouts = block.lines.map { lineRuns ->
                    makeLayout(buildSpannable(lineRuns), quotePaint, contentWidth - 28)
                }
                val textHeight = layouts.sumOf { it.height + 4 }.coerceAtLeast(24)
                elements += object : RenderedElement {
                    override val height = textHeight + 14
                    override fun draw(canvas: Canvas, x: Float, y: Float) {
                        canvas.drawRoundRect(RectF(x, y + 2f, x + 5f, y + textHeight), 2.5f, 2.5f, quoteBarPaint)
                        var curY = y
                        layouts.forEach { layout ->
                            canvas.save()
                            canvas.translate(x + 22f, curY)
                            layout.draw(canvas)
                            canvas.restore()
                            curY += layout.height + 4f
                        }
                    }
                }
            }
            is ShareMdBlock.CodeBlock -> {
                val pad = 20
                val headerH = if (block.language.isNotBlank()) 30 else 0
                val layout = makeLayout(block.code, codePaint, contentWidth - pad * 2, 6f)
                val boxH = pad * 2 + headerH + layout.height
                elements += object : RenderedElement {
                    override val height = boxH + 14
                    override fun draw(canvas: Canvas, x: Float, y: Float) {
                        val rect = RectF(x, y, x + contentWidth, y + boxH)
                        canvas.drawRoundRect(rect, 14f, 14f, codeBgPaint)
                        canvas.drawRoundRect(rect, 14f, 14f, borderPaint)
                        if (headerH > 0) {
                            canvas.drawText(block.language, x + pad, y + pad + 14f, codeHeaderPaint)
                        }
                        canvas.save()
                        canvas.translate(x + pad, y + pad + headerH)
                        layout.draw(canvas)
                        canvas.restore()
                    }
                }
            }
            is ShareMdBlock.Table -> {
                val colCount = maxOf(block.headers.size, block.rows.maxOfOrNull { it.size } ?: 0).coerceAtLeast(1)
                val colW = contentWidth / colCount
                val cellPadH = 12
                val cellPadV = 10
                val headerLayouts = (0 until colCount).map { c ->
                    val runs = block.headers.getOrNull(c) ?: emptyList()
                    makeLayout(buildSpannable(runs), tableHeaderPaint, colW - cellPadH * 2, 4f)
                }
                val headerRowH = (headerLayouts.maxOfOrNull { it.height } ?: 24) + cellPadV * 2
                val rowLayouts = block.rows.map { row ->
                    val cells = (0 until colCount).map { c ->
                        val runs = row.getOrNull(c) ?: emptyList()
                        makeLayout(buildSpannable(runs), tableCellPaint, colW - cellPadH * 2, 4f)
                    }
                    val rowH = (cells.maxOfOrNull { it.height } ?: 24) + cellPadV * 2
                    cells to rowH
                }
                val tableH = headerRowH + rowLayouts.sumOf { it.second }
                elements += object : RenderedElement {
                    override val height = tableH + 16
                    override fun draw(canvas: Canvas, x: Float, y: Float) {
                        val headerRect = RectF(x, y, x + contentWidth, y + headerRowH)
                        canvas.drawRect(headerRect, codeBgPaint)
                        var curY = y
                        headerLayouts.forEachIndexed { c, layout ->
                            canvas.save()
                            canvas.translate(x + c * colW + cellPadH, curY + cellPadV)
                            layout.draw(canvas)
                            canvas.restore()
                        }
                        curY += headerRowH
                        rowLayouts.forEach { (cells, rowH) ->
                            canvas.drawLine(x, curY, x + contentWidth, curY, borderPaint)
                            cells.forEachIndexed { c, layout ->
                                canvas.save()
                                canvas.translate(x + c * colW + cellPadH, curY + cellPadV)
                                layout.draw(canvas)
                                canvas.restore()
                            }
                            curY += rowH
                        }
                        for (c in 1 until colCount) {
                            val cx = x + c * colW
                            canvas.drawLine(cx, y, cx, y + tableH, borderPaint)
                        }
                        val outer = RectF(x, y, x + contentWidth, y + tableH)
                        canvas.drawRoundRect(outer, 10f, 10f, borderPaint)
                    }
                }
            }
            ShareMdBlock.HorizontalRule -> {
                elements += object : RenderedElement {
                    override val height = 22
                    override fun draw(canvas: Canvas, x: Float, y: Float) {
                        canvas.drawLine(x, y + 10f, x + contentWidth, y + 10f, hrPaint)
                    }
                }
            }
        }
    }
    return elements
}

private fun formatBitmapTime(tsSeconds: Long?): String {
    if (tsSeconds == null || tsSeconds <= 0L) return ""
    return SimpleDateFormat("yyyy-MM-dd HH:mm", Locale.getDefault()).format(Date(tsSeconds * 1000))
}

private fun formatBitmapDuration(ms: Long): String = when {
    ms < 1000 -> "${ms}ms"
    ms < 60_000 -> String.format(Locale.US, "%.1fs", ms / 1000.0)
    else -> "${ms / 60_000}m${(ms % 60_000) / 1000}s"
}

internal fun renderMarkdownShareBitmap(
    messages: List<UiMessage>,
    widthPx: Int,
    includeMeta: Boolean,
    includeStats: Boolean,
    includeCards: Boolean,
    cardsOnly: Boolean,
): Bitmap {
    val paddingH = (widthPx * 0.055f).toInt().coerceAtLeast(36)
    val paddingV = 44
    val contentWidth = widthPx - paddingH * 2

    val rolePaint = TextPaint(Paint.ANTI_ALIAS_FLAG).apply {
        textSize = 24f
        typeface = Typeface.create(Typeface.DEFAULT, Typeface.BOLD)
    }
    val timePaint = TextPaint(Paint.ANTI_ALIAS_FLAG).apply {
        textSize = 22f
        color = android.graphics.Color.parseColor("#8B949E")
    }
    val bodyPaint = TextPaint(Paint.ANTI_ALIAS_FLAG).apply {
        textSize = 28f
        color = android.graphics.Color.parseColor("#1F2328")
    }
    val quotePaint = TextPaint(Paint.ANTI_ALIAS_FLAG).apply {
        textSize = 27f
        color = android.graphics.Color.parseColor("#57606A")
    }
    val codePaint = TextPaint(Paint.ANTI_ALIAS_FLAG).apply {
        textSize = 24f
        typeface = Typeface.MONOSPACE
        color = android.graphics.Color.parseColor("#1F2328")
    }
    val codeHeaderPaint = TextPaint(Paint.ANTI_ALIAS_FLAG).apply {
        textSize = 20f
        typeface = Typeface.MONOSPACE
        color = android.graphics.Color.parseColor("#6B7280")
    }
    val tableHeaderPaint = TextPaint(Paint.ANTI_ALIAS_FLAG).apply {
        textSize = 24f
        typeface = Typeface.create(Typeface.DEFAULT, Typeface.BOLD)
        color = android.graphics.Color.parseColor("#1F2328")
    }
    val tableCellPaint = TextPaint(Paint.ANTI_ALIAS_FLAG).apply {
        textSize = 24f
        color = android.graphics.Color.parseColor("#1F2328")
    }
    val statPaint = TextPaint(Paint.ANTI_ALIAS_FLAG).apply {
        textSize = 20f
        color = android.graphics.Color.parseColor("#57606A")
    }
    val logoPaint = TextPaint(Paint.ANTI_ALIAS_FLAG).apply {
        textSize = 30f
        typeface = Typeface.create(Typeface.DEFAULT, Typeface.BOLD)
        color = android.graphics.Color.parseColor("#1F2328")
    }
    val dividerPaint = Paint(Paint.ANTI_ALIAS_FLAG).apply {
        color = android.graphics.Color.parseColor("#EAEEF2")
        strokeWidth = 2f
    }
    val badgeBgPaint = Paint(Paint.ANTI_ALIAS_FLAG)

    data class Block(
        val msg: UiMessage,
        val elements: List<RenderedElement>,
        val statsText: String?,
    )

    val blocks = messages.map { msg ->
        val elements = if (!cardsOnly && msg.content.isNotBlank()) {
            if (msg.role == "user") {
                val layout = makeLayout(msg.content, bodyPaint, contentWidth)
                listOf(object : RenderedElement {
                    override val height = layout.height + 12
                    override fun draw(canvas: Canvas, x: Float, y: Float) {
                        canvas.save()
                        canvas.translate(x, y)
                        layout.draw(canvas)
                        canvas.restore()
                    }
                })
            } else {
                prepareMarkdownElements(
                    markdown = msg.content,
                    contentWidth = contentWidth,
                    bodyPaint = bodyPaint,
                    quotePaint = quotePaint,
                    codePaint = codePaint,
                    codeHeaderPaint = codeHeaderPaint,
                    tableHeaderPaint = tableHeaderPaint,
                    tableCellPaint = tableCellPaint,
                )
            }
        } else emptyList()

        val stats = if (includeStats && msg.role == "assistant" && !cardsOnly) {
            buildList {
                val totalTokens = (msg.usage?.input ?: 0) + (msg.usage?.output ?: 0)
                if (totalTokens > 0) add("$totalTokens tokens")
                msg.ttfbMs?.let { add("首字 ${formatBitmapDuration(it)}") }
                msg.totalDurationMs?.let { add("总计 ${formatBitmapDuration(it)}") }
            }.takeIf { it.isNotEmpty() }?.joinToString("  ·  ")
        } else null

        Block(msg, elements, stats)
    }

    val footerReserve = 68 + paddingV
    val truncationReserve = 42
    var rawHeight = paddingV
    blocks.forEachIndexed { idx, block ->
        if (includeMeta) rawHeight += 42
        rawHeight += block.elements.sumOf { it.height }
        if (includeCards && block.msg.cards.isNotEmpty()) {
            rawHeight += block.msg.cards.size * 52 + 12
        }
        block.statsText?.let { rawHeight += 36 }
        if (idx < blocks.lastIndex) rawHeight += 32
    }
    rawHeight += footerReserve

    val (cappedHeight, needsTruncation) = capShareBitmapHeight(rawHeight, widthPx)
    val contentLimitY = (cappedHeight - footerReserve - (if (needsTruncation) truncationReserve else 0))
        .coerceAtLeast(paddingV + 60)

    // Pre-walk to compute exact final height when truncated cleanly at element boundaries
    var actualEndY = paddingV
    var truncated = false
    run layoutMeasure@{
        blocks.forEachIndexed { idx, block ->
            if (includeMeta) {
                if (actualEndY + 42 > contentLimitY) { truncated = true; return@layoutMeasure }
                actualEndY += 42
            }
            block.elements.forEach { el ->
                if (actualEndY + el.height > contentLimitY) { truncated = true; return@layoutMeasure }
                actualEndY += el.height
            }
            if (includeCards && block.msg.cards.isNotEmpty()) {
                val h = block.msg.cards.size * 52 + 12
                if (actualEndY + h > contentLimitY) { truncated = true; return@layoutMeasure }
                actualEndY += h
            }
            block.statsText?.let {
                if (actualEndY + 36 > contentLimitY) { truncated = true; return@layoutMeasure }
                actualEndY += 36
            }
            if (idx < blocks.lastIndex) {
                if (actualEndY + 32 > contentLimitY) { truncated = true; return@layoutMeasure }
                actualEndY += 32
            }
        }
    }
    val finalHeight = (actualEndY + (if (truncated) truncationReserve else 0) + footerReserve)
        .coerceIn(200, cappedHeight)

    val bitmap = Bitmap.createBitmap(widthPx, finalHeight, Bitmap.Config.ARGB_8888)
    val canvas = Canvas(bitmap)
    canvas.drawColor(android.graphics.Color.WHITE)

    var y = paddingV.toFloat()
    run drawLoop@{
        blocks.forEachIndexed { idx, block ->
            val msg = block.msg
            if (includeMeta) {
                if (y + 42 > contentLimitY) return@drawLoop
                val isUser = msg.role == "user"
                val label = if (isUser) "你" else "Ethan"
                badgeBgPaint.color = android.graphics.Color.parseColor(if (isUser) "#DDF4FF" else "#EAEEF2")
                rolePaint.color = android.graphics.Color.parseColor(if (isUser) "#0969DA" else "#1F2328")
                val textW = rolePaint.measureText(label)
                val badgeRect = RectF(paddingH.toFloat(), y, paddingH + textW + 28f, y + 34f)
                canvas.drawRoundRect(badgeRect, 10f, 10f, badgeBgPaint)
                canvas.drawText(label, paddingH + 14f, y + 25f, rolePaint)

                val timeStr = formatBitmapTime(msg.createdAt)
                if (timeStr.isNotEmpty()) {
                    canvas.drawText(timeStr, badgeRect.right + 16f, y + 25f, timePaint)
                }
                y += 42f
            }

            block.elements.forEach { el ->
                if (y + el.height > contentLimitY) return@drawLoop
                el.draw(canvas, paddingH.toFloat(), y)
                y += el.height
            }

            if (includeCards && msg.cards.isNotEmpty()) {
                val cardsH = msg.cards.size * 52 + 12
                if (y + cardsH > contentLimitY) return@drawLoop
                badgeBgPaint.color = android.graphics.Color.parseColor("#F6F8FA")
                msg.cards.forEach { card ->
                    val rect = RectF(paddingH.toFloat(), y, (widthPx - paddingH).toFloat(), y + 44f)
                    canvas.drawRoundRect(rect, 10f, 10f, badgeBgPaint)
                    canvas.drawText(
                        card.title?.takeIf { it.isNotBlank() } ?: card.filename.ifBlank { card.path.ifBlank { "附件" } },
                        paddingH + 16f,
                        y + 29f,
                        statPaint,
                    )
                    y += 52f
                }
                y += 12f
            }

            block.statsText?.let { stats ->
                if (y + 36 > contentLimitY) return@drawLoop
                canvas.drawText(stats, paddingH.toFloat(), y + 22f, statPaint)
                y += 36f
            }

            if (idx < blocks.lastIndex) {
                if (y + 32 > contentLimitY) return@drawLoop
                y += 14f
                canvas.drawLine(paddingH.toFloat(), y, (widthPx - paddingH).toFloat(), y, dividerPaint)
                y += 18f
            }
        }
    }

    if (truncated) {
        canvas.drawText("内容过长，已截断部分内容", paddingH.toFloat(), y + 24f, timePaint)
        y += truncationReserve
    }

    y += 16f
    canvas.drawLine(paddingH.toFloat(), y, (widthPx - paddingH).toFloat(), y, dividerPaint)
    y += 40f
    canvas.drawText("Ethan", paddingH.toFloat(), y, logoPaint)
    val dateStr = SimpleDateFormat("yyyy-MM-dd HH:mm", Locale.getDefault()).format(Date())
    val dateW = timePaint.measureText(dateStr)
    canvas.drawText(dateStr, widthPx - paddingH - dateW, y, timePaint)

    return bitmap
}
