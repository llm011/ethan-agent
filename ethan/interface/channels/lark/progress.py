"""Deterministic, session-local Lark progress cards (never displays reasoning)."""
from __future__ import annotations

import asyncio
import html
import logging
import re
import time
from collections import Counter
from dataclasses import dataclass

from ethan.interface.channels.lark.send import _edit_interactive_card, _send_interactive_card
from ethan.interface.channels.lark.tool_trace import sanitize_args_summary, sanitize_result_preview
from ethan.providers.base import ToolEvent
from ethan.tools.builtin.plan import _load_plan, _session_plan_path

logger = logging.getLogger(__name__)
_HEARTBEAT_SECONDS = 10
_TEXT_LIMIT = 360
_PLAN_LIMIT = 30
_PLAN_TOOLS = {"plan_write", "plan_read", "plan_update"}
_LABELS = {
    "running": "进行中", "done": "已完成", "error": "失败",
    "cancelled": "已取消", "interrupted": "已中断",
}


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
        self._heartbeat_task: asyncio.Task | None = None
        self._calls: dict[str, _Call] = {}
        self._anonymous = 0
        self._plan: list[dict] = []
        self._answer_ready = False

    async def start(self):
        async with self._lock:
            if self._started is not None or self._finished:
                return
            self._started = time.monotonic()
            # Send immediately, before any tools or plan disk IO.
            await self._publish(allow_send=True)
            if self._message_id:
                self._heartbeat_task = asyncio.create_task(self._heartbeat())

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
            call = self._calls.get(key)
            if event.state == "start":
                if call is None:
                    self._calls[key] = _Call(
                        _safe(event.tool_name, limit=80), _safe(event.args_summary),
                        _safe(event.intent), now,
                    )
            else:
                if call is None:
                    call = _Call(_safe(event.tool_name, limit=80), _safe(event.args_summary),
                                 _safe(event.intent), now)
                    self._calls[key] = call
                # Late duplicate start/done cannot resurrect or change a terminal call.
                if call.state == "running":
                    call.state = event.state
                    call.ended = now
                    call.result = _safe(event.result_preview, result=True)
                if (
                    event.state == "done" and event.tool_name in _PLAN_TOOLS and self.session_id
                    and not re.match(
                        r"\s*(?:plan_(?:write|read|update)\s*)?(?:失败|failed\b|error\b)",
                        event.result_preview or "", re.I,
                    )
                ):
                    await self._refresh_plan()
            # Heartbeats never create/retry messages. A failed initial send remains disabled.
            await self._publish()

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
                for call in self._calls.values():
                    if call.state == "running":
                        call.state, call.ended = terminal, self._ended
            task = self._heartbeat_task
            if task:
                task.cancel()
        if task:
            try:
                await task
            except asyncio.CancelledError:
                pass
            except Exception:
                logger.warning("Could not join Lark progress heartbeat", exc_info=True)
        async with self._lock:
            self._heartbeat_task = None
            await self._publish()

    async def _heartbeat(self):
        try:
            while True:
                await asyncio.sleep(_HEARTBEAT_SECONDS)
                async with self._lock:
                    if self._finished or not self._message_id:
                        return
                    await self._publish()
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

    async def _publish(self, *, allow_send: bool = False):
        try:
            card = self._card()
            if self._message_id:
                await _edit_interactive_card(self._message_id, card)
            elif allow_send:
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
        except Exception:
            # Progress is best-effort and must never abort the answer stream.
            logger.warning("Could not publish Lark progress card", exc_info=True)

    def _call_element(self, call: _Call, now: float) -> dict:
        # Keep the original compact tool trace inside the new outer layout.
        display = {
            "shell": "💻 terminal", "web_fetch": "🌐 web_fetch",
            "web_search": "🔍 web_search", "knowledge_search": "🧠 knowledge_search",
            "rg_search": "🔍 search", "fd_find": "🔍 find",
            "file_read": "📖 read_file", "file_write": "✏️ write_file",
            "file_list": "📁 list_files", "skill_read": "📖 skill_read",
            "skill_list": "📋 skill_list", "memory_write": "🧠 memory_write",
        }.get(call.name, f"🔧 {call.name}")
        title = f"**{_markdown(display, limit=100)}**"
        if call.intent:
            title += " · " + _markdown(call.intent.replace("\n", " "), limit=250)
        if call.args:
            brief = call.args.replace("\n", " ")
            brief = brief if len(brief) <= 60 else brief[:60] + "…"
            title += " (" + _markdown(brief) + ")" if call.intent else " · " + _markdown(brief)
        elapsed = max(0, (call.ended if call.ended is not None else now) - call.started)
        duration = f"{int(elapsed * 1000)}ms" if elapsed < 1 else f"{elapsed:.1f}s"
        mark = {"running": "◉", "done": "✓", "error": "✗", "cancelled": "■", "interrupted": "⚠"}[call.state]
        status = "" if call.state in {"done", "error"} else f" {_LABELS[call.state]}"
        result = f"{mark}{status} {duration}"
        if call.result:
            preview = call.result.replace("\n", " ⏎ ")
            limit = 80 if call.state == "done" else 200
            result += " · " + _markdown(preview[:limit], limit=250)
        return {"tag": "markdown", "content": title + "  \n" + result}

    def _card(self) -> dict:
        now = self._ended if self._ended is not None else time.monotonic()
        elapsed = max(0, int(now - (self._started if self._started is not None else now)))
        calls = list(self._calls.values())
        running = [c for c in calls if c.state == "running"]
        success = sorted((c for c in calls if c.state == "done"), key=lambda c: c.ended or 0)
        failed = sorted((c for c in calls if c.state not in {"running", "done"}), key=lambda c: c.ended or 0)
        elements = []
        if not calls:
            elements.append(_text("正在处理请求" if not self._finished else "没有工具调用"))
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
        if running:
            first = running[0]
            summary = first.intent or first.name
            running_elapsed = max(0, int(now - first.started))
            title = f"进行中 {len(running)} · {summary} · {running_elapsed}s"
            if len(running) > 1:
                title += f" · 另外 {len(running) - 1} 并行"
            children = [self._call_element(c, now) for c in running[:8]]
            if len(running) > 8:
                children.append(_text(f"省略 {len(running) - 8} 个运行项"))
            elements.append(_panel(title, children))
        if failed:
            # Failures are separate and immediately visible, not hidden in success panels.
            elements.append(_text(f"❌ 失败 / 中断 / 取消：{len(failed)}"))
            elements.extend(self._call_element(c, now) for c in failed[-8:])
            if len(failed) > 8:
                elements.append(_text(f"省略 {len(failed) - 8} 个失败 / 中断 / 取消项"))
        if success:
            children = [self._call_element(c, now) for c in success[-30:]]
            if len(success) > 30:
                children.append(_text(f"省略 {len(success) - 30} 个成功项"))
            title = f"执行过程 · 共 {len(calls)} 项操作" if self._finished else f"已完成操作 · {len(success)} 项"
            elements.append(_panel(title, children))
        # Execution completion is not proof that the user's whole plan succeeded.
        incomplete = any(s["status"] != "done" for s in self._plan)
        if self._state == "done":
            color = "orange" if failed or incomplete else "green"
            label = "⚠ 本轮执行已结束" if failed or incomplete else "✓ 本轮执行已完成"
        else:
            color = {"running": "blue", "error": "red"}.get(self._state, "grey")
            label = {"running": "◉ 执行中", "error": "✗ 本轮执行失败", "cancelled": "■ 本轮已取消",
                     "interrupted": "⚠ 本轮已中断"}.get(self._state, "执行已结束")
        footer = f"**{label}** · 总耗时 {_duration(elapsed)}"
        if self._plan:
            footer += f" · 步骤 {sum(s['status'] == 'done' for s in self._plan)}/{len(self._plan)}"
        if self._finished and self._answer_ready:
            footer += " · 详见回复卡片"
        elif self._finished and self._state == "done":
            footer += " · 未生成有效总结"
        elements.extend([{"tag": "hr"}, {"tag": "markdown", "content": f"<font color='{color}'>" + footer + "</font>"}])
        # Fixed display budgets yield <100 elements including nested panel headers,
        # and <100KB serialized JSON even with escaped command text.
        return {
            "schema": "2.0", "config": {"width_mode": "default", "update_multi": True},
            "header": {
                "title": {"tag": "plain_text", "content": "执行进度"},
                "template": color,
            },
            "body": {"elements": elements},
        }
