"""MemoryStore 的 summaries 分组（mixin）。

由 store.py 按职责机械拆分，方法体保持原样；MemoryStore 在 store.py 组合这些 mixin。
"""
from __future__ import annotations

import json
import logging
from typing import Any

from ethan.memory.records import (
    DailySummary,
)

logger = logging.getLogger(__name__)

_SCHEMA_VERSION = "4"
DAILY_SUMMARY_DATES_MAX = 3660


class SummaryMixin:
    def upsert_daily_summary(self, summary: DailySummary) -> str:
        with self.transaction() as conn:
            conn.execute("""
                INSERT INTO daily_summaries(
                    id,user_id,local_date,pipeline_version,memory_domain,summary_text,
                    structured_data,source_from,source_until,created_at,updated_at
                ) VALUES (?,?,?,?,?,?,?,?,?,?,?)
                ON CONFLICT(user_id,local_date,pipeline_version,memory_domain) DO UPDATE SET
                    summary_text=excluded.summary_text,
                    structured_data=excluded.structured_data,
                    source_from=excluded.source_from,
                    source_until=excluded.source_until,
                    updated_at=excluded.updated_at
            """, (
                summary.id,summary.user_id,summary.local_date,summary.pipeline_version,
                summary.memory_domain,summary.summary_text,self._json(summary.structured_data),
                summary.source_from,summary.source_until,summary.created_at,summary.updated_at,
            ))
            row = conn.execute("""
                SELECT id FROM daily_summaries WHERE user_id=? AND local_date=?
                  AND pipeline_version=? AND memory_domain=?
            """, (summary.user_id, summary.local_date, summary.pipeline_version, summary.memory_domain)).fetchone()
        return row["id"]

    def count_daily_summaries(self, *, memory_domain: str | None = None) -> int:
        """日摘要总数。

        过滤口径必须与 `list_daily_summaries` 完全一致 —— 前端拿 `total` 算
        「还有没有下一页」，两者不自洽就会少翻一页或多转一次圈。
        """
        if memory_domain:
            row = self._get_conn().execute(
                "SELECT COUNT(*) AS n FROM daily_summaries WHERE memory_domain=?",
                (memory_domain,),
            ).fetchone()
        else:
            row = self._get_conn().execute("SELECT COUNT(*) AS n FROM daily_summaries").fetchone()
        return int(row["n"])

    def list_daily_summaries(
        self, *, memory_domain: str | None = None, limit: int = 30, offset: int = 0
    ) -> list[dict[str, Any]]:
        if memory_domain:
            rows = self._get_conn().execute("""
                SELECT * FROM daily_summaries WHERE memory_domain=?
                ORDER BY local_date DESC LIMIT ? OFFSET ?
            """, (memory_domain, limit, offset)).fetchall()
        else:
            rows = self._get_conn().execute("""
                SELECT * FROM daily_summaries ORDER BY local_date DESC, memory_domain
                LIMIT ? OFFSET ?
            """, (limit, offset)).fetchall()
        result = []
        for row in rows:
            item = dict(row)
            item["structured_data"] = json.loads(item["structured_data"] or "{}")
            result.append(item)
        return result

    def get_daily_summary(
        self, local_date: str, *, memory_domain: str | None = None
    ) -> list[dict[str, Any]]:
        rows = self.list_daily_summaries(memory_domain=memory_domain, limit=366)
        return [row for row in rows if row["local_date"] == local_date]

    def list_daily_summary_dates(
        self, *, memory_domain: str | None = None, limit: int = DAILY_SUMMARY_DATES_MAX
    ) -> tuple[list[str], int]:
        """存在日摘要的 local_date（倒序去重），返回 `(最近 N 天, 去重总数)`。

        ⚠️ 第一个元素是**受 [limit] 截断后的最近 N 天**，不是全集。第二个元素是
        去重后的真实天数，所以 `len(dates) < total` 即表示「还有更早的日期没返回」。
        不要拿 `len(dates)` 当总数。

        总数用同一条 SQL 的 `COUNT(*) OVER ()` 窗口函数取，而不是另发一条
        `COUNT(DISTINCT ...)`：两条查询不在同一个事务里，中间若有日结/心跳写入一条
        日摘要，总数和返回条数就会对不上，`truncated` 会误报或漏报。窗口函数在
        同一次扫描里算完，没有这个缝隙，也省一条查询。

        给前端日历用：让「没有摘要的日子」置灰不可选。默认 [DAILY_SUMMARY_DATES_MAX]
        （≈10 年）远大于实际使用年限，正常不会截断。

        单独走一条 `GROUP BY` 而不是复用 `list_daily_summaries` 再过滤 —— 后者会把
        每条摘要的正文（动辄几 KB）全读进内存，而这里只要日期串。

        窗口函数在 LIMIT **之前**求值，所以 total 拿到的是截断前的完整去重天数 ——
        这正是我们要的「是否还有更早的」判据。
        """
        if memory_domain:
            rows = self._get_conn().execute("""
                SELECT local_date, COUNT(*) OVER () AS total
                FROM daily_summaries WHERE memory_domain=?
                GROUP BY local_date ORDER BY local_date DESC LIMIT ?
            """, (memory_domain, limit)).fetchall()
        else:
            rows = self._get_conn().execute("""
                SELECT local_date, COUNT(*) OVER () AS total
                FROM daily_summaries
                GROUP BY local_date ORDER BY local_date DESC LIMIT ?
            """, (limit,)).fetchall()
        dates = [row["local_date"] for row in rows]
        total = int(rows[0]["total"]) if rows else 0
        return dates, total

