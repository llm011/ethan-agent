import asyncio
import json
import logging
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import httpx
import pytest

from ethan.core.agent_generation import StreamTransport
from ethan.core.agent_loop_state import LoopState, inject_decision_context
from ethan.core.config import ProviderConfig
from ethan.core.context import SUPPLEMENT_RUN
from ethan.core.run_manager import ChatRun
from ethan.core.supplement_images import PRIVATE_IMAGE_ERROR, SupplementImage
from ethan.providers.base import Message
from ethan.providers.openai_compat import OpenAICompatProvider


def backend(content="synthetic response"):
    return httpx.Response(200, headers={"Content-Type": "text/event-stream"}, content=(
        f'data: {json.dumps({"choices": [{"index": 0, "delta": {"content": content}, "finish_reason": "stop"}]})}\n\n'
        'data: {"choices": [], "usage": {"prompt_tokens": 2, "completion_tokens": 1, "total_tokens": 3}}\n\n'
        'data: [DONE]\n\n'
    ))


@pytest.mark.parametrize("case", ["ok", "empty", "http-error", "stream-error", "redirect", "changed", "usage-eof", "finish-eof", "initial-usage-eof"])
def test_single_request_without_sdk_body_logs_or_model_switch(case, caplog):
    caplog.set_level(logging.DEBUG)
    put = []
    private = "synthetic-private-caption"
    asset = SupplementImage("image/png", b"synthetic-raster-bytes")
    encoded = asset.model_payload()["data"]

    async def scenario():
        provider = OpenAICompatProvider(ProviderConfig(api_key="synthetic-key", base_url="https://synthetic.test/v1"), "synthetic", vision=True)
        other = Mock()

        def receive(request):
            data = request.read().decode()
            put.append(data)
            assert request.url.host == "synthetic.test"
            if case == "initial-usage-eof" or (case == "usage-eof" and private in data):
                response = backend()
                return httpx.Response(200, content=response.content.replace(b'"finish_reason": "stop"', b'"finish_reason": null').replace(b'data: [DONE]\n\n', b''))
            if private not in data:
                return backend()
            if case == "finish-eof":
                return httpx.Response(200, content=backend().content.replace(b'data: [DONE]\n\n', b''))
            if case == "empty":
                return backend("")
            if case == "http-error":
                return httpx.Response(400, json={"error": f"{encoded} {private}"})
            if case == "stream-error":
                return httpx.Response(200, content=f'data: {json.dumps({"error": {"message": encoded + private}})}\n\n')
            if case == "redirect":
                return httpx.Response(307, headers={"Location": "https://other.test/v1/chat/completions"})
            return backend()

        http = httpx.AsyncClient(transport=httpx.MockTransport(receive), follow_redirects=True)
        provider._http_client = http
        # Use the installed real SDK for both the ordinary generation and private SSE parsing.
        from ethan.providers._usage_observation import ObservedAsyncOpenAI
        provider._client = ObservedAsyncOpenAI(api_key="synthetic-key", base_url="https://synthetic.test/v1", http_client=http, max_retries=0)
        run = ChatRun("synthetic", user_id="owner")
        marker = SUPPLEMENT_RUN.set(run)
        agent = SimpleNamespace(_provider=provider, usage=SimpleNamespace(add=lambda _: None), _parse_stream_text_tool_calls=lambda _: [])
        state = LoopState([Message("user", "synthetic ordinary message")], "", [], 3, provider, 1)
        transport = StreamTransport()
        try:
            assert not run.supplement_capability
            events = [event async for event in transport.generate(agent, state, None, "")]
            if case == "initial-usage-eof":
                assert events and run.supplement_capability is None
                return
            assert events and run.supplement_recipient is provider and run.supplement_capability
            state.append_injection([{"id": "synthetic-id", "content": private, "assets": [asset], "capability": run.supplement_capability}])
            if case == "changed":
                state.provider = other
            if case == "ok":
                assert [event async for event in transport.generate(agent, state, None, "")]
                assert [event async for event in transport.generate(agent, state, None, "", purpose="nudge")]
            else:
                with pytest.raises(RuntimeError, match=PRIVATE_IMAGE_ERROR) as error:
                    _ = [event async for event in transport.generate(agent, state, None, "")]
                assert error.value.__suppress_context__
            assert not state.private_injections
            assert all(private not in msg.content and not msg.images for msg in state.working + state.wire_transcript)
            assert private not in json.dumps(run.events)
            assert other.mock_calls == []
        finally:
            SUPPLEMENT_RUN.reset(marker)
            await provider._client.close()

    asyncio.run(scenario())
    assert sum(private in body and encoded in body for body in put) == (0 if case in {"changed", "initial-usage-eof"} else 1)
    assert private not in caplog.text and encoded not in caplog.text


@pytest.mark.parametrize("vision,proxy,valid", [(None, None, False), (False, None, False), (True, "http://proxy.test:8000", False), (True, None, True)])
def test_only_explicit_unproxied_vision_can_receive_private_images(vision, proxy, valid):
    async def scenario():
        provider = OpenAICompatProvider(ProviderConfig(api_key="synthetic-key", base_url="https://synthetic.test/v1"), "synthetic", proxy=proxy, vision=vision)
        try:
            assert provider.can_accept_private_supplement() is valid
        finally:
            await provider._client.close()
    asyncio.run(scenario())


def test_auxiliary_recall_never_receives_private_supplement():
    recall = AsyncMock(return_value="synthetic recall")
    agent = SimpleNamespace(_build_extended_memory=recall, _get_last_user_text=lambda msgs: msgs[-1].content,
                            _build_all_skills_brief=lambda: "", _build_all_tools_brief=lambda: "")
    state = LoopState([Message("user", "original synthetic question")], "", [], 3, None, 1)
    state.need_enhanced = True
    state.response = Message("assistant", "synthetic answer")
    state.append_injection([{"id": "synthetic", "content": "private synthetic caption", "assets": []}])
    asyncio.run(inject_decision_context(agent, state))
    recall.assert_awaited_once_with("original synthetic question", max_items=30)
    assert "private synthetic caption" not in repr(state.working + state.wire_transcript)
