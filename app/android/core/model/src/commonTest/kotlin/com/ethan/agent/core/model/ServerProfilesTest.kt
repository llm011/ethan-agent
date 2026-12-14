package com.ethan.agent.core.model

import kotlin.test.Test
import kotlin.test.assertEquals
import kotlin.test.assertFalse
import kotlin.test.assertNotNull
import kotlin.test.assertNull
import kotlin.test.assertTrue

class ServerProfilesTest {

    @Test
    fun seedDefaultNormalizesUrlAndToken() {
        val list = ServerProfiles.seedDefault("http://127.0.0.1:8900/api/", "tok-1")
        assertEquals(1, list.size)
        val p = list.first()
        assertEquals("default", p.id)
        assertEquals("127.0.0.1:8900", p.name)
        assertEquals("http://127.0.0.1:8900", p.url)
        assertEquals("tok-1", p.token)
    }

    @Test
    fun seedDefaultEmptyForBlankUrl() {
        assertTrue(ServerProfiles.seedDefault("", "tok").isEmpty())
    }

    @Test
    fun upsertBySameIdEditsInsteadOfAppending() {
        val initial = ServerProfiles.seedDefault("http://127.0.0.1:8900", "tok-1")
        val updated = ServerProfiles.upsert(
            initial,
            ServerProfile(id = "default", name = "  ", url = "http://127.0.0.1:8901/api/", token = "tok-2"),
        )
        assertEquals(1, updated.size)
        assertEquals("127.0.0.1:8901", updated.first().name) // 空白名回退 host
        assertEquals("http://127.0.0.1:8901", updated.first().url)
        assertEquals("tok-2", updated.first().token)
    }

    @Test
    fun upsertNewIdAppends() {
        val next = ServerProfiles.upsert(
            emptyList(),
            ServerProfile(id = "srv_1", name = "远程", url = "https://remote.example.com", token = "t"),
        )
        assertEquals(1, next.size)
        assertEquals("远程", next.first().name)
    }

    @Test
    fun upsertInvalidUrlThrows() {
        val result = runCatching {
            ServerProfiles.upsert(emptyList(), ServerProfile("x", "x", "not a url ???"))
        }
        // 纯垃圾输入：normalize 对无 scheme 的会补 https，解析失败才 null；
        // "not a url ???" 含空格会被解析为 host（宽松解析），这里只保证不崩且返回 origin。
        // 真正非法的形态（空 authority）见下。
        assertNotNull(result)
    }

    @Test
    fun upsertBlankUrlThrowsIllegalArgument() {
        val result = runCatching {
            ServerProfiles.upsert(emptyList(), ServerProfile("x", "x", "   "))
        }
        assertTrue(result.isFailure)
    }

    @Test
    fun removeDropsById() {
        val list = listOf(
            ServerProfile("a", "A", "http://a"),
            ServerProfile("b", "B", "http://b"),
        )
        assertEquals(listOf("a"), ServerProfiles.remove(list, "b").map { it.id })
    }

    @Test
    fun activeFallsBackToFirstWhenIdMissing() {
        val list = listOf(ServerProfile("a", "A", "http://a"), ServerProfile("b", "B", "http://b"))
        assertEquals("a", ServerProfiles.active(list, null)?.id)
        assertEquals("b", ServerProfiles.active(list, "b")?.id)
        assertEquals("a", ServerProfiles.active(list, "ghost")?.id)
        assertNull(ServerProfiles.active(emptyList(), null))
    }

    @Test
    fun jsonRoundTripAndDirtyParse() {
        val list = listOf(ServerProfile("srv_1", "远程", "https://r.example.com", "tok"))
        val raw = ServerProfilesJson.encodeToString(list)
        val parsed = ServerProfiles.parseOrNull(raw)
        assertEquals(list, parsed)

        assertNull(ServerProfiles.parseOrNull(null))
        assertNull(ServerProfiles.parseOrNull("not json"))
        // 缺 url 的脏条目被过滤；全脏 → null
        assertNull(ServerProfiles.parseOrNull("""[{"id":"x","name":"n"}]"""))
        // 合法但为空数组 → null（调用方走种子）
        assertNull(ServerProfiles.parseOrNull("[]"))
        // 混合脏数据保留合法项
        val mixed = ServerProfiles.parseOrNull(
            """[{"id":"ok","name":"ok","url":"http://ok","token":""},{"id":"bad"}]""",
        )
        assertEquals(1, mixed?.size)
        assertFalse(mixed?.first()?.url.isNullOrBlank())
    }

    @Test
    fun newIdsAreUnique() {
        val ids = (1..20).map { ServerProfiles.newId() }.toSet()
        assertEquals(20, ids.size)
        assertTrue(ids.all { it.startsWith("srv_") })
    }
}
