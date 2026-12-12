"""创建定时任务时的相关性提示：纯启发式，宁可漏报不乱报。"""
import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

from ethan.memory.session import SessionStore
from ethan.scheduler.related import cron_clock, find_related, format_hint, tokens
from ethan.tools.builtin import schedule as tools


def _new(**over):
    job = {"job_id": "new-job", "title": "每日早报汇总", "prompt": "汇总今天的新闻并推送",
           "cron": "5 8 * * *", "scene": "work", "tags": []}
    job.update(over)
    return job


def _job(**over):
    job = {"id": "morning-report", "title": "每日早报", "prompt": "每天早上汇总新闻",
           "cron": "0 8 * * *", "trigger": "cron[hour='8', minute='0']", "scene": "work", "tags": []}
    job.update(over)
    return job


def test_tokens_drop_stop_phrases_before_splitting():
    # 先剔除高频词再切 bigram：否则「任务提醒」会切出「务提」这种跨词边界的假重合。
    assert tokens("每天的任务提醒") == set()
    assert tokens("每周提醒我一下") == set()
    assert tokens("每日早报") == {"每日", "日早", "早报"}
    assert tokens("Daily Backup") == {"daily", "backup"}


def test_cron_clock_only_accepts_comparable_crons():
    assert cron_clock("5 8 * * *") == (8, 5)
    assert cron_clock("0 8 1 * *") is None  # 每月某天：和每天的不可比
    assert cron_clock("*/5 * * * *") is None
    assert cron_clock("bad") is None


def test_title_overlap_reports_time_gap():
    related = find_related(_new(), [_job()])
    assert [item.job_id for item in related] == ["morning-report"]
    assert related[0].gap_minutes == 5
    assert any("重合词" in reason for reason in related[0].reasons)
    hint = format_hint(_new(), related)
    assert "morning-report" in hint and "几乎同时" in hint and "合并" in hint


def test_unrelated_jobs_are_ignored():
    unrelated = _new(title="给妈妈打电话", prompt="每周六晚上打个电话", cron="0 20 * * 6")
    assert find_related(unrelated, [_job()]) == []
    assert format_hint(unrelated, []) == ""


def test_shared_tag_marks_related_across_scenes():
    new = _new(title="喝水", prompt="喝水", cron="0 9 * * 2", scene="life", tags=["health"])
    other = _job(scene="work", tags=["health"], title="每周运动", prompt="去跑步", cron="0 7 * * 1")
    related = find_related(new, [other])
    assert [item.job_id for item in related] == ["morning-report"]
    assert related[0].reasons[0] == "共同标签：health"
    assert related[0].gap_minutes is None  # 周二 vs 周一：不同时段不可比


def test_same_job_id_update_has_no_hint():
    assert find_related(_new(), [_job(id="new-job")]) == []


def test_stopwords_alone_do_not_match():
    new = _new(title="每天的任务提醒", prompt="每天提醒我一下", cron="0 9 * * *")
    other = _job(title="每周任务提醒", prompt="每周提醒我一下", cron="0 9 * * 1")
    assert find_related(new, [other]) == []


def test_gap_wording_for_later_and_earlier():
    later = find_related(_new(cron="30 9 * * *"), [_job()])
    assert later[0].gap_minutes == 90
    assert "比本任务早 90 分钟" in format_hint(_new(cron="30 9 * * *"), later)
    earlier = find_related(_new(cron="30 7 * * *"), [_job()])
    assert earlier[0].gap_minutes == -30
    assert "几乎同时" in format_hint(_new(cron="30 7 * * *"), earlier)


def _tool_client(monkeypatch, jobs, *, get_error=None):
    client = AsyncMock()
    client.__aenter__.return_value = client
    client.post.return_value = SimpleNamespace(raise_for_status=lambda: None, json=lambda: {"session_id": "allocated"})
    if get_error is not None:
        client.get.side_effect = get_error
    else:
        client.get.return_value = SimpleNamespace(raise_for_status=lambda: None, json=lambda: {"jobs": jobs})
    monkeypatch.setattr(tools, "_http_client", lambda: client)
    return client


def _run_tool(tmp_path, monkeypatch, jobs, *, get_error=None):
    async def run():
        store = SessionStore(db_path=tmp_path / "sessions.db")
        await store.init()
        monkeypatch.setattr("ethan.memory.session.get_session_store", AsyncMock(return_value=store))
        _tool_client(monkeypatch, jobs, get_error=get_error)
        try:
            return await tools.ScheduleCreateTool().run(
                job_id="new-job", title="每日早报汇总", prompt="汇总今天的新闻并推送", cron="5 8 * * *")
        finally:
            await store.close()
    return asyncio.run(run())


def test_create_appends_related_note(tmp_path, monkeypatch):
    result = _run_tool(tmp_path, monkeypatch, [_job()])
    assert "(Session: allocated)" in result
    assert "发现可能相关的已有定时任务" in result and "morning-report" in result


def test_create_without_related_jobs_has_no_note(tmp_path, monkeypatch):
    result = _run_tool(tmp_path, monkeypatch, [_job(title="给妈妈打电话", prompt="每周六晚上打个电话", cron="0 20 * * 6")])
    assert result.endswith("(Session: allocated)")


def test_list_failure_does_not_block_creation(tmp_path, monkeypatch):
    result = _run_tool(tmp_path, monkeypatch, [], get_error=RuntimeError("schedule API down"))
    assert result.endswith("(Session: allocated)")


def test_schedule_create_description_tells_model_to_check_existing_tasks():
    """提示词层规则：创建前先看邻居；有硬约束时先拆成有先后的任务。

    写在工具描述里而不是 agent.md：agent.md 每轮全文注入且已有预算上限
    （tests/test_prompt_budget.py），规则跟着工具走才能在 fast/full 两档都到模型眼前。
    """
    from ethan.tools.builtin.schedule import ScheduleCreateTool

    description = ScheduleCreateTool.description
    assert "schedule_list" in description
    assert "hard constraint" in description
