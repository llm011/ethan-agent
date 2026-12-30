"""飞书打字状态管理：THINKING 表情 add/remove + TypingState 上下文管理器。"""
from __future__ import annotations

import asyncio
import logging
import time

from ethan.interface.channels.lark.client import _lark_client, run_lark_io

logger = logging.getLogger(__name__)


async def _send_reaction(message_id: str, emoji_type: str = "THINKING") -> str | None:
    """给消息添加表情，返回 reaction_id 以便后续删除。"""
    from lark_oapi.api.im.v1 import (
        CreateMessageReactionRequest,
        CreateMessageReactionRequestBody,
    )
    from lark_oapi.api.im.v1.model.emoji import Emoji

    client = _lark_client()
    if client is None:
        return None

    started = time.monotonic()
    try:
        req = (
            CreateMessageReactionRequest.builder()
            .message_id(message_id)
            .request_body(
                CreateMessageReactionRequestBody.builder()
                .reaction_type(Emoji.builder().emoji_type(emoji_type).build())
                .build()
            )
            .build()
        )
        resp = await run_lark_io(client.im.v1.message_reaction.create, req)
        elapsed_ms = int((time.monotonic() - started) * 1000)
        if resp.success() and resp.data:
            logger.info("[Lark] reaction add msg=%s emoji=%s elapsed_ms=%d ok=true", message_id, emoji_type, elapsed_ms)
            return resp.data.reaction_id
        logger.warning(
            "Failed to add reaction to %s: code=%s msg=%s elapsed_ms=%d",
            message_id, resp.code, resp.msg, elapsed_ms,
        )
        return None
    except Exception:
        logger.warning("Failed to add reaction to %s", message_id, exc_info=True)
        return None


async def _remove_reaction(message_id: str, reaction_id: str) -> None:
    """删除之前添加的 THINKING_FACE 表情。"""
    from lark_oapi.api.im.v1 import DeleteMessageReactionRequest

    client = _lark_client()
    if client is None:
        return

    try:
        req = (
            DeleteMessageReactionRequest.builder()
            .message_id(message_id)
            .reaction_id(reaction_id)
            .build()
        )
        await run_lark_io(client.im.v1.message_reaction.delete, req)
    except Exception:
        pass


class TypingState:
    """管理飞书 THINKING 表情的生命周期（非阻塞添加 + 有序清理）。"""

    def __init__(self, message_id: str):
        self.message_id = message_id
        self.reaction_id: str | None = None
        self._add_task: asyncio.Task[str | None] | None = None
        self._op_lock = asyncio.Lock()

    async def _settle_add(self) -> None:
        if self._add_task is None:
            return
        task = self._add_task
        self._add_task = None
        cancelled = False
        while not task.done():
            try:
                await asyncio.shield(task)
            except asyncio.CancelledError:
                cancelled = True
            except Exception:
                break
        try:
            rid = task.result()
        except (asyncio.CancelledError, Exception):
            rid = None
        if rid:
            self.reaction_id = rid
        if cancelled:
            raise asyncio.CancelledError

    async def __aenter__(self) -> "TypingState":
        """后台异步触发添加 THINKING 表情，不阻塞后续入队与准备流程。"""
        if self.message_id:
            self._add_task = asyncio.create_task(_send_reaction(self.message_id))
        return self

    async def __aexit__(self, exc_type, exc_val, exc_tb) -> None:
        """退出上下文时按序等待在途添加完成并移除 THINKING 表情，避免残留。"""
        await self.clear()

    async def move_to(self, new_message_id: str) -> None:
        """把表情从当前消息迁移到新消息，严格保证先删后加。"""
        async with self._op_lock:
            await self._settle_add()
            old_msg_id = self.message_id
            old_reaction_id = self.reaction_id
            self.message_id = new_message_id
            self.reaction_id = None

            if old_reaction_id:
                await _remove_reaction(old_msg_id, old_reaction_id)

            if new_message_id:
                self._add_task = asyncio.create_task(_send_reaction(new_message_id, "STRIVE"))

    async def clear(self) -> None:
        """立刻按序等待在途添加并移除当前消息上的表情，防止悬挂残留。"""
        async with self._op_lock:
            cancelled = False
            try:
                await self._settle_add()
            except asyncio.CancelledError:
                cancelled = True
            if self.reaction_id:
                rid = self.reaction_id
                self.reaction_id = None
                try:
                    await asyncio.shield(_remove_reaction(self.message_id, rid))
                except asyncio.CancelledError:
                    cancelled = True
                except Exception:
                    logger.debug("TypingState.clear failed", exc_info=True)
            if cancelled:
                raise asyncio.CancelledError
