package com.ethan.agent.core.model

import kotlinx.serialization.json.Json
import kotlin.test.Test
import kotlin.test.assertEquals
import kotlin.test.assertTrue

/**
 * 流式等待状态事件（对齐 Web/Desktop `use-chat-stream.ts`）必须能被解析：
 * thinking / bg_polling / background_polling / polling_message / heartbeat / elapsed。
 * 否则 Android 在模型重试或长静默等待期间只能显示裸转圈。
 */
class ChatStreamStatusFieldsTest {

    private val json = Json { ignoreUnknownKeys = true }

    @Test
    fun parsesThinkingEvent() {
        val event = json.decodeFromString(
            ChatStreamEvent.serializer(),
            """{"thinking":true}""",
        )
        assertEquals(true, event.thinking)
    }

    @Test
    fun parsesBgPollingEvent() {
        val event = json.decodeFromString(
            ChatStreamEvent.serializer(),
            """{"bg_polling":true,"polling_message":"上游排队中，稍后重试"}""",
        )
        assertEquals(true, event.bgPolling)
        assertEquals("上游排队中，稍后重试", event.pollingMessage)

        val cleared = json.decodeFromString(
            ChatStreamEvent.serializer(),
            """{"bg_polling":false}""",
        )
        assertEquals(false, cleared.bgPolling)
    }

    @Test
    fun parsesBackgroundPollingAndHeartbeat() {
        val background = json.decodeFromString(
            ChatStreamEvent.serializer(),
            """{"background_polling":true,"polling_message":"Get 笔记后台检索中"}""",
        )
        assertEquals(true, background.backgroundPolling)
        assertEquals("Get 笔记后台检索中", background.pollingMessage)

        val heartbeat = json.decodeFromString(
            ChatStreamEvent.serializer(),
            """{"heartbeat":true,"elapsed":75}""",
        )
        assertTrue(heartbeat.heartbeat == true)
        assertEquals(75L, heartbeat.elapsed)
    }
}
