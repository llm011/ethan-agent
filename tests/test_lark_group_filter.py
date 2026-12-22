"""飞书群聊响应过滤回归测试。

背景：群消息事件会带上所有被 @ 的对象（@别的 bot / @普通人）。旧逻辑在
bot_name 为空时把「任意 @」都当成 @ 本 bot，导致群里 @ 别人时机器人也回复。
现在必须精确命中本 bot 身份（open_id 或显示名），bot 身份可由
/open-apis/bot/v3/info 自动解析。
"""
from __future__ import annotations

import asyncio

import pytest

from ethan.core.config_parts.models import LarkConfig
from ethan.interface.channels.lark import client as lark_client
from ethan.interface.channels.lark.state import _should_respond_to_group_message


def _run(text, cfg, event_data):
    return asyncio.run(_should_respond_to_group_message(text, cfg, event_data))


@pytest.fixture(autouse=True)
def _no_bot_identity_network(monkeypatch):
    async def _fake(cfg):
        return getattr(cfg, "bot_open_id", "") or "", getattr(cfg, "bot_name", "") or ""

    monkeypatch.setattr(lark_client, "_resolve_bot_identity", _fake)


def test_mention_of_someone_else_without_bot_identity_is_ignored():
    """旧配置没填 bot_name/bot_open_id 时，不能把任意 @ 当成本 bot。"""
    cfg = LarkConfig()
    event = {"mentions": [{"key": "@_user_1", "id": "ou_other", "name": "胡波"}]}
    assert _run("@胡波 发一下", cfg, event) is False


def test_mention_matching_bot_name_responds():
    cfg = LarkConfig(bot_name="小艺")
    event = {"mentions": [{"key": "@_user_1", "id": "ou_bot", "name": "小艺"}]}
    assert _run("@小艺 hi", cfg, event) is True


def test_mention_matching_bot_open_id_responds():
    cfg = LarkConfig(bot_open_id="ou_bot", bot_name="旧名字")
    event = {"mentions": [{"key": "@_user_1", "id": "ou_bot", "name": "新名字"}]}
    assert _run("@新名字 hi", cfg, event) is True


def test_mention_of_someone_else_is_ignored_when_bot_name_set():
    cfg = LarkConfig(bot_name="小艺")
    event = {"mentions": [{"key": "@_user_1", "id": "ou_other", "name": "张三"}]}
    assert _run("@张三 hi", cfg, event) is False


def test_mention_of_someone_else_is_ignored_when_bot_open_id_set():
    cfg = LarkConfig(bot_open_id="ou_bot", bot_name="小艺")
    event = {"mentions": [{"key": "@_user_1", "id": "ou_other", "name": "张三"}]}
    assert _run("@张三 hi", cfg, event) is False


def test_plain_group_message_without_mention_is_ignored():
    cfg = LarkConfig()
    event = {"mentions": []}
    assert _run("hi", cfg, event) is False


def test_text_fallback_matches_bot_name():
    cfg = LarkConfig(bot_name="小艺")
    assert _run("@小艺 在吗", cfg, {"mentions": []}) is True


def test_is_mentioned_flag_without_bot_identity_is_ignored():
    cfg = LarkConfig()
    event = {"mentions": [], "is_mentioned": True}
    assert _run("hi", cfg, event) is False


def test_is_mentioned_flag_with_bot_identity_responds():
    cfg = LarkConfig(bot_name="小艺")
    event = {"mentions": [], "is_mentioned": True}
    assert _run("hi", cfg, event) is True


def test_always_mode_responds():
    cfg = LarkConfig(group_response_mode="always")
    assert _run("hi", cfg, {"mentions": []}) is True


def test_resolve_bot_identity_uses_config_first():
    cfg = LarkConfig(app_id="app_x", app_secret="secret", bot_open_id="ou_cfg", bot_name="钱泽锋")
    assert asyncio.run(lark_client._resolve_bot_identity(cfg)) == ("ou_cfg", "钱泽锋")
