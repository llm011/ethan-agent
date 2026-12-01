"""User-interaction waits must propagate run cancellation instead of swallowing it."""
import asyncio

import pytest

from ethan.core.agent_tool_phase import StreamToolPhase
from ethan.core.ask_user import _REGISTRY as ASK_REGISTRY
from ethan.core.ask_user import AskUserEvent, AskUserProvider
from ethan.core.consent import _REGISTRY as CONSENT_REGISTRY
from ethan.core.consent import ConsentEvent, WebConsentProvider, set_consent_provider
from ethan.core.wait_for_user import _REGISTRY as WFU_REGISTRY
from ethan.core.wait_for_user import WaitForUserEvent, WaitForUserProvider
from ethan.providers.base import ToolCall
from ethan.tools.registry import ToolRegistry


@pytest.mark.parametrize("kind", ["ask_user", "wait_for_user"])
def test_interaction_wait_cancellation_cleans_pending_and_propagates(monkeypatch, kind):
    async def run():
        phase = StreamToolPhase()
        agent = type("AgentFixture", (), {"_registry": ToolRegistry(), "_consent_msgs": {}})()
        working = []
        args = (
            {"question": "continue?", "options": [], "default": "no"}
            if kind == "ask_user"
            else {"prompt": "finish the external step", "timeout": 300}
        )
        provider = AskUserProvider() if kind == "ask_user" else WaitForUserProvider()
        created = []

        def create(*args, **kwargs):
            event, future = original_create(*args, **kwargs)
            created.append((event, future))
            return event, future

        original_create = provider.create
        monkeypatch.setattr(provider, "create", create)
        if kind == "ask_user":
            monkeypatch.setattr("ethan.core.ask_user.AskUserProvider", lambda: provider)
        else:
            monkeypatch.setattr("ethan.core.wait_for_user.WaitForUserProvider", lambda: provider)

        calls = [ToolCall("call-1", kind, args)]
        stream = phase.prepare(agent, calls, working, 0)
        event = await anext(stream)
        assert getattr(event, "state", None) == "start"
        event = await anext(stream)
        assert isinstance(event, AskUserEvent if kind == "ask_user" else WaitForUserEvent)
        assert len(provider._pending) == 1
        waiting = asyncio.create_task(anext(stream))
        await asyncio.sleep(0)
        waiting.cancel()
        with pytest.raises(asyncio.CancelledError):
            await waiting
        assert provider._pending == {}
        await stream.aclose()

    asyncio.run(run())


@pytest.mark.parametrize("kind", ["ask_user", "wait_for_user"])
def test_interaction_generator_close_cleans_registry(monkeypatch, kind):
    async def run():
        phase = StreamToolPhase()
        agent = type("AgentFixture", (), {"_registry": ToolRegistry(), "_consent_msgs": {}})()
        provider = AskUserProvider() if kind == "ask_user" else WaitForUserProvider()
        if kind == "ask_user":
            monkeypatch.setattr("ethan.core.ask_user.AskUserProvider", lambda: provider)
            args = {"question": "continue?", "options": [], "default": "no"}
            registry = ASK_REGISTRY
        else:
            monkeypatch.setattr("ethan.core.wait_for_user.WaitForUserProvider", lambda: provider)
            args = {"prompt": "finish", "timeout": 300}
            registry = WFU_REGISTRY

        stream = phase.prepare(agent, [ToolCall("call-1", kind, args)], [], 0)
        await anext(stream)  # start
        event = await anext(stream)
        assert isinstance(event, AskUserEvent if kind == "ask_user" else WaitForUserEvent)
        assert registry.get(event.request_id) is provider
        await stream.aclose()
        assert provider._pending == {}
        assert event.request_id not in registry

    asyncio.run(run())


def test_consent_generator_close_cleans_registry():
    async def run():
        class Tool:
            side_effect = True

            def consent_check(self, **kwargs):
                return "write fixture"

            def consent_scope(self, **kwargs):
                return "fixture"

            def consent_always(self, **kwargs):
                return False

            def consent_destructive(self, **kwargs):
                return False

        tool = Tool()
        phase = StreamToolPhase()
        agent = type(
            "AgentFixture", (),
            {"_registry": type("Registry", (), {"get": lambda self, name: tool})()},
        )()
        provider = WebConsentProvider(session_id="interaction-close")
        set_consent_provider(provider)
        try:
            stream = phase.prepare(agent, [ToolCall("call-1", "danger", {})], [], 0)
            event = await anext(stream)
            assert isinstance(event, ConsentEvent)
            assert CONSENT_REGISTRY.get(event.request_id) is provider
            await stream.aclose()
            assert provider._pending == {}
            assert event.request_id not in CONSENT_REGISTRY
        finally:
            set_consent_provider(None)

    asyncio.run(run())
