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


class JobMixin:
    def claim_job(self, job: ConsolidationJob) -> bool:
        with self.transaction() as conn:
            row = conn.execute(
                "SELECT status, attempt_count FROM consolidation_jobs WHERE job_key=?", (job.job_key,)
            ).fetchone()
            if row and row["status"] in {JobStatus.COMPLETED.value, JobStatus.RUNNING.value}:
                return False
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

