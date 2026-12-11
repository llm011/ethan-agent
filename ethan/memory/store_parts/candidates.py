"""MemoryStore 的 candidates 分组（mixin）。

由 store.py 按职责机械拆分，方法体保持原样；MemoryStore 在 store.py 组合这些 mixin。
"""
from __future__ import annotations

import logging
import sqlite3
import time
from typing import Any

from ethan.memory.records import (
    CandidateStatus,
    MemoryCandidate,
    MemoryEvidence,
    MemoryRecord,
    MemoryStatus,
)

logger = logging.getLogger(__name__)

_SCHEMA_VERSION = "4"
DAILY_SUMMARY_DATES_MAX = 3660


class CandidateMixin:
    def create_candidate_batch(self, candidates: list[MemoryCandidate]) -> list[str]:
        inserted: list[str] = []
        with self.transaction() as conn:
            for c in candidates:
                fingerprint = self._candidate_fingerprint(c)
                cursor = conn.execute("""
                    INSERT OR IGNORE INTO memory_candidates(
                        id,user_id,memory_type,dimension,memory_key,content,structured_data,
                        scope_type,scope_id,memory_domain,evidence_level,confidence,importance,
                        sensitivity,valid_from,valid_until,source_session_id,source_message_id,
                        source_role,source_quote,extractor_name,extractor_version,extraction_job_key,
                        fingerprint,processing_status,processing_reason,admitted_memory_id,created_at,processed_at
                    ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                """, (
                    c.id,c.user_id,c.memory_type,c.dimension,c.memory_key,c.content,self._json(c.structured_data),
                    c.scope_type,c.scope_id,c.memory_domain,c.evidence_level,c.confidence,c.importance,
                    c.sensitivity,c.valid_from,c.valid_until,c.source_session_id,c.source_message_id,
                    c.source_role,c.source_quote,c.extractor_name,c.extractor_version,c.extraction_job_key,
                    fingerprint,c.processing_status,c.processing_reason,c.admitted_memory_id,c.created_at,c.processed_at,
                ))
                if cursor.rowcount:
                    inserted.append(c.id)
        return inserted

    def list_pending_candidates(
        self, *, memory_key: str | None = None, scope_type: str | None = None,
        scope_id: str | None = None, memory_domain: str | None = None, limit: int = 200
    ) -> list[MemoryCandidate]:
        clauses = ["processing_status=?"]
        params: list[Any] = [CandidateStatus.PENDING.value]
        for column, value in (
            ("memory_key", memory_key), ("scope_type", scope_type),
            ("scope_id", scope_id), ("memory_domain", memory_domain),
        ):
            if value is not None:
                clauses.append(f"{column}=?")
                params.append(value)
        params.append(limit)
        rows = self._get_conn().execute(
            f"SELECT * FROM memory_candidates WHERE {' AND '.join(clauses)} ORDER BY created_at LIMIT ?",
            params,
        ).fetchall()
        return [self._candidate_from_row(r) for r in rows]

    def get_candidate(self, candidate_id: str) -> MemoryCandidate | None:
        row = self._get_conn().execute(
            "SELECT * FROM memory_candidates WHERE id=?", (candidate_id,)
        ).fetchone()
        return self._candidate_from_row(row) if row else None

    def create_memory_with_evidence(
        self, record: MemoryRecord, evidence: list[MemoryEvidence]
    ) -> str:
        if record.status == MemoryStatus.ACTIVE.value and not evidence:
            raise ValueError("active memory requires evidence")
        with self.transaction() as conn:
            if record.status == MemoryStatus.ACTIVE.value:
                current = conn.execute("""
                    SELECT id FROM memories WHERE memory_key=? AND scope_type=? AND scope_id=?
                      AND memory_domain=? AND status=?
                """, (
                    record.memory_key, record.scope_type, record.scope_id,
                    record.memory_domain, MemoryStatus.ACTIVE.value,
                )).fetchone()
                if current:
                    raise ValueError("active memory already exists for key and scope")
            self._insert_record(conn, record)
            for item in evidence:
                if item.memory_id != record.id:
                    raise ValueError("evidence memory_id does not match record")
                self._insert_evidence(conn, item)
            self._sync_fts(conn, record)
        return record.id

    def _insert_record(self, conn: sqlite3.Connection, r: MemoryRecord) -> None:
        conn.execute("""
            INSERT INTO memories(
                id,user_id,memory_type,dimension,memory_key,content,structured_data,scope_type,
                scope_id,memory_domain,memory_role,status,evidence_level,confidence,importance,
                sensitivity,valid_from,valid_until,source_session_id,source_message_id,created_at,
                updated_at,last_recalled_at,superseded_by,forgotten_at,dormant_at
            ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
        """, (
            r.id,r.user_id,r.memory_type,r.dimension,r.memory_key,r.content,self._json(r.structured_data),
            r.scope_type,r.scope_id,r.memory_domain,r.memory_role,r.status,r.evidence_level,r.confidence,
            r.importance,r.sensitivity,r.valid_from,r.valid_until,r.source_session_id,r.source_message_id,
            r.created_at,r.updated_at,r.last_recalled_at,r.superseded_by,r.forgotten_at,r.dormant_at,
        ))

    def _insert_evidence(self, conn: sqlite3.Connection, e: MemoryEvidence) -> None:
        conn.execute("""
            INSERT OR IGNORE INTO memory_evidence(
                id,memory_id,candidate_id,evidence_level,source_session_id,source_message_id,
                source_role,source_quote,quote_hash,observed_at,extractor_version,created_at
            ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)
        """, (
            e.id,e.memory_id,e.candidate_id,e.evidence_level,e.source_session_id,e.source_message_id,
            e.source_role,e.source_quote,self._quote_hash(e.source_quote),e.observed_at,
            e.extractor_version,e.created_at,
        ))

    def add_evidence(self, evidence: MemoryEvidence) -> None:
        """补证据 = 强化 = 活跃信号：插入 evidence 行后同事务 bump updated_at。

        不 bump 的话，Tier B scope 休眠检测（project_scope_last_activity 含
        MAX(updated_at)）会漏掉 merge 强化，把仍在被反复印证的项目误判休眠。
        """
        with self.transaction() as conn:
            self._insert_evidence(conn, evidence)
            conn.execute(
                "UPDATE memories SET updated_at=? WHERE id=?",
                (time.time(), evidence.memory_id),
            )

    def mark_candidate_processed(
        self, candidate_id: str, status: str, reason: str = "", memory_id: str | None = None
    ) -> None:
        status = CandidateStatus(status).value
        conn = self._get_conn()
        cursor = conn.execute("""
            UPDATE memory_candidates SET processing_status=?,processing_reason=?,
                admitted_memory_id=?,processed_at=? WHERE id=?
        """, (status,reason[:1000],memory_id,time.time(),candidate_id))
        conn.commit()
        if not cursor.rowcount:
            raise KeyError(candidate_id)

