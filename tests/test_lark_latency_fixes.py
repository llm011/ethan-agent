"""Offline tests for Feishu inbound latency fixes (proxy bypass, pooling, async typing/progress)."""
from __future__ import annotations

import asyncio
import json
import socket
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest.mock import AsyncMock, patch

from ethan.interface.channels.lark import client as lark_client_mod
from ethan.interface.channels.lark import progress as progress_mod
from ethan.interface.channels.lark.progress import ProgressCard
from ethan.interface.channels.lark.typing import TypingState
from ethan.providers.base import ToolEvent


class _ReusableHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    seen_ports: list[int] = []
    last_post_content_type: str = ""
    last_post_body: bytes = b""

    def do_GET(self):  # noqa: N802
        self.__class__.seen_ports.append(self.client_address[1])
        body = json.dumps({"code": 0, "msg": "ok"}).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self):  # noqa: N802
        self.__class__.seen_ports.append(self.client_address[1])
        length = int(self.headers.get("Content-Length", "0") or "0")
        self.__class__.last_post_content_type = self.headers.get("Content-Type", "")
        self.__class__.last_post_body = self.rfile.read(length) if length > 0 else b""
        body = json.dumps({"code": 0, "msg": "ok"}).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, format, *args):  # noqa: A002
        pass


def test_feishu_url_and_proxy_bypass_rules(monkeypatch):
    assert lark_client_mod._is_feishu_url("https://open.feishu.cn/open-apis/bot/v3/info")
    assert lark_client_mod._is_feishu_url("https://open.larksuite.com/open-apis/im/v1/messages")
    assert lark_client_mod._is_feishu_url("https://open.larkoffice.com/open-apis/im/v1/messages")
    assert not lark_client_mod._is_feishu_url("https://example.com/api")

    monkeypatch.delenv("ETHAN_LARK_USE_SYSTEM_PROXY", raising=False)
    assert lark_client_mod._should_bypass_proxy("https://open.feishu.cn/open-apis/bot/v3/info")
    assert not lark_client_mod._should_bypass_proxy("https://example.com/api")

    monkeypatch.setenv("ETHAN_LARK_USE_SYSTEM_PROXY", "1")
    assert not lark_client_mod._should_bypass_proxy("https://open.feishu.cn/open-apis/bot/v3/info")


def test_transport_bypasses_blackhole_proxy_and_reuses_connection(monkeypatch):
    _ReusableHandler.seen_ports = []
    server = ThreadingHTTPServer(("127.0.0.1", 0), _ReusableHandler)
    srv_thread = threading.Thread(target=server.serve_forever, daemon=True)
    srv_thread.start()

    # Bind a blackhole proxy socket that accepts and never responds.
    blackhole = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    blackhole.bind(("127.0.0.1", 0))
    blackhole.listen(4)
    bh_port = blackhole.getsockname()[1]

    try:
        proxy_url = f"http://127.0.0.1:{bh_port}"
        monkeypatch.setenv("HTTP_PROXY", proxy_url)
        monkeypatch.setenv("HTTPS_PROXY", proxy_url)
        monkeypatch.setenv("http_proxy", proxy_url)
        monkeypatch.setenv("https_proxy", proxy_url)
        monkeypatch.delenv("ETHAN_LARK_USE_SYSTEM_PROXY", raising=False)
        monkeypatch.setattr(lark_client_mod, "_is_feishu_url", lambda _u: True)

        lark_client_mod._install_lark_transport_patch()

        from lark_oapi.core.enum import HttpMethod
        from lark_oapi.core.http.transport import Transport
        from lark_oapi.core.model import BaseRequest, Config

        conf = Config()
        conf.domain = f"http://127.0.0.1:{server.server_port}"
        conf.timeout = 2.0

        req1 = BaseRequest()
        req1.http_method = HttpMethod.GET
        req1.uri = "/open-apis/bot/v3/info"
        req2 = BaseRequest()
        req2.http_method = HttpMethod.GET
        req2.uri = "/open-apis/bot/v3/info"

        # Reset thread-local direct session so test is deterministic.
        if hasattr(lark_client_mod._THREAD_LOCAL, "direct_session"):
            lark_client_mod._THREAD_LOCAL.direct_session.close()
            delattr(lark_client_mod._THREAD_LOCAL, "direct_session")

        resp1 = Transport.execute(conf, req1)
        resp2 = Transport.execute(conf, req2)
        assert resp1.status_code == 200
        assert resp2.status_code == 200
        assert len(_ReusableHandler.seen_ports) == 2
        # Same client source port confirms keep-alive connection reuse.
        assert _ReusableHandler.seen_ports[0] == _ReusableHandler.seen_ports[1]
    finally:
        if hasattr(lark_client_mod._THREAD_LOCAL, "direct_session"):
            lark_client_mod._THREAD_LOCAL.direct_session.close()
            delattr(lark_client_mod._THREAD_LOCAL, "direct_session")
        server.shutdown()
        server.server_close()
        blackhole.close()


def test_run_lark_io_uses_dedicated_thread_pool():
    async def _run():
        name = await lark_client_mod.run_lark_io(lambda: threading.current_thread().name)
        assert name.startswith("lark-http")

    asyncio.run(_run())


def test_typing_state_nonblocking_and_ordered_cleanup():
    events: list[tuple[str, str]] = []

    async def fake_send(message_id: str, emoji_type: str = "THINKING") -> str:
        await asyncio.sleep(0.08)
        events.append(("add", f"{message_id}:{emoji_type}"))
        return f"rid_{emoji_type}"

    async def fake_remove(message_id: str, reaction_id: str) -> None:
        events.append(("remove", f"{message_id}:{reaction_id}"))

    async def _run():
        with (
            patch("ethan.interface.channels.lark.typing._send_reaction", side_effect=fake_send),
            patch("ethan.interface.channels.lark.typing._remove_reaction", side_effect=fake_remove),
        ):
            t0 = time.monotonic()
            async with TypingState("om_1") as ts:
                enter_elapsed = time.monotonic() - t0
                assert enter_elapsed < 0.05
                # Immediately move_to while initial add is still in-flight.
                await ts.move_to("om_2")
            assert events == [
                ("add", "om_1:THINKING"),
                ("remove", "om_1:rid_THINKING"),
                ("add", "om_2:STRIVE"),
                ("remove", "om_2:rid_STRIVE"),
            ]

    asyncio.run(_run())


def test_progress_start_wait_false_flushes_and_finishes_cleanly(monkeypatch):
    class SlowEntity:
        def __init__(self):
            self.message_id = None
            self.initial = None
            self.appends = []
            self.patches = []
            self.replaced = None
            self.send_unknown = False

        async def create(self, card, chat_id, reply_to_msg_id=""):
            await asyncio.sleep(0.08)
            self.initial = card
            self.message_id = "om_ent"
            return self.message_id

        async def append(self, elements, target_element_id=""):
            self.appends.append((target_element_id, elements))
            return True

        async def patch(self, element_id, partial_element):
            self.patches.append((element_id, partial_element))
            return True

        async def delete(self, element_id):
            return True

        async def replace_all(self, card):
            self.replaced = card
            return True

    entity = SlowEntity()
    monkeypatch.setattr(progress_mod, "_CardEntity", lambda: entity)
    monkeypatch.setattr(progress_mod, "_send_interactive_card", AsyncMock(return_value="om_fb"))
    monkeypatch.setattr(progress_mod, "_edit_interactive_card", AsyncMock(return_value=True))

    async def _run():
        card = ProgressCard("oc_1", reply_to_msg_id="om_q", session_id="s_1")
        t0 = time.monotonic()
        await card.start(wait=False)
        assert time.monotonic() - t0 < 0.05
        assert card._message_id is None

        # Tool events arrive while start is still in-flight.
        await card.tool_event(ToolEvent(tool_name="shell", state="start", args_summary="ls", tool_call_id="tc1"))
        await card.tool_event(ToolEvent(tool_name="shell", state="done", args_summary="ls", result_preview="ok", tool_call_id="tc1"))

        await card.finish("done", answer_ready=True)
        assert card._message_id == "om_ent"
        assert entity.replaced is not None
        assert entity.replaced["header"]["template"] == "green"

    asyncio.run(_run())


def test_transport_multipart_encoder_post_preserved(monkeypatch):
    from requests_toolbelt import MultipartEncoder

    _ReusableHandler.seen_ports = []
    _ReusableHandler.last_post_content_type = ""
    _ReusableHandler.last_post_body = b""
    server = ThreadingHTTPServer(("127.0.0.1", 0), _ReusableHandler)
    srv_thread = threading.Thread(target=server.serve_forever, daemon=True)
    srv_thread.start()

    try:
        monkeypatch.setattr(lark_client_mod, "_is_feishu_url", lambda _u: True)
        lark_client_mod._install_lark_transport_patch()

        from lark_oapi.core.enum import HttpMethod
        from lark_oapi.core.http.transport import Transport
        from lark_oapi.core.model import BaseRequest, Config

        conf = Config()
        conf.domain = f"http://127.0.0.1:{server.server_port}"
        conf.timeout = None  # Verify fallback timeout works cleanly.

        encoder = MultipartEncoder(fields={"image_type": "message", "image": ("a.png", b"PNGDATA", "image/png")})
        req = BaseRequest()
        req.http_method = HttpMethod.POST
        req.uri = "/open-apis/im/v1/images"
        req.headers = {"Content-Type": encoder.content_type}
        req.body = encoder

        resp = Transport.execute(conf, req)
        assert resp.status_code == 200
        assert "multipart/form-data" in _ReusableHandler.last_post_content_type
        assert "boundary=" in _ReusableHandler.last_post_content_type
        assert b"PNGDATA" in _ReusableHandler.last_post_body
    finally:
        server.shutdown()
        server.server_close()


def test_typing_state_cancel_still_cleans_up_inflight_reaction():
    import pytest

    events: list[tuple[str, str]] = []
    add_started = asyncio.Event()

    async def fake_send(message_id: str, emoji_type: str = "THINKING") -> str:
        add_started.set()
        await asyncio.sleep(0.06)
        events.append(("add", message_id))
        return "rid_cancel"

    async def fake_remove(message_id: str, reaction_id: str) -> None:
        events.append(("remove", f"{message_id}:{reaction_id}"))

    async def _run():
        with (
            patch("ethan.interface.channels.lark.typing._send_reaction", side_effect=fake_send),
            patch("ethan.interface.channels.lark.typing._remove_reaction", side_effect=fake_remove),
        ):
            ts = TypingState("om_cancel")
            await ts.__aenter__()
            await add_started.wait()
            clear_task = asyncio.create_task(ts.clear())
            await asyncio.sleep(0.01)
            clear_task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await clear_task
            assert events == [("add", "om_cancel"), ("remove", "om_cancel:rid_cancel")]

    asyncio.run(_run())


def test_progress_finish_handles_start_exception_cleanly(monkeypatch):
    class FailingEntity:
        send_unknown = False

        async def create(self, card, chat_id, reply_to_msg_id=""):
            await asyncio.sleep(0.02)
            raise RuntimeError("boom")

    monkeypatch.setattr(progress_mod, "_CardEntity", lambda: FailingEntity())
    monkeypatch.setattr(progress_mod, "_send_interactive_card", AsyncMock(side_effect=RuntimeError("boom")))
    monkeypatch.setattr(progress_mod, "_edit_interactive_card", AsyncMock(return_value=True))

    async def _run():
        card = ProgressCard("oc_1", reply_to_msg_id="om_q", session_id="s_1")
        await card.start(wait=False)
        await card.finish("done", answer_ready=True)
        assert card._message_id is None
        assert card._start_task is None

    asyncio.run(_run())


def test_resolve_bot_identity_cold_start_patches_transport_and_bypasses_proxy(monkeypatch):
    from types import SimpleNamespace

    class _BotInfoHandler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def do_POST(self):  # noqa: N802
            length = int(self.headers.get("Content-Length", "0") or "0")
            if length > 0:
                self.rfile.read(length)
            body = json.dumps({"code": 0, "tenant_access_token": "t-fake", "expire": 7200}).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):  # noqa: N802
            body = json.dumps({"code": 0, "bot": {"open_id": "ou_cold_bot", "app_name": "ColdBot"}}).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, format, *args):  # noqa: A002
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), _BotInfoHandler)
    srv_thread = threading.Thread(target=server.serve_forever, daemon=True)
    srv_thread.start()

    blackhole = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    blackhole.bind(("127.0.0.1", 0))
    blackhole.listen(4)
    bh_port = blackhole.getsockname()[1]

    from lark_oapi.core.http.transport import Transport

    orig_execute = Transport.execute
    try:
        proxy_url = f"http://127.0.0.1:{bh_port}"
        monkeypatch.setenv("HTTP_PROXY", proxy_url)
        monkeypatch.setenv("HTTPS_PROXY", proxy_url)
        monkeypatch.delenv("ETHAN_LARK_USE_SYSTEM_PROXY", raising=False)
        monkeypatch.setattr(lark_client_mod, "_is_feishu_url", lambda _u: True)
        monkeypatch.setattr(lark_client_mod, "_TRANSPORT_PATCHED", False)
        lark_client_mod._bot_identity_cache.clear()
        lark_client_mod._bot_identity_failed_at.clear()

        cfg = SimpleNamespace(
            app_id="cli_cold_start",
            app_secret="sec_cold_start",
            domain=f"http://127.0.0.1:{server.server_port}",
            bot_open_id="",
            bot_name="",
        )
        open_id, name = asyncio.run(lark_client_mod._resolve_bot_identity(cfg))
        assert lark_client_mod._TRANSPORT_PATCHED is True
        assert open_id == "ou_cold_bot"
        assert name == "ColdBot"
    finally:
        Transport.execute = orig_execute
        lark_client_mod._TRANSPORT_PATCHED = False
        lark_client_mod._bot_identity_cache.clear()
        lark_client_mod._bot_identity_failed_at.clear()
        server.shutdown()
        server.server_close()
        blackhole.close()
