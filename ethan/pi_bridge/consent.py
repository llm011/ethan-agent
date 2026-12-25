"""Consent providers bridging Ethan's tool consent to Pi RPC or TUI prompts."""
from __future__ import annotations

import asyncio
import uuid
from typing import Any, Awaitable, Callable

from ethan.core.consent import ConsentEvent, ConsentProvider


class RpcConsentProvider(ConsentProvider):
    """Streamed consent via Pi `extension_ui_request` (`method: "confirm"`).

    Orca's `uPe` dialog handler parses `confirm` (id, title, message) and replies
    with `{"type": "extension_ui_response", "id": ..., "confirmed": bool}`.
    """

    streamed = True

    def __init__(self, session_id: str = "", send_fn: Callable[[dict[str, Any]], Awaitable[None]] | None = None) -> None:
        self.session_id = session_id
        self._send_fn = send_fn
        self._pending: dict[str, asyncio.Future] = {}

    def create(self, description: str, tool: str = "", detail: str = "", always: bool = False):
        req_id = str(uuid.uuid4())
        fut: asyncio.Future = asyncio.get_running_loop().create_future()
        self._pending[req_id] = fut
        msg = description or f"Allow tool {tool}?"
        if detail and detail not in msg:
            msg = f"{msg}\n\n{detail}"
        event = ConsentEvent(request_id=req_id, description=description, tool=tool, detail=detail, always=always)
        self._last_wire_request: dict[str, Any] = {
            "type": "extension_ui_request",
            "id": req_id,
            "method": "confirm",
            "title": f"Allow {tool or 'tool'}?",
            "message": msg[:8000],
        }
        return event, fut

    def wire_request_for(self, req_id: str) -> dict[str, Any] | None:
        w = getattr(self, "_last_wire_request", None)
        return w if isinstance(w, dict) and w.get("id") == req_id else None

    def resolve(self, req_id: str, result: Any) -> None:
        fut = self._pending.get(req_id)
        if fut is not None and not fut.done():
            fut.set_result(result)

    def expire(self, req_id: str) -> None:
        self._pending.pop(req_id, None)

    async def handle_stream_event(self, event: ConsentEvent) -> None:
        wire = self.wire_request_for(event.request_id)
        if wire is not None and self._send_fn is not None:
            await self._send_fn(wire)


class StdinConsentProvider(ConsentProvider):
    """Interactive y/N prompt for TUI terminal mode.

    Prompts are written to stdout (normal terminal I/O), read from /dev/tty when
    available so tool execution doesn't fight a readline prompt buffer.
    """

    streamed = False

    def __init__(self, session_id: str = "") -> None:
        self.session_id = session_id

    async def request(self, description: str, tool: str = "", detail: str = "", always: bool = False) -> bool:
        loop = asyncio.get_running_loop()
        return await loop.run_in_executor(None, self._ask, description, tool, detail)

    def _ask(self, description: str, tool: str, detail: str) -> bool:
        try:
            tty = open("/dev/tty", "r+")
        except OSError:
            return False
        try:
            tty.write(f"\n[授权请求] {tool}: {description}\n")
            if detail:
                tty.write(f"  {detail}\n")
            tty.write("允许执行？(y/N): ")
            tty.flush()
            line = tty.readline()
            if not line:
                return False
            return line.strip().lower() in ("y", "yes")
        finally:
            tty.close()

