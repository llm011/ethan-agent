"""Query 时间表达式解析 —— 把「上周那个决定」变成一个时间窗。

为什么需要：召回的两条通道（FTS/LIKE 精确 + 向量语义）都只看「像不像」和
「词对不对」，问「上周那个决定」和「上个月」召回结果完全一样。而
`decay.rank_decay_factor` 只是软降权，且对 Tier A（user scope / identity /
preference / relationship / companion 域）恒返回 1.0 —— 实测库里绝大多数记忆
是 user scope，等于**根本不参与衰减**。所以时间维度目前是缺的。

本模块只做一件事：纯规则把 query 里的中文/英文相对时间表达式解析成
`(start_ts, end_ts)`。零 LLM、零新依赖（不引入 dateparser，规则覆盖不了就
返回 None，让召回退化成现状 —— 宁可不受时间窗约束，也不能误收窄）。

**刻意保守**：解析不出返回 None。误加窗口会砍掉真值（漏召回），代价远高于
不加窗口（多几条噪声）。窗口只收窄，不放大。

时区：本地时区（`ethan.core.timezone.get_local_timezone`），与记忆
created_at 的写入时刻同一口径。

覆盖范围（都返回闭区间 [start, end)）：

    今天 / 昨天 / 前天 / 大前天
    本周 / 这周 / 上周 / 上上周
    这个月 / 本月 / 上个月 / 上上个月
    今年 / 去年
    N 天前 / N 周前 / N 个月前 / N 小时前
    最近 N 天 / 近 N 天 / 过去 N 天
    N 月 N 日 / N月N号（当年，不跨年）

不支持：模糊词（「最近」「前阵子」「之前」）—— 它们的窗口宽度无定义，
强行给窗口等于猜。不支持具体年份的绝对日期（「2025 年 3 月」）——
库里的记忆时间跨度有限，跨年查询罕见，加了反而增加误解析面。
"""
from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from datetime import datetime, timedelta

logger = logging.getLogger(__name__)

# 中文数字 → 阿拉伯数字。只覆盖表达式里可能出现的范围；「两」按 2 处理。
_CN_DIGITS = {
    "零": 0, "〇": 0, "一": 1, "二": 2, "两": 2, "俩": 2, "三": 3, "四": 4,
    "五": 5, "六": 6, "七": 7, "八": 8, "九": 9,
}
_SECONDS_PER_DAY = 86400.0


@dataclass(frozen=True)
class Timeframe:
    """解析出的时间窗，`start <= ts < end`。

    `matched` 是命中的原文片段，供日志/评测定位（哪个词触发了窗口）。
    """

    start: float
    end: float
    matched: str

    def contains(self, ts: float) -> bool:
        return self.start <= ts < self.end

    def __repr__(self) -> str:  # pragma: no cover - 调试用
        return (
            f"Timeframe({datetime.fromtimestamp(self.start):%Y-%m-%d %H:%M} → "
            f"{datetime.fromtimestamp(self.end):%Y-%m-%d %H:%M}, {self.matched!r})"
        )


def _to_int(token: str) -> int | None:
    """把「3」「三」「十五」「二十」解析成 int。解析不了返回 None。"""
    token = token.strip()
    if not token:
        return None
    if token.isdigit():
        return int(token)
    if token in _CN_DIGITS:
        return _CN_DIGITS[token]
    # 十 / 十五 / 二十 / 二十五 / 一百
    if "十" in token:
        head, _, tail = token.partition("十")
        tens = _CN_DIGITS.get(head, 1) if head else 1
        ones = _CN_DIGITS.get(tail, 0) if tail else 0
        if tail and tail not in _CN_DIGITS:
            return None
        if head and head not in _CN_DIGITS:
            return None
        return tens * 10 + ones
    return None


def _day_bounds(day: datetime) -> tuple[float, float]:
    """某一天的 [00:00, 次日 00:00)。"""
    start = day.replace(hour=0, minute=0, second=0, microsecond=0)
    return start.timestamp(), (start + timedelta(days=1)).timestamp()


def _week_bounds(now: datetime, offset_weeks: int) -> tuple[float, float]:
    """相对当前周的时间窗。周一为一周之始（国内习惯）。

    offset_weeks=0 本周，-1 上周，-2 上上周。
    """
    monday = now.replace(hour=0, minute=0, second=0, microsecond=0) - timedelta(days=now.weekday())
    start = monday + timedelta(weeks=offset_weeks)
    return start.timestamp(), (start + timedelta(days=7)).timestamp()


def _month_bounds(now: datetime, offset_months: int) -> tuple[float, float]:
    """相对当前月的时间窗。offset_months=0 本月，-1 上月，-2 上上月。"""
    total = now.year * 12 + (now.month - 1) + offset_months
    year, month = divmod(total, 12)
    start = now.replace(year=year, month=month + 1, day=1,
                        hour=0, minute=0, second=0, microsecond=0)
    # 下个月 1 号：走同样的月偏移，避免 12 月的 overflow
    total_end = year * 12 + month + 1
    year_end, month_end = divmod(total_end, 12)
    end = start.replace(year=year_end, month=month_end + 1, day=1)
    return start.timestamp(), end.timestamp()


def _year_bounds(now: datetime, offset_years: int) -> tuple[float, float]:
    year = now.year + offset_years
    start = now.replace(year=year, month=1, day=1, hour=0, minute=0, second=0, microsecond=0)
    end = start.replace(year=year + 1)
    return start.timestamp(), end.timestamp()


# ── 规则表 ────────────────────────────────────────────────────────
#
# 每条规则是 (正则, handler)。handler 收 (now, match) 返回 (start, end)，
# 返回 None 表示这条不适用（继续试下一条）。顺序即优先级：**具体优先于宽泛**。
#
# 「上个月」和「N 个月前」都是月份窗口，但前者锚定自然月、后者锚定滚动区间，
# 语义不同，所以分开写。

def _rel_days(now: datetime, match: re.Match) -> tuple[float, float] | None:
    """今天 / 昨天 / 前天 / 大前天。"""
    word = match.group(0)
    offset = {"今天": 0, "今日": 0, "昨天": -1, "昨日": -1, "前天": -2, "大前天": -3}.get(word)
    if offset is None:
        return None
    return _day_bounds(now + timedelta(days=offset))


def _rel_week(now: datetime, match: re.Match) -> tuple[float, float] | None:
    word = match.group(0)
    offset = {"本周": 0, "这周": 0, "这星期": 0, "本星期": 0,
              "上周": -1, "上星期": -1, "上上周": -2}.get(word)
    if offset is None:
        return None
    return _week_bounds(now, offset)


def _rel_month(now: datetime, match: re.Match) -> tuple[float, float] | None:
    word = match.group(0)
    offset = {"本月": 0, "这个月": 0, "上个月": -1, "上月": -1, "上上个月": -2}.get(word)
    if offset is None:
        return None
    return _month_bounds(now, offset)


def _rel_year(now: datetime, match: re.Match) -> tuple[float, float] | None:
    word = match.group(0)
    offset = {"今年": 0, "本年": 0, "去年": -1, "上年": -1}.get(word)
    if offset is None:
        return None
    return _year_bounds(now, offset)


def _n_units_ago(now: datetime, match: re.Match) -> tuple[float, float] | None:
    """「N 天前」「N 周前」「N 个月前」「N 小时前」—— 滚动窗口，锚在 now。

    窗口右端锚在 now，左端按单位回溯 —— 用户说「3 天前的决定」通常是想找
    那段时间的事，而精确到某一天会漏掉当天早些时候的记录。

    「N 个月前」是个例外：左端取 **N 个自然月前的月初**，不是 now - 30N 天。
    理由是中文里「3 个月前」多半指「那个月」，与「上个月」同一族语义；按 90 天
    滚动会算出 12-12 → 09-13 这种非自然月边界，用户自己都对不上。
    """
    n = _to_int(match.group("n"))
    if n is None or n <= 0:
        return None
    unit = match.group("unit")
    if unit in ("天", "日"):
        return (now - timedelta(days=n)).timestamp(), now.timestamp()
    if unit in ("周", "星期", "礼拜"):
        return (now - timedelta(weeks=n)).timestamp(), now.timestamp()
    if unit in ("个月", "月"):
        return _month_bounds(now, -n)[0], now.timestamp()
    if unit == "小时":
        return (now - timedelta(hours=n)).timestamp(), now.timestamp()
    return None


def _recent_n_days(now: datetime, match: re.Match) -> tuple[float, float] | None:
    """「最近/近/过去 N 天|周|个月|小时」—— 滚动窗口，锚在 now。

    「个月」走自然月对齐（与「N 个月前」同口径），其余按单位滚动。
    """
    n = _to_int(match.group("n"))
    if n is None or n <= 0:
        return None
    unit = match.group("unit")
    if unit in ("天", "日"):
        return (now - timedelta(days=n)).timestamp(), now.timestamp()
    if unit in ("周", "星期", "礼拜"):
        return (now - timedelta(weeks=n)).timestamp(), now.timestamp()
    if unit in ("个月", "月"):
        return _month_bounds(now, -n)[0], now.timestamp()
    if unit == "小时":
        return (now - timedelta(hours=n)).timestamp(), now.timestamp()
    return None


def _abs_month_day(now: datetime, match: re.Match) -> tuple[float, float] | None:
    """「12 月 5 日」「3月5号」—— 当年，不跨年。

    带年份的写法（「2025 年 3 月 5 日」）不支持，也不允许退化成「当年」：
    正则只吃到「3 月 5 日」的话会静默把 2025 解析成今年，宁可返回 None。
    """
    if re.search(r"(?:19|20)\d{2}\s*年\s*$", match.string[: match.start()]):
        return None
    month, day = _to_int(match.group("month")), _to_int(match.group("day"))
    if month is None or day is None:
        return None
    try:
        target = now.replace(month=month, day=day, hour=0, minute=0, second=0, microsecond=0)
    except ValueError:
        return None  # 2 月 30 日之类
    return _day_bounds(target)


_NUM = r"(?P<n>\d+|[零〇一二两俩三四五六七八九十]{1,3})"

_RULES: list[tuple[re.Pattern[str], object]] = [
    # 绝对日期放最前：「12 月 5 日」里的「月」不能被相对月规则吃掉。
    (re.compile(r"(?P<month>\d{1,2}|[一二三四五六七八九十]{1,2})\s*月\s*(?P<day>\d{1,2}|[一二三四五六七八九十]{1,2})\s*[日号]"), _abs_month_day),
    # 「N 天前」类必须排在「今天/昨天」之前吗？不需要——两者不重叠。
    # 但「最近 N 天」必须排在「最近」相关的宽泛规则之前（本模块没有宽泛「最近」规则）。
    (re.compile(r"(?:最近|近|过去)\s*" + _NUM + r"\s*(?P<unit>天|日|周|星期|礼拜|个月|月|小时)"), _recent_n_days),
    (re.compile(_NUM + r"\s*(?P<unit>天|日|周|星期|礼拜|个月|月|小时)\s*前"), _n_units_ago),
    # 长词优先：「上上周」必须在「上周」之前匹配，否则正则会先吃掉「上周」，
    # 剩下孤立的「上」。同理「大前天」先于「前天」，「上上个月」先于「上个月」。
    (re.compile(r"大前天|前天|昨天|昨日|今天|今日"), _rel_days),
    (re.compile(r"上上周|上星期|上周|本周|这星期|这周|本星期"), _rel_week),
    (re.compile(r"上上个月|上个月|上月|这个月|本月"), _rel_month),
    (re.compile(r"去年|上年|今年|本年"), _rel_year),
]


def parse_timeframe(query: str, *, now: datetime | None = None) -> Timeframe | None:
    """解析 query 里的时间表达式，返回时间窗；解析不出返回 None。

    `now` 只供测试注入（固定「现在」才能断言窗口）。生产传 None 走本地时区
    的当前时刻。
    """
    if not query or not query.strip():
        return None
    try:
        if now is None:
            from ethan.core.timezone import get_local_timezone

            now = datetime.now(get_local_timezone())
    except Exception:
        logger.debug("[Timeframe] timezone unavailable", exc_info=True)
        return None

    for pattern, handler in _RULES:
        match = pattern.search(query)
        if match is None:
            continue
        try:
            bounds = handler(now, match)  # type: ignore[operator]
        except Exception:
            logger.debug("[Timeframe] handler failed for %r", match.group(0), exc_info=True)
            continue
        if bounds is None:
            continue
        start, end = bounds
        if end <= start:
            continue
        return Timeframe(start=start, end=end, matched=match.group(0))
    return None
