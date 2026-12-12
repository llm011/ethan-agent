"""progress_note：长任务中途用一句话汇报进展（工具、注册与广播、飞书进度卡）。"""
import asyncio
import json
from unittest.mock import AsyncMock

from ethan.core.agent_factory import build_tool_registry
from ethan.core.config_parts.models import RoutingConfig
from ethan.interface.channels.lark import progress as lark_progress
from ethan.interface.channels.lark.progress import ProgressCard
from ethan.providers.base import ToolEvent
from ethan.tools.builtin.progress_note import ProgressNoteTool


def test_tool_returns_the_note_itself():
    async def run():
        tool = ProgressNoteTool()
        assert await tool.run(text="  已完成 2 个步骤，\n两家店都已受理但没订上 ") == "已完成 2 个步骤， 两家店都已受理但没订上"
        assert "未汇报" in await tool.run(text="   ")
        assert tool.side_effect is False
    asyncio.run(run())


def test_registered_and_broadcast_in_both_tiers():
    assert build_tool_registry(toolset="full", channel="web").get("progress_note") is not None
    routing = RoutingConfig()
    assert "progress_note" in routing.fast_base_tools
    assert "progress_note" in routing.base_tools


class _OfflineEntity:
    available = False
    active = False
    message_id = None


def test_lark_card_shows_note_once_as_its_own_line(monkeypatch):
    monkeypatch.setattr(lark_progress, "_send_interactive_card", AsyncMock(return_value="om"))
    monkeypatch.setattr(lark_progress, "_edit_interactive_card", AsyncMock(return_value=True))
    monkeypatch.setattr(lark_progress, "_CardEntity", lambda: _OfflineEntity())

    async def check():
        card = ProgressCard("chat")
        await card.start()
        await card.tool_event(ToolEvent("progress_note", "text=已完成 2 个步骤", "start", tool_call_id="n1"))
        assert "n1" not in card._calls  # start 不上屏
        await card.tool_event(ToolEvent("progress_note", "text=已完成 2 个步骤", "done", tool_call_id="n1",
                                        result_preview="已完成 2 个步骤，两家店都已受理但没订上"))
        call = card._calls["n1"]
        assert call.state == "done"
        assert call.intent == "已完成 2 个步骤，两家店都已受理但没订上"
        rendered = json.dumps(card._card(), ensure_ascii=False)
        assert "进展" in rendered and "两家店都已受理但没订上" in rendered
        await card.finish()
    asyncio.run(check())
