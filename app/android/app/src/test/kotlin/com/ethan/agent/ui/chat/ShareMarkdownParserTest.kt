package com.ethan.agent.ui.chat

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

class ShareMarkdownParserTest {
    @Test
    fun parsesHeadingsListsQuotesCodeBlocksAndTablesWithoutRawSyntax() {
        val md = """
            # 发布检查清单

            这是一段包含 **加粗**、*斜体*、`inline()` 与 [文档](https://example.com) 说明。

            - 第一项
              1. 子步骤

            > 合成引用提示

            ```kotlin
            val ok = true
            ```

            | 项目 | 状态 |
            | --- | --- |
            | 构建 | 通过 |
        """.trimIndent()

        val blocks = parseShareMarkdownBlocks(md)

        val heading = blocks[0] as ShareMdBlock.Heading
        assertEquals(1, heading.level)
        assertEquals("发布检查清单", heading.runs.joinToString("") { it.text })

        val para = blocks[1] as ShareMdBlock.Paragraph
        assertTrue(para.runs.any { it.bold && it.text == "加粗" })
        assertTrue(para.runs.any { it.italic && it.text == "斜体" })
        assertTrue(para.runs.any { it.code && it.text == "inline()" })
        assertTrue(para.runs.any { it.isLink && it.text == "文档" })
        val renderedPara = para.runs.joinToString("") { it.text }
        assertFalse(renderedPara.contains("**"))
        assertFalse(renderedPara.contains("https://example.com"))

        assertTrue(blocks[2] is ShareMdBlock.BulletItem)
        assertTrue(blocks[3] is ShareMdBlock.OrderedItem)
        assertTrue(blocks[4] is ShareMdBlock.Blockquote)

        val code = blocks[5] as ShareMdBlock.CodeBlock
        assertEquals("kotlin", code.language)
        assertEquals("val ok = true", code.code)

        val table = blocks[6] as ShareMdBlock.Table
        assertEquals(listOf("项目", "状态"), table.headers.map { runs -> runs.joinToString("") { it.text } })
        assertEquals(listOf(listOf("构建", "通过")), table.rows.map { row -> row.map { runs -> runs.joinToString("") { it.text } } })
    }

    @Test
    fun preservesIntrawordUnderscoresAndHandlesEdgeCases() {
        val runs = parseShareInlineRuns("变量 a_b_c 和 foo_bar_baz，以及 _斜体_ 与 **粗体**")
        val fullText = runs.joinToString("") { it.text }
        assertTrue(fullText.contains("a_b_c"))
        assertTrue(fullText.contains("foo_bar_baz"))
        assertFalse(runs.any { it.italic && it.text == "b" })
        assertTrue(runs.any { it.italic && it.text == "斜体" })
        assertTrue(runs.any { it.bold && it.text == "粗体" })

        assertTrue(parseShareMarkdownBlocks("").isEmpty())

        val unclosed = parseShareMarkdownBlocks("```kotlin\nval x = 1")
        assertEquals(1, unclosed.size)
        val code = unclosed[0] as ShareMdBlock.CodeBlock
        assertEquals("kotlin", code.language)
        assertEquals("val x = 1", code.code)

        val unevenTable = parseShareMarkdownBlocks("| A | B |\n| --- | --- |\n| 1 |\n| 2 | 3 | 4 |")
        assertEquals(1, unevenTable.size)
        val table = unevenTable[0] as ShareMdBlock.Table
        assertEquals(2, table.headers.size)
        assertEquals(1, table.rows[0].size)
        assertEquals(3, table.rows[1].size)
    }

    @Test
    fun stripMarkdownForSnippetPreservesSnakeCaseAndLoneAsterisk() {
        val raw = "## 标题\n保留 a_b_c 与 foo_bar_baz 以及 2 * 3，去掉 _斜体_、**粗体**、[链接](https://example.com) 和 `code`"
        val snippet = stripMarkdownForSnippet(raw, maxLen = 140)
        assertFalse(snippet.contains("##"))
        assertFalse(snippet.contains("**"))
        assertFalse(snippet.contains("https://example.com"))
        assertTrue(snippet.contains("a_b_c"))
        assertTrue(snippet.contains("foo_bar_baz"))
        assertTrue(snippet.contains("2 * 3"))
        assertTrue(snippet.contains("斜体"))
        assertTrue(snippet.contains("粗体"))
        assertTrue(snippet.contains("链接"))
        assertTrue(snippet.contains("code"))
    }

    @Test
    fun capShareBitmapHeightClampsTallAndHighPixelBitmaps() {
        val (normalH, normalTruncated) = capShareBitmapHeight(requestedHeight = 1200, widthPx = 960)
        assertEquals(1200, normalH)
        assertFalse(normalTruncated)

        val (tallH, tallTruncated) = capShareBitmapHeight(requestedHeight = 50_000, widthPx = 720)
        assertEquals(MAX_SHARE_BITMAP_HEIGHT_PX, tallH)
        assertTrue(tallTruncated)

        val (wideH, wideTruncated) = capShareBitmapHeight(requestedHeight = 30_000, widthPx = 2400)
        assertEquals((MAX_SHARE_BITMAP_PIXELS / 2400).toInt(), wideH)
        assertTrue(wideTruncated)
    }
}
