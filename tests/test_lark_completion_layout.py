"""完成态清晰分层且不伪造任务成功。"""
import asyncio
from unittest.mock import AsyncMock

import pytest

from ethan.interface.channels.lark import progress
from ethan.providers.base import ToolEvent


class _OfflineEntity:
    """CardKit 不可用的离线替身：这些用例验证的是整卡 patch 路径的布局。"""

    send_unknown = False

    async def create(self, card, chat_id, reply_to_msg_id=""):
        return None


def _offline_entity():
    return _OfflineEntity()


@pytest.mark.parametrize("seconds, expected", [(0, "0s"), (59, "59s"), (60, "1m 00s"), (284, "4m 44s"), (4440, "1h 14m")])
def test_duration(seconds, expected):
    assert progress._duration(seconds) == expected


@pytest.mark.parametrize("state, statuses, expected_color", [
    ("done", ["done", "done"], "green"),
    ("done", ["done", "pending"], "orange"),
    ("done", ["done", "skipped"], "orange"),
    ("error", ["done"], "red"),
    ("cancelled", ["done"], "grey"),
])
def test_completion_sections(monkeypatch, state, statuses, expected_color):
    monkeypatch.setattr(progress, "_send_interactive_card", AsyncMock(return_value="om_test"))
    monkeypatch.setattr(progress, "_edit_interactive_card", AsyncMock(return_value=True))
    monkeypatch.setattr(progress, "_CardEntity", _offline_entity)

    async def check():
        p = progress.ProgressCard("chat")
        await p.start()
        p._plan = [{"desc": f"步骤{i}", "status": status} for i, status in enumerate(statuses)]
        await p.tool_event(ToolEvent("shell", "echo test", "start", tool_call_id="a"))
        await p.tool_event(ToolEvent("shell", "", "done", tool_call_id="a"))
        await p.finish(state, answer_ready=True)
        card = p._card()
        assert card["header"]["template"] == expected_color
        elements = card["body"]["elements"]
        plan = next(e for e in elements if e["tag"] == "column_set")
        assert plan["columns"][0]["background_style"] == "grey-50"
        assert "执行步骤" in plan["columns"][0]["elements"][0]["content"]
        details = next(e for e in elements if e["tag"] == "collapsible_panel" and e.get("element_id") != "steps")
        assert not details["expanded"] and "border" not in details
        assert details["background_color"] == "grey-50"
        assert "执行过程" in details["header"]["title"]["content"]
        assert elements[-2]["tag"] == "hr"
        assert f"<font color='{expected_color}'>" in elements[-1]["content"]
        assert "font_color" not in elements[-1]
        assert "详见回复卡片" in elements[-1]["content"]
        if expected_color == "orange":
            assert "本轮执行已完成" not in elements[-1]["content"]
            assert "全部完成" not in plan["columns"][0]["elements"][0]["content"]
        if expected_color == "green":
            assert "全部完成" in plan["columns"][0]["elements"][0]["content"]
        assert p._heartbeat_task is None
    asyncio.run(check())


def test_no_answer_does_not_point_to_nonexistent_card(monkeypatch):
    monkeypatch.setattr(progress, "_send_interactive_card", AsyncMock(return_value="om_test"))
    monkeypatch.setattr(progress, "_edit_interactive_card", AsyncMock(return_value=True))
    monkeypatch.setattr(progress, "_CardEntity", _offline_entity)

    async def check():
        p = progress.ProgressCard("chat")
        await p.start()
        await p.finish()
        footer = p._card()["body"]["elements"][-1]["content"]
        assert "未生成有效总结" in footer
        assert "详见回复卡片" not in footer
    asyncio.run(check())
