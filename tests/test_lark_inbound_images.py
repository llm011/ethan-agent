"""Offline tests for Feishu inbound image downloading and multimodal injection."""
from __future__ import annotations

import asyncio
import base64
import io
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

from ethan.interface.channels.lark import agent as lark_agent_mod
from ethan.interface.channels.lark import fetch as lark_fetch_mod
from ethan.interface.channels.lark import state as lark_state_mod
from ethan.interface.channels.lark import stream as lark_stream_mod

_PNG_1X1 = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII="
)


def test_detect_image_mime_magic_bytes_and_fallback():
    assert lark_fetch_mod._detect_image_mime(b"\x89PNG\r\n\x1a\nxxxx") == "image/png"
    assert lark_fetch_mod._detect_image_mime(b"\xff\xd8\xff\xe0xxxx") == "image/jpeg"
    assert lark_fetch_mod._detect_image_mime(b"GIF89axxxx") == "image/gif"
    assert lark_fetch_mod._detect_image_mime(b"RIFF\x00\x00\x00\x00WEBPxxxx") == "image/webp"
    assert lark_fetch_mod._detect_image_mime(b"unknownbytes", "photo.jpg") == "image/jpeg"
    assert lark_fetch_mod._detect_image_mime(b"unknownbytes", None) == "image/png"


def test_build_resource_hints_includes_as_bot_and_output():
    hints = lark_agent_mod._build_resource_hints(
        "![Image](img_v3_abc) <file key=\"file_v3_xyz\"/>",
        "om_msg_1",
    )
    joined = "\n".join(hints)
    assert "--as bot" in joined
    assert "--output /tmp/ethan_lark_images/img_v3_abc" in joined
    assert "--output /tmp/ethan_lark_images/file_v3_xyz" in joined
    assert "--message-id om_msg_1" in joined


def test_download_lark_image_request_and_validation(monkeypatch):
    captured_reqs = []

    class _FakeResp:
        def __init__(self, ok=True, data=b"", code=0, file_name="test.png"):
            self._ok = ok
            self.file = io.BytesIO(data) if data is not None else None
            self.code = code
            self.file_name = file_name

        def success(self):
            return self._ok

    class _FakeMessageResource:
        @staticmethod
        def get(req):
            captured_reqs.append(req)
            return _FakeResp(ok=True, data=_PNG_1X1, file_name="pic.png")

    fake_client = SimpleNamespace(
        im=SimpleNamespace(v1=SimpleNamespace(message_resource=_FakeMessageResource()))
    )

    async def _direct_run_lark_io(fn, *args, **kwargs):
        return fn(*args, **kwargs)

    monkeypatch.setattr("ethan.interface.channels.lark.client._lark_client", lambda: fake_client)
    monkeypatch.setattr("ethan.interface.channels.lark.client.run_lark_io", _direct_run_lark_io)

    async def _run():
        # Invalid key / path traversal rejected before any API call
        bad = await lark_fetch_mod.download_lark_image("om_1", "../secret")
        assert bad == {"ok": False, "error": "invalid_key"}
        assert len(captured_reqs) == 0

        # Valid PNG download
        ok_res = await lark_fetch_mod.download_lark_image("om_1", "img_v3_001")
        assert ok_res["ok"] is True
        assert ok_res["media_type"] == "image/png"
        assert ok_res["size_bytes"] == len(_PNG_1X1)
        assert base64.b64decode(ok_res["data"]) == _PNG_1X1
        assert len(captured_reqs) == 1
        req = captured_reqs[0]
        assert req.message_id == "om_1"
        assert req.file_key == "img_v3_001"
        assert req.type == "image"

        # Oversize image rejected
        big = await lark_fetch_mod.download_lark_image("om_1", "img_v3_002", max_bytes=10)
        assert big == {"ok": False, "error": "image_too_large"}

    asyncio.run(_run())


def test_download_lark_image_error_and_timeout(monkeypatch):
    class _FailResp:
        code = 230001
        file = None
        file_name = None

        @staticmethod
        def success():
            return False

    fake_client = SimpleNamespace(
        im=SimpleNamespace(
            v1=SimpleNamespace(
                message_resource=SimpleNamespace(get=lambda _req: _FailResp())
            )
        )
    )

    async def _direct_run(fn, *args, **kwargs):
        return fn(*args, **kwargs)

    monkeypatch.setattr("ethan.interface.channels.lark.client._lark_client", lambda: fake_client)
    monkeypatch.setattr("ethan.interface.channels.lark.client.run_lark_io", _direct_run)

    res = asyncio.run(lark_fetch_mod.download_lark_image("om_1", "img_v3_fail"))
    assert res == {"ok": False, "error": "api_error_230001"}

    async def _slow_run(_fn, *args, **kwargs):
        await asyncio.sleep(0.2)
        return _FailResp()

    monkeypatch.setattr("ethan.interface.channels.lark.client.run_lark_io", _slow_run)
    res_to = asyncio.run(lark_fetch_mod.download_lark_image("om_1", "img_v3_to", timeout=0.01))
    assert res_to == {"ok": False, "error": "timeout"}


def test_debounce_preserves_per_message_ids_for_text_then_image_and_multi_image(monkeypatch):
    lark_state_mod._debounce_queue.clear()
    captured_calls = []

    async def _fake_handle_agent_message(event_data, **kwargs):
        captured_calls.append((event_data, kwargs))

    monkeypatch.setattr(lark_agent_mod, "_handle_agent_message", _fake_handle_agent_message)

    class _FakeTS:
        async def clear(self):
            return None

    # Scenario 1: text first, then image
    lark_state_mod._init_debounce_queue(
        "oc_chat1",
        "ou_user1",
        event_data={"message_type": "text", "chat_id": "oc_chat1"},
        text="看下这张图",
        message_id="om_text_1",
        owner_open_id="ou_user1",
        is_owner=True,
        owner_claimed=True,
        btw_mode=False,
        ts=_FakeTS(),
    )
    lark_state_mod._append_debounce_queue(
        "oc_chat1",
        "ou_user1",
        text="![Image](img_v3_second)",
        message_id="om_img_2",
        message_type="image",
    )
    asyncio.run(lark_stream_mod._run_debounce_flush("oc_chat1", "ou_user1"))

    assert len(captured_calls) == 1
    _ev, kw = captured_calls[0]
    assert kw["message_id"] == "om_text_1"
    assert kw["merged_items"] == [
        {"message_id": "om_text_1", "message_type": "text", "text": "看下这张图"},
        {"message_id": "om_img_2", "message_type": "image", "text": "![Image](img_v3_second)"},
    ]

    pairs, skipped = lark_agent_mod._collect_image_pairs(
        [(it["message_id"], it["message_type"], it["text"]) for it in kw["merged_items"]]
    )
    assert skipped == []
    assert pairs == [("om_img_2", "img_v3_second")]


def _run_handle_agent_message_scenario(
    monkeypatch,
    *,
    event_data: dict,
    message_id: str,
    text: str,
    is_owner: bool = True,
    merged_items: list[dict] | None = None,
    quoted: tuple[str, str] = ("", ""),
    download_map: dict[tuple[str, str], dict] | None = None,
):
    recorded_context = []
    download_calls = []

    class _FakeSessionStore:
        async def load(self, _sid):
            return SimpleNamespace(messages=[], mode="")

        async def save_message(self, _sid, _msg):
            return 1

        async def update_message(self, _mid, _sid, _msg):
            return None

        async def touch(self, _sid):
            return None

    class _FakeProgress:
        def __init__(self, *args, **kwargs):
            pass

        async def start(self, wait=False):
            return None

        async def finish(self, *args, **kwargs):
            return None

    class _FakeAgent:
        def __init__(self, *args, **kwargs):
            self.usage = SimpleNamespace(input_tokens=1, output_tokens=1, cache_tokens=0)
            self._provider = SimpleNamespace(model="fake-vision-model")
            self.runtime_context = ""

        async def stream_chat(self, context_messages):
            recorded_context.extend(context_messages)
            yield "ok"

    class _FakeTS:
        async def clear(self):
            return None

    async def _fake_download(mid, fkey, **_kwargs):
        download_calls.append((mid, fkey))
        if download_map and (mid, fkey) in download_map:
            return download_map[(mid, fkey)]
        return {
            "ok": True,
            "data": base64.b64encode(_PNG_1X1).decode("ascii"),
            "media_type": "image/png",
            "size_bytes": len(_PNG_1X1),
            "local_path": None,
        }

    monkeypatch.setattr(lark_agent_mod, "download_lark_image", _fake_download)
    monkeypatch.setattr(lark_agent_mod, "ProgressCard", _FakeProgress)
    monkeypatch.setattr(lark_agent_mod, "_resolve_quoted_text", AsyncMock(return_value=quoted))
    monkeypatch.setattr(lark_agent_mod, "_send_reply", AsyncMock(return_value="om_reply_1"))
    monkeypatch.setattr(
        "ethan.core.config.get_config",
        lambda: SimpleNamespace(defaults=SimpleNamespace(model="fake-model"), lark=None),
    )
    monkeypatch.setattr(
        "ethan.memory.session.get_session_store",
        AsyncMock(return_value=_FakeSessionStore()),
    )
    monkeypatch.setattr("ethan.core.agent.Agent", _FakeAgent)
    monkeypatch.setattr("ethan.core.agent_factory.build_tool_registry", lambda **_kw: MagicMock(all=lambda: []))
    monkeypatch.setattr("ethan.skills.registry.SkillRegistry", lambda: SimpleNamespace(load=lambda: None))
    monkeypatch.setattr("ethan.core.consent.set_consent_provider", lambda _p: None)
    monkeypatch.setattr(lark_stream_mod, "_lark_chat_map", {"oc_p2p": "s_test"})

    asyncio.run(
        lark_agent_mod._handle_agent_message(
            event_data,
            chat_id="oc_p2p",
            message_id=message_id,
            text=text,
            sender_open_id="ou_sender",
            owner_open_id="ou_owner",
            is_owner=is_owner,
            owner_claimed=True,
            btw_mode=True,
            ts=_FakeTS(),
            save_user_msg=False,
            merged_items=merged_items,
        )
    )
    return recorded_context, download_calls


def test_agent_message_image_post_quoted_debounce_and_non_owner(monkeypatch):
    # 1. msg_type="image" + non-owner still receives multimodal images
    ctx1, calls1 = _run_handle_agent_message_scenario(
        monkeypatch,
        event_data={"message_type": "image"},
        message_id="om_img_single",
        text="![Image](img_v3_single)",
        is_owner=False,
    )
    assert calls1 == [("om_img_single", "img_v3_single")]
    assert len(ctx1) == 1
    assert len(ctx1[0].images) == 1
    assert ctx1[0].images[0]["media_type"] == "image/png"

    # 2. msg_type="post" (rich text with embedded images)
    ctx2, calls2 = _run_handle_agent_message_scenario(
        monkeypatch,
        event_data={"message_type": "post"},
        message_id="om_post_1",
        text="请看图：\n![Image](img_v3_post_a)\n和\n![Image](img_v3_post_b)",
    )
    assert calls2 == [("om_post_1", "img_v3_post_a"), ("om_post_1", "img_v3_post_b")]
    assert len(ctx2[0].images) == 2

    # 3. Debounce: text first + 2 images, each binds to its own message_id
    ctx3, calls3 = _run_handle_agent_message_scenario(
        monkeypatch,
        event_data={"message_type": "text"},
        message_id="om_t1",
        text="对比这两张\n![Image](img_v3_d1)\n![Image](img_v3_d2)",
        merged_items=[
            {"message_id": "om_t1", "message_type": "text", "text": "对比这两张"},
            {"message_id": "om_i1", "message_type": "image", "text": "![Image](img_v3_d1)"},
            {"message_id": "om_i2", "message_type": "image", "text": "![Image](img_v3_d2)"},
        ],
    )
    assert calls3 == [("om_i1", "img_v3_d1"), ("om_i2", "img_v3_d2")]
    assert len(ctx3[0].images) == 2

    # 4. Quoted message containing image + download failure graceful degradation + fallback hint preserved
    ctx4, calls4 = _run_handle_agent_message_scenario(
        monkeypatch,
        event_data={"message_type": "text"},
        message_id="om_reply_q",
        text="这是啥",
        quoted=("![Image](img_v3_q1)", "om_quoted_1"),
        download_map={
            ("om_quoted_1", "img_v3_q1"): {"ok": False, "error": "api_error_230001"},
        },
    )
    assert calls4 == [("om_quoted_1", "img_v3_q1")]
    assert ctx4[0].images == []
    assert "[图片下载失败: api_error_230001]" in ctx4[0].content
    assert "--as bot --message-id om_quoted_1 --file-key img_v3_q1 --type image --output" in ctx4[0].content

    # 5. msg_type == "text" with bare img_xxx literal must NOT trigger download or failure noise
    ctx5, calls5 = _run_handle_agent_message_scenario(
        monkeypatch,
        event_data={"message_type": "text"},
        message_id="om_text_literal",
        text="日志里出现了 img_v3_literal_log 和 file_v3_literal_log",
        quoted=("引用普通文本 img_v3_quoted_literal", "om_quoted_text"),
    )
    assert calls5 == []
    assert ctx5[0].images == []
    assert "[图片下载失败" not in ctx5[0].content
    assert "+messages-resources-download" not in ctx5[0].content
