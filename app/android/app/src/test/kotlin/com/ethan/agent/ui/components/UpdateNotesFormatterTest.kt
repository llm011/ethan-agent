package com.ethan.agent.ui.components

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

class UpdateNotesFormatterTest {

    @Test
    fun `blank input returns fallback without extra details`() {
        val result = UpdateNotesFormatter.format("   \n\r\n  ")
        assertEquals("暂无更新说明", result.summary)
        assertEquals("暂无更新说明", result.full)
        assertFalse(result.hasExtraDetails)
    }

    @Test
    fun `converts middle dot bullets to markdown list and collapses docker section`() {
        val raw = """
            · 新增认证兼容模型发现接口
            · 修复工具输出流式读取异常
            · 等共 5 项更新

            ---

            ## 🐳 Docker 部署

            镜像（linux/amd64 + linux/arm64）：

            ```bash
            docker pull ghcr.io/llm011/ethan-agent:v1.0.76
            ```
        """.trimIndent()

        val result = UpdateNotesFormatter.format(raw)

        assertEquals(
            "- 新增认证兼容模型发现接口\n- 修复工具输出流式读取异常\n- 等共 5 项更新",
            result.summary,
        )
        assertTrue(result.hasExtraDetails)
        assertTrue(result.full.contains("## 🐳 Docker 部署"))
        assertTrue(result.full.contains("- 新增认证兼容模型发现接口"))
    }

    @Test
    fun `preserves standard markdown headings, bold, code, lists and links`() {
        val raw = """
            ## Features
            - **Markdown 渲染**：支持 `SimpleMarkdown` 富文本排版
            - 查看 [发布说明](https://example.com/releases/v1.0.76)

            ### Bug Fixes
            - 修复更新弹窗滚动问题
        """.trimIndent()

        val result = UpdateNotesFormatter.format(raw)

        assertEquals(raw, result.summary)
        assertEquals(raw, result.full)
        assertFalse(result.hasExtraDetails)
    }

    @Test
    fun `does not rewrite middle dot inside fenced code block`() {
        val raw = """
            · 更新日志条目

            ```text
            · 保持代码块内原样
            ```
        """.trimIndent()

        val result = UpdateNotesFormatter.format(raw)

        assertTrue(result.summary.startsWith("- 更新日志条目"))
        assertTrue(result.summary.contains("· 保持代码块内原样"))
        assertFalse(result.hasExtraDetails)
    }

    @Test
    fun `keeps docker section when there is no preceding changelog`() {
        val raw = """
            ## 🐳 Docker 部署

            ```bash
            docker compose up -d
            ```
        """.trimIndent()

        val result = UpdateNotesFormatter.format(raw)

        assertEquals(raw, result.summary)
        assertFalse(result.hasExtraDetails)
    }

    @Test
    fun `handles crlf and long notes safely`() {
        val items = (1..30).joinToString("\r\n") { "· 第 $it 项更新 **加粗** `code`" }
        val raw = "$items\r\n\r\n---\r\n\r\n## Docker 部署\r\n\r\n内容"

        val result = UpdateNotesFormatter.format(raw)

        assertTrue(result.hasExtraDetails)
        assertFalse(result.summary.contains("\r"))
        assertFalse(result.summary.contains("Docker 部署"))
        assertTrue(result.summary.contains("- 第 1 项更新 **加粗** `code`"))
        assertTrue(result.summary.contains("- 第 30 项更新 **加粗** `code`"))
    }
}
