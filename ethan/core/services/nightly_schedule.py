"""夜间记忆整理的调度纯逻辑：固定目标日 + 有界幂等补跑。

为什么单独成模块
----------------
``heartbeat._midnight_loop`` 过去在**唤醒之后**才用 ``date.today() - 1`` 推导目标日，
而 Mac 睡眠/唤醒会让 ``asyncio.sleep`` 的实际唤醒时刻偏离计划（实测漂移近 24 小时，
落到 23:59:59.9）。于是「处理哪一天」取决于机器何时醒来，无法从 arm 日志推断；
更糟的是，任务跑完后循环按「当前」时间重新 arm，被错过的那一整段时间再也没人
处理——被跳过的那一整个目标日就这样丢了。

两处修正，都不引入新的调度框架，各解决一个问题：

1. **arm 时固定目标日**解决**不确定性**：计算等待时长的同一瞬间把目标日定下来，
   唤醒后原样使用。处理的日期只由 arm 时刻决定，与实际唤醒时刻无关。
   注意它本身**不补回**已经错过的日子——在上面那个实测场景里，固定下来的目标日
   与唤醒后现算的恰好是同一天。
2. **有界补跑**解决**漏跑**：复用现有心跳 tick，对照 job 表里已完成的日期，把窗口内
   缺失的目标日逐日交给同一个 ``run_nightly_consolidation(date)``。claim 幂等保证
   不会重做。被跳过的目标日靠这一步补回。

本模块只有纯函数（时间与「已完成日期集合」都由调用方传入），不碰 IO，
便于用合成数据验证午夜临界与漏跑补偿。
"""
from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import Iterable
from zoneinfo import ZoneInfo

logger = logging.getLogger(__name__)

# 补跑窗口：最多回看这么多天。窗口外的缺口不再追——太久远的会话多半已归档，
# 而且一次补几十天会长时间占着 LLM/embedding 配额。
CATCHUP_WINDOW_DAYS = 7
# 单次 tick 最多补几天，避免刚恢复时一个 tick 里连跑十几个夜间任务。
CATCHUP_MAX_PER_TICK = 3
# 同一个缺失日最多补跑几次。没有上限时，一个「数据本身导致必失败」的日子会在
# 窗口内被每个 tick（默认 10 分钟）重试一次，连续 7 天白烧 LLM 配额。
CATCHUP_MAX_ATTEMPTS = 3

__all__ = [
    "CATCHUP_WINDOW_DAYS",
    "CATCHUP_MAX_PER_TICK",
    "CATCHUP_MAX_ATTEMPTS",
    "MidnightArm",
    "arm_midnight",
    "missing_target_dates",
]


@dataclass(frozen=True)
class MidnightArm:
    """一次 midnight arm 的结果：睡多久 + 醒来后处理哪一天。"""

    target_date: date
    wake_at: datetime
    wait_seconds: float


def arm_midnight(
    now: datetime,
    *,
    tz: ZoneInfo | None = None,
) -> MidnightArm:
    """在 ``now`` 这一刻固定「下一个本地午夜」及其目标日。

    ``now`` 应为带时区的本地时间；不带时区时按 ``tz``（默认 Asia/Shanghai）解释。
    目标日 = ``now`` 的本地日期 - 1 天，**在 arm 时确定**，与实际唤醒时刻无关。
    """
    local = now if now.tzinfo is not None else now.replace(tzinfo=tz or ZoneInfo("Asia/Shanghai"))
    target = local.date() - timedelta(days=1)
    midnight = local.replace(hour=0, minute=0, second=0, microsecond=0)
    wake = midnight if midnight > local else midnight + timedelta(days=1)
    return MidnightArm(target_date=target, wake_at=wake, wait_seconds=(wake - local).total_seconds())


def missing_target_dates(
    *,
    today: date,
    completed: Iterable[str],
    attempts: dict[str, int] | None = None,
    window_days: int = CATCHUP_WINDOW_DAYS,
    max_per_tick: int = CATCHUP_MAX_PER_TICK,
    max_attempts: int = CATCHUP_MAX_ATTEMPTS,
) -> list[date]:
    """返回需要补跑的目标日，按时间正序（先补最早的）。

    候选范围是 ``[today - window_days, today - 1]``——**不含今天**：今天的会话还在
    产生，午夜任务要等它结束才有完整输入。``completed`` 是 job 表里已 completed 的
    ``local_date`` 集合；不在这个集合里的日子视为缺失。

    ``attempts`` 是每个 ``local_date`` 已有的尝试次数（job 表的 ``attempt_count``）。
    达到 ``max_attempts`` 的日子不再重试——它多半是数据本身导致必失败，需要人来看，
    而不是让每个 tick 都去撞一次。

    ``max_per_tick`` 限制单次返回条数；剩下的留给下一次 tick（返回值按正序截断，
    所以总是先补最旧的缺口）。
    """
    done = set(completed)
    tried = attempts or {}
    oldest = today - timedelta(days=max(1, int(window_days)))
    missing: list[date] = []
    day = oldest
    while day < today:
        iso = day.isoformat()
        if iso not in done and int(tried.get(iso, 0)) < max(1, int(max_attempts)):
            missing.append(day)
        day += timedelta(days=1)
    limit = max(1, int(max_per_tick))
    return missing[:limit]
