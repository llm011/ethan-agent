"""CardEntity 传输层：请求形态、sequence 串行、取消与失败语义。离线 mock SDK。"""
import asyncio
import json
import threading
import time
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from ethan.interface.channels.lark import card_entity
from ethan.interface.channels.lark.card_entity import CardEntity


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

    card = SimpleNamespace(create=method("create", card_id="card1"), update=method("full"))
    element = SimpleNamespace(create=method("append"), patch=method("patch"), delete=method("delete"))
    message = SimpleNamespace(create=method("send", message_id="om1"),
                              reply=method("reply", message_id="om1"))
    client = SimpleNamespace(cardkit=SimpleNamespace(v1=SimpleNamespace(card=card, card_element=element)),
                             im=SimpleNamespace(v1=SimpleNamespace(message=message)))
    monkeypatch.setattr(card_entity, "_lark_client", lambda: client)
    return SimpleNamespace(client=client, card=card, element=element, message=message, calls=calls)


def run(coro):
    return asyncio.run(coro)


def test_create_reply_and_local_operations(sdk):
    async def check():
        e = CardEntity()
        assert not e.active
        assert not await e.append([{"tag": "hr"}], "steps")  # 未建实体时静默失败
        card = {"schema": "2.0", "body": {"elements": [{"tag": "markdown", "element_id": "status", "content": "x"}]}}
        assert await e.create(card, "oc1", "source") == "om1"
        assert e.active and e.card_id == "card1"
        assert await e.create(card, "oc1", "source") == "om1"  # 幂等，不重复发送
        assert [name for name, _ in sdk.calls] == ["create", "reply"]
        assert json.loads(sdk.calls[0][1].request_body.data) == card
        assert sdk.calls[1][1].message_id == "source"
        assert json.loads(sdk.calls[1][1].request_body.content) == {"type": "card", "data": {"card_id": "card1"}}

        step = [{"tag": "markdown", "element_id": "s1", "content": "读取"}]
        assert await e.append(step, "steps")
        # patch 主动剥掉 tag / element_id：CardKit 的 partial_element 带 tag 会报 300312
        assert await e.patch("status", {"tag": "markdown", "element_id": "status", "content": "执行中"})
        assert await e.delete("s1")
        names = [name for name, _ in sdk.calls]
        assert names == ["create", "reply", "append", "patch", "delete"]
        # sequence 在同一实体上严格递增
        bodies = [req.request_body for _, req in sdk.calls[2:]]
        assert [b.sequence for b in bodies] == [1, 2, 3]
        assert len({b.uuid for b in bodies}) == 3
        append = sdk.calls[2][1]
        assert append.card_id == "card1" and append.request_body.type == "append"
        assert append.request_body.target_element_id == "steps"
        assert json.loads(append.request_body.elements) == step
        patch = sdk.calls[3][1]
        assert patch.element_id == "status"
        assert json.loads(patch.request_body.partial_element) == {"content": "执行中"}
        delete = sdk.calls[4][1]
        assert delete.element_id == "s1"
    run(check())


def test_create_without_reply_uses_chat_id(sdk):
    async def check():
        e = CardEntity()
        assert await e.create({"schema": "2.0"}, "oc1") == "om1"
        sent = sdk.calls[1][1]
        assert sdk.calls[1][0] == "send"
        assert sent.receive_id_type == "chat_id" and sent.request_body.receive_id == "oc1"
        assert sent.request_body.msg_type == "interactive"
    run(check())


@pytest.mark.parametrize("failure", ["denied", "exception", "missing", "no_client"])
def test_create_failure_returns_none(sdk, monkeypatch, failure):
    async def check():
        if failure == "denied":
            sdk.card.create.side_effect = lambda req: response(999)
        elif failure == "exception":
            sdk.card.create.side_effect = RuntimeError("offline")
        elif failure == "missing":
            sdk.card.create.side_effect = lambda req: response()
        else:
            monkeypatch.setattr(card_entity, "_lark_client", lambda: None)
        e = CardEntity()
        assert await e.create({"schema": "2.0"}, "oc1") is None
        assert not e.active
        assert sdk.message.create.call_count == 0
    run(check())


def test_ambiguous_send_keeps_entity_unsent(sdk):
    async def check():
        sdk.message.create.side_effect = RuntimeError("timeout")
        e = CardEntity()
        assert await e.create({"schema": "2.0"}, "oc1") is None
        # 实体已建但消息状态未知：不能做局部更新（用户可能看得到），也不能补发
        assert not e.active
        assert not await e.append([{"tag": "hr"}])
        assert sdk.message.create.call_count == 1
    run(check())


def test_local_failures_are_false_and_consume_sequence(sdk):
    async def check():
        e = CardEntity()
        await e.create({"schema": "2.0"}, "oc1")
        outcome = {"fail": "denied"}

        def invoke(req):
            sdk.calls.append(("append", req))
            if outcome["fail"] == "denied":
                return response(300305)
            if outcome["fail"] == "offline":
                raise RuntimeError("offline")
            return response()

        sdk.element.create.side_effect = invoke
        assert not await e.append([{"tag": "hr"}])
        outcome["fail"] = "offline"
        assert not await e.append([{"tag": "hr"}])
        outcome["fail"] = ""
        assert await e.append([{"tag": "hr"}])
        # 失败也占用序号：服务端可能已经应用了那次操作
        assert [req.request_body.sequence for _, req in sdk.calls[2:]] == [1, 2, 3]
    run(check())


def test_operations_are_serialized(sdk):
    async def check():
        e = CardEntity()
        await e.create({"schema": "2.0"}, "oc1")
        active, maximum, sequences = 0, 0, []
        guard = threading.Lock()

        def invoke(req):
            nonlocal active, maximum
            with guard:
                active += 1
                maximum = max(maximum, active)
                sequences.append(req.request_body.sequence)
            time.sleep(0.002)
            with guard:
                active -= 1
            return response()

        sdk.element.create.side_effect = invoke
        sdk.element.patch.side_effect = invoke
        results = await asyncio.gather(*(e.append([{"tag": "hr"}]) for _ in range(10)),
                                       *(e.patch("status", {"content": "x"}) for _ in range(10)))
        assert all(results)
        assert maximum == 1 and sequences == list(range(1, 21))
    run(check())


def test_cancelled_thread_does_not_release_lock_early(sdk):
    async def check():
        e = CardEntity()
        await e.create({"schema": "2.0"}, "oc1")
        entered, release = threading.Event(), threading.Event()

        def blocked(req):
            entered.set()
            release.wait(5)
            return response()

        sdk.element.create.side_effect = blocked
        first = asyncio.create_task(e.append([{"tag": "hr"}]))
        assert await asyncio.to_thread(entered.wait, 5)
        first.cancel()
        second = asyncio.create_task(e.patch("status", {"content": "x"}))
        await asyncio.sleep(0)
        sdk.element.patch.assert_not_called()
        release.set()
        with pytest.raises(asyncio.CancelledError):
            await first
        assert await second
        assert sdk.calls[-1][1].request_body.sequence == 2
    run(check())


def test_ambiguous_send_marks_unknown_but_definite_failure_does_not(sdk):
    async def check():
        # 超时：结果未知，消息可能已发出
        sdk.message.create.side_effect = RuntimeError("timeout")
        e = CardEntity()
        assert await e.create({"schema": "2.0"}, "oc1") is None
        assert e.send_unknown and not e.active
        # 明确失败：可以安全降级
        sdk.message.create.side_effect = lambda req: response(999)
        e2 = CardEntity()
        assert await e2.create({"schema": "2.0"}, "oc1") is None
        assert not e2.send_unknown and not e2.active
        # 发送成功但响应里没有 message_id：消息已发出，同样算未知
        sdk.message.create.side_effect = lambda req: response()
        e3 = CardEntity()
        assert await e3.create({"schema": "2.0"}, "oc1") is None
        assert e3.send_unknown
    run(check())


def test_replace_all_uses_full_card_update(sdk):
    async def check():
        card = {"schema": "2.0", "header": {"template": "green"}, "body": {"elements": []}}
        e = CardEntity()
        await e.create({"schema": "2.0"}, "oc1")
        assert await e.replace_all(card)
        req = sdk.calls[-1][1]
        assert sdk.calls[-1][0] == "full"
        assert json.loads(req.request_body.card.data) == card
    run(check())
