"""SDK-native CardKit answer transport (no CLI or credentials at import time).

Official specifications: /document/cardkit-v1/card/{create,settings,update}.md
and /document/cardkit-v1/card-element/content.md on open.feishu.cn.
A card entity is sent once; all subsequent operations share one lock/sequence.
After nine minutes, switch to full-card updates rather than relying on the
server's ten-minute streaming timeout. Final cards use the existing renderer.
"""
from __future__ import annotations

import asyncio
import json
import logging
import time
from uuid import uuid4

from ethan.interface.channels.lark.client import _lark_client, run_lark_io
from ethan.interface.channels.lark.render import (
    _hard_wrap_outside_tables,
    _optimize_markdown_style,
    _render_card_content,
    _sanitize_text_for_card,
)
from ethan.interface.channels.lark.send import _edit_message, _send_message

logger = logging.getLogger(__name__)
_STREAMING_SECONDS = 9 * 60  # Leave a minute for network latency before auto-close.


def _markdown(text: str) -> str:
    # Streaming has one stable element; final rendering restores native tables.
    return _hard_wrap_outside_tables(
        _optimize_markdown_style(_sanitize_text_for_card(text))
    ) or " "  # content API requires at least one character.


def _config(streaming: bool) -> dict:
    config = {"update_multi": True, "streaming_mode": streaming}
    if streaming:
        config["streaming_config"] = {
            "print_strategy": "fast",
            "print_frequency_ms": {"default": 20},
            "print_step": {"default": 20},
        }
    return config


class StreamingCard:
    """One answer/message, with legacy send/edit fallback on definite failures.

    ``False`` means the latest body was not acknowledged; callers may retry it.
    A timeout during message send is ambiguous: never send a second card in that
    case. In particular, failures after a successful send only edit that message.
    """

    def __init__(self) -> None:
        self._lock = asyncio.Lock()
        self._client = None
        self._card_id = ""
        self._message_id: str | None = None
        self._sequence = 0
        self._started_at = 0.0
        self._streaming = True
        self._legacy = False
        self._legacy_use_card = True
        self._create_attempted = False
        self._send_unknown = False
        self._finished = False
        self._latest_text = ""

    @property
    def message_id(self) -> str | None:
        return self._message_id

    def _next_sequence(self) -> int:
        # Consume even on failure: the server may already have applied the call.
        self._sequence += 1
        return self._sequence

    async def _settle(self, awaitable, commit=None):
        """Hold the lock until IO settles, commit its result, then deliver cancellation."""
        task = asyncio.create_task(awaitable)
        cancelled = False
        while not task.done():
            try:
                await asyncio.shield(task)
            except asyncio.CancelledError:
                cancelled = True
            except Exception:
                break
        try:
            result = task.result()
        except Exception:
            result = None
            logger.warning("CardKit IO failed", exc_info=True)
        if commit is not None:
            commit(result)
        if cancelled:
            if not self._message_id and not self._send_unknown:
                self._create_attempted = False
            raise asyncio.CancelledError
        return result

    async def _call(self, method, request, commit=None):
        response = await self._settle(run_lark_io(method, request), commit)
        if response is not None and not response.success():
            logger.warning("CardKit API failed: code=%s msg=%s", response.code, response.msg)
        return response

    def _commit_send(self, response):
        if response is None:
            self._send_unknown = True
        elif response.success():
            self._message_id = getattr(response.data, "message_id", None)
            self._send_unknown = not bool(self._message_id)
        else:
            self._create_attempted = False

    async def _fallback_create(self, chat_id: str, text: str, reply_to_msg_id: str):
        self._legacy = True

        def commit(result):
            if result is None:
                self._send_unknown = True
                return
            mid, msg_type = result
            self._message_id = mid
            self._legacy_use_card = msg_type == "interactive"
            if not mid:
                self._create_attempted = False

        await self._settle(
            _send_message(chat_id, text, use_card=True, reply_to_msg_id=reply_to_msg_id),
            commit,
        )
        return self._message_id

    async def create(self, chat_id: str, text: str, reply_to_msg_id: str = "") -> str | None:
        async with self._lock:
            self._latest_text = text
            if self._message_id or self._send_unknown or self._create_attempted:
                return self._message_id
            self._create_attempted = True
            self._legacy = False
            self._card_id = ""
            self._sequence = 0
            self._streaming = True
            # Everything before IM send is safe to fall back: no visible message yet.
            try:
                from lark_oapi.api.cardkit.v1 import CreateCardRequest, CreateCardRequestBody
                from lark_oapi.api.im.v1 import (
                    CreateMessageRequest,
                    CreateMessageRequestBody,
                    ReplyMessageRequest,
                    ReplyMessageRequestBody,
                )

                self._client = _lark_client()
                if self._client is None:
                    return await self._fallback_create(chat_id, text, reply_to_msg_id)
                card = {
                    "schema": "2.0", "config": _config(True),
                    "body": {"elements": [{
                        "tag": "markdown", "element_id": "answer", "content": _markdown(text),
                    }]},
                }
                req = CreateCardRequest.builder().request_body(
                    CreateCardRequestBody.builder().type("card_json")
                    .data(json.dumps(card, ensure_ascii=False)).build()
                ).build()
                resp = await self._call(self._client.cardkit.v1.card.create, req)
                if resp is None or not resp.success() or not resp.data or not resp.data.card_id:
                    return await self._fallback_create(chat_id, text, reply_to_msg_id)
                self._card_id = resp.data.card_id
                self._started_at = time.monotonic()
                content = json.dumps({"type": "card", "data": {"card_id": self._card_id}})
                if reply_to_msg_id:
                    req = ReplyMessageRequest.builder().message_id(reply_to_msg_id).request_body(
                        ReplyMessageRequestBody.builder().msg_type("interactive")
                        .content(content).uuid(str(uuid4())).build()
                    ).build()
                    method = self._client.im.v1.message.reply
                else:
                    req = CreateMessageRequest.builder().receive_id_type("chat_id").request_body(
                        CreateMessageRequestBody.builder().receive_id(chat_id)
                        .msg_type("interactive").content(content).uuid(str(uuid4())).build()
                    ).build()
                    method = self._client.im.v1.message.create
            except Exception:
                logger.warning("CardKit setup failed; using legacy transport", exc_info=True)
                return await self._fallback_create(chat_id, text, reply_to_msg_id)

            resp = await self._call(method, req, self._commit_send)
            if resp is None:
                # Unknown send outcome: a fallback here could duplicate the answer.
                return None
            if not resp.success():
                return await self._fallback_create(chat_id, text, reply_to_msg_id)
            # Commit the message identity before any optional/further work.
            self._message_id = getattr(resp.data, "message_id", None)
            return self._message_id

    async def _close_streaming(self) -> bool:
        if not self._streaming:
            return True
        try:
            from lark_oapi.api.cardkit.v1 import SettingsCardRequest, SettingsCardRequestBody

            req = SettingsCardRequest.builder().card_id(self._card_id).request_body(
                SettingsCardRequestBody.builder()
                .settings(json.dumps({"config": _config(False)}))
                .sequence(self._next_sequence()).uuid(str(uuid4())).build()
            ).build()
            resp = await self._call(self._client.cardkit.v1.card.settings, req)
            if resp is not None and resp.success():
                self._streaming = False
                return True
        except Exception:
            logger.warning("CardKit close streaming failed", exc_info=True)
        return False

    async def _full_update(self, text: str, actions: list[dict] | None = None) -> bool:
        try:
            from lark_oapi.api.cardkit.v1 import Card, UpdateCardRequest, UpdateCardRequestBody

            card = json.loads(_render_card_content(text, actions=actions))
            card.setdefault("config", {}).update(_config(False))
            req = UpdateCardRequest.builder().card_id(self._card_id).request_body(
                UpdateCardRequestBody.builder().card(
                    Card.builder().type("card_json")
                    .data(json.dumps(card, ensure_ascii=False)).build()
                ).sequence(self._next_sequence()).uuid(str(uuid4())).build()
            ).build()
            resp = await self._call(self._client.cardkit.v1.card.update, req)
            if resp is not None and resp.success():
                self._streaming = False
                return True
        except Exception:
            logger.warning("CardKit full update failed", exc_info=True)
        return False

    async def _fallback_edit(self, text: str, actions: list[dict] | None = None) -> bool:
        try:
            ok = await self._settle(_edit_message(
                self._message_id, text, use_card=self._legacy_use_card, actions=actions
            ))
            if ok:
                self._legacy = True
            return ok
        except Exception:
            logger.warning("CardKit fallback edit failed", exc_info=True)
            return False

    async def update(self, text: str) -> bool:
        async with self._lock:
            if not self._message_id or self._finished:
                return False
            self._latest_text = text
            if self._legacy:
                return await self._fallback_edit(text)
            if not self._streaming or time.monotonic() - self._started_at >= _STREAMING_SECONDS:
                await self._close_streaming()
                if await self._full_update(text):
                    return True
            else:
                try:
                    from lark_oapi.api.cardkit.v1 import (
                        ContentCardElementRequest,
                        ContentCardElementRequestBody,
                    )

                    req = ContentCardElementRequest.builder().card_id(self._card_id).element_id(
                        "answer"
                    ).request_body(
                        ContentCardElementRequestBody.builder().content(_markdown(text))
                        .sequence(self._next_sequence()).uuid(str(uuid4())).build()
                    ).build()
                    resp = await self._call(self._client.cardkit.v1.card_element.content, req)
                    if resp is not None and resp.success():
                        return True
                except Exception:
                    logger.warning("CardKit content update failed", exc_info=True)
                # Includes server-side auto-close (200850/300309), schema errors,
                # permission errors and uncertain outcomes: preserve the whole body.
                await self._close_streaming()
                if await self._full_update(text):
                    return True
            return await self._fallback_edit(text)

    async def finish(self, text: str, actions: list[dict] | None = None) -> bool:
        async with self._lock:
            if not self._message_id:
                return False
            if self._finished:
                return True
            self._latest_text = text
            if self._legacy:
                # A native entity can still exist after an edit fallback.
                if self._card_id:
                    await self._close_streaming()
                ok = await self._fallback_edit(text, actions)
            else:
                # Still try full update if settings fails: its config also closes mode.
                await self._close_streaming()
                ok = await self._full_update(text, actions)
                if not ok:
                    ok = await self._fallback_edit(text, actions)
            self._finished = ok
            return ok
