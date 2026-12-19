"""多段 cron 表达式的重叠检测。

同一任务的多段 cron 取并集触发；若两段存在共同的触发时刻，同一时间会重复
执行任务，因此创建/修改时拒绝重叠组合。

判定与 APScheduler ``CronTrigger.from_crontab`` 的实际语义保持一致：
- 各字段（月、日、星期、时、分）独立过滤后取 AND；星期数字 0=周一 … 6=周日；
- 在覆盖完整 28 年星期循环（含闰年 2/29 全部星期组合）的窗口内枚举可达日期；
- 只要存在共同日期、共同小时、共同分钟，就认为两段存在重叠。
"""
from datetime import date, datetime, timedelta


# 28 年完整覆盖公历星期循环（含 2/29 的全部星期组合），避免遗漏低频组合。
_WINDOW_START = date(2000, 1, 1)
_WINDOW_END = date(2028, 1, 1)
_SCAN_DATES = tuple(
    _WINDOW_START + timedelta(days=offset)
    for offset in range((_WINDOW_END - _WINDOW_START).days)
)


def _matches(field, value) -> bool:
    """字段是否匹配该日期/时间。APScheduler 的 get_next_value 返回 >= 当前值的最小匹配值。"""
    return field.get_next_value(value) == field.get_value(value)


def _cron_signature(trigger) -> tuple[frozenset, frozenset, frozenset]:
    """计算 trigger 的可达日期/小时/分钟集合。"""
    fields = {field.name: field for field in trigger.fields}
    month_field = fields["month"]
    day_field = fields["day"]
    dow_field = fields["day_of_week"]
    hour_field = fields["hour"]
    minute_field = fields["minute"]

    dates = frozenset(
        value
        for value in _SCAN_DATES
        if _matches(month_field, value)
        and _matches(day_field, value)
        and _matches(dow_field, value)
    )
    hours = frozenset(
        hour
        for hour in range(24)
        if _matches(hour_field, datetime(2025, 1, 1, hour, 0))
    )
    minutes = frozenset(
        minute
        for minute in range(60)
        if _matches(minute_field, datetime(2025, 1, 1, 0, minute))
    )
    return dates, hours, minutes


def find_overlapping_cron_pair(triggers) -> tuple[int, int] | None:
    """返回第一对存在共同触发时刻的 trigger 下标；无重叠返回 None。"""
    signatures = [_cron_signature(trigger) for trigger in triggers]
    for i in range(len(signatures)):
        dates_i, hours_i, minutes_i = signatures[i]
        if not dates_i:
            continue
        for j in range(i + 1, len(signatures)):
            dates_j, hours_j, minutes_j = signatures[j]
            if (
                not dates_i.isdisjoint(dates_j)
                and not hours_i.isdisjoint(hours_j)
                and not minutes_i.isdisjoint(minutes_j)
            ):
                return i, j
    return None


def validate_cron_overlap(exprs: list[str], triggers) -> None:
    """多段 cron 存在重叠触发时刻时抛 ValueError（消息带段号与原表达式）。"""
    if len(triggers) < 2:
        return
    pair = find_overlapping_cron_pair(triggers)
    if pair is None:
        return
    first, second = pair
    raise ValueError(
        f"时间段 {first + 1}（{exprs[first]}）与时间段 {second + 1}（{exprs[second]}）存在重叠的触发时间"
    )
