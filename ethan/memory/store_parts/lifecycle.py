"""MemoryStore 的 lifecycle 分组（mixin）。

由 store.py 按职责机械拆分，方法体保持原样；MemoryStore 在 store.py 组合这些 mixin。
"""
from __future__ import annotations

import logging
import time
from typing import Any

from ethan.memory.records import (
    MemoryRecord,
    MemoryStatus,
)

logger = logging.getLogger(__name__)

_SCHEMA_VERSION = "4"
DAILY_SUMMARY_DATES_MAX = 3660


class LifecycleMixin:
    def set_status(self, memory_id: str, status: str) -> None:
        status = MemoryStatus(status).value
        with self.transaction() as conn:
            row = conn.execute("SELECT * FROM memories WHERE id=?", (memory_id,)).fetchone()
            if not row:
                raise KeyError(memory_id)
            record = self._record_from_row(row)
            if status == MemoryStatus.ACTIVE.value:
                evidence = conn.execute(
                    "SELECT 1 FROM memory_evidence WHERE memory_id=? LIMIT 1", (memory_id,)
                ).fetchone()
                if not evidence:
                    raise ValueError("active memory requires evidence")
            now = time.time()
            record.status = status
            record.updated_at = now
            if status == MemoryStatus.DORMANT.value:
                # 转入休眠写时间戳——180 天硬遗忘窗口（decay._forget_long_dormant）靠它判定
                record.dormant_at = now
                conn.execute(
                    "UPDATE memories SET status=?, dormant_at=?, updated_at=? WHERE id=?",
                    (status, now, now, memory_id),
                )
            elif row["dormant_at"] is not None:
                # 从 dormant 迁出（唤醒/转 expired 等）时清掉休眠时间戳
                record.dormant_at = None
                conn.execute(
                    "UPDATE memories SET status=?, dormant_at=NULL, updated_at=? WHERE id=?",
                    (status, now, memory_id),
                )
            else:
                conn.execute(
                    "UPDATE memories SET status=?, updated_at=? WHERE id=?",
                    (status, now, memory_id),
                )
            self._sync_fts(conn, record)

    def forget_memory(self, memory_id: str) -> None:
        with self.transaction() as conn:
            row = conn.execute("SELECT * FROM memories WHERE id=?", (memory_id,)).fetchone()
            if not row:
                raise KeyError(memory_id)
            now = time.time()
            conn.execute("""
                UPDATE memories SET status=?, content='[forgotten]', structured_data='{}',
                    forgotten_at=?, updated_at=? WHERE id=?
            """, (MemoryStatus.FORGOTTEN.value, now, now, memory_id))
            conn.execute(
                "UPDATE memory_evidence SET source_quote='[forgotten]', quote_hash=? WHERE memory_id=?",
                (self._quote_hash("[forgotten]"), memory_id),
            )
            if self._fts_available:
                conn.execute("DELETE FROM memory_fts WHERE memory_id=?", (memory_id,))
        # 向量索引同步删除:vec_items.text 留有原文,不删等于没脱敏
        from ethan.memory.memory_vectors import remove_memory_index
        remove_memory_index(memory_id, db_path=self._db_path)

    def delete_memory(self, memory_id: str) -> bool:
        with self.transaction() as conn:
            if self._fts_available:
                conn.execute("DELETE FROM memory_fts WHERE memory_id=?", (memory_id,))
            cursor = conn.execute("DELETE FROM memories WHERE id=?", (memory_id,))
        from ethan.memory.memory_vectors import remove_memory_index
        remove_memory_index(memory_id, db_path=self._db_path)
        return cursor.rowcount > 0

    def bulk_set_dormant(self, memory_ids: list[str]) -> int:
        """active → dormant 批量（Tier B 项目休眠归档）。单事务 bulk UPDATE + 批量
        FTS 删除；向量索引不动——同夜 reindex_all 只重灌 active 自然清除，召回侧
        status 复查兜住白天窗口。只迁移 status=active 的行，幂等。返回实际迁移数。
        """
        if not memory_ids:
            return 0
        now = time.time()
        with self.transaction() as conn:
            changed = 0
            for start in range(0, len(memory_ids), 500):  # SQLite 999 变量上限防御
                ids = memory_ids[start : start + 500]
                placeholders = ",".join("?" * len(ids))
                cursor = conn.execute(
                    f"UPDATE memories SET status=?, dormant_at=?, updated_at=? "
                    f"WHERE id IN ({placeholders}) AND status=?",
                    (MemoryStatus.DORMANT.value, now, now, *ids, MemoryStatus.ACTIVE.value),
                )
                changed += cursor.rowcount
                if self._fts_available:
                    conn.execute(
                        f"DELETE FROM memory_fts WHERE memory_id IN ({placeholders})", ids
                    )
        return changed

    def wake_memories(self, memory_ids: list[str]) -> int:
        """dormant → active。逐条走 set_status（含 evidence 完整性检查与 FTS 恢复），
        再显式重建向量索引——set_status 不碰向量，等夜间 reindex 最多滞后 24h，
        唤醒的记忆应立即参与语义召回。返回唤醒数。
        """
        woken = 0
        for memory_id in memory_ids:
            record = self.get_memory(memory_id)
            if record is None or record.status != MemoryStatus.DORMANT.value:
                continue
            try:
                self.set_status(memory_id, MemoryStatus.ACTIVE.value)
            except (ValueError, KeyError) as exc:
                # ValueError: evidence 被清（理论上 dormant 不脱敏不会发生）
                # KeyError: record 并发删除（极端场景）
                # 两种情况跳过而非中断整批
                logger.warning("wake skipped for %s: %s: %s", memory_id, type(exc).__name__, exc)
                continue
            try:
                from ethan.memory.memory_vectors import index_memory

                index_memory(self.get_memory(memory_id), db_path=self._db_path)
            except Exception:
                # sqlite-vec 虚拟表 UNIQUE 约束等异常在 index_memory 内部未必被
                # 完全吞掉（virtual table 的 OperationalError 有时穿透 Python
                # try/except）。唤醒失败只意味着该记忆晚一步再索引，不阻塞主链路。
                logger.debug("[MemoryStore] reindex failed for %s during wake", memory_id, exc_info=True)
            woken += 1
        return woken

    def wake_scope(self, scope_type: str, scope_id: str) -> int:
        """唤醒一个 scope 下全部 dormant 记忆（项目回归时 admission 唤醒钩子 / UI 批量恢复用）。"""
        ids = [
            record.id
            for record in self.list_memories(
                scope_type=scope_type, scope_id=scope_id,
                status=MemoryStatus.DORMANT.value, limit=1000,
            )
        ]
        return self.wake_memories(ids)

    def evidence_session_counts(self, *, status: str | None = None) -> dict[str, int]:
        """按 memory_id 聚合 distinct evidence session 数。夜间批量晋升用——
        一趟 GROUP BY 拿全量，避免逐条 COUNT。status=None 不过滤（默认只查 active
        由调用方传）。"""
        sql = (
            "SELECT e.memory_id AS memory_id, COUNT(DISTINCT e.source_session_id) AS sessions "
            "FROM memory_evidence e JOIN memories m ON m.id=e.memory_id"
        )
        params: list[Any] = []
        if status is not None:
            sql += " WHERE m.status=?"
            params.append(status)
        sql += " GROUP BY e.memory_id"
        rows = self._get_conn().execute(sql, params).fetchall()
        return {row["memory_id"]: row["sessions"] for row in rows}

    def batch_last_evidence_at(self, memory_ids: list[str]) -> dict[str, float]:
        """批量查询多条记忆的最后 evidence 时间，返回 {memory_id: timestamp}。

        替代逐条 last_evidence_at 调用，消除 N+1 查询。分 chunk 避免 SQLite 999 变量上限。
        """
        if not memory_ids:
            return {}
        result: dict[str, float] = {}
        for i in range(0, len(memory_ids), 500):
            chunk = memory_ids[i:i + 500]
            placeholders = ",".join("?" for _ in chunk)
            rows = self._get_conn().execute(
                f"SELECT memory_id, MAX(created_at) AS t FROM memory_evidence "
                f"WHERE memory_id IN ({placeholders}) GROUP BY memory_id",
                chunk,
            ).fetchall()
            for row in rows:
                if row["t"] is not None:
                    result[row["memory_id"]] = float(row["t"])
        return result

    def project_scope_last_activity(self) -> list[tuple[str, float]]:
        """每个 project scope 的最后活跃时间（用于休眠检测）。

        四路信号取 MAX：updated_at（编辑/强化 bump）、created_at（新准入）、
        last_recalled_at（召回 touch）、evidence.created_at（兜住历史上
        add_evidence 不 bump updated_at 的存量数据——没有这路上线首跑会把
        真实活跃的老项目误判休眠）。
        """
        rows = self._get_conn().execute("""
            SELECT m.scope_id AS scope_id,
                   MAX(m.updated_at) AS lu, MAX(m.created_at) AS lc,
                   MAX(m.last_recalled_at) AS lr, MAX(e.created_at) AS le
            FROM memories m LEFT JOIN memory_evidence e ON e.memory_id=m.id
            WHERE m.scope_type=? AND m.status=?
            GROUP BY m.scope_id
        """, ("project", MemoryStatus.ACTIVE.value)).fetchall()
        return [
            (row["scope_id"], max(row["lu"] or 0.0, row["lc"] or 0.0, row["lr"] or 0.0, row["le"] or 0.0))
            for row in rows
        ]

    def list_active_tentative(self) -> list[MemoryRecord]:
        """active 且 structured_data 带 tentative 的 decision/activity（Tier C 扫描集）。
        LIKE 预筛 + Python 精判（structured_data.get("tentative") is True），
        decision/activity 子集小。"""
        rows = self._get_conn().execute(
            "SELECT * FROM memories WHERE status=? AND memory_type IN ('decision','activity') "
            "AND structured_data LIKE '%\"tentative\"%' ORDER BY updated_at",
            (MemoryStatus.ACTIVE.value,),
        ).fetchall()
        return [r for r in (self._record_from_row(row) for row in rows)
                if r.structured_data.get("tentative") is True]

    def set_confidence_quiet(self, memory_id: str, confidence: float) -> None:
        """只动 confidence，不动 updated_at（单条便捷入口，不变量见批量版）。"""
        self.bulk_set_confidence_quiet([(memory_id, confidence)])

    def bulk_set_confidence_quiet(self, updates: list[tuple[str, float]]) -> None:
        """批量只动 confidence，不动 updated_at；整体单事务、一次 commit。

        夜间晋升阶梯的关键不变量：批量晋升若刷新 updated_at 会永久重置 Tier B
        scope 休眠计时（scope 活跃信号含 MAX(updated_at)），休眠检测失效。

        必须整体走单个事务：若逐条内部 commit，会打断调用方的外层事务
        （第一条就提前提交，后续退化回逐条自动提交，N 条 N 次 fsync），
        且中途失败无法整体回滚、留下半批晋升状态。
        """
        if not updates:
            return
        rows = [
            (min(1.0, max(0.0, float(confidence))), memory_id)
            for memory_id, confidence in updates
        ]
        with self.transaction() as conn:
            conn.executemany("UPDATE memories SET confidence=? WHERE id=?", rows)

    def touch_recalled(self, memory_ids: list[str]) -> None:
        if not memory_ids:
            return
        placeholders = ",".join("?" for _ in memory_ids)
        conn = self._get_conn()
        conn.execute(
            f"UPDATE memories SET last_recalled_at=? WHERE id IN ({placeholders})",
            (time.time(), *memory_ids),
        )
        conn.commit()

