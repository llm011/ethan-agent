"""夜间记忆整理的调度（全部使用合成数据，不触碰真实库）。

覆盖夜间调度的几类失效模式：

- **午夜临界**：唤醒时刻漂移时，目标日仍必须是 arm 时固定的那一天；
- **漏跑补偿**：对照已完成的日期找出缺口，有界、按时间正序、不含今天；
- **重复 claim**：同一天重复触发只做一次；陈旧的 running 可被回收；
- **午夜循环 / 补跑任务**：heartbeat 把固定目标日传下去，并对缺口逐日补跑。

分阶段执行、阶段幂等与日摘要的测试在 ``test_nightly_stages.py``。

隔离：涉及库的测试把 ``CONFIG_DIR`` 指向临时目录。进程级的隔离检查见
``conftest.py`` 的 ``_check_data_dir_isolation``（``ETHAN_TEST_REQUIRE_ISOLATION=1`` 可强制）。
"""

from __future__ import annotations

import asyncio
import time
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from ethan.core.services.nightly_schedule import (
    CATCHUP_MAX_ATTEMPTS,
    CATCHUP_MAX_PER_TICK,
    arm_midnight,
    missing_target_dates,
)
from ethan.memory.records import ConsolidationJob
from ethan.memory.store import MemoryStore

TZ = ZoneInfo("Asia/Shanghai")
CST = TZ


# ── 午夜临界：目标日在 arm 时固定 ──────────────────────────────────────────


def test_arm_fixes_target_date_at_arm_time():
    """23:00 arm → 目标日 = 当天 - 1；无论几点醒，处理的都是这一天。"""
    now = datetime(2026, 12, 13, 23, 0, 0, tzinfo=CST)
    arm = arm_midnight(now)
    assert arm.target_date == date(2026, 12, 12)
    assert arm.wake_at == datetime(2026, 12, 14, 0, 0, 0, tzinfo=CST)
    assert arm.wait_seconds == 3600.0


def test_midnight_boundary_wakeup_uses_armed_target_not_wakeup_date():
    """临界场景：00:00:20 arm，却到当天 23:59:59.9 才醒。

    固定目标日保证的是**确定性**：唤醒后处理的日期只由 arm 时刻决定，不会因为唤醒
    时刻漂移而变成另一个日子。本例中 arm 时「昨天」是 12-12，所以处理的就是 12-12
    （已完成 → 幂等跳过），而不是旧逻辑在唤醒后现算出的、同样错误且不可预测的日期。

    注意：单靠固定目标日**不能**补回被跳过的那一天——那要靠漏跑补偿
    （``missing_target_dates``，见下面的测试）。两者解决的是不同的问题。
    """
    armed_at = datetime(2026, 12, 13, 0, 0, 20, tzinfo=CST)
    arm = arm_midnight(armed_at)
    assert arm.target_date == date(2026, 12, 12)
    # 唤醒时刻（漂移了 ~24h）不影响目标日：目标日只由 arm 时刻决定
    woke_at = datetime(2026, 12, 13, 23, 59, 59, 900000, tzinfo=CST)
    assert woke_at.date() - timedelta(days=1) == date(2026, 12, 12)
    assert arm.target_date == armed_at.date() - timedelta(days=1)
    # 漂移后重新 arm：下一个目标日是被跳过的那一天，由补跑保证它不被遗漏
    rearm = arm_midnight(woke_at + timedelta(seconds=1))
    assert rearm.target_date == date(2026, 12, 13)


def test_arm_just_before_midnight_targets_previous_day():
    """23:59:59.9 arm → 下一个午夜是 1 毫秒后，目标日 = 当天 - 1。"""
    now = datetime(2026, 12, 20, 23, 59, 59, 900000, tzinfo=CST)
    arm = arm_midnight(now)
    assert arm.target_date == date(2026, 12, 19)
    assert arm.wake_at == datetime(2026, 12, 21, 0, 0, 0, tzinfo=CST)
    assert 0.0 <= arm.wait_seconds < 1.0


def test_arm_exactly_at_midnight_targets_previous_day():
    """00:00:00.000 整点 arm：下一个午夜是明天，目标日 = 昨天。"""
    now = datetime(2026, 12, 21, 0, 0, 0, 0, tzinfo=CST)
    arm = arm_midnight(now)
    assert arm.target_date == date(2026, 12, 20)
    assert arm.wake_at == datetime(2026, 12, 22, 0, 0, 0, tzinfo=CST)
    assert arm.wait_seconds == 86400.0


def test_arm_accepts_naive_datetime_as_local():
    arm = arm_midnight(datetime(2026, 12, 20, 15, 0, 0))
    assert arm.target_date == date(2026, 12, 19)


# ── 漏跑补偿：有界、正序、不含今天 ────────────────────────────────────────


def test_catchup_finds_missing_days_in_order():
    """已完成的日期不补，缺失的日期按时间正序补。"""
    today = date(2026, 12, 24)
    done = {"2026-12-22", "2026-12-23"}  # 最近两天正常
    missing = missing_target_dates(today=today, completed=done, max_per_tick=100)
    # 窗口 [12-17, 12-23]：只有 12-22、12-23 已完成，其余都缺失
    assert date(2026, 12, 20) in missing
    assert missing == sorted(missing), "必须按时间正序，先补最早的"
    # 默认单次上限下，较新的缺口要到第二个 tick 才轮到（先补更旧的）
    first_tick = missing_target_dates(today=today, completed=done)
    assert date(2026, 12, 20) not in first_tick
    assert first_tick == [date(2026, 12, 17), date(2026, 12, 18), date(2026, 12, 19)]


def test_catchup_excludes_today_and_days_outside_window():
    today = date(2026, 12, 24)
    done = {d.isoformat() for d in (today - timedelta(days=n) for n in range(1, 8))}
    missing = missing_target_dates(today=today, completed=done)
    assert missing == []
    # 今天永远不在候选里，即使它没有 job
    assert today not in missing_target_dates(today=today, completed=set())


def test_catchup_window_is_bounded():
    today = date(2026, 12, 24)
    missing = missing_target_dates(today=today, completed=set(), max_per_tick=100)
    assert len(missing) == 7
    assert min(missing) == today - timedelta(days=7)
    assert max(missing) == today - timedelta(days=1)


def test_catchup_limits_per_tick_and_keeps_oldest_first():
    today = date(2026, 12, 24)
    missing = missing_target_dates(today=today, completed=set())
    assert len(missing) == CATCHUP_MAX_PER_TICK
    # 总是先补最旧的缺口
    assert missing[0] == today - timedelta(days=7)


def test_catchup_respects_max_attempts():
    """反复失败的日子不再无限重试。"""
    today = date(2026, 12, 24)
    target = (today - timedelta(days=2)).isoformat()
    missing = missing_target_dates(
        today=today, completed=set(), attempts={target: CATCHUP_MAX_ATTEMPTS}, max_per_tick=100,
    )
    assert date.fromisoformat(target) not in missing
    # 未达上限的仍然重试
    missing2 = missing_target_dates(
        today=today, completed=set(), attempts={target: CATCHUP_MAX_ATTEMPTS - 1}, max_per_tick=100,
    )
    assert date.fromisoformat(target) in missing2


# ── 重复 claim / 陈旧 running 回收 ────────────────────────────────────────


def _job(day: date) -> ConsolidationJob:
    return ConsolidationJob(
        user_id="", job_type="daily_consolidation",
        job_key=f"daily:default:{day.isoformat()}:v1", pipeline_version="v1",
    )


def test_duplicate_claim_only_one_wins(tmp_path):
    store = MemoryStore(tmp_path / "memory.db")
    job = _job(date(2026, 12, 23))
    assert store.claim_job(job) is True
    # 重复 claim（同一进程内重入、或补跑与午夜任务撞车）都拿不到
    assert store.claim_job(job) is False
    assert store.claim_job(job) is False
    store.complete_job(job.job_key, {"ok": True})
    assert store.claim_job(job) is False
    store.close()


def test_failed_job_can_be_retried(tmp_path):
    store = MemoryStore(tmp_path / "memory.db")
    job = _job(date(2026, 11, 27))
    assert store.claim_job(job) is True
    store.fail_job(job.job_key, "summary_text exceeds 12000 characters")
    assert store.claim_job(job) is True
    store.close()


def test_fresh_running_job_is_not_reclaimed(tmp_path):
    """正在跑的 job（未超时）不能被另一个进程抢走。"""
    store = MemoryStore(tmp_path / "memory.db")
    job = _job(date(2026, 12, 23))
    assert store.claim_job(job) is True
    assert store.claim_job(job) is False
    store.close()


def test_stale_running_job_is_reclaimed(tmp_path):
    """进程中途被杀留下的 running 僵尸，超时后可以重新 claim。"""
    store = MemoryStore(tmp_path / "memory.db")
    job = _job(date(2026, 8, 5))
    assert store.claim_job(job) is True
    # 把 started_at 拨回 3 小时前
    conn = store._get_conn()
    conn.execute("UPDATE consolidation_jobs SET started_at=? WHERE job_key=?", (time.time() - 3 * 3600, job.job_key))
    conn.commit()
    assert store.claim_job(job) is True
    row = conn.execute("SELECT attempt_count FROM consolidation_jobs WHERE job_key=?", (job.job_key,)).fetchone()
    assert row["attempt_count"] == 2
    store.close()


def test_stale_reclaim_can_be_disabled(tmp_path):
    store = MemoryStore(tmp_path / "memory.db")
    job = _job(date(2026, 8, 5))
    assert store.claim_job(job) is True
    conn = store._get_conn()
    conn.execute("UPDATE consolidation_jobs SET started_at=? WHERE job_key=?", (time.time() - 3 * 3600, job.job_key))
    conn.commit()
    assert store.claim_job(job, stale_after=None) is False
    store.close()


def test_completed_daily_dates_and_attempts(tmp_path):
    store = MemoryStore(tmp_path / "memory.db")
    for day in (date(2026, 12, 22), date(2026, 12, 23)):
        job = _job(day)
        assert store.claim_job(job) is True
        store.complete_job(job.job_key, {"ok": True})
    failed = _job(date(2026, 12, 20))
    assert store.claim_job(failed) is True
    store.fail_job(failed.job_key, "boom")
    assert store.claim_job(failed) is True
    store.fail_job(failed.job_key, "boom again")

    assert store.completed_daily_dates(user_id="") == {"2026-12-22", "2026-12-23"}
    assert store.daily_attempts(user_id="") == {"2026-12-22": 1, "2026-12-23": 1, "2026-12-20": 2}
    store.close()


# ── 午夜循环使用固定目标日 ────────────────────────────────────────────────


@pytest.mark.anyio
async def test_midnight_loop_passes_armed_target_date(monkeypatch):
    """_midnight_loop 唤醒后传给 run_nightly_consolidation 的必须是 arm 时固定的日期。

    场景必须让「arm 时固定」与「唤醒后现算」给出**不同**日期，否则测试区分不了
    新旧实现：12-13 23:00 arm（目标日 = 12-12），但 sleep 漂移到 12-14 00:30 才醒。
    旧逻辑在唤醒后现算 ``date.today() - 1`` 会得到 12-13；新逻辑必须仍用 12-12。
    """
    import ethan.core.services.heartbeat as hb

    armed = datetime(2026, 12, 13, 23, 0, 0, tzinfo=CST)
    woke = datetime(2026, 12, 14, 0, 30, 0, tzinfo=CST)
    # 前提自检：这个场景确实能区分两种实现
    assert armed.date() - timedelta(days=1) == date(2026, 12, 12)
    assert woke.date() - timedelta(days=1) == date(2026, 12, 13)

    class _TwoShotDatetime:
        """第一次 now() 是 arm 时刻，之后都是唤醒时刻。"""

        calls = 0

        @classmethod
        def now(cls, tz=None):
            cls.calls += 1
            return armed if cls.calls == 1 else woke

    seen: list[date] = []

    async def fake_run(target_date=None):
        seen.append(target_date)
        raise asyncio.CancelledError()  # 跑完一轮就结束循环，避免测试挂死

    class _Store:
        def all_user_ids(self):
            return [""]

    async def fake_sleep(seconds):
        return None  # 立刻「唤醒」

    monkeypatch.setattr(hb, "datetime", _TwoShotDatetime)
    monkeypatch.setattr("ethan.core.timezone.get_local_timezone", lambda: CST)
    monkeypatch.setattr("ethan.core.users.get_user_store", _Store)
    monkeypatch.setattr("ethan.memory.nightly_consolidation.run_nightly_consolidation", fake_run)
    monkeypatch.setattr(hb.asyncio, "sleep", fake_sleep)

    with pytest.raises(asyncio.CancelledError):
        await hb._midnight_loop()

    assert seen == [date(2026, 12, 12)], "必须使用 arm 时固定的目标日，而不是唤醒后现算的日期"


@pytest.mark.anyio
async def test_catchup_task_runs_missing_dates(monkeypatch, tmp_path):
    """_catchup_nightly_consolidation 对每个用户找出缺口并逐日补跑。"""
    import ethan.core.paths as paths
    import ethan.core.services.heartbeat as hb

    monkeypatch.setattr(paths, "CONFIG_DIR", tmp_path)
    paths._vectors_db_migrated = False
    store = MemoryStore()
    for day in (date(2026, 12, 22), date(2026, 12, 23)):
        job = _job(day)
        assert store.claim_job(job) is True
        store.complete_job(job.job_key, {"ok": True})
    store.close()

    ran: list[date] = []

    async def fake_run(target_date=None):
        ran.append(target_date)
        return {"insights_added": 0}

    class _Store:
        def all_user_ids(self):
            return [""]

    monkeypatch.setattr("ethan.core.users.get_user_store", _Store)
    monkeypatch.setattr("ethan.memory.nightly_consolidation.run_nightly_consolidation", fake_run)
    monkeypatch.setattr("ethan.core.timezone.get_local_timezone", lambda: CST)
    monkeypatch.setattr(hb, "datetime", _FixedNow)

    await hb._catchup_nightly_consolidation()
    paths._vectors_db_migrated = False

    # 窗口 [12-17, 12-23]，已完成 12-22/12-23；单次上限 3 条，按正序
    assert ran == [date(2026, 12, 17), date(2026, 12, 18), date(2026, 12, 19)]


@pytest.mark.anyio
async def test_catchup_task_swallows_errors(monkeypatch, tmp_path):
    """补跑出错只记日志，不拖垮同一 tick 的其他维护任务。"""
    import ethan.core.paths as paths
    import ethan.core.services.heartbeat as hb

    monkeypatch.setattr(paths, "CONFIG_DIR", tmp_path / "does" / "not" / "exist")
    paths._vectors_db_migrated = False

    class _Boom:
        def all_user_ids(self):
            raise RuntimeError("user store down")

    monkeypatch.setattr("ethan.core.users.get_user_store", _Boom)
    await hb._catchup_nightly_consolidation()  # 不应抛出
    paths._vectors_db_migrated = False


class _FixedNow:
    """``heartbeat`` 模块里 ``datetime`` 的替身：``now()`` 永远返回固定时刻。"""

    _now: datetime = datetime(2026, 12, 24, 12, 0, 0, tzinfo=CST)

    @classmethod
    def now(cls, tz=None):
        return cls._now




# ── 补跑查询不得阻塞事件循环 ──────────────────────────────────────────────


@pytest.mark.anyio
async def test_catchup_gap_query_runs_off_the_event_loop(monkeypatch):
    """查询缺口用的是同步 sqlite 连接，库被锁时要等很久；它必须在线程里跑。

    直接在事件循环里调用的话，等待期间服务无法响应任何请求。

    这里替换的是 heartbeat 模块自己的 ``_missing_dates_for_user``，而不是
    ``MemoryStore`` 类：后者被很多模块在顶层各自绑定，替换它会干扰别的测试。
    """
    import ethan.core.services.heartbeat as hb

    def slow_gap_query(uid, today):
        time.sleep(0.5)  # 模拟等锁
        return []

    ticks: list[float] = []

    async def ticker():
        while True:
            ticks.append(time.time())
            await asyncio.sleep(0.02)

    tick_task = asyncio.create_task(ticker())
    monkeypatch.setattr(hb, "_missing_dates_for_user", slow_gap_query)
    try:
        await hb._catchup_nightly_consolidation()
    finally:
        tick_task.cancel()

    # 查询睡了 0.5 秒；事件循环若被阻塞，这期间一次 tick 都不会有
    assert len(ticks) >= 10, f"事件循环在查询期间被阻塞，只有 {len(ticks)} 次 tick"


# ── 从 job_key 反解日期：user_id 含特殊字符时也要正确 ─────────────────────


@pytest.mark.parametrize("uid", ["alice", "a:b", "team:x:y", "pct%", "under_", ""])
def test_completed_dates_and_attempts_survive_awkward_user_ids(tmp_path, uid):
    """job_key 是 daily:<user>:<date>:<pipeline>。user_id 里有冒号时不能被当成日期，
    有 LIKE 通配符时也不能匹配到别的用户。"""
    from ethan.memory.admission import daily_job_key

    def job_for(day: date) -> ConsolidationJob:
        return ConsolidationJob(
            user_id=uid, job_type="daily_consolidation",
            job_key=daily_job_key(uid, day.isoformat()), pipeline_version="v1",
        )

    store = MemoryStore(tmp_path / "memory.db")
    done = job_for(date(2026, 12, 22))
    assert store.claim_job(done) is True
    store.complete_job(done.job_key, {"ok": True})
    retried = job_for(date(2026, 12, 20))
    assert store.claim_job(retried) is True
    store.fail_job(retried.job_key, "boom")
    assert store.claim_job(retried) is True
    store.fail_job(retried.job_key, "boom again")

    assert store.completed_daily_dates(user_id=uid) == {"2026-12-22"}
    assert store.daily_attempts(user_id=uid) == {"2026-12-22": 1, "2026-12-20": 2}
    store.close()


def test_daily_job_queries_do_not_leak_across_users_with_shared_prefixes(tmp_path):
    """前缀相近的 user_id（a 与 a:b）不能互相看到对方的 job。"""
    from ethan.memory.admission import daily_job_key

    store = MemoryStore(tmp_path / "memory.db")
    for uid, day in (("a", "2026-12-22"), ("a:b", "2026-12-23"), ("ab", "2026-12-21")):
        job = ConsolidationJob(
            user_id=uid, job_type="daily_consolidation",
            job_key=daily_job_key(uid, day), pipeline_version="v1",
        )
        assert store.claim_job(job) is True
        store.complete_job(job.job_key, {"ok": True})

    assert store.completed_daily_dates(user_id="a") == {"2026-12-22"}
    assert store.completed_daily_dates(user_id="a:b") == {"2026-12-23"}
    assert store.completed_daily_dates(user_id="ab") == {"2026-12-21"}
    store.close()
