package com.ethan.agent.ui.components

import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test

class MarkdownTokenizeTest {

    @Test
    fun `extracts atx headings outside fenced code blocks`() {
        val md = """
            ## Features
            - **Markdown** support with `code`

            ### Bug Fixes
            - Fix scroll

            ```bash
            # this comment inside code block must stay code
            docker pull ghcr.io/llm011/ethan-agent:v1.0.76
            ```
        """.trimIndent()

        val tokens = tokenizeMarkdown(md)

        assertTrue(tokens.any { it == MdToken.Heading(2, "Features") })
        assertTrue(tokens.any { it == MdToken.Heading(3, "Bug Fixes") })
        val codeToken = tokens.filterIsInstance<MdToken.FencedCode>().single()
        assertEquals("bash", codeToken.lang)
        assertTrue(codeToken.code.contains("# this comment inside code block must stay code"))
    }
}
