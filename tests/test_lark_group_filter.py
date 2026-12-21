"""飞书群聊响应过滤回归测试。

背景：群聊默认 mention_only，旧实例 config.yaml 里没有 bot_name（_handle_agent_message
只在首次认主时写入）。此时消息带结构化 mentions（@小艺）却因 bot_name 为空被静默丢弃。
按 LarkConfig.bot_name 的契约「空则任意 @ 都触发」，有 mentions 时应响应。
"""
from __future__ import annotations

import asyncio

from ethan.interface.channels.lark.state import _should_respond_to_group_message
from ethan.core.config_parts.models import LarkConfig


def _run(text, cfg, event_data):
    return asyncio.run(_should_respond_to_group_message(text, cfg, event_data))


def test_mention_without_bot_name_responds():
    cfg = LarkConfig()  # bot_name 为空，旧配置形态
    event = {"mentions": [{"key": "@_user_1", "id": "ou_bot", "name": "小艺"}]}
    assert _run("@小艺 今天天气怎么样", cfg, event) is True


def test_mention_matching_bot_name_responds():
    cfg = LarkConfig(bot_name="小艺")
    event = {"mentions": [{"key": "@_user_1", "id": "ou_bot", "name": "小艺"}]}
    assert _run("@小艺 hi", cfg, event) is True


def test_mention_of_someone_else_is_ignored_when_bot_name_set():
    cfg = LarkConfig(bot_name="小艺")
    event = {"mentions": [{"key": "@_user_1", "id": "ou_other", "name": "张三"}]}
    assert _run("@张三 hi", cfg, event) is False


def test_plain_group_message_without_mention_is_ignored():
    cfg = LarkConfig()
    event = {"mentions": []}
    assert _run("hi", cfg, event) is False


def test_always_mode_responds():
    cfg = LarkConfig(group_response_mode="always")
    assert _run("hi", cfg, {"mentions": []}) is True
