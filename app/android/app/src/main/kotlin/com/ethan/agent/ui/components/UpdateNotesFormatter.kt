package com.ethan.agent.ui.components

/**
 * 格式化后的移动端更新说明。
 *
 * @property summary 面向手机用户的主视图文本（已将 `· ` 转为标准 Markdown 列表，并剥离服务端 Docker 部署段落）
 * @property full 完整发布说明（保留 Docker 部署等附加段落，供用户按需展开）
 * @property hasExtraDetails 是否存在被折叠的附加段落（如 Docker 部署说明）
 */
data class FormattedUpdateNotes(
    val summary: String,
    val full: String,
    val hasExtraDetails: Boolean,
)

/**
 * 预处理 GitHub Release body，使其适合在手机端更新弹窗中以 Markdown 渲染。
 *
 * 背景：`scripts/release_notes.py --body` 会把「更新要点 + --- + ## 🐳 Docker 部署」
 * 一起写入 GitHub Release body，且更新要点使用 `· ` 作为项目符号。
 * 直接交给 Markdown 渲染器时，`· ` 不会被识别为列表项（多行会被合并成一段），
 * 而长达十余行的 Docker 部署命令会淹没真正的更新内容。
 */
object UpdateNotesFormatter {
    private const val EMPTY_FALLBACK = "暂无更新说明"

    private val MIDDLE_DOT_BULLET_RE = Regex("""^\s*[·•]\s+(.*)$""")
    private val FENCE_LINE_RE = Regex("""^\s*```""")
    private val HORIZONTAL_RULE_RE = Regex("""^\s*(?:-{3,}|\*{3,}|_{3,})\s*$""")
    private val DOCKER_HEADING_RE = Regex("""^#{1,6}\s+(?:🐳\s*)?Docker\s*部署(?:\s.*)?$""", RegexOption.IGNORE_CASE)

    fun format(raw: String): FormattedUpdateNotes {
        val normalized = raw
            .replace("\r\n", "\n")
            .replace("\r", "\n")
            .trim()

        if (normalized.isEmpty()) {
            return FormattedUpdateNotes(
                summary = EMPTY_FALLBACK,
                full = EMPTY_FALLBACK,
                hasExtraDetails = false,
            )
        }

        val normalizedLines = normalizeBulletLines(normalized.lines())
        val fullText = normalizedLines.joinToString("\n").trim()

        val dockerStartIdx = findDockerSectionStart(normalizedLines)
        if (dockerStartIdx == null) {
            return FormattedUpdateNotes(
                summary = fullText,
                full = fullText,
                hasExtraDetails = false,
            )
        }

        val beforeDocker = trimTrailingSeparators(normalizedLines.subList(0, dockerStartIdx))
            .joinToString("\n")
            .trim()

        if (beforeDocker.isEmpty()) {
            return FormattedUpdateNotes(
                summary = fullText,
                full = fullText,
                hasExtraDetails = false,
            )
        }

        return FormattedUpdateNotes(
            summary = beforeDocker,
            full = fullText,
            hasExtraDetails = true,
        )
    }

    private fun normalizeBulletLines(lines: List<String>): List<String> {
        var inFence = false
        return lines.map { line ->
            if (FENCE_LINE_RE.containsMatchIn(line)) {
                inFence = !inFence
                line
            } else if (!inFence) {
                val match = MIDDLE_DOT_BULLET_RE.matchEntire(line)
                if (match != null) "- ${match.groupValues[1]}" else line
            } else {
                line
            }
        }
    }

    private fun findDockerSectionStart(lines: List<String>): Int? {
        var inFence = false
        for (i in lines.indices) {
            val line = lines[i]
            if (FENCE_LINE_RE.containsMatchIn(line)) {
                inFence = !inFence
                continue
            }
            if (!inFence && DOCKER_HEADING_RE.matches(line.trim())) {
                return i
            }
        }
        return null
    }

    private fun trimTrailingSeparators(lines: List<String>): List<String> {
        var end = lines.size
        while (end > 0) {
            val trimmed = lines[end - 1].trim()
            if (trimmed.isEmpty() || HORIZONTAL_RULE_RE.matches(trimmed)) {
                end--
            } else {
                break
            }
        }
        return lines.subList(0, end)
    }
}
