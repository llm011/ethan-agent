"""Deterministic, session-local Lark progress cards (never displays reasoning)."""
from __future__ import annotations

import asyncio
import html
import json
import logging
import re
import time
from collections import Counter
from dataclasses import dataclass

from ethan.interface.channels.lark.card_entity import CardEntity as _CardEntity
from ethan.interface.channels.lark.render import _build_tool_elements, _tool_post_rows_to_card_elements
from ethan.interface.channels.lark.send import _edit_interactive_card, _send_interactive_card
from ethan.interface.channels.lark.tool_trace import (
    TOOL_DISPLAY,
    format_tool_trace,
    sanitize_args_summary,
    sanitize_result_preview,
)
from ethan.providers.base import ToolEvent
from ethan.tools.builtin.plan import _load_plan, _session_plan_path

logger = logging.getLogger(__name__)
_HEARTBEAT_SECONDS = 10
# CardKit 在线时用高频心跳刷新头部旋转帧；离线整卡 patch 仍保持低频，避免大卡片高频重绘。
_SPINNER_INTERVAL_SECONDS = 0.5
_SPINNER_FRAME_SECONDS = 0.5
_SPINNER_FRAMES = ("◐", "◓", "◑", "◒")
_TEXT_LIMIT = 360
_PLAN_LIMIT = 30
_PLAN_TOOLS = {"plan_write", "plan_read", "plan_update"}
# 步骤行 element_id 前缀：CardKit 要求字母开头、≤20 字符。
_STEP_ID_PREFIX = "s"
# 步骤行到达上限后追加的溢出提示行。
_OVERFLOW_ID = "overflow"
# 单卡最多 200 个组件（飞书硬限制），卡片内容上限 30KB。
# 步骤行按「工具名 120 + 明细 100 + 标记开销」估算，80 行约 20KB，
# 给骨架、计划面板和明细折叠区留出余量。
_MAX_STEP_ROWS = 80
_STEP_INTENT_LIMIT = 60
_STEP_ARGS_LIMIT = 80
_STEP_RESULT_LIMIT = 120
_STEP_ERROR_LIMIT = 180
_CARD_BYTE_BUDGET = 29_500
_BATCH_BYTE_BUDGET = 24_000
_MIN_NEWEST_STEPS = 5
_STEP_COLOR = {"running": "blue", "done": "green", "error": "red", "cancelled": "grey", "interrupted": "orange"}


def _safe(value: str, *, result: bool = False, limit: int = _TEXT_LIMIT) -> str:
    """Sanitize BEFORE truncating; otherwise truncation can break secret matching."""
    cleaner = sanitize_result_preview if result else sanitize_args_summary
    value = cleaner(str(value or ""))
    value = re.sub(r"[\x00-\x08\x0b-\x1f\x7f]", "", value)
    return value if len(value) <= limit else value[:limit - 1] + "…"


def _markdown(value: str, limit: int = 900) -> str:
    """Only safe text in markdown: no tags, links, mentions or code fences."""
    # Budget the encoded text, not only source characters: HTML entities and
    # markdown escapes can expand hostile input severalfold. Encode whole
    # characters so clipping cannot leave a half entity or dangling escape.
    encoded = []
    size = 0
    for character in value:
        piece = html.escape(character, quote=True)
        piece = re.sub(r"([\\`*_{}\[\]()#!|~])", r"\\\1", piece)
        if size + len(piece) > limit:
            encoded.append("…")
            break
        encoded.append(piece)
        size += len(piece)
    return "".join(encoded)


def _text(value: str) -> dict:
    return {"tag": "markdown", "content": _markdown(value)}


def _duration(seconds: float) -> str:
    seconds = max(0, int(seconds))
    if seconds < 60:
        return f"{seconds}s"
    minutes, secs = divmod(seconds, 60)
    if minutes < 60:
        return f"{minutes}m {secs:02d}s"
    hours, minutes = divmod(minutes, 60)
    return f"{hours}h {minutes:02d}m"


def _spinner_mark(now: float) -> str:
    """飞书 Markdown 没有 CSS 动画；用四帧字符让头部 loading 看起来在转。"""
    return _SPINNER_FRAMES[int(now / _SPINNER_FRAME_SECONDS) % len(_SPINNER_FRAMES)]


def _panel(title: str, elements: list[dict]) -> dict:
    return {
        "tag": "collapsible_panel", "expanded": False,
        "header": {
            "title": {"tag": "markdown", "content": _markdown(title)},
            "icon": {"tag": "standard_icon", "token": "right_outlined", "color": "blue"},
            "icon_position": "right", "icon_expanded_angle": 90,
            "width": "fill",
        },
        "background_color": "grey-50",
        "padding": "8px 12px 8px 12px",
        "elements": elements,
    }


def _single_line_preview(value: str) -> str:
    """把多行结果折叠为单行预览，换行符统一转为 ⏎。"""
    if not value:
        return ""
    lines = [ln.strip() for ln in value.splitlines() if ln.strip()]
    return " ⏎ ".join(lines)


def _thinking_row(element_id: str = "") -> dict:
    """模型思考状态行（不展示思考正文）。"""
    row = {"tag": "markdown", "content": "<font color='grey'>*🤔 thinking...*</font>"}
    if element_id:
        row["element_id"] = element_id
    return row


def _step_row(call: "_Call", element_id: str = "") -> dict:
    """一条步骤含工具行与结果/耗时行，保持与旧版一致的信息密度与脱敏边界。"""
    display = TOOL_DISPLAY.get(call.name, f"🔧 {call.name}")
    color = _STEP_COLOR.get(call.state, "grey")
    mark = {"running": "◉", "done": "✓", "error": "✗", "cancelled": "■", "interrupted": "⚠"}.get(call.state, "○")
    line1 = f"<font color='{color}'>{mark}</font> **{_markdown(display, limit=120)}**"
    intent = " ".join((call.intent or "").splitlines()).strip()
    args = " ".join((call.args or "").splitlines()).strip()
    if intent:
        line1 += f" · *{_markdown(intent, limit=_STEP_INTENT_LIMIT)}*"
        if args:
            line1 += f" \\({_markdown(args, limit=_STEP_ARGS_LIMIT)}\\)"
    elif args:
        line1 += f" · {_markdown(args, limit=_STEP_ARGS_LIMIT)}"

    if call.state == "running":
        content = line1
    else:
        elapsed = max(0.0, (call.ended if call.ended is not None else time.monotonic()) - call.started)
        duration_ms = round(elapsed * 1000)
        dur_str = f"{duration_ms}ms" if duration_ms < 1000 else f"{duration_ms / 1000:.1f}s"
        status_label = {
            "done": "✓",
            "error": "✗",
            "cancelled": "■ 已取消",
            "interrupted": "⚠ 已中断",
        }.get(call.state, "○")
        preview = _single_line_preview(call.result)
        limit = _STEP_ERROR_LIMIT if call.state == "error" else _STEP_RESULT_LIMIT
        if preview:
            detail_text = _markdown(f"{status_label} {dur_str} · ") + _markdown(preview, limit=limit)
        else:
            detail_text = _markdown(f"{status_label} {dur_str}")
        if call.state == "error":
            line2 = f"<font color='red'>{detail_text}</font>"
        else:
            line2 = f"*{detail_text}*"
        content = f"{line1}  \n{line2}"

    row = {"tag": "markdown", "content": content}
    if element_id:
        row["element_id"] = element_id
    return row


def _json_utf8_bytes(value: object) -> int:
    return len(json.dumps(value, ensure_ascii=False).encode("utf-8"))


def _compact_step_row(call: "_Call", element_id: str = "") -> dict:
    """整卡接近 30KB 上限时，把较早步骤降级为单行紧凑摘要。"""
    display = TOOL_DISPLAY.get(call.name, f"🔧 {call.name}")
    color = _STEP_COLOR.get(call.state, "grey")
    mark = {"running": "◉", "done": "✓", "error": "✗", "cancelled": "■", "interrupted": "⚠"}.get(call.state, "○")
    line = f"<font color='{color}'>{mark}</font> **{_markdown(display, limit=80)}**"
    detail = " ".join((call.intent or call.args or "").splitlines()).strip()
    if detail:
        line += f" · {_markdown(detail, limit=48)}"
    if call.state != "running":
        elapsed = max(0.0, (call.ended if call.ended is not None else time.monotonic()) - call.started)
        duration_ms = round(elapsed * 1000)
        dur_str = f"{duration_ms}ms" if duration_ms < 1000 else f"{duration_ms / 1000:.1f}s"
        line += f" · {dur_str}"
    row = {"tag": "markdown", "content": line}
    if element_id:
        row["element_id"] = element_id
    return row


def _step_patch(call: "_Call") -> dict:
    """更新已有步骤行时只传 content：CardKit 的 partial_element 不允许带 tag（300312）。"""
    return {"content": _step_row(call)["content"]}


@dataclass
class _Call:
    name: str
    args: str
    intent: str
    started: float
    state: str = "running"
    result: str = ""
    ended: float | None = None


class ProgressCard:
    """One card per turn; ID-based pairing, serialized updates and owned heartbeat."""

    def __init__(self, chat_id: str, reply_to_msg_id: str = "", session_id: str = ""):
        self.chat_id = chat_id
        self.reply_to_msg_id = reply_to_msg_id
        self.session_id = session_id
        self._lock = asyncio.Lock()
        self._message_id: str | None = None
        self._started: float | None = None
        self._ended: float | None = None
        self._state = "running"
        self._finished = False
        self._start_task: asyncio.Task | None = None
        self._heartbeat_task: asyncio.Task | None = None
        self._calls: dict[str, _Call] = {}
        self._timeline: list[tuple[str, str]] = []
        self._thinking_seq = 0
        self._thinking_shown = False
        self._anonymous = 0
        self._plan: list[dict] = []
        self._answer_ready = False
        # 局部更新通道：CardKit 实体可用时逐条追加步骤，否则整卡 patch。
        # 经模块属性取类，便于测试替换成离线替身（避免单测打到真实 API）。
        self._entity = _CardEntity()
        self._live = False
        self._row_ids: dict[str, str] = {}
        self._rows_sent = 0
        # 后台刷新：网络 IO 不阻塞 Agent 主循环（慢网络下单个 CardKit 请求可达数秒）。
        self._dirty = False
        self._flush_task: asyncio.Task | None = None
        self._pending_rows: set[str] = set()  # 尚未上屏的调用 key
        self._pending_updates: set[str] = set()  # 状态变了、需要改写的已上屏行
        self._overflow_sent = False  # 溢出提示行是否已上屏

    async def start(self, *, wait: bool = True):
        async with self._lock:
            if self._started is not None or self._finished:
                return
            self._started = time.monotonic()
            if wait:
                # Send immediately, before any tools or plan disk IO.
                await self._publish(allow_send=True)
                if self._message_id:
                    self._heartbeat_task = asyncio.create_task(self._heartbeat())
            else:
                initial_card = self._card()
                self._start_task = asyncio.create_task(self._start_bg(initial_card))

    async def _start_bg(self, initial_card: dict) -> None:
        try:
            await self._publish(allow_send=True, initial_card=initial_card)
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.warning("Could not publish Lark progress card", exc_info=True)
        async with self._lock:
            if self._message_id and not self._finished:
                if self._heartbeat_task is None:
                    self._heartbeat_task = asyncio.create_task(self._heartbeat())
                if self._dirty:
                    self._schedule_flush()

    async def thinking(self):
        """在步骤流中记录一次思考状态行（同一思考阶段内去重，不展示思考正文）。"""
        if self._finished or self._thinking_shown:
            return
        async with self._lock:
            if self._finished or self._thinking_shown:
                return
            self._thinking_seq += 1
            key = f"_thinking:{self._thinking_seq}"
            self._timeline.append(("thinking", key))
            self._pending_rows.add(key)
            self._thinking_shown = True
            self._dirty = True
            self._schedule_flush()

    async def tool_event(self, event: ToolEvent):
        if not isinstance(event, ToolEvent) or event.state not in {"start", "done", "error", "cancelled"}:
            return
        async with self._lock:
            if self._finished:
                return
            now = time.monotonic()
            key = event.tool_call_id
            if not key:
                # Missing IDs cannot be safely paired, even when names happen to match.
                self._anonymous += 1
                key = f"anonymous:{self._anonymous}"
            is_note = event.tool_name == "progress_note"
            if is_note and event.state != "done":
                return  # 进展汇报只在完成时上屏一次，行内容就是那句话
            call = self._calls.get(key)
            if event.state == "start":
                self._thinking_shown = False
                if call is None:
                    self._calls[key] = _Call(
                        _safe(event.tool_name, limit=80), _safe(event.args_summary),
                        _safe(event.intent), now,
                    )
                    self._timeline.append(("call", key))
                    self._pending_rows.add(key)
            else:
                if call is None:
                    self._thinking_shown = False
                    call = _Call(_safe(event.tool_name, limit=80), _safe(event.args_summary),
                                 _safe(event.result_preview) if is_note else _safe(event.intent), now)
                    self._calls[key] = call
                    self._timeline.append(("call", key))
                    self._pending_rows.add(key)
                # Late duplicate start/done cannot resurrect or change a terminal call.
                if call.state == "running":
                    call.state = event.state
                    call.ended = now
                    call.result = _safe(event.result_preview, result=True)
                self._pending_updates.add(key)
                if (
                    event.state == "done" and event.tool_name in _PLAN_TOOLS and self.session_id
                    and not re.match(
                        r"\s*(?:plan_(?:write|read|update)\s*)?(?:失败|failed\b|error\b)",
                        event.result_preview or "", re.I,
                    )
                ):
                    await self._refresh_plan()
            self._dirty = True
            self._schedule_flush()

    def _schedule_flush(self):
        """确保有且仅有一个后台刷新任务在跑（调用方须持锁）。"""
        if self._flush_task is None or self._flush_task.done():
            self._flush_task = asyncio.create_task(self._flush_loop())

    async def _flush_loop(self):
        """把内存里的最新状态刷到卡片，直到没有新的脏数据。

        网络 IO 在锁外执行：Agent 主循环可以继续处理事件，只是标记脏数据。
        """
        while True:
            async with self._lock:
                if self._message_id is None:
                    return
                if not self._dirty:
                    self._dirty = False
                    return
                self._dirty = False
                rows, updates = self._pending_rows, set(self._pending_updates)
                self._pending_rows, self._pending_updates = set(), set()
            try:
                await self._apply(rows, updates)
            except asyncio.CancelledError:
                # 取消时这批可能没写完：放回队列，由 finish 触发的下一次刷新补上。
                async with self._lock:
                    self._pending_rows |= rows
                    self._pending_updates |= updates
                    self._dirty = True
                raise
            except Exception:
                # Progress is best-effort and must never abort the answer stream.
                # 局部更新意外出错后卡片可能与内存不一致：关掉局部通道，改用整卡 patch 兜底。
                # 整卡用的是内存里的完整状态，不依赖这批增量，所以不会丢步骤。
                logger.warning("Could not publish Lark progress card", exc_info=True)
                async with self._lock:
                    self._live = False
                try:
                    await _edit_interactive_card(self._message_id, self._card())
                except Exception:
                    # 兜底也失败（如断网）：安静停止，后续事件或 finish 会再触发刷新。
                    logger.warning("Could not repaint Lark progress card", exc_info=True)

    async def finish(self, state: str = "done", *, answer_ready: bool = False):
        # Freeze state under lock before cancelling the task. Never await it under lock:
        # the task could itself be waiting to acquire that same lock.
        async with self._lock:
            if not self._finished:
                self._answer_ready = answer_ready
                self._finished = True
                self._state = state if state in {"done", "error", "cancelled", "interrupted"} else "error"
                self._ended = time.monotonic()
                terminal = "interrupted" if self._state == "done" else self._state
                for key, call in self._calls.items():
                    if call.state == "running":
                        call.state, call.ended = terminal, self._ended
                        self._pending_updates.add(key)
            start_task = self._start_task
            task = self._heartbeat_task
            if task:
                task.cancel()
            # 终态必须上屏：标记脏数据并确保刷新任务在跑，然后等它把终态写出去。
            self._dirty = True
            if start_task is None or start_task.done():
                self._schedule_flush()
        if start_task is not None and not start_task.done():
            try:
                await start_task
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.warning("Could not finish Lark progress start", exc_info=True)
            async with self._lock:
                if self._message_id:
                    self._dirty = True
                    self._schedule_flush()
        if task:
            try:
                await task
            except asyncio.CancelledError:
                pass
            except Exception:
                logger.warning("Could not join Lark progress heartbeat", exc_info=True)
        # 等到终态真正写出去：刷新任务可能在中途被新的脏数据续上，所以要循环等到没有脏数据。
        for _ in range(50):
            async with self._lock:
                flush = self._flush_task
                pending = self._dirty or bool(self._pending_rows) or bool(self._pending_updates)
            if flush is None:
                break
            try:
                await flush
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.warning("Could not flush Lark progress card", exc_info=True)
            if not pending:
                break
        async with self._lock:
            self._start_task = None
            self._heartbeat_task = None
            self._flush_task = None
            live = self._live
        # 局部元素更新改不了卡片 header 的标题栏颜色；终态用一次整卡定稿同步颜色
        # （同时把 footer/所有行刷成最终态）。已降级为普通整卡 patch 时无需再画。
        if live and self._message_id:
            try:
                await self._entity.replace_all(self._card())
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.warning("Could not finalize Lark progress card", exc_info=True)

    async def _heartbeat(self):
        try:
            while True:
                async with self._lock:
                    live = self._live
                interval = _SPINNER_INTERVAL_SECONDS if live else _HEARTBEAT_SECONDS
                await asyncio.sleep(interval)
                async with self._lock:
                    if self._finished or not self._message_id:
                        return
                    self._dirty = True
                    self._schedule_flush()
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("Lark progress heartbeat failed")

    async def _refresh_plan(self):
        # No default plan, no loading an earlier turn at start, no model calls.
        try:
            plan = await asyncio.to_thread(_load_plan, _session_plan_path(self.session_id))
            steps = plan.get("steps", []) if isinstance(plan, dict) else []
            self._plan = [
                {"desc": _safe(s.get("desc", "")), "status": _safe(s.get("status", "pending"), limit=40)}
                for s in steps if isinstance(s, dict)
            ]
        except Exception:
            logger.warning("Could not load session-local progress plan", exc_info=True)

    async def _publish(self, *, allow_send: bool = False, initial_card: dict | None = None):
        """首次发送（start 调用）。之后的状态变化走后台刷新 _flush_loop。"""
        if self._message_id is None and allow_send:
            try:
                await self._send_initial(initial_card=initial_card)
            except asyncio.CancelledError:
                raise
            except Exception:
                # Progress is best-effort and must never abort the answer stream.
                logger.warning("Could not publish Lark progress card", exc_info=True)

    async def _send_initial(self, initial_card: dict | None = None):
        """首次发送：优先建 CardKit 实体（之后可逐条追加），失败回退普通卡片。"""
        card = initial_card if initial_card is not None else self._card()
        task = asyncio.create_task(self._entity.create(card, self.chat_id, self.reply_to_msg_id))
        try:
            self._message_id = await asyncio.shield(task)
        except asyncio.CancelledError:
            # Preserve an acknowledged send before handler cancellation
            # calls finish; the SDK request can outlive its awaiting task.
            try:
                self._message_id = await task
            except Exception:
                logger.warning("Cancelled progress send failed", exc_info=True)
            raise
        except Exception:
            self._message_id = None
        if self._message_id:
            self._live = True
            return
        if getattr(self._entity, "send_unknown", False):
            # 发送结果未知：消息可能已经发出，补发会让用户看到两张执行卡片。
            # 宁可这一轮没有进度卡片，也不重复发送。
            logger.warning("Lark progress card send outcome unknown; not resending")
            return
        # CardKit 不可用（未开权限 / 客户端不支持）：普通卡片 + 整卡 patch。
        task = asyncio.create_task(_send_interactive_card(
            self.chat_id, card, self.reply_to_msg_id,
        ))
        try:
            self._message_id = await asyncio.shield(task)
        except asyncio.CancelledError:
            # Preserve an acknowledged send before handler cancellation
            # calls finish; the SDK request can outlive its awaiting task.
            try:
                self._message_id = await task
            except Exception:
                logger.warning("Cancelled progress send failed", exc_info=True)
            raise

    async def _apply(self, rows: set[str], updates: set[str]) -> None:
        """把一批变化写到卡片（不持锁：网络 IO 不能阻塞 Agent 主循环）。

        rows 是尚未上屏的调用 key（按发生顺序追加），updates 是状态变化、需要改写的行。
        局部通道可用时只发增量；任何一步失败都回退到整卡 patch，保证卡片与内存一致。
        """
        if self._live:
            if await self._apply_delta(rows, updates):
                return
            # 局部更新失败：降级为整卡 patch，后续不再尝试局部通道。
            self._live = False
        await _edit_interactive_card(self._message_id, self._card())

    async def _apply_delta(self, rows: set[str], updates: set[str]) -> bool:
        """局部更新：追加新行 / 更新变化的行 + 刷新计数与状态。返回是否全部成功。"""
        ok = True
        if rows and self._rows_sent == 0:
            # 首个步骤上屏前移除「正在处理请求」占位行。
            ok = await self._entity.delete("placeholder") and ok
        # 同一批待追加的行合并成一次请求：慢网络下每个请求可达数秒，逐行发送会严重滞后。
        batch = []
        for kind, key in self._timeline:
            if key not in rows or key in self._row_ids:
                continue
            if self._rows_sent + len(batch) >= _MAX_STEP_ROWS:
                break
            row_id = f"{_STEP_ID_PREFIX}{self._rows_sent + len(batch)}"
            self._row_ids[key] = row_id
            if kind == "thinking":
                batch.append(_thinking_row(row_id))
            else:
                batch.append(_step_row(self._calls[key], row_id))
        if batch:
            self._rows_sent += len(batch)
            # 到达上限时补一行溢出提示：局部模式下整卡的「另有 N 个步骤」不会渲染，
            # 不补的话卡片停在 80 行、计数却继续涨，用户看不出还有没显示的步骤。
            if len(self._timeline) > _MAX_STEP_ROWS and not self._overflow_sent:
                batch.append({"tag": "markdown", "element_id": _OVERFLOW_ID, "content": _markdown(self._overflow_text())})
                self._overflow_sent = True
            chunk: list[dict] = []
            chunk_bytes = 2
            for item in batch:
                item_bytes = _json_utf8_bytes(item) + 1
                if chunk and chunk_bytes + item_bytes > _BATCH_BYTE_BUDGET:
                    ok = await self._entity.append(chunk, "steps") and ok
                    chunk = [item]
                    chunk_bytes = 2 + item_bytes
                else:
                    chunk.append(item)
                    chunk_bytes += item_bytes
            if chunk:
                ok = await self._entity.append(chunk, "steps") and ok
        if self._overflow_sent:
            # 溢出数字随新调用增长，每次刷新同步一次。
            ok = await self._entity.patch(_OVERFLOW_ID, {"content": _markdown(self._overflow_text())}) and ok
        for key in list(self._calls):
            # 刚追加的行已按当前状态渲染，无需再改写一次。
            if key in updates and key in self._row_ids and key not in rows:
                ok = await self._entity.patch(self._row_ids[key], _step_patch(self._calls[key])) and ok
        # 头部状态（含旋转帧/耗时）每次刷新都更新（高频心跳靠它转帧）。
        ok = await self._entity.patch("head", {"content": self._head_text()}) and ok
        # 底部状态行只在有工具事件/终态变化时刷新：纯心跳（rows/updates 为空）不刷，
        # 避免 0.5s 转帧心跳多一倍请求；终态另有整卡定稿兜底。
        if rows or updates:
            ok = await self._entity.patch("footer", {"content": self._footer_content()}) and ok
        return ok

    def _footer_color(self, failed: bool = False, incomplete: bool = False) -> str:
        if self._state == "done":
            return "orange" if failed or incomplete else "green"
        return {"running": "blue", "error": "red", "cancelled": "grey",
                "interrupted": "orange"}.get(self._state, "grey")

    def _footer_content(self) -> str:
        """底部状态行内容（带颜色包裹），供局部 patch；初始卡片与增量更新共用。"""
        elapsed = max(0, int((self._ended if self._ended is not None else time.monotonic())
                            - (self._started if self._started is not None else 0)))
        failed = any(c.state not in {"running", "done"} for c in self._calls.values())
        incomplete = any(s["status"] != "done" for s in self._plan)
        if self._state == "done":
            label = "⚠ 本轮执行已结束" if failed or incomplete else "✓ 本轮执行已完成"
        else:
            label = {"running": "◉ 执行中", "error": "✗ 本轮执行失败",
                     "cancelled": "■ 本轮已取消", "interrupted": "⚠ 本轮已中断"}.get(self._state, "执行已结束")
        color = self._footer_color(failed, incomplete)
        footer = f"**{label}** · 总耗时 {_duration(elapsed)}"
        if self._plan:
            footer += f" · 步骤 {sum(s['status'] == 'done' for s in self._plan)}/{len(self._plan)}"
        if self._finished and self._answer_ready:
            footer += " · 详见回复消息"
        elif self._finished and self._state == "done":
            footer += " · 未生成有效总结"
        return f"<font color='{color}'>{footer}</font>"

    def _overflow_text(self) -> str:
        return f"另有 {len(self._timeline) - _MAX_STEP_ROWS} 个步骤未逐条展示"

    def _running_suffix(self) -> str:
        running = sum(1 for c in self._calls.values() if c.state == "running")
        return f" · {running} 个并行进行中" if running > 1 else ""

    def _head_text(self) -> str:
        # 总调用数只在下方「执行过程 · 共 N 项操作」里出现，避免头部和折叠面板重复计数。
        return self._status_text()

    def _status_text(self) -> str:
        elapsed = max(0, int((self._ended if self._ended is not None else time.monotonic())
                            - (self._started if self._started is not None else 0)))
        if self._finished:
            label = {"done": "✓ 执行完成", "error": "✗ 执行失败", "cancelled": "■ 已取消",
                     "interrupted": "⚠ 已中断"}.get(self._state, "执行已结束")
            color = {"done": "green", "error": "red", "cancelled": "grey", "interrupted": "orange"}.get(self._state, "grey")
            text = f"**<font color='{color}'>{_markdown(label)}</font>** · {_duration(elapsed)}"
            if self._answer_ready:
                text += " · 详见回复消息"
            elif self._state == "done":
                text += " · 未生成有效总结"
            return text
        mark = _spinner_mark(time.monotonic())
        return (
            f"**<font color='blue'>{_markdown(mark + ' 执行中')}</font>** · "
            f"{_duration(elapsed)}{self._running_suffix()}"
        )

    def _call_element(self, call: _Call, now: float) -> dict:
        elapsed = max(0, (call.ended if call.ended is not None else now) - call.started)
        tool_text = format_tool_trace(
            call.name, call.args, call.intent, state=call.state,
            result_preview=call.result, duration_ms=int(elapsed * 1000),
        )
        rows = _build_tool_elements(tool_text)
        return _tool_post_rows_to_card_elements(rows, decode_literals=True)[0]

    def _card(self) -> dict:
        now = self._ended if self._ended is not None else time.monotonic()
        calls = list(self._calls.values())
        success = sorted((c for c in calls if c.state == "done"), key=lambda c: c.ended or 0)
        failed = sorted((c for c in calls if c.state not in {"running", "done"}), key=lambda c: c.ended or 0)
        elements = [
            {"tag": "markdown", "element_id": "head", "content": self._head_text()},
        ]
        # 步骤面板：默认展开，逐条追加。超过上限的旧步骤不再上屏，明细仍在下方折叠区。
        # 骨架位置固定（head / steps），CardKit 按 element_id 追加，不依赖下标。
        placeholder = "" if (calls or self._timeline) else ("正在处理请求" if not self._finished else "没有工具调用")
        placeholder_row = {"tag": "markdown", "element_id": "placeholder", "content": _markdown(placeholder)}
        visible_timeline = self._timeline[:_MAX_STEP_ROWS]
        step_rows = [
            _thinking_row(self._row_ids.get(k, ""))
            if kind == "thinking"
            else _step_row(self._calls[k], self._row_ids.get(k, ""))
            for kind, k in visible_timeline
        ]
        if len(self._timeline) > _MAX_STEP_ROWS:
            step_rows.append({"tag": "markdown", "element_id": _OVERFLOW_ID, "content": _markdown(self._overflow_text())})
        steps_panel = {
            "tag": "collapsible_panel", "element_id": "steps", "expanded": True,
            # 右侧箭头让折叠条可点可辨：收起朝右，展开旋转 90° 朝下。
            "header": {
                "title": {"tag": "plain_text", "content": "执行步骤"},
                "icon": {"tag": "standard_icon", "token": "right_outlined", "color": "grey"},
                "icon_position": "right", "icon_expanded_angle": 90, "width": "fill",
            },
            "elements": ([placeholder_row] if placeholder else []) + step_rows,
        }
        elements.append(steps_panel)
        if self._plan:
            counts = Counter(s["status"] for s in self._plan)
            summary = f"计划完成 {counts['done']}/{len(self._plan)} · " + " / ".join(
                f"{status} {count}" for status, count in counts.items() if status != "done"
            )
            plan_elements = []
            # Only actual in_progress can be called the current step. Pending is not current.
            current = [s for s in self._plan if s["status"] == "in_progress"]
            for step in current[:8]:
                plan_elements.append(_text(f"当前步骤：{step['desc']}"))
            if len(current) > 8:
                plan_elements.append(_text(f"另有 {len(current) - 8} 个 in_progress 步骤省略"))
            for step in self._plan[:_PLAN_LIMIT]:
                status = step['status']
                mark = {"done": "✓", "pending": "○", "in_progress": "◉", "failed": "✗", "skipped": "↷"}.get(status, "○")
                label = {"pending": "待执行", "in_progress": "执行中", "failed": "失败", "skipped": "已跳过"}.get(status, status)
                line = f"{mark} {step['desc']}" if status == "done" else f"{mark} {label} · {step['desc']}"
                row = _text(line)
                row_color = {"done": "green", "failed": "red", "in_progress": "blue"}.get(status, "grey")
                row["content"] = f"<font color='{row_color}'>" + row["content"] + "</font>"
                plan_elements.append(row)
            if len(self._plan) > _PLAN_LIMIT:
                plan_elements.append(_text(f"省略 {len(self._plan) - _PLAN_LIMIT} 个计划步骤"))
            plan_done = counts['done'] == len(self._plan)
            plan_title = f"✓ 全部完成 {counts['done']}/{len(self._plan)}" if plan_done else summary
            elements.append({
                "tag": "column_set", "columns": [{
                    "tag": "column", "width": "weighted", "weight": 1,
                    "background_style": "grey-50", "padding": "12px",
                    "elements": [
                        {"tag": "markdown", "content": "**执行步骤** · <font color='"
                         + ("green" if plan_done else "grey") + "'>" + _markdown(plan_title) + "</font>"},
                        {"tag": "hr"}, *plan_elements,
                    ],
                }],
            })
        # 运行中的调用已由步骤列表里的蓝色 ◉ 行标出，不再单独放「进行中」面板（避免重复）。
        if failed:
            # Failures are separate and immediately visible, not hidden in success panels.
            elements.append(_text(f"❌ 失败 / 中断 / 取消：{len(failed)}"))
            elements.extend(self._call_element(c, now) for c in failed[-8:])
            if len(failed) > 8:
                elements.append(_text(f"省略 {len(failed) - 8} 个失败 / 中断 / 取消项"))
        details_panel = None
        if success:
            children = [self._call_element(c, now) for c in success[-30:]]
            if len(success) > 30:
                children.append(_text(f"省略 {len(success) - 30} 个成功项"))
            title = f"执行过程 · 共 {len(calls)} 项操作" if self._finished else f"已完成操作 · {len(success)} 项"
            details_panel = _panel(title, children)
            elements.append(details_panel)
        # Execution completion is not proof that the user's whole plan succeeded.
        incomplete = any(s["status"] != "done" for s in self._plan)
        color = self._footer_color(failed, incomplete)
        elements.extend([
            {"tag": "hr"},
            {"tag": "markdown", "element_id": "footer", "content": self._footer_content()},
        ])
        card = {
            "schema": "2.0", "config": {"width_mode": "default", "update_multi": True},
            "header": {
                "title": {"tag": "plain_text", "content": "执行进度"},
                "template": color,
            },
            "body": {"elements": elements},
        }
        self._enforce_card_budget(
            card, steps_panel, visible_timeline, details_panel, len(success),
        )
        return card

    def _enforce_card_budget(
        self,
        card: dict,
        steps_panel: dict,
        visible_timeline: list[tuple[str, str]],
        details_panel: dict | None,
        total_success: int,
    ) -> None:
        """硬性整卡 UTF-8 字节预算（<= 29.5KB，安全低于飞书 30KB 限制），优先保留最新步骤详情。"""
        total_bytes = _json_utf8_bytes(card)
        if total_bytes <= _CARD_BYTE_BUDGET:
            return
        step_elems = steps_panel["elements"]
        keep_full_tail = min(len(visible_timeline), _MIN_NEWEST_STEPS)
        downgrade_end = max(0, len(visible_timeline) - keep_full_tail)
        # 1) 优先保留最新步骤完整双行，把最旧的步骤逐条降级为单行紧凑摘要。
        for idx in range(downgrade_end):
            if total_bytes <= _CARD_BYTE_BUDGET:
                return
            kind, key = visible_timeline[idx]
            if kind != "call" or idx >= len(step_elems):
                continue
            compact = _compact_step_row(self._calls[key], self._row_ids.get(key, ""))
            saved = _json_utf8_bytes(step_elems[idx]) - _json_utf8_bytes(compact)
            if saved > 0:
                step_elems[idx] = compact
                total_bytes -= saved
        # 2) 若仍超预算，把最旧的步骤折叠进溢出提示，至少保留最新 _MIN_NEWEST_STEPS 条。
        if total_bytes > _CARD_BYTE_BUDGET and visible_timeline:
            base_hidden = max(0, len(self._timeline) - _MAX_STEP_ROWS)
            kept = step_elems[:len(visible_timeline)]
            folded = 0
            while len(kept) > keep_full_tail and total_bytes > _CARD_BYTE_BUDGET:
                removed = kept.pop(0)
                folded += 1
                total_bytes -= _json_utf8_bytes(removed) + 1
                if folded == 1 and base_hidden == 0:
                    overflow_row = {
                        "tag": "markdown", "element_id": _OVERFLOW_ID,
                        "content": _markdown(f"另有 {folded} 个较早步骤未逐条展示"),
                    }
                    total_bytes += _json_utf8_bytes(overflow_row) + 1
            if folded:
                overflow_row = {
                    "tag": "markdown", "element_id": _OVERFLOW_ID,
                    "content": _markdown(f"另有 {base_hidden + folded} 个较早步骤未逐条展示"),
                }
                steps_panel["elements"] = kept + [overflow_row]
                total_bytes = _json_utf8_bytes(card)
        # 3) 若仍超预算，先从底部折叠区「执行过程」的最旧成功项开始裁剪（保留展开的最新步骤）。
        if total_bytes > _CARD_BYTE_BUDGET and details_panel is not None:
            detail_elems = details_panel["elements"]
            kept_details = [e for e in detail_elems if not e.get("content", "").startswith("省略 ")]
            while len(kept_details) > 1 and _json_utf8_bytes(card) > _CARD_BYTE_BUDGET:
                kept_details.pop(0)
                omitted = total_success - len(kept_details)
                details_panel["elements"] = kept_details + ([_text(f"省略 {omitted} 个成功项")] if omitted > 0 else [])
            total_bytes = _json_utf8_bytes(card)
        # 4) 极端兜底（如 plan + hostile 转义仍超预算）：继续折叠较早步骤至至少保留最新 1 条。
        if total_bytes > _CARD_BYTE_BUDGET and len(steps_panel["elements"]) > 2:
            base_hidden = max(0, len(self._timeline) - _MAX_STEP_ROWS)
            kept = [e for e in steps_panel["elements"] if e.get("element_id") != _OVERFLOW_ID]
            already_folded = len(visible_timeline) - len(kept)
            while len(kept) > 1 and _json_utf8_bytes(card) > _CARD_BYTE_BUDGET:
                kept.pop(0)
                already_folded += 1
                overflow_row = {
                    "tag": "markdown", "element_id": _OVERFLOW_ID,
                    "content": _markdown(f"另有 {base_hidden + already_folded} 个较早步骤未逐条展示"),
                }
                steps_panel["elements"] = kept + [overflow_row]
