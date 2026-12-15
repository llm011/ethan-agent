package com.ethan.agent.core.model

import kotlinx.serialization.json.Json
import kotlin.test.Test
import kotlin.test.assertEquals
import kotlin.test.assertTrue

/**
 * 服务端 `cards` 是混合类型数组（file / search_result / image），移动端只渲染文件卡片，
 * 必须过滤成 `type == "file"`。
 *
 * 回归：web_search 下发的 search_result（title/url/snippet）曾被整段反序列化成 `path` 为空的
 * [FileCard]，在移动端气泡里显示成一堆点不开的「文件卡片」，点击申请授权必失败。
 */
class FileCardTypeFilterTest {

    private val json = Json { ignoreUnknownKeys = true }

    @Test
    fun messageCardsKeepOnlyFileType() {
        val msg = json.decodeFromString(
            Message.serializer(),
            """{"role":"assistant","content":"hi","cards":[
                {"type":"search_result","title":"PEDro Consumer search","url":"https://example.com","snippet":"..."},
                {"type":"file","filename":"report.pptx","title":"report","path":"/tmp/report.pptx","size_kb":12.5,"kind":"pptx"},
                {"type":"image","title":"cat","url":"https://example.com/cat.png"}
            ]}""",
        )
        val filtered = msg.cards.fileCardsOnly()
        assertEquals(1, filtered.size)
        assertEquals("/tmp/report.pptx", filtered.single().path)
        assertEquals("file", filtered.single().type)
    }

    @Test
    fun streamEventSearchCardsYieldNoFileCards() {
        val event = json.decodeFromString(
            ChatStreamEvent.serializer(),
            """{"tool":"web_search","state":"done","cards":[
                {"type":"search_result","title":"t","url":"u","snippet":"s"}
            ]}""",
        )
        assertTrue(event.cards.fileCardsOnly().isEmpty())
    }

    @Test
    fun nullCardsYieldEmptyList() {
        assertEquals(emptyList<FileCard>(), (null as List<FileCard>?).fileCardsOnly())
    }

    @Test
    fun cardsWithoutTypeDefaultToFile() {
        val legacy = json.decodeFromString(
            FileCard.serializer(),
            """{"filename":"a.pdf","path":"/tmp/a.pdf","kind":"pdf"}""",
        )
        assertEquals("file", legacy.type)
        assertEquals(listOf(legacy), listOf(legacy).fileCardsOnly())
    }
}
