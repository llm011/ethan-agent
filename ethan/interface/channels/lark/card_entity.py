"""CardKit 卡片实体传输层：建实体 → 发送 → 局部增删改组件。

执行卡片（progress）用它把步骤逐条追加进同一张卡片，而不是每次整卡 patch。
答案流（cardkit.StreamingCard）仍走自己的文本流接口，两者互不依赖。

sequence 规则（官方 cardkit-v1 接口）：同一卡片实体的每次操作都必须比上一次严格递增，
所以所有操作串行化在一把锁后面，序号在锁内取。
"""
from __future__ import annotations

import asyncio
import json
import logging
from uuid import uuid4

from ethan.interface.channels.lark.client import _lark_client, run_lark_io

logger = logging.getLogger(__name__)


class CardEntity:
    """一张 CardKit 卡片实体的生命周期。失败不抛异常，返回 False / None。"""

    def __init__(self) -> None:
        self._lock = asyncio.Lock()
        self._card_id = ""
        self._message_id: str | None = None
        self._sequence = 0
        self._client = None
        # 发送结果未知（超时/响应丢失）：消息可能已经发出，调用方不得补发。
        self._send_unknown = False

    @property
    def message_id(self) -> str | None:
        return self._message_id

    @property
    def send_unknown(self) -> bool:
        return self._send_unknown

    @property
    def card_id(self) -> str:
        return self._card_id

    def _next_sequence(self) -> int:
        # 失败也占用序号：服务端可能已经应用了这次操作。
        self._sequence += 1
        return self._sequence

    async def _call(self, method, request):
        """在锁内执行一次 SDK 调用；取消时等线程收尾后再交还锁，避免旧状态盖掉终态。"""
        task = asyncio.create_task(run_lark_io(method, request))
        cancelled = False
        while not task.done():
            try:
                await asyncio.shield(task)
            except asyncio.CancelledError:
                cancelled = True
            except Exception:
                break
        try:
            resp = task.result()
        except Exception:
            logger.warning("CardKit request failed", exc_info=True)
            resp = None
        if resp is not None and not resp.success():
            logger.warning("CardKit API failed: code=%s msg=%s", resp.code, resp.msg)
        if cancelled:
            raise asyncio.CancelledError
        return resp

    async def create(self, card: dict, chat_id: str, reply_to_msg_id: str = "") -> str | None:
        """建实体并发送。返回 message_id；失败返回 None。

        返回 None 时看 send_unknown：True 表示发送结果未知（超时/响应丢失），
        消息可能已经发出，调用方不得补发；False 表示明确失败，可以安全降级。
        """
        async with self._lock:
            if self._message_id:
                return self._message_id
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
                    return None
                req = CreateCardRequest.builder().request_body(
                    CreateCardRequestBody.builder().type("card_json")
                    .data(json.dumps(card, ensure_ascii=False)).build()
                ).build()
                resp = await self._call(self._client.cardkit.v1.card.create, req)
                if resp is None or not resp.success() or not resp.data or not resp.data.card_id:
                    return None
                self._card_id = resp.data.card_id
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
                logger.warning("CardKit setup failed", exc_info=True)
                return None
            resp = await self._call(method, req)
            if resp is not None and resp.success():
                self._message_id = getattr(resp.data, "message_id", None) or None
                if self._message_id:
                    return self._message_id
                # 发送成功但拿不到 message_id：消息已发出，只是无法再更新它。
                self._send_unknown = True
                return None
            # resp 为 None（超时/响应丢失）→ 结果未知，消息可能已发出；
            # 明确失败 → 可以安全降级到普通卡片。
            self._send_unknown = resp is None
            return None

    @property
    def active(self) -> bool:
        """实体已建且消息已发出，才能做局部操作。"""
        return bool(self._card_id and self._message_id)

    async def append(self, elements: list[dict], target_element_id: str = "") -> bool:
        """把组件追加到某个容器组件末尾；target 为空则追加到卡片 body 末尾。"""
        if not self.active:
            return False
        async with self._lock:
            try:
                from lark_oapi.api.cardkit.v1 import CreateCardElementRequest, CreateCardElementRequestBody

                req = CreateCardElementRequest.builder().card_id(self._card_id).request_body(
                    CreateCardElementRequestBody.builder().type("append")
                    .target_element_id(target_element_id).sequence(self._next_sequence())
                    .uuid(str(uuid4())).elements(json.dumps(elements, ensure_ascii=False)).build()
                ).build()
                resp = await self._call(self._client.cardkit.v1.card_element.create, req)
                return bool(resp is not None and resp.success())
            except Exception:
                logger.warning("CardKit append failed", exc_info=True)
                return False

    async def patch(self, element_id: str, partial_element: dict) -> bool:
        """更新某个组件的属性。

        CardKit 规定 partial_element 不能带 tag（否则 300312 tag cannot be updated），
        element_id 由路径指定；这里主动剥掉，调用方可以直接传完整组件。
        """
        if not self.active:
            return False
        partial_element = {k: v for k, v in partial_element.items() if k not in ("tag", "element_id")}
        async with self._lock:
            try:
                from lark_oapi.api.cardkit.v1 import PatchCardElementRequest, PatchCardElementRequestBody

                req = PatchCardElementRequest.builder().card_id(self._card_id).element_id(element_id).request_body(
                    PatchCardElementRequestBody.builder().partial_element(json.dumps(partial_element, ensure_ascii=False))
                    .sequence(self._next_sequence()).uuid(str(uuid4())).build()
                ).build()
                resp = await self._call(self._client.cardkit.v1.card_element.patch, req)
                return bool(resp is not None and resp.success())
            except Exception:
                logger.warning("CardKit patch failed", exc_info=True)
                return False

    async def delete(self, element_id: str) -> bool:
        """删除某个组件。"""
        if not self.active:
            return False
        async with self._lock:
            try:
                from lark_oapi.api.cardkit.v1 import DeleteCardElementRequest, DeleteCardElementRequestBody

                req = DeleteCardElementRequest.builder().card_id(self._card_id).element_id(element_id).request_body(
                    DeleteCardElementRequestBody.builder().sequence(self._next_sequence())
                    .uuid(str(uuid4())).build()
                ).build()
                resp = await self._call(self._client.cardkit.v1.card_element.delete, req)
                return bool(resp is not None and resp.success())
            except Exception:
                logger.warning("CardKit delete failed", exc_info=True)
                return False

    async def replace_all(self, card: dict) -> bool:
        """整卡更新（终态定稿：同步 header 颜色等局部更新改不到的区域）。"""
        if not self.active:
            return False
        async with self._lock:
            try:
                from lark_oapi.api.cardkit.v1 import Card, UpdateCardRequest, UpdateCardRequestBody

                req = UpdateCardRequest.builder().card_id(self._card_id).request_body(
                    UpdateCardRequestBody.builder().card(
                        Card.builder().type("card_json")
                        .data(json.dumps(card, ensure_ascii=False)).build()
                    ).sequence(self._next_sequence()).uuid(str(uuid4())).build()
                ).build()
                resp = await self._call(self._client.cardkit.v1.card.update, req)
                return bool(resp is not None and resp.success())
            except Exception:
                logger.warning("CardKit full update failed", exc_info=True)
                return False
