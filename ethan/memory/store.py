"""SQLite storage for typed, source-backed memory records.

The structured tables live beside sqlite-vec's ``vec_items``/``vec_index`` in
per-profile ``memory.db``.  This module deliberately uses ordinary sqlite3 and
never loads or mutates the vector extension tables.

历史上这是一个 1340 行的单类；按职责把方法拆到 :mod:`ethan.memory.store_parts`
下的 mixin（schema / fts / candidates / memories / lifecycle / summaries / jobs），
本模块只负责组合成对外的 :class:`MemoryStore`，导入路径与公开方法签名完全不变。
"""
from __future__ import annotations

from ethan.memory.store_parts._base import StoreBaseMixin
from ethan.memory.store_parts.candidates import CandidateMixin
from ethan.memory.store_parts.fts import FtsMixin
from ethan.memory.store_parts.jobs import JobMixin
from ethan.memory.store_parts.lifecycle import LifecycleMixin
from ethan.memory.store_parts.memories import MemoryQueryMixin
from ethan.memory.store_parts.schema import SchemaMixin
from ethan.memory.store_parts.summaries import SummaryMixin

# 前端日历一次能拿到的「有日摘要的日期」上限（按天一条，一年 366）。
# 这个值只是防御性上限，不是业务约束——见 SummaryMixin.list_daily_summary_dates。
DAILY_SUMMARY_DATES_MAX = 3660


class MemoryStore(
    StoreBaseMixin,
    SchemaMixin,
    FtsMixin,
    CandidateMixin,
    MemoryQueryMixin,
    LifecycleMixin,
    SummaryMixin,
    JobMixin,
):
    """类型化、带来源证据的记忆存储；方法按职责分布在各 mixin。"""
