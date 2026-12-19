"""时间轴召回：query 时间表达式解析、created_at 时间窗过滤与召回接线。"""
from __future__ import annotations

from datetime import datetime, timedelta

import pytest

from ethan.memory.records import MemoryEvidence, MemoryRecord, MemoryStatus
from ethan.memory.store import MemoryStore
from ethan.memory.timeframe import Timeframe, parse_timeframe

NOW = datetime(2026, 12, 16, 14, 30)  # 周三


def _ts(*args: int) -> float:
    return datetime(*args).timestamp()


def _day_start(*args: int) -> float:
    return _ts(*args)


@pytest.mark.parametrize(
    ("query", "start", "end"),
    [
        ("今天有什么安排", _ts(2026, 12, 16), _ts(2026, 12, 17)),
        ("昨天讨论的方案", _ts(2026, 12, 15), _ts(2026, 12, 16)),
        ("前天的会议", _ts(2026, 12, 14), _ts(2026, 12, 15)),
        ("大前天说的事", _ts(2026, 12, 13), _ts(2026, 12, 14)),
        ("本周的计划", _ts(2026, 12, 14), _ts(2026, 12, 21)),
        ("上周那个决定", _ts(2026, 12, 7), _ts(2026, 12, 14)),
        ("上上周的进展", _ts(2026, 11, 30), _ts(2026, 12, 7)),
        ("这个月的开销", _ts(2026, 12, 1), _ts(2027, 1, 1)),
        ("上个月总结", _ts(2026, 11, 1), _ts(2026, 12, 1)),
        ("上上个月的事", _ts(2026, 10, 1), _ts(2026, 11, 1)),
        ("今年的目标", _ts(2026, 1, 1), _ts(2027, 1, 1)),
        ("去年的计划", _ts(2025, 1, 1), _ts(2026, 1, 1)),
        ("3 天前的记录", (NOW - timedelta(days=3)).timestamp(), NOW.timestamp()),
        ("三周前的决定", (NOW - timedelta(weeks=3)).timestamp(), NOW.timestamp()),
        ("五天前聊的", (NOW - timedelta(days=5)).timestamp(), NOW.timestamp()),
        ("2 小时前的事", (NOW - timedelta(hours=2)).timestamp(), NOW.timestamp()),
        ("3 个月前的方案", _ts(2026, 9, 1), NOW.timestamp()),
        ("最近 7 天的记录", (NOW - timedelta(days=7)).timestamp(), NOW.timestamp()),
        ("近三天", (NOW - timedelta(days=3)).timestamp(), NOW.timestamp()),
        ("过去两周", (NOW - timedelta(weeks=2)).timestamp(), NOW.timestamp()),
        ("12 月 5 日的决定", _ts(2026, 12, 5), _ts(2026, 12, 6)),
        ("十二月五号的事", _ts(2026, 12, 5), _ts(2026, 12, 6)),
    ],
)
def test_parse_timeframe_expressions(query, start, end):
    tf = parse_timeframe(query, now=NOW)
    assert tf is not None
    assert tf.start == pytest.approx(start)
    assert tf.end == pytest.approx(end)
    assert tf.matched and tf.matched in query


@pytest.mark.parametrize(
    "query",
    [
        "",
        "   ",
        "最近那个决定",
        "之前说过的方案",
        "2 月 30 日的事",
        "2025 年 3 月的记录",
        "2025 年 3 月 5 日的记录",
        "2024年12月5号的事",
        "没有时间词的普通问题",
    ],
)
def test_parse_timeframe_returns_none_when_unparsed(query):
    assert parse_timeframe(query, now=NOW) is None


def test_timeframe_is_half_open():
    tf = Timeframe(start=10.0, end=20.0, matched="窗口")
    assert tf.contains(10.0) is True
    assert tf.contains(19.999) is True
    assert tf.contains(20.0) is False
    assert tf.contains(9.999) is False


def _seed(
    store: MemoryStore,
    content: str,
    *,
    created_at: float,
    key: str,
    importance: float = 0.5,
) -> str:
    record = MemoryRecord(
        memory_type="decision",
        dimension="decision.chosen",
        memory_key=key,
        content=content,
        scope_type="user",
        scope_id="self",
        memory_domain="general",
        status=MemoryStatus.ACTIVE.value,
        evidence_level="explicit",
        confidence=0.9,
        importance=importance,
        created_at=created_at,
        updated_at=created_at,
    )
    evidence = MemoryEvidence(
        memory_id=record.id,
        evidence_level="explicit",
        source_session_id="s_test",
        source_message_id="m1",
        source_role="user",
        source_quote=content,
        created_at=created_at,
    )
    store.create_memory_with_evidence(record, [evidence])
    return record.id


@pytest.fixture
def store(tmp_path):
    s = MemoryStore(db_path=tmp_path / "memory.db")
    yield s
    s.close()


def test_store_list_and_count_filter_created_window(store):
    old = _seed(store, "旧决定", created_at=1_000.0, key="old")
    mid = _seed(store, "中间决定", created_at=2_000.0, key="mid")
    new = _seed(store, "新决定", created_at=3_000.0, key="new")

    listed = store.list_memories(created_after=2_000.0, created_before=3_000.0)
    assert [m.id for m in listed] == [mid]
    assert mid in {m.id for m in listed} and old not in {m.id for m in listed}
    assert new not in {m.id for m in listed}
    assert store.count_memories(created_after=2_000.0, created_before=3_000.0) == 1
    # 左闭右开：边界时刻属于窗口起点、不属于终点
    assert store.count_memories(created_after=1_000.0, created_before=2_000.0) == 1
    assert store.count_memories(created_after=1_000.0, created_before=3_000.0) == 2
    # 不传时间窗时行为不变
    assert store.count_memories() == 3


def test_store_search_filters_created_window_for_fts_and_like(store):
    in_window = _seed(store, "上周决定切换数据库方案", created_at=2_000.0, key="in")
    outside = _seed(store, "上周决定切换数据库方案（旧）", created_at=4_000.0, key="out")

    hits = store.search_memories("上周决定切换数据库方案", created_after=1_000.0, created_before=3_000.0)
    assert [m.id for m in hits] == [in_window]
    # 不传时间窗时两条都能搜索到
    all_hits = store.search_memories("上周决定切换数据库方案")
    assert {m.id for m in all_hits} == {in_window, outside}


def test_recall_applies_timeframe_to_fts_and_fallback(store, monkeypatch):
    from ethan.memory import memory_vectors
    from ethan.memory.recall import _collect

    now = datetime.now().astimezone().replace(microsecond=0)
    in_window = _seed(
        store, "上周决定用关系型数据库", created_at=(now - timedelta(days=2)).timestamp(),
        key="in", importance=0.4,
    )
    outside = _seed(
        store, "去年决定用文档型数据库", created_at=(now - timedelta(days=60)).timestamp(),
        key="out", importance=0.9,
    )
    monkeypatch.setattr(memory_vectors, "recall_neighbors", lambda **kwargs: [])

    hits = _collect(store, "最近 7 天决定的数据库方案", domain="general", max_items=8)
    assert {m.id for m in hits} == {in_window}
    assert outside not in {m.id for m in hits}

    # 无 FTS/向量命中时，兜底路径也只取时间窗内记忆
    fallback = _collect(store, "最近 7 天 zzz 无匹配", domain="general", max_items=8)
    assert {m.id for m in fallback} == {in_window}


def test_recall_filters_vector_hits_by_timeframe_and_overfetches(store, monkeypatch):
    from ethan.memory import memory_vectors
    from ethan.memory.recall import _collect

    now = datetime.now().astimezone()
    in_window = _seed(
        store, "窗内语义候选", created_at=(now - timedelta(days=2)).timestamp(), key="vin",
    )
    outside = _seed(
        store, "窗外语义候选", created_at=(now - timedelta(days=60)).timestamp(), key="vout",
    )
    calls: list[dict] = []

    def fake_recall(**kwargs):
        calls.append(kwargs)
        return [(outside, 0.1), (in_window, 0.2)]

    monkeypatch.setattr(memory_vectors, "recall_neighbors", fake_recall)

    hits = _collect(store, "最近 7 天看到的语义候选", domain="general", max_items=8)
    assert {m.id for m in hits} == {in_window}
    assert calls and calls[0]["limit"] == 8 * 2 * 4  # 4 = 默认 over-fetch 倍数


def test_timeframe_switch_off_keeps_baseline(store, monkeypatch):
    from ethan.memory import memory_vectors
    from ethan.memory.recall import _collect

    now = datetime.now().astimezone()
    in_window = _seed(
        store, "昨天决定的方案", created_at=(now - timedelta(days=1)).timestamp(), key="in",
    )
    outside = _seed(
        store, "去年决定的方案", created_at=(now - timedelta(days=60)).timestamp(), key="out",
    )
    monkeypatch.setattr(memory_vectors, "recall_neighbors", lambda **kwargs: [])
    monkeypatch.setenv("ETHAN_MEMORY_TIMEFRAME", "0")

    hits = _collect(store, "昨天决定的方案", domain="general", max_items=8)
    assert {m.id for m in hits} == {in_window, outside}
