"""MemoryStore 的 jobs 分组（mixin）。

由 store.py 按职责机械拆分，方法体保持原样；MemoryStore 在 store.py 组合这些 mixin。
"""
from __future__ import annotations

import logging
import time
from typing import Any

from ethan.memory.records import (
    ConsolidationJob,
    JobStatus,
)

logger = logging.getLogger(__name__)

_SCHEMA_VERSION = "4"
DAILY_SUMMARY_DATES_MAX = 3660

# running 行超过这个时长仍没结束，视为持有者已死（进程被杀/机器断电），允许重新
# claim。夜间整理实测 2~4 分钟，留两个数量级余量；正常运行的 job 远不会触达。
STALE_RUNNING_SECONDS = 2 * 60 * 60


class JobMixin:
    def claim_job(self, job: ConsolidationJob, *, stale_after: float | None = STALE_RUNNING_SECONDS) -> bool:
        """抢占一个 job。completed 永不重做；running 只在陈旧时才可回收。

        ``stale_after=None`` 关闭陈旧回收（保持旧行为：running 一律不可 claim）。
        没有这个回收时，进程在 job 中途被杀会留下一行永久 ``running`` 的僵尸，
        对应的日期从此再也 claim 不到——补跑也救不回来。
        """
        with self.transaction() as conn:
            row = conn.execute(
                "SELECT status, attempt_count, started_at FROM consolidation_jobs WHERE job_key=?", (job.job_key,)
            ).fetchone()
            if row and row["status"] == JobStatus.COMPLETED.value:
                return False
            if row and row["status"] == JobStatus.RUNNING.value:
                if stale_after is None:
                    return False
                started = row["started_at"]
                if started is not None and time.time() - float(started) < stale_after:
                    return False
                logger.warning(
                    "[Jobs] reclaiming stale running job %s (started %.0fs ago)",
                    job.job_key, time.time() - float(started or 0),
                )
            if row:
                conn.execute("""
                    UPDATE consolidation_jobs SET status=?, attempt_count=?, started_at=?,
                        completed_at=NULL,error_message='',source_from=?,source_until=? WHERE job_key=?
                """, (
                    JobStatus.RUNNING.value,row["attempt_count"]+1,time.time(),
                    job.source_from,job.source_until,job.job_key,
                ))
            else:
                conn.execute("""
                    INSERT INTO consolidation_jobs(
                        id,user_id,job_type,job_key,pipeline_version,status,source_from,source_until,
                        attempt_count,started_at,completed_at,error_message,result_json
                    ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)
                """, (
                    job.id,job.user_id,job.job_type,job.job_key,job.pipeline_version,
                    JobStatus.RUNNING.value,job.source_from,job.source_until,job.attempt_count,
                    job.started_at,None,"",self._json(job.result),
                ))
        return True

    def complete_job(self, job_key: str, result: dict[str, Any]) -> None:
        conn = self._get_conn()
        cursor = conn.execute("""
            UPDATE consolidation_jobs SET status=?,completed_at=?,error_message='',result_json=?
            WHERE job_key=?
        """, (JobStatus.COMPLETED.value,time.time(),self._json(result),job_key))
        conn.commit()
        if not cursor.rowcount:
            raise KeyError(job_key)

    def fail_job(self, job_key: str, error_message: str) -> None:
        conn = self._get_conn()
        cursor = conn.execute("""
            UPDATE consolidation_jobs SET status=?,completed_at=?,error_message=? WHERE job_key=?
        """, (JobStatus.FAILED.value,time.time(),error_message[:1000],job_key))
        conn.commit()
        if not cursor.rowcount:
            raise KeyError(job_key)

    def last_completed_incremental_boundary(self, session_id: str) -> float | None:
        row = self._get_conn().execute("""
            SELECT source_until FROM consolidation_jobs
            WHERE job_type='incremental_extraction' AND status='completed'
              AND job_key LIKE ? ORDER BY source_until DESC LIMIT 1
        """, (f"incremental:%:{session_id}:%",)).fetchone()
        return row["source_until"] if row else None

    def get_meta(self, key: str) -> str | None:
        row = self._get_conn().execute(
            "SELECT value FROM structured_memory_meta WHERE key=?", (key,)
        ).fetchone()
        return row["value"] if row else None

    def set_meta(self, key: str, value: str) -> None:
        conn = self._get_conn()
        conn.execute(
            "INSERT OR REPLACE INTO structured_memory_meta(key, value) VALUES (?, ?)",
            (key, value),
        )
        conn.commit()

    # ------------------------------------------------------------------
    # 夜间整理：已完成日期查询 + 阶段级幂等
    # 都复用现有的表（consolidation_jobs / structured_memory_meta），不新增 schema。
    # ------------------------------------------------------------------

    def _daily_job_rows(self, *, user_id: str, job_type: str, status: str | None = None) -> list:
        """某个用户的 daily job 行。

        用字符串范围而不是 ``LIKE`` 做前缀匹配：``LIKE`` 会把 user_id 里的 ``%`` 和 ``_``
        当成通配符，范围比较不会。下界是 ``daily:<user>:``；上界把末尾的 ``:`` 换成
        字典序上的下一个字符 ``;``，正好夹住所有以该前缀开头的 key。
        """
        prefix = f"daily:{user_id or 'default'}:"
        sql = (
            "SELECT job_key, attempt_count FROM consolidation_jobs "
            "WHERE job_type=? AND job_key>=? AND job_key<?"
        )
        params: list[Any] = [job_type, prefix, prefix[:-1] + ";"]
        if status is not None:
            sql += " AND status=?"
            params.append(status)
        return self._get_conn().execute(sql, params).fetchall()

    @staticmethod
    def _date_from_daily_key(job_key: str, prefix: str) -> str | None:
        """从 ``daily:<user>:<YYYY-MM-DD>:<pipeline>`` 里取出日期。

        从右往左解析：日期和 pipeline 版本固定在末尾两段，这样 user_id 里即使含有
        冒号也不会被误当成日期。
        """
        if not job_key.startswith(prefix):
            return None
        tail = job_key[len(prefix):]
        parts = tail.rsplit(":", 1)
        if len(parts) != 2:
            return None
        local_date = parts[0]
        if len(local_date) != 10 or local_date[4] != "-" or local_date[7] != "-":
            return None
        return local_date

    def completed_daily_dates(self, *, user_id: str, job_type: str = "daily_consolidation") -> set[str]:
        """已 completed 的 daily job 对应的 local_date 集合。

        job 表本身就是权威记录，补跑只信它，所以这里从 job_key 反解日期，不另存一列。
        """
        prefix = f"daily:{user_id or 'default'}:"
        dates: set[str] = set()
        for row in self._daily_job_rows(user_id=user_id, job_type=job_type, status=JobStatus.COMPLETED.value):
            local_date = self._date_from_daily_key(row["job_key"], prefix)
            if local_date is not None:
                dates.add(local_date)
        return dates

    def daily_attempts(self, *, user_id: str, job_type: str = "daily_consolidation") -> dict[str, int]:
        """每个 local_date 的 daily job 尝试次数（``attempt_count``）。

        补跑用它给「反复失败的日子」设重试上限；同一天只有一行 job（job_key 唯一）。
        """
        prefix = f"daily:{user_id or 'default'}:"
        out: dict[str, int] = {}
        for row in self._daily_job_rows(user_id=user_id, job_type=job_type):
            local_date = self._date_from_daily_key(row["job_key"], prefix)
            if local_date is not None:
                out[local_date] = int(row["attempt_count"] or 0)
        return out

    def stage_done(self, key: str) -> bool:
        return self.get_meta(key) is not None

    def mark_stage_done(self, key: str, value: str = "") -> None:
        self.set_meta(key, value or new_stage_marker())

    def claim_stage(self, key: str) -> bool:
        """原子地认领一个阶段：没人做过才返回 True 并打上标记。

        与 claim_job 不同，这里**先打标记再干活**（at-most-once）。阶段都是幂等的
        全量维护（pending 复评 / TTL / 衰减），漏做一次的代价远低于崩溃后无限重做；
        标记里带时间戳，便于排查「为什么今晚没跑」。

        认领后如果阶段失败，调用方必须用 ``release_stage`` 撤回标记，否则不会重试。
        """
        conn = self._get_conn()
        try:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute(
                "SELECT value FROM structured_memory_meta WHERE key=?", (key,)
            ).fetchone()
            if row is not None:
                conn.execute("ROLLBACK")
                return False
            conn.execute(
                "INSERT INTO structured_memory_meta(key, value) VALUES (?, ?)",
                (key, new_stage_marker()),
            )
            conn.commit()
            return True
        except Exception:
            conn.execute("ROLLBACK")
            raise

    def release_stage(self, key: str) -> None:
        """撤回阶段标记（阶段失败时调用），让下一次可以重试。"""
        conn = self._get_conn()
        conn.execute("DELETE FROM structured_memory_meta WHERE key=?", (key,))
        conn.commit()


def new_stage_marker() -> str:
    return f"done@{time.time():.0f}"

