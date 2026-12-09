"""Offline SDK request/transport tests; no credentials or real messages."""
import asyncio
import json
import threading
import time
from functools import wraps
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from ethan.interface.channels.lark import cardkit
from ethan.interface.channels.lark.render import _render_card_content


def run_async(fn):
    """Keep these offline tests runnable without the optional asyncio plugin."""
    @wraps(fn)
    def run(*args, **kwargs):
        return asyncio.run(fn(*args, **kwargs))
    return run


@run_async
async def test_real_legacy_patch_cancel_order(monkeypatch):
    from ethan.interface.channels.lark import send

    entered, release = threading.Event(), threading.Event()
    writes = []

    def invoke(req):
        body = json.loads(req.request_body.content)["body"]["elements"][0]["content"]
        if body == "old partial":
            entered.set()
            release.wait(5)
        writes.append(body)
        return response()

    client = SimpleNamespace(im=SimpleNamespace(v1=SimpleNamespace(message=SimpleNamespace(patch=invoke))))
    monkeypatch.setattr(send, "_lark_client", lambda: client)
    monkeypatch.setattr(cardkit, "_edit_message", send._edit_message)
    c = cardkit.StreamingCard()
    c._message_id, c._legacy = "legacy1", True
    task = asyncio.create_task(c.update("old partial"))
    try:
        assert await asyncio.to_thread(entered.wait, 5)
        task.cancel()
        terminal = asyncio.create_task(c.finish("final stopped"))
        await asyncio.sleep(.01)
        assert not task.done() and not terminal.done() and not writes
    finally:
        release.set()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert await terminal
    assert writes == ["old partial", "final stopped"]
    assert c._finished


def response(code=0, **data):
    return SimpleNamespace(success=lambda: code == 0, code=code, msg="test", data=SimpleNamespace(**data))


@pytest.fixture
def sdk(monkeypatch):
    calls = []

    def method(name, **data):
        def invoke(req):
            calls.append((name, req))
            return response(**data)
        return Mock(side_effect=invoke)

    card = SimpleNamespace(create=method("create", card_id="card1"),
                           settings=method("settings"), update=method("full"))
    element = SimpleNamespace(content=method("content"))
    message = SimpleNamespace(create=method("send", message_id="om1"),
                              reply=method("reply", message_id="om1"))
    client = SimpleNamespace(cardkit=SimpleNamespace(v1=SimpleNamespace(card=card, card_element=element)),
                             im=SimpleNamespace(v1=SimpleNamespace(message=message)))
    monkeypatch.setattr(cardkit, "_lark_client", lambda: client)
    send = AsyncMock(return_value=("legacy1", "interactive"))
    edit = AsyncMock(return_value=True)
    monkeypatch.setattr(cardkit, "_send_message", send)
    monkeypatch.setattr(cardkit, "_edit_message", edit)
    return SimpleNamespace(client=client, card=card, element=element, message=message,
                           calls=calls, send=send, edit=edit)


@run_async
async def test_native_order_payload_and_finish(sdk):
    c = cardkit.StreamingCard()
    assert await c.create("oc1", "first") == "om1"
    assert c.message_id == "om1"
    assert await c.update("first\nsecond")
    text = "# Done\n\n| A | B |\n|---|---|\n| x | y |"
    actions = [{"cmd": "retry", "text": "重试"}]
    assert await c.finish(text, actions)
    assert [name for name, _ in sdk.calls] == ["create", "send", "content", "settings", "full"]
    entity = json.loads(sdk.calls[0][1].request_body.data)
    assert entity["schema"] == "2.0"
    assert entity["body"]["elements"][0]["element_id"] == "answer"
    config = entity["config"]
    assert config["streaming_mode"] is True and config["update_multi"] is True
    assert config["streaming_config"]["print_strategy"] == "fast"
    assert config["streaming_config"]["print_step"]["default"] > 1
    sent = sdk.calls[1][1]
    assert sent.receive_id_type == "chat_id" and sent.request_body.receive_id == "oc1"
    assert sent.request_body.msg_type == "interactive"
    assert json.loads(sent.request_body.content) == {"type": "card", "data": {"card_id": "card1"}}
    updates = [req for _, req in sdk.calls[2:]]
    assert [req.request_body.sequence for req in updates] == [1, 2, 3]
    assert len({req.request_body.uuid for req in updates}) == 3
    assert updates[0].element_id == "answer"
    assert json.loads(updates[1].request_body.settings)["config"]["streaming_mode"] is False
    final = json.loads(updates[2].request_body.card.data)
    expected = json.loads(_render_card_content(text, actions))
    assert final["body"] == expected["body"]
    assert final["config"]["streaming_mode"] is False
    assert await c.finish(text, actions)  # idempotent
    assert not await c.update("late")
    assert len(sdk.calls) == 5
    sdk.send.assert_not_awaited()
    sdk.edit.assert_not_awaited()


@run_async
async def test_reply_and_duplicate_create(sdk):
    c = cardkit.StreamingCard()
    assert await c.create("oc1", "body", "source") == "om1"
    assert sdk.calls[1][0] == "reply"
    assert sdk.calls[1][1].message_id == "source"
    assert await c.create("oc1", "again") == "om1"
    assert len(sdk.calls) == 2


@run_async
@pytest.mark.parametrize("failure", ["denied", "exception", "missing", "no_client"])
async def test_creation_fallback(sdk, monkeypatch, failure):
    if failure == "denied":
        sdk.card.create.side_effect = lambda req: response(999)
    elif failure == "exception":
        sdk.card.create.side_effect = RuntimeError("offline")
    elif failure == "missing":
        sdk.card.create.side_effect = lambda req: response()
    else:
        monkeypatch.setattr(cardkit, "_lark_client", lambda: None)
    c = cardkit.StreamingCard()
    assert await c.create("oc1", "complete", "source") == "legacy1"
    sdk.send.assert_awaited_once_with("oc1", "complete", use_card=True, reply_to_msg_id="source")
    assert await c.update("complete body")
    actions = [{"cmd": "retry", "text": "重试"}]
    assert await c.finish("final body", actions)
    sdk.edit.assert_awaited_with("legacy1", "final body", use_card=True, actions=actions)
    sdk.message.create.assert_not_called()


@run_async
async def test_definite_send_failure_falls_back(sdk):
    sdk.message.create.side_effect = lambda req: response(999)
    c = cardkit.StreamingCard()
    assert await c.create("oc1", "body") == "legacy1"
    sdk.send.assert_awaited_once()


@run_async
@pytest.mark.parametrize("failure", ["exception", "missing_id"])
async def test_ambiguous_send_never_duplicates(sdk, failure):
    sdk.message.create.side_effect = RuntimeError("timeout") if failure == "exception" else lambda req: response()
    c = cardkit.StreamingCard()
    assert await c.create("oc1", "body") is None
    assert await c.create("oc1", "retry") is None
    assert not await c.update("body")
    assert not await c.finish("body")
    sdk.send.assert_not_awaited()
    assert sdk.message.create.call_count == 1


@run_async
@pytest.mark.parametrize("error", [200850, 300309, 999])
async def test_content_failure_recovers_same_entity(sdk, error):
    c = cardkit.StreamingCard()
    await c.create("oc1", "body")
    sdk.element.content.side_effect = lambda req: response(error)
    assert await c.update("whole body")
    assert [n for n, _ in sdk.calls] == ["create", "send", "settings", "full"]
    assert sdk.card.settings.call_args[0][0].request_body.sequence == 2
    assert sdk.card.update.call_args[0][0].request_body.sequence == 3
    assert "whole body" in sdk.card.update.call_args[0][0].request_body.card.data
    assert await c.update("whole body plus")
    assert sdk.element.content.call_count == 1  # full-card mode stays off
    sdk.send.assert_not_awaited()


@run_async
async def test_all_updates_fail_edits_existing_no_new_card(sdk):
    c = cardkit.StreamingCard()
    await c.create("oc1", "body")
    sdk.element.content.side_effect = RuntimeError("offline")
    sdk.card.settings.side_effect = lambda req: response(999)
    sdk.card.update.side_effect = lambda req: response(999)
    assert await c.update("complete body")
    sdk.edit.assert_awaited_with("om1", "complete body", use_card=True, actions=None)
    assert await c.finish("final", [{"cmd": "retry", "text": "重试"}])
    sdk.send.assert_not_awaited()
    assert sdk.message.create.call_count == 1


@run_async
async def test_finish_settings_failure_still_finalizes(sdk):
    c = cardkit.StreamingCard()
    await c.create("oc1", "body")
    sdk.card.settings.side_effect = RuntimeError("offline")
    assert await c.finish("final")
    assert sdk.card.update.call_args[0][0].request_body.sequence == 2
    assert json.loads(sdk.card.update.call_args[0][0].request_body.card.data)["config"]["streaming_mode"] is False


@run_async
async def test_finish_failure_is_retryable(sdk):
    c = cardkit.StreamingCard()
    await c.create("oc1", "body")
    sdk.card.update.side_effect = lambda req: response(999)
    sdk.edit.return_value = False
    assert not await c.finish("complete final")
    sdk.edit.return_value = True
    assert await c.finish("complete final")
    assert sdk.card.update.call_count == 2
    assert sdk.card.update.call_args[0][0].request_body.sequence == 3
    sdk.send.assert_not_awaited()


@run_async
async def test_long_round_closes_before_timeout(sdk, monkeypatch):
    clock = [0.0]
    monkeypatch.setattr(cardkit.time, "monotonic", lambda: clock[0])
    c = cardkit.StreamingCard()
    await c.create("oc1", "body")
    clock[0] = 541
    assert await c.update("long answer")
    assert [n for n, _ in sdk.calls] == ["create", "send", "settings", "full"]
    clock[0] = 900
    assert await c.update("long answer continues")
    assert sdk.card.settings.call_count == 1
    assert sdk.card.update.call_count == 2
    sdk.element.content.assert_not_called()


@run_async
async def test_concurrent_updates_and_finish_are_serialized(sdk):
    c = cardkit.StreamingCard()
    await c.create("oc1", "body")
    active = 0
    maximum = 0
    sequences = []
    guard = threading.Lock()

    def invoke(req):
        nonlocal active, maximum
        with guard:
            active += 1
            maximum = max(maximum, active)
            sequences.append(req.request_body.sequence)
        time.sleep(0.002)  # Ensure overlapping SDK calls would be observable.
        with guard:
            active -= 1
        return response()

    sdk.element.content.side_effect = invoke
    sdk.card.settings.side_effect = invoke
    sdk.card.update.side_effect = invoke
    results = await asyncio.gather(*(c.update(str(i)) for i in range(20)), c.finish("final"))
    assert all(results)
    assert maximum == 1 and sequences == list(range(1, 23))
    sdk.send.assert_not_awaited()


@run_async
async def test_cancelled_sdk_thread_does_not_release_lock_early(sdk):
    c = cardkit.StreamingCard()
    await c.create("oc1", "body")
    entered = threading.Event()
    release = threading.Event()

    def blocked(req):
        entered.set()
        release.wait(5)
        return response()

    sdk.element.content.side_effect = blocked
    first = asyncio.create_task(c.update("one"))
    assert await asyncio.to_thread(entered.wait, 5)
    first.cancel()
    second = asyncio.create_task(c.finish("final"))
    await asyncio.sleep(0)
    sdk.card.settings.assert_not_called()
    release.set()
    with pytest.raises(asyncio.CancelledError):
        await first
    assert await second
    assert sdk.card.settings.call_args[0][0].request_body.sequence == 2


@run_async
async def test_empty_streaming_text_and_before_create(sdk):
    c = cardkit.StreamingCard()
    assert not await c.update("body")
    assert not await c.finish("body")
    await c.create("oc1", "")
    assert await c.update("")
    assert sdk.element.content.call_args[0][0].request_body.content == " "


@run_async
@pytest.mark.parametrize("reply", [False, True])
async def test_cancel_during_native_send_commits_id_before_reraise(sdk, reply):
    c = cardkit.StreamingCard()
    entered = threading.Event()
    release = threading.Event()

    def blocked(req):
        entered.set()
        release.wait(5)
        return response(message_id="sent-before-cancel")

    method = sdk.message.reply if reply else sdk.message.create
    method.side_effect = blocked
    task = asyncio.create_task(c.create("oc1", "body", "source" if reply else ""))
    assert await asyncio.to_thread(entered.wait, 5)
    task.cancel()
    await asyncio.sleep(0)
    assert not task.done()
    release.set()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert c.message_id == "sent-before-cancel"
    assert await c.finish("complete final")
    assert await c.create("oc1", "retry") == "sent-before-cancel"
    assert method.call_count == 1
    sdk.send.assert_not_awaited()


@run_async
async def test_cancel_during_legacy_send_commits_id_before_reraise(sdk):
    c = cardkit.StreamingCard()
    sdk.card.create.side_effect = lambda req: response(999)
    entered = threading.Event()
    release = threading.Event()

    def blocked():
        entered.set()
        release.wait(5)
        return "legacy-cancel", "interactive"

    async def legacy(*args, **kwargs):
        return await asyncio.to_thread(blocked)

    sdk.send.side_effect = legacy
    task = asyncio.create_task(c.create("oc1", "body"))
    assert await asyncio.to_thread(entered.wait, 5)
    task.cancel()
    await asyncio.sleep(0)
    assert not task.done()
    release.set()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert c.message_id == "legacy-cancel"
    assert await c.finish("complete final")
    sdk.edit.assert_awaited_with("legacy-cancel", "complete final", use_card=True, actions=None)
    assert sdk.send.await_count == 1


@run_async
async def test_definite_failure_allows_create_retry_with_latest_body(sdk):
    c = cardkit.StreamingCard()
    sdk.card.create.side_effect = lambda req: response(999)
    sdk.send.return_value = (None, "interactive")
    assert await c.create("oc1", "initial") is None
    sdk.card.create.side_effect = lambda req: response(card_id="recovered")
    assert await c.create("oc1", "complete latest") == "om1"
    assert c._latest_text == "complete latest"
    entity = json.loads(sdk.card.create.call_args[0][0].request_body.data)
    assert entity["body"]["elements"][0]["content"] == "complete latest"
    assert await c.finish("final")
    assert sdk.card.create.call_count == 2
    assert sdk.message.create.call_count == 1


@run_async
async def test_cancel_during_entity_creation_allows_safe_retry(sdk):
    c = cardkit.StreamingCard()
    entered = threading.Event()
    release = threading.Event()

    def blocked(req):
        entered.set()
        release.wait(5)
        return response(card_id="unused")

    sdk.card.create.side_effect = blocked
    task = asyncio.create_task(c.create("oc1", "initial"))
    assert await asyncio.to_thread(entered.wait, 5)
    task.cancel()
    release.set()
    with pytest.raises(asyncio.CancelledError):
        await task
    sdk.card.create.side_effect = lambda req: response(card_id="recovered")
    assert await c.create("oc1", "latest") == "om1"
    assert sdk.message.create.call_count == 1
