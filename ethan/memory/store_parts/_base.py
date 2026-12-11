"""MemoryStore 的 _base 分组（mixin）。

由 store.py 按职责机械拆分，方法体保持原样；MemoryStore 在 store.py 组合这些 mixin。
"""
from __future__ import annotations

import logging
import sqlite3
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

logger = logging.getLogger(__name__)

_SCHEMA_VERSION = "4"
DAILY_SUMMARY_DATES_MAX = 3660


class StoreBaseMixin:
    def __init__(self, db_path: Path | None = None):
        if db_path is None:
            from ethan.core.paths import user_vectors_db_path
            db_path = user_vectors_db_path()
        self._db_path = db_path
        self._db_path.parent.mkdir(parents=True, exist_ok=True)
        self._conn: sqlite3.Connection | None = None
        self._fts_available = False

    @property
    def db_path(self) -> Path:
        return self._db_path

    def _get_conn(self) -> sqlite3.Connection:
        if self._conn is None:
            # busy_timeout 对齐 SessionStore（30s）：三者写同一 sessions.db，
            # DELETE 模式下写会阻塞读，_maybe_consolidate / collect_signals
            # 与召回/心跳并发时 5s 不够。
            conn = sqlite3.connect(str(self._db_path), timeout=30.0)
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA foreign_keys=ON")
            conn.execute("PRAGMA busy_timeout=30000")
            self._conn = conn
            self._init_schema()
        return self._conn

    def close(self) -> None:
        if self._conn is not None:
            self._conn.close()
            self._conn = None

    def __enter__(self) -> "MemoryStore":  # noqa: F821  # 组合后的类在 store.py
        self._get_conn()
        return self

    def __exit__(self, *_args) -> None:
        self.close()

    @contextmanager
    def transaction(self) -> Iterator[sqlite3.Connection]:
        conn = self._get_conn()
        conn.execute("BEGIN IMMEDIATE")
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise

