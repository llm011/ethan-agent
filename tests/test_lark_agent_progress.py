"""飞书真实 handler 消费事件：不中断答案流、终态清理和持久化。"""
import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from ethan.providers.base import ThinkingEvent, ToolEvent


@pytest.mark.parametrize("outcome", ["done", "cancelled", "error"])
def test_handler_progress_lifecycle(outcome):
    from ethan.interface.channels.lark import agent as handler
    from ethan.interface.channels.lark import stream

    store = SimpleNamespace(
        load=AsyncMock(return_value=SimpleNamespace(messages=[], mode="")),
        save_message=AsyncMock(return_value=42), update_message=AsyncMock(), touch=AsyncMock(),
    )
    progress = SimpleNamespace(start=AsyncMock(), tool_event=AsyncMock(), finish=AsyncMock())
    send_markdown = AsyncMock(return_value="om_markdown")

    async def events(_):
        yield ToolEvent(tool_name="shell", tool_call_id="a", args_summary="true", state="start")
        yield ToolEvent(tool_name="shell", tool_call_id="a", args_summary="", state="done")
        yield "这是已经完成的结果，并且正在实时输出正文。" * 3
        if outcome == "cancelled":
            raise asyncio.CancelledError()
        if outcome == "error":
            raise RuntimeError("provider failure")
        yield "最后一段。"

    fake_agent = SimpleNamespace(
        stream_chat=events,
        usage=SimpleNamespace(input_tokens=10, output_tokens=20, cache_tokens=0),
        _provider=SimpleNamespace(model="fake"),
    )
    cfg = SimpleNamespace(defaults=SimpleNamespace(model="fake", agent_name="Ethan"))
    original = dict(stream._lark_chat_map)
    stream._lark_chat_map["oc_test"] = "session-test"
    try:
        with (
            patch("ethan.memory.session.get_session_store", AsyncMock(return_value=store)),
            patch("ethan.core.config.get_config", return_value=cfg),
            patch("ethan.core.agent.Agent", return_value=fake_agent),
            patch("ethan.core.agent_factory.build_tool_registry", return_value=MagicMock()),
            patch("ethan.skills.registry.SkillRegistry"),
            patch.object(handler, "_resolve_quoted_text", AsyncMock(return_value=("", ""))),
            patch.object(handler, "ProgressCard", return_value=progress),
            patch.object(handler, "_send_reply", send_markdown),
            patch("ethan.interface.routers.tasks._maybe_consolidate", AsyncMock()),
        ):
            asyncio.run(handler._handle_agent_message(
                {}, chat_id="oc_test", message_id="om_q", text="test", sender_open_id="owner",
                owner_open_id="owner", is_owner=True, owner_claimed=True, btw_mode=False,
                ts=SimpleNamespace(clear=AsyncMock(), move_to=AsyncMock()),
            ))
        progress.start.assert_awaited_once()
        assert progress.tool_event.await_count == 2
        if outcome == "done":
            progress.finish.assert_awaited_once_with(outcome, answer_ready=True)
            assert send_markdown.await_count >= 1
            sent_text = send_markdown.await_args.args[1]
            assert "这是已经完成的结果" in sent_text
        else:
            progress.finish.assert_awaited_once_with(outcome)
            assert send_markdown.await_count >= 1
        assert not stream._lark_running_tasks.get("oc_test")
        if outcome == "done":
            response = store.update_message.call_args.args[-1]
            assert "这是已经完成的结果" in response.content
            assert "true" not in response.content
            assert response.tool_steps[0]["state"] == "done"
    finally:
        stream._lark_chat_map.clear()
        stream._lark_chat_map.update(original)
        stream._lark_running_tasks.pop("oc_test", None)


def test_handler_forwards_thinking_events():
    from ethan.interface.channels.lark import agent as handler
    from ethan.interface.channels.lark import stream

    store = SimpleNamespace(
        load=AsyncMock(return_value=SimpleNamespace(messages=[], mode="")),
        save_message=AsyncMock(return_value=42), update_message=AsyncMock(), touch=AsyncMock(),
    )
    progress = SimpleNamespace(
        start=AsyncMock(), thinking=AsyncMock(), tool_event=AsyncMock(), finish=AsyncMock(),
    )
    send_markdown = AsyncMock(return_value="om_markdown")

    async def events(_):
        yield ThinkingEvent(delta="internal reasoning")
        yield ToolEvent(tool_name="skill_read", tool_call_id="a", args_summary="name=demo", state="start")
        yield ToolEvent(tool_name="skill_read", tool_call_id="a", args_summary="", state="done", result_preview="ok")
        yield "完成。"

    fake_agent = SimpleNamespace(
        stream_chat=events,
        usage=SimpleNamespace(input_tokens=10, output_tokens=20, cache_tokens=0),
        _provider=SimpleNamespace(model="fake"),
    )
    cfg = SimpleNamespace(defaults=SimpleNamespace(model="fake", agent_name="Ethan"))
    original = dict(stream._lark_chat_map)
    stream._lark_chat_map["oc_test"] = "session-test"
    try:
        with (
            patch("ethan.memory.session.get_session_store", AsyncMock(return_value=store)),
            patch("ethan.core.config.get_config", return_value=cfg),
            patch("ethan.core.agent.Agent", return_value=fake_agent),
            patch("ethan.core.agent_factory.build_tool_registry", return_value=MagicMock()),
            patch("ethan.skills.registry.SkillRegistry"),
            patch.object(handler, "_resolve_quoted_text", AsyncMock(return_value=("", ""))),
            patch.object(handler, "ProgressCard", return_value=progress),
            patch.object(handler, "_send_reply", send_markdown),
            patch("ethan.interface.routers.tasks._maybe_consolidate", AsyncMock()),
        ):
            asyncio.run(handler._handle_agent_message(
                {}, chat_id="oc_test", message_id="om_q", text="test", sender_open_id="owner",
                owner_open_id="owner", is_owner=True, owner_claimed=True, btw_mode=False,
                ts=SimpleNamespace(clear=AsyncMock(), move_to=AsyncMock()),
            ))
        progress.thinking.assert_awaited_once()
        assert progress.tool_event.await_count == 2
        progress.finish.assert_awaited_once_with("done", answer_ready=True)
    finally:
        stream._lark_chat_map.clear()
        stream._lark_chat_map.update(original)
        stream._lark_running_tasks.pop("oc_test", None)
