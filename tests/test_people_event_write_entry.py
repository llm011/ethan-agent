"""通用人物事件写入入口（people_event_write）的合成用例验证。

全部用临时目录 + 假/本地 KB，不触碰正式 ~/.ethan、不联网、不发飞书、
不调用任何自动批准。覆盖任务要求的关键语义：

- 真实工具入口（preview 默认只读 / preview=false 才写）
- 幂等（同事件重放不重复）
- 多来源合并且来源全保留
- 不同事件不被吞
- 更正单独保留、不覆盖原文
- 无名单 → 拒绝
- 不依赖飞书任务（模块/工具导入与运行无 lark task 依赖）
- 权限边界：敏感信号默认拦截；非隔离后端拒绝敏感写入
- 事件时间归季度（跨季不按写入时间）
- HOME / ETHAN_DATA_DIR 隔离确认
"""

from __future__ import annotations

import asyncio
import os
from pathlib import Path

import pytest

from ethan.knowledge.filesystem import FilesystemKnowledgeBase
from ethan.knowledge.people_event_writer import (
    build_people_event_plan,
    commit_people_event_plan,
    load_roster_members,
)
from ethan.tools.builtin import people_event_write as pew_mod
from ethan.tools.builtin.people_event_write import PeopleEventWriteTool


@pytest.fixture
def isolated_env(tmp_path, monkeypatch):
    """把 HOME / ETHAN_DATA_DIR 都钉到临时目录，确保不碰正式库。"""
    data_dir = tmp_path / "ethan-data"
    home = tmp_path / "home"
    data_dir.mkdir()
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("ETHAN_DATA_DIR", str(data_dir))
    # config 模块在导入时固化了 CONFIG_DIR，显式 patch 两处。
    import ethan.core.config as cfg_mod

    monkeypatch.setattr(cfg_mod, "CONFIG_DIR", data_dir)
    monkeypatch.setattr(cfg_mod, "CONFIG_FILE", data_dir / "config.yaml")
    # paths 模块 from ...config import CONFIG_DIR 的绑定
    import ethan.core.paths as paths_mod

    monkeypatch.setattr(paths_mod, "CONFIG_DIR", data_dir)
    # 知识库注册表缓存清掉，避免拿到别的测试/真实后端实例
    from ethan.knowledge import registry as kb_registry

    kb_registry.clear_registry_cache()

    kb = FilesystemKnowledgeBase(data_dir / "knowledge" / "work")
    monkeypatch.setattr(pew_mod, "_kb_for", lambda user_id="", scene="": kb)
    return {"root": tmp_path, "data": data_dir, "home": home, "kb": kb}


def _run(coro):
    return asyncio.run(coro)


def _events():
    return [
        {
            "person": "张三",
            "text": "完成支付联调，卡点全清",
            "event_date": "2026-12-10",
            "source": "需求群 10:00",
            "event_key": "msg-1",
        },
        {
            "person": "张三",
            "text": "支付联调已完成，卡点全清",
            "event_date": "2026-12-10",
            "source": "私聊-李四",
            "event_key": "msg-1",
        },
    ]


# ── 隔离与依赖边界 ──────────────────────────────────────────────────────


def test_home_and_data_dir_are_isolated(isolated_env):
    assert Path(os.environ["ETHAN_DATA_DIR"]).is_relative_to(isolated_env["root"])
    assert Path(os.environ["HOME"]).is_relative_to(isolated_env["root"])
    # 名单文件不存在 → 空名单，绝不回退读真实 ~/.ethan
    assert load_roster_members() == set()


def test_entry_does_not_depend_on_lark_tasks():
    # 工具模块只依赖知识库写入服务；源码层面不得导入飞书任务相关模块。
    import inspect

    src = inspect.getsource(pew_mod) + inspect.getsource(
        __import__("ethan.knowledge.people_event_writer", fromlist=["x"])
    )
    for forbidden in ("lark_task", "lark-task", "task_and_schedule", "lark-cli task"):
        assert forbidden not in src, f"写入入口不应依赖 {forbidden}"
    # 工具可在无任何飞书配置下实例化
    tool = PeopleEventWriteTool()
    assert tool.name == "people_event_write"


# ── 无名单 / 授权边界 ────────────────────────────────────────────────────


def test_no_roster_and_no_named_consent_blocks(isolated_env):
    tool = PeopleEventWriteTool()
    out = _run(tool.run(events=_events(), preview=True))
    assert "未通过授权范围检查" in out
    assert "team.yaml" in out
    # 预览被拒时不得有任何档案文件
    assert list(isolated_env["kb"]._dir.rglob("*.md")) == []

    out_commit = _run(tool.run(events=_events(), preview=False))
    assert "拒绝写入" in out_commit
    assert list(isolated_env["kb"]._dir.rglob("*.md")) == []


def test_roster_allows_listed_person(tmp_path, monkeypatch):
    data_dir = tmp_path / "data"
    work = data_dir / "work"
    work.mkdir(parents=True)
    (work / "team.yaml").write_text(
        "members:\n  - name: 张三\n    role: 后端\n  - name: ''\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("ETHAN_DATA_DIR", str(data_dir))
    import ethan.core.config as cfg_mod

    monkeypatch.setattr(cfg_mod, "CONFIG_DIR", data_dir)
    import ethan.core.paths as paths_mod

    monkeypatch.setattr(paths_mod, "CONFIG_DIR", data_dir)
    roster = load_roster_members(work / "team.yaml")
    assert roster == {"张三"}

    kb = FilesystemKnowledgeBase(data_dir / "knowledge" / "work")
    plan = build_people_event_plan(_events(), kb=kb, roster=roster)
    assert plan.authorized is True
    assert len(plan.entries) == 1  # 两条同 key 来源聚成一条


def test_named_consent_only_allows_named_person(isolated_env):
    plan = build_people_event_plan(
        _events() + [{"person": "王五", "text": "整理文档", "event_date": "2026-12-09"}],
        kb=isolated_env["kb"],
        authorized_persons=["张三"],
    )
    assert plan.authorized is False
    assert any("王五" in s.reason for s in plan.skipped)


# ── 默认预览：不写盘 ────────────────────────────────────────────────────


def test_default_preview_does_not_write(isolated_env):
    tool = PeopleEventWriteTool()
    out = _run(tool.run(events=_events(), authorized_persons=["张三"]))  # preview 默认 True
    assert "预览" in out and "未落盘" in out
    assert "拟写入 1 条" in out
    assert "需求群 10:00" in out and "私聊-李四" in out
    assert list(isolated_env["kb"]._dir.rglob("*.md")) == []


# ── 真实提交 + 幂等 + 多来源 ─────────────────────────────────────────────


def test_commit_idempotent_and_keeps_all_sources(isolated_env):
    tool = PeopleEventWriteTool()
    kwargs = dict(events=_events(), preview=False, authorized_persons=["张三"])

    out1 = _run(tool.run(**kwargs))
    assert "已写入 1 条" in out1
    files = list(isolated_env["kb"]._dir.rglob("人物-张三.md"))
    assert len(files) == 1
    text = files[0].read_text(encoding="utf-8")
    # 多来源全部保留在同一条目
    assert "需求群 10:00" in text
    assert "私聊-李四" in text
    assert text.count("完成支付联调") + text.count("支付联调已完成") >= 1
    # 锚点进独立账本（Filesystem 后端不保留 frontmatter）
    ledger = isolated_env["data"] / "people_events" / "anchors.json"
    assert ledger.exists()
    assert "key:msg-1" in ledger.read_text(encoding="utf-8")
    # Obsidian 等支持 frontmatter 的后端也会写锚点（由专用测试覆盖）

    # 第二次提交：幂等，不新增条目/文件
    out2 = _run(tool.run(**kwargs))
    assert "没有需要写入的新事件" in out2 or "已写入 0 条" in out2
    files2 = list(isolated_env["kb"]._dir.rglob("人物-张三.md"))
    assert len(files2) == 1
    text2 = files2[0].read_text(encoding="utf-8")
    # 事件正文仍然只有一条（来源行不重复追加）
    assert text2.count("需求群 10:00") == 1
    assert text2.count("支付联调已完成") == 1
    # 账本里锚点仍只有一条记录
    import json

    ledger_data = json.loads(ledger.read_text(encoding="utf-8"))
    assert sum(1 for k in ledger_data if k.endswith("key:msg-1")) == 1


def test_short_substring_events_are_not_swallowed(isolated_env):
    """「11月事件」与「1月事件」是不同事实，子串包含不得判重吞掉。"""
    events = [
        {"person": "张三", "text": "11月复盘完成", "event_date": "2026-11-20", "source": "A", "event_key": "k11"},
        {"person": "张三", "text": "1月规划完成", "event_date": "2027-01-02", "source": "B", "event_key": "k1"},
    ]
    # 先写 11 月，再单独提交 1 月（档案里已有短文本相似条目），不得误判重复。
    kb = isolated_env["kb"]
    p1 = build_people_event_plan([events[0]], kb=kb, authorized_persons=["张三"])
    commit_people_event_plan(p1, kb=kb)
    p2 = build_people_event_plan([events[1]], kb=kb, authorized_persons=["张三"])
    assert len(p2.entries) == 1, [(s.text, s.reason) for s in p2.skipped]
    commit_people_event_plan(p2, kb=kb)
    text = (kb._dir / "people" / "人物-张三.md").read_text(encoding="utf-8")
    assert "11月复盘完成" in text and "1月规划完成" in text


def test_new_source_for_existing_event_is_merged_not_dropped(isolated_env):
    """首次写入来源 A；重放同一事件带来源 B：不新增事件，来源补进原条目。"""
    first = [{"person": "张三", "text": "完成支付联调", "event_date": "2026-12-10", "source": "群A", "event_key": "m1"}]
    plan1 = build_people_event_plan(first, kb=isolated_env["kb"], authorized_persons=["张三"])
    commit_people_event_plan(plan1, kb=isolated_env["kb"])

    second = [
        {"person": "张三", "text": "支付联调已完成", "event_date": "2026-12-10", "source": "群B", "event_key": "m1"}
    ]
    plan2 = build_people_event_plan(second, kb=isolated_env["kb"], authorized_persons=["张三"])
    assert len(plan2.entries) == 1
    assert plan2.entries[0].augment_only is True
    commit_people_event_plan(plan2, kb=isolated_env["kb"])

    text = (isolated_env["kb"]._dir / "people" / "人物-张三.md").read_text(encoding="utf-8")
    assert text.count("支付联调") >= 1
    assert "群A" in text and "群B" in text
    # 仍然只有一条事件 bullet
    assert sum(1 for ln in text.splitlines() if ln.strip().startswith("- ") and "联调" in ln) == 1


def test_content_fingerprint_idempotent_without_event_key(isolated_env):
    events = [
        {"person": "张三", "text": "修复登录态跨域问题", "event_date": "2026-12-11"},
        {"person": "张三", "text": "修复登录态跨域问题！", "event_date": "2026-12-11"},
    ]
    plan1 = build_people_event_plan(events, kb=isolated_env["kb"], authorized_persons=["张三"])
    assert len(plan1.entries) == 1
    commit_people_event_plan(plan1, kb=isolated_env["kb"])
    plan2 = build_people_event_plan(events, kb=isolated_env["kb"], authorized_persons=["张三"])
    assert len(plan2.entries) == 0
    assert len(plan2.skipped) == 1
    assert "锚点命中" in plan2.skipped[0].reason or "文本去重" in plan2.skipped[0].reason


# ── 不同事件不被吞；不同人不合并 ────────────────────────────────────────


def test_distinct_events_and_people_kept(isolated_env):
    events = [
        {"person": "张三", "text": "完成支付联调", "event_date": "2026-12-10"},
        {"person": "张三", "text": "修复登录态跨域问题", "event_date": "2026-12-11"},
        {"person": "李四", "text": "完成支付联调", "event_date": "2026-12-10"},
    ]
    plan = build_people_event_plan(events, kb=isolated_env["kb"], authorized_persons=["张三", "李四"])
    assert len(plan.entries) == 3
    report = commit_people_event_plan(plan, kb=isolated_env["kb"])
    assert len(report["written"]) == 3
    zhang = (isolated_env["kb"]._dir / "people" / "人物-张三.md").read_text(encoding="utf-8")
    li = (isolated_env["kb"]._dir / "people" / "人物-李四.md").read_text(encoding="utf-8")
    assert "支付联调" in zhang and "登录态" in zhang
    assert "支付联调" in li and "登录态" not in li


# ── 更正单独保留 ────────────────────────────────────────────────────────


def test_correction_kept_separately_and_original_not_overwritten(isolated_env):
    events = [
        {
            "person": "张三",
            "text": "支付联调在 12 月 10 日完成",
            "event_date": "2026-12-10",
            "source": "群",
            "event_key": "k1",
        },
        {
            "person": "张三",
            "text": "更正：支付联调实际是 12 月 11 日完成",
            "event_date": "2026-12-11",
            "source": "私聊",
            "kind": "correction",
        },
    ]
    plan = build_people_event_plan(events, kb=isolated_env["kb"], authorized_persons=["张三"])
    kinds = {(e.text[:6], e.correction) for e in plan.entries}
    assert any(corr for _, corr in kinds)
    assert len(plan.entries) == 2

    commit_people_event_plan(plan, kb=isolated_env["kb"])
    text = (isolated_env["kb"]._dir / "people" / "人物-张三.md").read_text(encoding="utf-8")
    # 原文保留
    assert "支付联调在 12 月 10 日完成" in text
    # 更正独立成行且带 [更正]
    assert "[更正]" in text and "实际是 12 月 11 日" in text
    # 更正日期归到 12-11，原事件在 12-10
    assert "## 12-11" in text and "## 12-10" in text

    # 重放：更正也幂等
    plan2 = build_people_event_plan(events, kb=isolated_env["kb"], authorized_persons=["张三"])
    assert all(s.reason for s in plan2.skipped)
    assert plan2.entries == []


# ── 事件时间归季度 ──────────────────────────────────────────────────────


def test_quarter_follows_event_time_across_year_boundary(isolated_env):
    events = [
        {"person": "张三", "text": "年末复盘提交", "event_date": "2026-12-31"},
        {"person": "张三", "text": "年初规划启动", "event_date": "2027-01-02"},
    ]
    plan = build_people_event_plan(events, kb=isolated_env["kb"], authorized_persons=["张三"])
    q = {e.text: e.quarter for e in plan.entries}
    assert q["年末复盘提交"] == "2026-Q4"
    assert q["年初规划启动"] == "2027-Q1"

    commit_people_event_plan(plan, kb=isolated_env["kb"])
    text = (isolated_env["kb"]._dir / "people" / "人物-张三.md").read_text(encoding="utf-8")
    assert "# 2027-01" in text and "# 2026-12" in text


def test_missing_event_date_rejected_not_today(isolated_env):
    with pytest.raises(Exception):
        build_people_event_plan(
            [{"person": "张三", "text": "某事件", "event_date": ""}],
            kb=isolated_env["kb"],
            authorized_persons=["张三"],
        )
    tool = PeopleEventWriteTool()
    out = _run(tool.run(events=[{"person": "张三", "text": "x", "event_date": ""}], authorized_persons=["张三"]))
    assert "event_date" in out


# ── 敏感与共享后端边界 ──────────────────────────────────────────────────


def test_sensitive_default_blocked(isolated_env):
    events = [{"person": "张三", "text": "Q4 绩效评级 A，排名第 2", "event_date": "2026-12-10"}]
    plan = build_people_event_plan(events, kb=isolated_env["kb"], authorized_persons=["张三"])
    assert plan.entries == []
    assert any("敏感" in s.reason for s in plan.skipped)
    # 即便 preview=false，服务层也不会写
    report = commit_people_event_plan(plan, kb=isolated_env["kb"])
    assert report["written"] == []
    assert list(isolated_env["kb"]._dir.rglob("*.md")) == []


class _RemoteLikeKB(FilesystemKnowledgeBase):
    """模拟 external/notion 这类不保证访问隔离的后端（名字不含 filesystem/obsidian）。"""


def test_sensitive_blocked_on_non_isolated_backend(tmp_path):
    kb = _RemoteLikeKB(tmp_path / "remote")
    events = [{"person": "张三", "text": "薪资调整到 50k", "event_date": "2026-12-10"}]
    plan = build_people_event_plan(events, kb=kb, authorized_persons=["张三"], allow_sensitive=True)
    assert plan.isolation_ok is False
    assert plan.entries == []
    assert any("隔离" in s.reason for s in plan.skipped)


def test_sensitive_allowed_on_local_backend_with_explicit_flag(isolated_env):
    events = [{"person": "张三", "text": "绩效评级 A（用户明确要求本地留存）", "event_date": "2026-12-10"}]
    plan = build_people_event_plan(events, kb=isolated_env["kb"], authorized_persons=["张三"], allow_sensitive=True)
    assert len(plan.entries) == 1
    commit_people_event_plan(plan, kb=isolated_env["kb"])
    assert (isolated_env["kb"]._dir / "people" / "人物-张三.md").exists()


# ── 工具 consent：preview=false 才要授权 ────────────────────────────────


def test_consent_gate_only_for_commit():
    tool = PeopleEventWriteTool()
    assert tool.consent_check(events=[{}], preview=True) is None
    desc = tool.consent_check(events=[{}, {}], preview=False)
    assert desc and "2 条" in desc
    assert tool.consent_scope(events=[], preview=False) == "people_event_write"


def test_single_char_cjk_name_accepted():
    plan = build_people_event_plan(
        [{"person": "李", "text": "完成评审", "event_date": "2026-12-10"}],
        kb=None, authorized_persons=["李"],
    )
    assert plan.authorized is True
    assert plan.persons == ["李"]


def test_sensitive_signal_in_source_metadata_still_blocked(isolated_env):
    events = [{"person": "张三", "text": "完成季度沟通", "event_date": "2026-12-10",
               "source": "绩效评级排名表"}]
    plan = build_people_event_plan(events, kb=isolated_env["kb"], authorized_persons=["张三"])
    assert plan.entries == []
    assert any("敏感" in s.reason for s in plan.skipped)


def test_consent_gate_recognizes_string_false_before_schema_coercion():
    # consent_check 在 registry schema 强转之前用原始参数调用，
    # 文本型通道可能传 "false" 字符串，不能被当成真值跳过授权。
    tool = PeopleEventWriteTool()
    assert tool.consent_check(events=[{"person": "张三"}], preview="false") is not None
    assert tool.consent_check(events=[{"person": "张三"}], preview="0") is not None
    assert tool.consent_check(events=[{"person": "张三"}], preview="true") is None
    assert tool.consent_check(events=[{"person": "张三"}], preview=None) is None


# ── 跨季度冲突标记但不丢事件 ────────────────────────────────────────────


def test_append_keeps_entries_inside_day_section(isolated_env):
    """同一档案多次追加：bullet 必须落在日期小节内，不被插到月份分隔线之后。"""
    tool = PeopleEventWriteTool()
    for i, text in enumerate(["完成支付联调", "修复登录跨域", "组织周会"], start=1):
        events = [
            {"person": "张三", "text": text, "event_date": "2026-12-10", "source": f"src{i}", "event_key": f"k{i}"}
        ]
        out = _run(tool.run(events=events, preview=False, authorized_persons=["张三"]))
        assert "已写入 1 条" in out
    text = (isolated_env["kb"]._dir / "people" / "人物-张三.md").read_text(encoding="utf-8")
    lines = text.splitlines()
    month_idx = lines.index("# 2026-12")
    day_idx = lines.index("## 12-10")
    bullets = [i for i, ln in enumerate(lines) if ln.strip().startswith("- ") and "来源" in ln]
    assert month_idx < day_idx < min(bullets)
    # 所有事件 bullet 都在日期标题之后，且没有 bullet 出现在任何分隔线之后
    for b in bullets:
        assert not any(lines[s].strip() == "---" and s < b for s in range(day_idx, b))
    assert text.count("完成支付联调") == 1 and text.count("组织周会") == 1

    # 再追加另一个月，旧条目仍在 12 月小节内、新月在最上
    out = _run(
        tool.run(
            events=[
                {"person": "张三", "text": "跨年规划", "event_date": "2027-01-02", "source": "src4", "event_key": "k4"}
            ],
            preview=False,
            authorized_persons=["张三"],
        )
    )
    assert "已写入 1 条" in out
    text2 = (isolated_env["kb"]._dir / "people" / "人物-张三.md").read_text(encoding="utf-8")
    assert text2.index("# 2027-01") < text2.index("# 2026-12")
    assert text2.index("组织周会") > text2.index("## 12-10")
    lines2 = text2.splitlines()
    for i, ln in enumerate(lines2):
        if ln.strip() == "---" and i > 8:
            assert lines2[i - 1].strip() == "" and lines2[i + 1].strip() == ""


def test_cross_quarter_conflict_reported(isolated_env):
    events = [
        {"person": "张三", "text": "季度复盘材料已提交", "event_date": "2026-09-30", "event_key": "q1"},
        {"person": "张三", "text": "季度复盘材料已提交", "event_date": "2026-10-01", "event_key": "q1"},
    ]
    plan = build_people_event_plan(events, kb=isolated_env["kb"], authorized_persons=["张三"])
    assert plan.quarter_conflicts
    # 同一 event_key 但事件日期不同：不吞掉不同日期事实，按日期拆成两条，
    # 各自锚点带日期后缀保证幂等；跨季冲突通过 warnings 提示人工确认。
    assert len(plan.entries) == 2
    assert plan.warnings
    quarters = {e.quarter for e in plan.entries}
    assert quarters == {"2026-Q3", "2026-Q4"}

    # 重放幂等
    commit_people_event_plan(plan, kb=isolated_env["kb"])
    plan2 = build_people_event_plan(events, kb=isolated_env["kb"], authorized_persons=["张三"])
    assert plan2.entries == []
