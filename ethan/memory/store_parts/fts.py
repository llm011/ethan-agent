"""MemoryStore 的 fts 分组（mixin）。

由 store.py 按职责机械拆分，方法体保持原样；MemoryStore 在 store.py 组合这些 mixin。
"""
from __future__ import annotations

import hashlib
import json
import logging
import re
import sqlite3
from typing import Any

from ethan.memory.records import (
    MemoryCandidate,
    MemoryRecord,
    MemoryStatus,
)

logger = logging.getLogger(__name__)

_SCHEMA_VERSION = "4"
DAILY_SUMMARY_DATES_MAX = 3660


class FtsMixin:
    _CJK_RE = re.compile(r"[\u3400-\u9fff]+")

    _ASCII_WORD_RE = re.compile(r"[A-Za-z0-9_]+")

    _MAX_QUERY_BIGRAMS = 200

    @staticmethod
    def _json(value: dict[str, Any]) -> str:
        return json.dumps(value, ensure_ascii=False, separators=(",", ":"))

    @staticmethod
    def _quote_hash(quote: str) -> str:
        return hashlib.sha256(quote.strip().encode("utf-8")).hexdigest()

    @classmethod
    def _ngrams(cls, text: str, n: int) -> list[str]:
        """CJK 段切 n-gram，ASCII 词整取，去重保序。

        这是 FTS 词法通道的索引/查询共用分词器。probe 实测：unicode61 tokenizer
        对整段 CJK 不分词，trigram（n=3）OR 查询在 120 case 上 0 命中；只有
        n=2（bigram）能把「用户偏好用中文交流」这类 query 拆成可命中记忆的 token
        （59.2% 精度 / 15.3% recall / 24% case 覆盖）。所以索引列存 bigram 串、
        查询侧也用 bigram OR，两侧必须用同一个函数。
        """
        out: list[str] = []
        for run in cls._CJK_RE.findall(text):
            if len(run) <= n:
                out.append(run)
            else:
                out.extend(run[i : i + n] for i in range(len(run) - n + 1))
        out.extend(cls._ASCII_WORD_RE.findall(text.lower()))
        return list(dict.fromkeys(out))

    @staticmethod
    def _candidate_fingerprint(candidate: MemoryCandidate) -> str:
        raw = "\x1f".join([
            candidate.extractor_version,
            candidate.source_session_id,
            candidate.source_message_id,
            candidate.memory_key.lower(),
            candidate.scope_type,
            candidate.scope_id.lower(),
            candidate.memory_domain,
            FtsMixin._quote_hash(candidate.source_quote),
        ])
        return hashlib.sha256(raw.encode("utf-8")).hexdigest()

    def _sync_fts(self, conn: sqlite3.Connection, record: MemoryRecord) -> None:
        if not self._fts_available:
            return
        conn.execute("DELETE FROM memory_fts WHERE memory_id=?", (record.id,))
        if record.status in {MemoryStatus.ACTIVE.value, MemoryStatus.DISPUTED.value}:
            # 索引列存 bigram 串而非原文：见 _init_schema 里 schema v2 的说明。
            # content/memory_key 用 bigram；dimension 是离散枚举值，原文整取即可。
            searchable = " ".join(self._flatten(record.structured_data))
            conn.execute(
                "INSERT INTO memory_fts(memory_id, content, memory_key, dimension, searchable_data) "
                "VALUES (?, ?, ?, ?, ?)",
                (
                    record.id,
                    " ".join(self._ngrams(record.content, 2)),
                    " ".join(self._ngrams(record.memory_key, 2)),
                    record.dimension,
                    " ".join(self._ngrams(searchable, 2)),
                ),
            )

    @classmethod
    def _flatten(cls, value: Any) -> list[str]:
        if isinstance(value, dict):
            out: list[str] = []
            for key, item in value.items():
                out.append(str(key))
                out.extend(cls._flatten(item))
            return out
        if isinstance(value, list):
            out = []
            for item in value:
                out.extend(cls._flatten(item))
            return out
        if value is None:
            return []
        return [str(value)]

