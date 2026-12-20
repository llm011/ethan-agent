"""飞书消息回环防护测试：bot 消息过滤 + 重复文本熔断。

背景：本机另一个代理（LarkAgentX）以主人用户身份向主渠道反复发同一句
「（无需回复。）」，Ethan 飞书渠道当成主人消息回复，回复又触发对方，
形成每秒一轮的死循环。修复：入口丢弃 sender_type=bot/app 的消息，
并对同 (chat, sender) 在窗口内重复同一文本的消息做熔断。
"""
from __future__ import annotations

import asyncio

from ethan.interface.channels.lark import state as lark_state
from ethan.interface.channels.lark.stream import _handle_message


def run(coro):
    return asyncio.run(coro)


def _reset_repeat():
    lark_state._repeat_state.clear()


def test_repeat_loop_suppresses_after_limit():
    _reset_repeat()
    chat, sender, text = "oc_test", "ou_owner", "（无需回复。）"
    # 前 5 条放行
    for _ in range(5):
        assert lark_state._is_repeat_loop(chat, sender, text) is False
    # 第 6 条起熔断
    assert lark_state._is_repeat_loop(chat, sender, text) is True
    assert lark_state._is_repeat_loop(chat, sender, text) is True
    _reset_repeat()


def test_repeat_loop_resets_on_text_change():
    _reset_repeat()
    chat, sender = "oc_test", "ou_owner"
    for _ in range(5):
        assert lark_state._is_repeat_loop(chat, sender, "same") is False
    assert lark_state._is_repeat_loop(chat, sender, "same") is True
    # 文本变化后重新计数
    assert lark_state._is_repeat_loop(chat, sender, "different") is False
    _reset_repeat()


def test_repeat_loop_recovers_after_cooldown(monkeypatch):
    _reset_repeat()
    chat, sender, text = "oc_test", "ou_owner", "same"
    for _ in range(6):
        lark_state._is_repeat_loop(chat, sender, text)
    assert lark_state._is_repeat_loop(chat, sender, text) is True
    # 跳过冷却期后恢复
    base = lark_state._time.time()
    monkeypatch.setattr(lark_state._time, "time", lambda: base + lark_state._REPEAT_COOLDOWN + 1)
    assert lark_state._is_repeat_loop(chat, sender, text) is False
    _reset_repeat()


def test_bot_sender_type_dropped(monkeypatch):
    """sender_type=bot/app 的消息不应进入任何下游处理。"""
    called = {"typing": False}
    import ethan.interface.channels.lark.stream as stream_mod

    class FakeTyping:
        def __init__(self, *a, **k):
            called["typing"] = True

    monkeypatch.setattr(stream_mod, "TypingState", FakeTyping)
    event = {
        "message_type": "text",
        "content": "（无需回复。）",
        "chat_id": "oc_test",
        "message_id": "om_bot_msg_1",
        "sender_id": "ou_80e43b8ef065e4a59dd0489332704e5a",
        "sender_type": "bot",
        "chat_type": "p2p",
        "create_time": str(int(lark_state._time.time() * 1000)),
    }
    run(_handle_message(event))
    assert called["typing"] is False


def test_repeat_loop_dropped_before_typing(monkeypatch):
    """同一文本连续超过阈值后，消息不应再进入 debounce / TypingState。"""
    _reset_repeat()
    called = {"typing": False}
    import ethan.interface.channels.lark.stream as stream_mod

    class FakeTyping:
        def __init__(self, *a, **k):
            called["typing"] = True

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

    monkeypatch.setattr(stream_mod, "TypingState", FakeTyping)
    # 熔断判定本身用真实实现，但让它直接命中
    monkeypatch.setattr(stream_mod, "_is_repeat_loop", lambda *a, **k: True)
    event = {
        "message_type": "text",
        "content": "same",
        "chat_id": "oc_test2",
        "message_id": "om_loop_1",
        "sender_id": "ou_80e43b8ef065e4a59dd0489332704e5a",
        "sender_type": "user",
        "chat_type": "p2p",
        "create_time": str(int(lark_state._time.time() * 1000)),
    }
    run(_handle_message(event))
    assert called["typing"] is False
    _reset_repeat()
