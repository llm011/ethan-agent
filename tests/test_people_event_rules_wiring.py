"""通用人物事件规则的接线契约。

钉住三件事：
1. 规则只放在产品自带、实际会被 skill_read 加载的 people-kb 模板里，
   不依赖 lark-chat-snapshot-monitor 或任何供应商；
2. SKILL.md 必须指向新 reference，且 reference 覆盖授权名单/事件时间/
   季度/去重/更正/敏感边界；
3. 纯函数模块可在没有任何快照任务/数据目录的情况下导入使用。
"""
from __future__ import annotations

from pathlib import Path

from ethan.knowledge.event_records import cluster_events, event_quarter  # noqa: F401

ROOT = Path(__file__).resolve().parent.parent
PEOPLE_KB = ROOT / "ethan" / "defaults" / "skills" / "people-kb"
SKILL_MD = PEOPLE_KB / "SKILL.md"
RULES_MD = PEOPLE_KB / "references" / "event-record-rules.md"


def test_rules_reference_exists_and_is_wired_in_skill():
    assert RULES_MD.exists()
    skill = SKILL_MD.read_text(encoding="utf-8")
    assert "event-record-rules.md" in skill
    # SKILL.md 必须给出通用规则的最小要点，而不是只放一个链接
    for keyword in ("关注名单", "事件发生时间", "季度", "更正", "评分"):
        assert keyword in skill, f"SKILL.md 缺少通用规则要点: {keyword}"


def test_rules_doc_is_source_agnostic():
    text = RULES_MD.read_text(encoding="utf-8")
    # 通用规范不得点名绑定某个具体监控任务或供应商
    assert "lark-chat-snapshot-monitor" not in text
    assert "不依赖任何具体采集任务" in text
    assert "停用对应采集/定时任务" in text
    for keyword in ("显式配置的关注名单", "event_quarter", "cluster_events", "人工复核", "保留期"):
        assert keyword in text, f"规则文档缺少: {keyword}"


def test_module_works_without_any_task_context():
    # 不设置任何 ETHAN_DATA_DIR / 网络 / 任务文件，纯函数仍可用
    assert event_quarter("2026-12-23") == "2026-Q4"
    clusters = cluster_events([])
    assert clusters == []
