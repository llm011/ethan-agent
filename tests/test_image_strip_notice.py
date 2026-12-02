"""图片被上游拒绝时的可诊断性：必须留日志、必须让用户看到。

回归背景：
`agent_generation` 的图片分支（`_is_image_error` → 剥图 → 重试）此前完全静默：
不打日志、不给用户任何提示。于是上游一旦拒图，用户只会收到一句「我没看到
图片」——既不知道该换模型，也不知道图被 ethan 主动拿掉了；线上排查时也
拿不到上游那句原始报错。本文件锁住两件事：
1. 剥图重试必须打 WARNING（带 session 与上游原文）；
2. 提示必须进入 assistant 正文（流式与非流式一致），刷新后仍在。
"""
from __future__ import annotations

import asyncio
import logging
from pathlib import Path
from types import SimpleNamespace

import pytest

from ethan.core import agent_generation, reply_quality
from ethan.core.agent import UsageStats
from ethan.providers.base import Message, StreamChunk

IMAGE_ERROR = RuntimeError(
    'Error code: 400 - {"error": {"message": "image_dimension_exceeded: '
    'max allowed size 8000px", "type": "invalid_request_error"}}'
)
REJECT_ERROR = RuntimeError(
    'Error code: 400 - {"error": {"message": "unknown variant `image_url`, expected `text`"}}'
)
OTHER_ERROR = RuntimeError("Error code: 400 - bad request id=req_abc account=someone")


def _img_message(text: str = "这张图里是什么？") -> Message:
    return Message(role="user", content=text,
                   images=[{"data": "aGVsbG8=", "media_type": "image/png"}])


@pytest.fixture(autouse=True)
def _no_disk(monkeypatch):
    """剥图会把图片落盘：测试里换成假路径，避免写进真实 ~/.ethan/assets。"""
    monkeypatch.setattr("ethan.core.assets.save_image",
                        lambda sid, idx, data, media_type: [("s_test/fake.png", media_type)])
    monkeypatch.setattr("ethan.core.assets.image_file_path",
                        lambda rel: Path("/tmp/fake-assets") / rel)


# ── 纯函数 ────────────────────────────────────────────────────────────


def test_inline_image_count():
    msgs = [_img_message(), Message("assistant", "好的"), Message(
        "user", "再看两张", images=[{"data": "a"}, {"data": "b"}])]
    assert reply_quality._inline_image_count(msgs) == 3
    assert reply_quality._inline_image_count([Message("user", "纯文本")]) == 0


@pytest.mark.parametrize("error,reason", [
    (IMAGE_ERROR, "图片尺寸超出上游限制"),
    (REJECT_ERROR, "上游模型不接受图片内容"),
    (OTHER_ERROR, "上游报错，已按图片问题处理"),
])
def test_image_error_reason(error, reason):
    assert reply_quality._image_error_reason(error) == reason


def test_notice_mentions_count_and_next_step():
    notice = reply_quality._image_strip_notice(IMAGE_ERROR, 2)
    assert "2 张图" in notice
    assert "图片尺寸超出上游限制" in notice
    assert "支持图片输入的模型" in notice, "必须告诉用户下一步怎么办"
    # 不透传原始报文（含 request id / 账号等）
    assert "image_dimension_exceeded" not in notice
    assert "req_abc" not in notice


def test_notice_falls_back_to_one_when_count_unknown():
    assert "1 张图" in reply_quality._image_strip_notice(OTHER_ERROR, 0)


# ── 传输层：日志 + 用户可见提示 ────────────────────────────────────────


class StrippingProvider:
    """第一次调用抛图片错误，之后正常返回；记录每次请求里还剩几张内联图。"""

    model = "fake-vlm"

    def __init__(self, error, reply="图我看不到，但文字我读到了。"):
        self.error = error
        self.reply = reply
        self.image_counts: list[int] = []

    def _record(self, messages):
        self.image_counts.append(sum(len(m.images or ()) for m in messages))

    async def chat(self, messages, tools=None, system=None):
        self._record(messages)
        if len(self.image_counts) == 1:
            raise self.error
        return Message("assistant", self.reply)

    async def stream_chat(self, messages, tools=None, system=None):
        self._record(messages)
        if len(self.image_counts) == 1:
            raise self.error
        yield StreamChunk(content=self.reply)
        yield StreamChunk(content="", is_final=True, usage={"input": 10, "output": 3})


def _agent(provider):
    return SimpleNamespace(
        session_id="s_20261202_1641_5f7f",
        usage=UsageStats(),
        _provider=provider,
        _get_timeout_fallback=lambda *_a, **_k: None,
        _parse_stream_text_tool_calls=lambda content: [],
    )


def _state(provider, messages):
    return SimpleNamespace(
        provider=provider,
        working=list(messages),
        image_stripped=False,
        length_trimmed=False,
        same_model_retried=False,
        response=None,
        generated_wire=None,
        final_chunk=None,
        wire_transcript=[],
        gen_ms=0,
    )


async def _drain(gen):
    return [event async for event in gen]


def test_stream_strip_logs_and_surfaces_notice(caplog):
    provider = StrippingProvider(IMAGE_ERROR)
    agent = _agent(provider)
    state = _state(provider, [_img_message()])
    transport = agent_generation.StreamTransport()

    with caplog.at_level(logging.WARNING, logger="ethan.core.agent_generation"):
        events = asyncio.run(_drain(transport.generate(agent, state, None, "SYSTEM")))

    # 1) 重试请求里已经没有图
    assert provider.image_counts[0] == 1 and provider.image_counts[1] == 0
    # 2) 提示进了正文流（= 前端可见 + collector.full 落库）
    text = "".join(e for e in events if isinstance(e, str))
    assert "图片没能送达模型" in text
    assert "图片尺寸超出上游限制" in text
    assert "1 张图" in text
    assert provider.reply in text
    # 3) 日志带 session / 张数 / 上游原文，便于事后归类
    assert any("图片被上游拒绝" in r.message and "s_20261202_1641_5f7f" in r.message
               and "image_dimension_exceeded" in r.message for r in caplog.records)
    assert state.image_stripped is True


def test_chat_strip_logs_and_prefixes_notice(caplog):
    provider = StrippingProvider(REJECT_ERROR)
    agent = _agent(provider)
    state = _state(provider, [_img_message()])
    transport = agent_generation.ChatTransport()

    with caplog.at_level(logging.WARNING, logger="ethan.core.agent_generation"):
        asyncio.run(_drain(transport.generate(agent, state, None, "SYSTEM")))

    assert provider.image_counts == [1, 0]
    content = state.response.content
    assert content.startswith("> ⚠️ 图片没能送达模型")
    assert "上游模型不接受图片内容" in content
    assert content.endswith(provider.reply)
    assert any("图片被上游拒绝" in r.message for r in caplog.records)


def test_no_notice_when_error_is_not_image_related(caplog):
    """非图片错误不能走进剥图分支，也不能冒出图片提示（避免误导用户）。"""
    provider = StrippingProvider(RuntimeError("Error code: 500 - upstream boom"))
    agent = _agent(provider)
    state = _state(provider, [_img_message()])
    transport = agent_generation.StreamTransport()

    with caplog.at_level(logging.WARNING, logger="ethan.core.agent_generation"):
        with pytest.raises(RuntimeError):
            asyncio.run(_drain(transport.generate(agent, state, None, "SYSTEM")))

    assert provider.image_counts == [1]
    assert not any("图片被上游拒绝" in r.message for r in caplog.records)
    assert state.image_stripped is False
