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

            这是一段 **加粗**、*斜体*、`inline()` 与 [文档](https://example.com) 说明。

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
    fun stripMarkdownForSnippetRemovesRawMarkers() {
        val raw = "## 标题\n这是一段 **加粗** 和 [链接](https://example.com) 以及 `code`"
        val snippet = stripMarkdownForSnippet(raw, maxLen = 100)
        assertFalse(snippet.contains("##"))
        assertFalse(snippet.contains("**"))
        assertFalse(snippet.contains("https://example.com"))
        assertTrue(snippet.contains("标题"))
        assertTrue(snippet.contains("加粗"))
        assertTrue(snippet.contains("链接"))
        assertTrue(snippet.contains("code"))
    }
}
