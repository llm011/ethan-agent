"""通用人物事件记录规则测试（不依赖任何采集任务/外部服务）。

覆盖：事件时间季度归档、身份+事件聚类、多来源保留、更正与重复区分、
跨季度冲突、去标识聚合报告。
"""
from __future__ import annotations

from datetime import date

import pytest

from ethan.knowledge.event_records import (
    EventRecord,
    cluster_events,
    clusters_to_report,
    event_quarter,
    normalize_event_text,
    text_similarity,
)


def test_quarter_follows_event_time_not_write_time():
    assert event_quarter(date(2026, 1, 31)) == "2026-Q1"
    assert event_quarter("2026-04-01 23:59") == "2026-Q2"
    assert event_quarter("2026-07-15") == "2026-Q3"
    assert event_quarter("2026-12-31T10:00:00") == "2026-Q4"
    with pytest.raises(ValueError):
        event_quarter("not-a-date")


def test_normalize_ignores_punctuation_and_case():
    assert normalize_event_text("完成 支付联调！") == normalize_event_text("完成支付联调")
    assert normalize_event_text("HTML 重构") == normalize_event_text("html重构")


def test_similarity_identical_and_unrelated():
    assert text_similarity("完成支付联调", "完成支付联调") == 1.0
    assert text_similarity("", "x") == 0.0
    assert 0.0 < text_similarity("完成支付联调", "搞定支付对接") < 1.0


def test_same_person_same_event_merges_and_keeps_sources():
    events = [
        EventRecord("张三", "完成支付联调，卡点全清", date(2026, 12, 10), source="需求群 10:00"),
        EventRecord("张三", "支付联调已完成，卡点全清", date(2026, 12, 10), source="私聊-李四"),
    ]
    clusters = cluster_events(events)
    assert len(clusters) == 1
    c = clusters[0]
    assert len(c.events) == 2
    assert set(c.sources) == {"需求群 10:00", "私聊-李四"}
    assert c.corrections == []
    # 保留归一化后信息最全（最长）的表述
    assert c.canonical_text == "支付联调已完成，卡点全清"


def test_paraphrase_below_threshold_is_not_auto_merged():
    # 动词替换型改写没有稳定的语义等价信号，保守地不自动合并（留人工复核）
    events = [
        EventRecord("张三", "完成支付联调", date(2026, 12, 10)),
        EventRecord("张三", "搞定支付对接", date(2026, 12, 10)),
    ]
    assert len(cluster_events(events)) == 2


def test_same_stable_event_key_merges_even_with_different_wording():
    events = [
        EventRecord("张三", "完成支付联调", date(2026, 12, 10), event_key="msg-1"),
        EventRecord("张三", "支付对接搞定了", date(2026, 12, 10), event_key="msg-1"),
    ]
    assert len(cluster_events(events)) == 1


def test_same_text_different_people_never_merge():
    events = [
        EventRecord("张三", "完成支付联调", date(2026, 12, 10), source="g1"),
        EventRecord("李四", "完成支付联调", date(2026, 12, 10), source="g2"),
    ]
    clusters = cluster_events(events)
    assert len(clusters) == 2
    assert {c.person for c in clusters} == {"张三", "李四"}


def test_distinct_events_stay_separate():
    events = [
        EventRecord("张三", "完成支付联调", date(2026, 12, 10)),
        EventRecord("张三", "修复登录态跨域问题", date(2026, 12, 11)),
    ]
    clusters = cluster_events(events)
    assert len(clusters) == 2


def test_correction_is_kept_separately_and_linked_by_similarity():
    events = [
        EventRecord("张三", "支付联调在 12 月 10 日完成", date(2026, 12, 10), source="群"),
        EventRecord(
            "张三", "更正：支付联调实际是 12 月 11 日完成", date(2026, 12, 11), source="私聊"
        ),
    ]
    clusters = cluster_events(events)
    # 更正挂到同一身份的相关簇，但作为 correction 单独留存，不与重复混同
    assert len(clusters) == 1
    c = clusters[0]
    assert len(c.corrections) == 1
    assert "更正" in c.corrections[0].text
    assert len(c.events) == 2


def test_correction_without_related_event_forms_own_cluster():
    events = [EventRecord("张三", "更正：汇报线已调整到王五", date(2026, 12, 12))]
    clusters = cluster_events(events)
    assert len(clusters) == 1
    assert len(clusters[0].corrections) == 1


def test_cross_quarter_same_cluster_flags_conflict():
    events = [
        EventRecord("张三", "季度复盘材料已提交", date(2026, 9, 30), source="a"),
        EventRecord("张三", "季度复盘材料已提交", date(2026, 10, 1), source="b"),
    ]
    c = cluster_events(events)[0]
    assert c.quarters == {"2026-Q3", "2026-Q4"}
    assert c.quarter_conflict is True


def test_report_is_aggregate_only():
    events = [
        EventRecord("张三", "完成支付联调", date(2026, 12, 10), source="g1"),
        EventRecord("张三", "支付联调完成", date(2026, 12, 10), source="g2"),
        EventRecord("李四", "组织评审会", date(2026, 12, 10), source="g3"),
    ]
    report = clusters_to_report(cluster_events(events))
    assert report["cluster_count"] == 2
    assert report["duplicate_clusters"] == 1
    assert report["multi_source_clusters"] == 1
    assert report["correction_count"] == 0
    assert "text" not in report


def test_empty_input():
    assert cluster_events([]) == []
    assert clusters_to_report([]) == {
        "cluster_count": 0,
        "duplicate_clusters": 0,
        "correction_count": 0,
        "multi_source_clusters": 0,
        "quarter_conflicts": 0,
    }
