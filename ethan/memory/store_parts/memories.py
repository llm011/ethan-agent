"""MemoryStore 的 memories 分组（mixin）。

由 store.py 按职责机械拆分，方法体保持原样；MemoryStore 在 store.py 组合这些 mixin。
"""
from __future__ import annotations

import json
import logging
import sqlite3
import time
from typing import Any

from ethan.memory.records import (
    MemoryCandidate,
    MemoryEvidence,
    MemoryRecord,
    MemoryStatus,
)

logger = logging.getLogger(__name__)

_SCHEMA_VERSION = "4"
DAILY_SUMMARY_DATES_MAX = 3660


class MemoryQueryMixin:
    def find_current_by_key_scope(
        self, memory_key: str, scope_type: str, scope_id: str, memory_domain: str
    ) -> MemoryRecord | None:
        row = self._get_conn().execute("""
            SELECT * FROM memories WHERE memory_key=? AND scope_type=? AND scope_id=?
              AND memory_domain=? AND status=? ORDER BY updated_at DESC LIMIT 1
        """, (memory_key, scope_type, scope_id, memory_domain, MemoryStatus.ACTIVE.value)).fetchone()
        return self._record_from_row(row) if row else None

    def supersede_and_create(
        self, old_id: str, record: MemoryRecord, evidence: list[MemoryEvidence]
    ) -> str:
        if record.status != MemoryStatus.ACTIVE.value or not evidence:
            raise ValueError("replacement must be active and source-backed")
        with self.transaction() as conn:
            old_row = conn.execute("SELECT * FROM memories WHERE id=?", (old_id,)).fetchone()
            if not old_row:
                raise KeyError(old_id)
            old = self._record_from_row(old_row)
            identity = ("memory_key", "scope_type", "scope_id", "memory_domain")
            if any(getattr(old, k) != getattr(record, k) for k in identity):
                raise ValueError("supersession requires identical key, scope, and domain")
            conn.execute(
                "UPDATE memories SET status=?, updated_at=? WHERE id=?",
                (MemoryStatus.SUPERSEDED.value, time.time(), old_id),
            )
            old.status = MemoryStatus.SUPERSEDED.value
            self._sync_fts(conn, old)
            self._insert_record(conn, record)
            # Point the old record at its replacement only after the replacement row exists,
            # so the memories.superseded_by foreign key is satisfied.
            conn.execute(
                "UPDATE memories SET superseded_by=? WHERE id=?",
                (record.id, old_id),
            )
            for item in evidence:
                if item.memory_id != record.id:
                    raise ValueError("evidence memory_id does not match replacement")
                self._insert_evidence(conn, item)
            self._sync_fts(conn, record)
        return record.id

    def mark_disputed(self, memory_ids: list[str]) -> int:
        if not memory_ids:
            return 0
        with self.transaction() as conn:
            changed = 0
            for memory_id in memory_ids:
                row = conn.execute("SELECT * FROM memories WHERE id=?", (memory_id,)).fetchone()
                if not row:
                    continue
                record = self._record_from_row(row)
                record.status = MemoryStatus.DISPUTED.value
                record.updated_at = time.time()
                conn.execute(
                    "UPDATE memories SET status=?, updated_at=? WHERE id=?",
                    (record.status, record.updated_at, memory_id),
                )
                self._sync_fts(conn, record)
                changed += 1
        return changed

    @staticmethod
    def _list_filters(
        *, memory_type: str | list[str] | None = None, dimension: str | None = None,
        scope_type: str | None = None, scope_id: str | None = None,
        memory_domain: str | None = None, status: str | list[str] | None = None,
        memory_role: str | None = None,
        created_after: float | None = None, created_before: float | None = None,
    ) -> tuple[str, list[Any]]:
        """把过滤参数拼成 `(where_sql, params)`。

        `list_memories` 与 `count_memories` 共用这一份，避免两处 WHERE 各写一遍后
        悄悄漂移 —— 分页语义错位（"翻到头但条数比 total 少"）大半就是这么来的。

        `memory_type` / `status` 额外接受**列表**，生成 `IN (?, ?)`：facts 页要
        `status in (active, superseded)`，Web 的「决定与约定」tab 要
        `type in (decision, relationship)`，都是多值。空列表视为「不限制」而不是
        「匹配不到任何东西」—— 否则前端传空数组会把列表清空。

        `created_after` / `created_before` 是**时间轴召回**的时间窗（左闭右开）：
        「上周那个决定」解析出窗口后，只召回 created_at 落在窗内的记忆。锚点是
        created_at 而不是 valid_from —— 实测库里 active 记忆的 valid_from 全是
        NULL，拿它当时间轴等于空转。不传即不加窗，行为与改造前逐位一致。
        """
        clauses: list[str] = []
        params: list[Any] = []
        for column, value in (
            ("memory_type", memory_type), ("dimension", dimension),
            ("scope_type", scope_type), ("scope_id", scope_id),
            ("memory_domain", memory_domain), ("status", status),
            ("memory_role", memory_role),
        ):
            if value is None:
                continue
            if isinstance(value, (list, tuple)):
                if not value:
                    continue
                placeholders = ",".join("?" * len(value))
                clauses.append(f"{column} IN ({placeholders})")
                params.extend(value)
            else:
                clauses.append(f"{column}=?")
                params.append(value)
        if created_after is not None:
            clauses.append("created_at >= ?")
            params.append(float(created_after))
        if created_before is not None:
            clauses.append("created_at < ?")
            params.append(float(created_before))
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        return where, params

    def list_memories(
        self, *, memory_type: str | list[str] | None = None, dimension: str | None = None,
        scope_type: str | None = None, scope_id: str | None = None,
        memory_domain: str | None = None, status: str | list[str] | None = None,
        memory_role: str | None = None,
        created_after: float | None = None, created_before: float | None = None,
        limit: int = 100, offset: int = 0,
    ) -> list[MemoryRecord]:
        where, params = self._list_filters(
            memory_type=memory_type, dimension=dimension, scope_type=scope_type,
            scope_id=scope_id, memory_domain=memory_domain, status=status,
            memory_role=memory_role,
            created_after=created_after, created_before=created_before,
        )
        params.extend([limit, offset])
        rows = self._get_conn().execute(
            f"SELECT * FROM memories {where} ORDER BY updated_at DESC, id LIMIT ? OFFSET ?", params
        ).fetchall()
        return [self._record_from_row(r) for r in rows]

    def count_memories(
        self, *, memory_type: str | list[str] | None = None, dimension: str | None = None,
        scope_type: str | None = None, scope_id: str | None = None,
        memory_domain: str | None = None, status: str | list[str] | None = None,
        memory_role: str | None = None,
        created_after: float | None = None, created_before: float | None = None,
    ) -> int:
        """计数（过滤参数与 `list_memories` 完全一致）。

        分页接口返回 `total` 用。注意调用方必须把**同一套过滤条件**传给这里，
        否则 total 与 items 对不上。
        """
        where, params = self._list_filters(
            memory_type=memory_type, dimension=dimension, scope_type=scope_type,
            scope_id=scope_id, memory_domain=memory_domain, status=status,
            memory_role=memory_role,
            created_after=created_after, created_before=created_before,
        )
        row = self._get_conn().execute(
            f"SELECT COUNT(*) FROM memories {where}", params
        ).fetchone()
        return row[0] if row else 0

    def get_memory(self, memory_id: str) -> MemoryRecord | None:
        row = self._get_conn().execute(
            "SELECT * FROM memories WHERE id=?", (memory_id,)
        ).fetchone()
        return self._record_from_row(row) if row else None

    def update_memory(
        self,
        memory_id: str,
        *,
        content: str | None = None,
        structured_data: dict[str, Any] | None = None,
        confidence: float | None = None,
        importance: float | None = None,
        valid_from: float | None = None,
        valid_until: float | None = None,
        clear_valid_from: bool = False,
        clear_valid_until: bool = False,
    ) -> MemoryRecord:
        """Update user-editable fields and keep FTS in sync.

        Identity fields (type/key/scope/domain/status) are intentionally not
        editable in place: changing those would bypass the admission and
        supersession invariants.
        """
        with self.transaction() as conn:
            row = conn.execute("SELECT * FROM memories WHERE id=?", (memory_id,)).fetchone()
            if not row:
                raise KeyError(memory_id)
            current = self._record_from_row(row)
            updated = MemoryRecord(
                id=current.id,
                user_id=current.user_id,
                memory_type=current.memory_type,
                dimension=current.dimension,
                memory_key=current.memory_key,
                content=content if content is not None else current.content,
                structured_data=structured_data if structured_data is not None else current.structured_data,
                scope_type=current.scope_type,
                scope_id=current.scope_id,
                memory_domain=current.memory_domain,
                status=current.status,
                evidence_level=current.evidence_level,
                confidence=confidence if confidence is not None else current.confidence,
                importance=importance if importance is not None else current.importance,
                sensitivity=current.sensitivity,
                valid_from=(None if clear_valid_from else valid_from) if (clear_valid_from or valid_from is not None) else current.valid_from,
                valid_until=(None if clear_valid_until else valid_until) if (clear_valid_until or valid_until is not None) else current.valid_until,
                source_session_id=current.source_session_id,
                source_message_id=current.source_message_id,
                created_at=current.created_at,
                updated_at=time.time(),
                last_recalled_at=current.last_recalled_at,
                superseded_by=current.superseded_by,
                forgotten_at=current.forgotten_at,
                dormant_at=current.dormant_at,
            )
            conn.execute(
                """UPDATE memories SET content=?, structured_data=?, confidence=?, importance=?,
                   valid_from=?, valid_until=?, updated_at=? WHERE id=?""",
                (
                    updated.content, self._json(updated.structured_data), updated.confidence,
                    updated.importance, updated.valid_from, updated.valid_until,
                    updated.updated_at, memory_id,
                ),
            )
            self._sync_fts(conn, updated)
        return updated

    def list_evidence(self, memory_id: str, *, redact_restricted: bool = False) -> list[dict[str, Any]]:
        rows = self._get_conn().execute(
            "SELECT * FROM memory_evidence WHERE memory_id=? ORDER BY created_at", (memory_id,)
        ).fetchall()
        result = [dict(r) for r in rows]
        if redact_restricted:
            record = self.get_memory(memory_id)
            if record and record.sensitivity == "restricted":
                for item in result:
                    item["source_quote"] = "[redacted]"
        return result

    def search_memories(
        self, query: str = "", *, memory_types: list[str] | None = None,
        memory_domain: str | None = None, statuses: list[str] | None = None,
        scope_pairs: list[tuple[str, str]] | None = None, limit: int = 20,
        memory_role: str | None = None,
        created_after: float | None = None, created_before: float | None = None,
    ) -> list[MemoryRecord]:
        conn = self._get_conn()
        clauses: list[str] = []
        params: list[Any] = []
        if memory_types:
            clauses.append(f"m.memory_type IN ({','.join('?' * len(memory_types))})")
            params.extend(memory_types)
        if statuses:
            clauses.append(f"m.status IN ({','.join('?' * len(statuses))})")
            params.extend(statuses)
        if memory_domain is not None:
            clauses.append("m.memory_domain=?")
            params.append(memory_domain)
        if memory_role is not None:
            clauses.append("m.memory_role=?")
            params.append(memory_role)
        if created_after is not None:
            clauses.append("m.created_at >= ?")
            params.append(float(created_after))
        if created_before is not None:
            clauses.append("m.created_at < ?")
            params.append(float(created_before))
        if scope_pairs:
            pieces = []
            for scope_type, scope_id in scope_pairs:
                pieces.append("(m.scope_type=? AND m.scope_id=?)")
                params.extend([scope_type, scope_id])
            clauses.append(f"({' OR '.join(pieces)})")
        now = time.time()
        clauses.append("(m.valid_from IS NULL OR m.valid_from<=?)")
        clauses.append("(m.valid_until IS NULL OR m.valid_until>=?)")
        params.extend([now, now])
        where = " AND ".join(clauses)

        if query.strip() and self._fts_available:
            try:
                # bigram OR 查询：把 query 切成 2 字符 n-gram（CJK）+ ASCII 整词，
                # OR 拼 MATCH。与索引侧（_sync_fts 写 bigram 串）同口径，token 相等
                # 匹配才能命中。OR 意味着 query 的任意一个 bigram 出现在文档里就命中，
                # 比 AND（默认）宽松，CJK 子串匹配终于能工作。探针实测 trigram(n=3) 全
                # 0 命中，只有 n=2 有效。
                terms = self._ngrams(query, 2)
                if terms:
                    if len(terms) > self._MAX_QUERY_BIGRAMS:
                        terms = terms[: self._MAX_QUERY_BIGRAMS]
                    expr = " OR ".join(f'"{t}"' for t in terms)
                    sql = f"""
                        SELECT m.* FROM memory_fts f JOIN memories m ON m.id=f.memory_id
                        WHERE memory_fts MATCH ? AND {where}
                        ORDER BY bm25(memory_fts), m.importance DESC, m.confidence DESC,
                                 m.updated_at DESC, m.id LIMIT ?
                    """
                    rows = conn.execute(sql, [expr, *params, limit]).fetchall()
                    if rows:
                        return [self._record_from_row(r) for r in rows]
                # bigram 为空（极短 query）或 FTS 0 命中，落到下面的 LIKE 兜底
            except sqlite3.DatabaseError:
                pass
        if query.strip():
            # LIKE 兜底：2 字符 bigram OR 匹配。比整串 LIKE 宽松——query 的任意
            # 2 字符子串出现在 content 或 memory_key 里就命中。bigram FTS 对 query
            # 与文档无 2 字符重叠时会漏（理论上极少，因为 bigram 粒度够细），这里兜住，
            # 也兜住 FTS 表不可用的环境。
            bigrams = self._ngrams(query, 2)
            if bigrams:
                if len(bigrams) > self._MAX_QUERY_BIGRAMS:
                    bigrams = bigrams[: self._MAX_QUERY_BIGRAMS]
                like_parts = ["(m.content LIKE ? ESCAPE '\\' OR m.memory_key LIKE ? ESCAPE '\\')"] * len(bigrams)
                where += f" AND ({' OR '.join(like_parts)})"
                escaped = [bg.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") for bg in bigrams]
                for bg in escaped:
                    params.extend([f"%{bg}%", f"%{bg}%"])
            else:
                # 纯 ASCII 单词或单字 query，ngrams 退化为整词，回退整串子串
                escaped_q = query.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
                where += " AND (m.content LIKE ? ESCAPE '\\' OR m.memory_key LIKE ? ESCAPE '\\')"
                params.extend([f"%{escaped_q}%", f"%{escaped_q}%"])
        rows = conn.execute(
            f"SELECT m.* FROM memories m WHERE {where} ORDER BY m.importance DESC, "
            "m.confidence DESC, m.updated_at DESC, m.id LIMIT ?",
            [*params, limit],
        ).fetchall()
        return [self._record_from_row(r) for r in rows]

    @staticmethod
    def _record_from_row(row: sqlite3.Row) -> MemoryRecord:
        return MemoryRecord(
            id=row["id"],user_id=row["user_id"],memory_type=row["memory_type"],
            dimension=row["dimension"],memory_key=row["memory_key"],content=row["content"],
            structured_data=json.loads(row["structured_data"] or "{}"),scope_type=row["scope_type"],
            scope_id=row["scope_id"],memory_domain=row["memory_domain"],
            memory_role=row["memory_role"],status=row["status"],
            evidence_level=row["evidence_level"],confidence=row["confidence"],importance=row["importance"],
            sensitivity=row["sensitivity"],valid_from=row["valid_from"],valid_until=row["valid_until"],
            source_session_id=row["source_session_id"] or "",source_message_id=row["source_message_id"] or "",
            created_at=row["created_at"],updated_at=row["updated_at"],last_recalled_at=row["last_recalled_at"],
            superseded_by=row["superseded_by"],forgotten_at=row["forgotten_at"],
            dormant_at=row["dormant_at"],
        )

    @staticmethod
    def _candidate_from_row(row: sqlite3.Row) -> MemoryCandidate:
        return MemoryCandidate(
            id=row["id"],user_id=row["user_id"],memory_type=row["memory_type"],
            dimension=row["dimension"],memory_key=row["memory_key"],content=row["content"],
            structured_data=json.loads(row["structured_data"] or "{}"),scope_type=row["scope_type"],
            scope_id=row["scope_id"],memory_domain=row["memory_domain"],evidence_level=row["evidence_level"],
            confidence=row["confidence"],importance=row["importance"],sensitivity=row["sensitivity"],
            valid_from=row["valid_from"],valid_until=row["valid_until"],
            source_session_id=row["source_session_id"],source_message_id=row["source_message_id"] or "",
            source_role=row["source_role"],source_quote=row["source_quote"],
            extractor_name=row["extractor_name"],extractor_version=row["extractor_version"],
            extraction_job_key=row["extraction_job_key"],processing_status=row["processing_status"],
            processing_reason=row["processing_reason"],admitted_memory_id=row["admitted_memory_id"],
            created_at=row["created_at"],processed_at=row["processed_at"],
        )

