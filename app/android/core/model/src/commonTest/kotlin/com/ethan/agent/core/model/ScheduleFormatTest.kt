package com.ethan.agent.core.model

import kotlin.test.Test
import kotlin.test.assertEquals
import kotlin.test.assertFalse
import kotlinx.datetime.TimeZone

class ScheduleFormatTest {

    @Test
    fun `每小时特定分钟`() {
        val trigger = "cron[month='*', day='*', day_of_week='*', hour='*', minute='17']"
        assertEquals("每小时第 17 分", ScheduleFormat.formatTrigger(trigger))
    }

    @Test
    fun `每小时多个分钟`() {
        val trigger = "cron[month='*', day='*', day_of_week='*', hour='*', minute='0,30']"
        assertEquals("每小时 00、30 分", ScheduleFormat.formatTrigger(trigger))
    }

    @Test
    fun `每小时整点`() {
        val trigger = "cron[month='*', day='*', day_of_week='*', hour='*', minute='0']"
        assertEquals("每小时整点", ScheduleFormat.formatTrigger(trigger))
    }

    @Test
    fun `工作日特定时间`() {
        val trigger = "cron[month='*', day='*', day_of_week='mon-fri', hour='9', minute='30']"
        assertEquals("工作日 09:30", ScheduleFormat.formatTrigger(trigger))
    }

    @Test
    fun `周末特定时间`() {
        val trigger = "cron[month='*', day='*', day_of_week='sat,sun', hour='10', minute='0']"
        assertEquals("周末 10:00", ScheduleFormat.formatTrigger(trigger))
    }

    @Test
    fun `每天多个小时`() {
        val trigger = "cron[month='*', day='*', day_of_week='*', hour='9,21', minute='0']"
        assertEquals("每天 09:00、21:00", ScheduleFormat.formatTrigger(trigger))
    }

    @Test
    fun `小时范围`() {
        val trigger = "cron[month='*', day='*', day_of_week='*', hour='10-23', minute='0']"
        assertEquals("每天 10-23 点 整点", ScheduleFormat.formatTrigger(trigger))
    }

    @Test
    fun `每月固定日`() {
        val trigger = "cron[month='*', day='15', day_of_week='*', hour='8', minute='0']"
        assertEquals("每月 15 日 08:00", ScheduleFormat.formatTrigger(trigger))
    }

    @Test
    fun `特定星期几`() {
        val trigger = "cron[month='*', day='*', day_of_week='1,3,5', hour='14', minute='0']"
        assertEquals("每 周一、周三、周五 14:00", ScheduleFormat.formatTrigger(trigger))
    }

    @Test
    fun `单次时间`() {
        val trigger = "date[2026-10-01 10:00:00+08:00]"
        assertEquals("单次 2026-10-01 10:00", ScheduleFormat.formatTrigger(trigger))
    }

    @Test
    fun `时间间隔`() {
        assertEquals("每 10 分钟", ScheduleFormat.formatTrigger("interval[0:10:00]"))
        assertEquals("每 2 小时", ScheduleFormat.formatTrigger("interval[2:00:00]"))
    }

    @Test
    fun `不会泄露机器星号语法`() {
        val trigger = "cron[month='*', day='*', day_of_week='*', hour='*', minute='42']"
        val formatted = ScheduleFormat.formatTrigger(trigger)
        assertFalse(formatted.contains("*"))
        assertFalse(formatted.contains("cron["))
    }

    @Test
    fun `recentCompletedSessions 按完成时间倒序取前五条并忽略无效时间戳`() {
        val sessions = listOf(
            SessionInfo(id = "", title = "[定时] 空id", model = "m", updatedAt = 999L),
            SessionInfo(id = "bad", title = "[定时] 无效", model = "m", updatedAt = 0L),
            SessionInfo(id = "s1", title = "[定时] 1", model = "m", updatedAt = 100L),
            SessionInfo(id = "s6", title = "[定时] 6", model = "m", updatedAt = 600L),
            SessionInfo(id = "s6", title = "[定时] 6旧副本", model = "m", updatedAt = 550L),
            SessionInfo(id = "s3", title = "[定时] 3", model = "m", updatedAt = 300L),
            SessionInfo(id = "s5", title = "[定时] 5", model = "m", updatedAt = 500L),
            SessionInfo(id = "s2", title = "[定时] 2", model = "m", updatedAt = 200L),
            SessionInfo(id = "s4", title = "[定时] 4", model = "m", updatedAt = 400L),
        )
        val result = ScheduleFormat.recentCompletedSessions(sessions)
        assertEquals(listOf("s6", "s5", "s4", "s3", "s2"), result.map { it.id })
        assertEquals("[定时] 6", result.first().title)
    }

    @Test
    fun `completedTitleOf 去掉定时前缀并兜底空标题`() {
        assertEquals("微信消息自动同步", ScheduleFormat.completedTitleOf("[定时] 微信消息自动同步"))
        assertEquals("日报推送", ScheduleFormat.completedTitleOf("[定时]日报推送"))
        assertEquals("未命名任务", ScheduleFormat.completedTitleOf("[定时]   "))
    }

    @Test
    fun `formatEpochShort 当天显示时分跨天显示月日时分`() {
        val tz = TimeZone.of("UTC+8")
        // 2027-01-01 02:24:00+08:00
        val now = 1798741440L
        // 2027-01-01 01:05:00+08:00
        val today = 1798736700L
        // 2026-12-31 23:40:00+08:00
        val yesterday = 1798731600L
        assertEquals("01:05", ScheduleFormat.formatEpochShort(today, now, tz))
        assertEquals("12/31 23:40", ScheduleFormat.formatEpochShort(yesterday, now, tz))
    }
}
