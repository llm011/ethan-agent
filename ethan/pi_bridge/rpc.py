"""Pi `--mode rpc` JSON-lines protocol server over stdin/stdout.

Protocol rules verified against Pi's `rpc-mode.js` / `rpc-types.d.ts` and Orca's
decoder in `packed-backend-lazy-agents-Bu-0lVL_.js` (`Y8`/`K8`, `iPe`, `pNe`, `SZ`,
`IMe`, `EZ`, `tx`/`ex`, `dPe`):

- stdin: one JSON object per line (command with optional `id`, or `extension_ui_response`)
- responses: `{"type": "response", "id": <echo>, "command": <type>, "success": true, "data": ...}`
  - `command` MUST match the request command name, `id` MUST echo the request id
    (Orca's `K8` rejects mismatched `command` and hangs forever on missing reply).
- events streamed on stdout:
  - `agent_start`, `turn_start`
  - `message_start` / `message_update` (with `assistantMessageEvent.type` of
    `text_delta` / `thinking_delta` and `delta`) / `message_end`
    (with `message: {role, content: [...], provider, model, stopReason, timestamp}`)
  - `tool_execution_start` / `tool_execution_end` (with `toolCallId`, `toolName`, `args`/`result`, `isError`)
  - `turn_end`, `agent_end`, `agent_settled`
  - Orca finishes a turn on `agent_end` or `agent_settled` by polling `get_state`
    until `!isStreaming && !isCompacting && pendingMessageCount == 0`.
- `prompt` response is sent once the turn is accepted (`{"id": ..., "type": "response", "command": "prompt", "success": true}`),
  events follow on stdout asynchronously; `agent_settled` + idle `get_state` settles the turn.

stdout carries ONLY protocol frames. All logging goes to stderr; stdout of any
imported ethan code is redirected to stderr for safety (mirrors Pi's `takeOverStdout`).
"""
from __future__ import annotations

import asyncio
import json
import logging
import sys
import threading
from dataclasses import replace
from typing import Any

from ethan.pi_bridge.cli_args import PiCliOptions
from ethan.pi_bridge.consent import RpcConsentProvider
from ethan.pi_bridge.session import (
    PiBridgeSession,
    create_or_resume_session,
    find_available_models,
)

logger = logging.getLogger(__name__)


class StdoutGuard:
    """Replace `sys.stdout` with a stderr proxy so library `print()` never corrupts RPC."""

    def __init__(self) -> None:
        self._real_stdout = None

    def __enter__(self):
        self._real_stdout = sys.stdout
        sys.stdout = sys.stderr  # type: ignore[assignment]
        return self._real_stdout

    def __exit__(self, *exc):
        sys.stdout = self._real_stdout



class PiRpcServer:
    def __init__(self, opts: PiCliOptions) -> None:
        self.opts = opts
        self._session: PiBridgeSession | None = None
        self._out_lock = asyncio.Lock()
        self._real_stdout = sys.stdout
        self._write_buf: asyncio.Queue[str | None] | None = None
        self._writer_task: asyncio.Task | None = None
        self._prompt_task: asyncio.Task | None = None
        self._compact_task: asyncio.Task | None = None
        self._consent: RpcConsentProvider | None = None
        self._last_tool_results: list[dict[str, Any]] = []
        self._closed = False

    # ── output plumbing ────────────────────────────────────────────────

    async def _send(self, obj: dict[str, Any]) -> None:
        if self._closed:
            return
        line = json.dumps(obj, ensure_ascii=False, separators=(",", ":")) + "\n"
        if self._write_buf is not None:
            await self._write_buf.put(line)

    async def _writer_loop(self, out_stream) -> None:
        assert self._write_buf is not None
        while True:
            line = await self._write_buf.get()
            if line is None:
                break
            try:
                out_stream.write(line)
                if hasattr(out_stream, "flush"):
                    out_stream.flush()
            except Exception:
                logger.error("RPC stdout write failed", exc_info=True)
                break

    # ── lifecycle ──────────────────────────────────────────────────────

    async def serve(self, stdin=None, stdout=None) -> None:
        stdin = stdin if stdin is not None else sys.stdin
        out_stream = stdout if stdout is not None else self._real_stdout

        with StdoutGuard() as raw_out:
            out_stream = stdout if stdout is not None else raw_out
            self._write_buf = asyncio.Queue()
            self._writer_task = asyncio.create_task(self._writer_loop(out_stream))
            loop = asyncio.get_running_loop()
            reader_queue: asyncio.Queue[str | None] = asyncio.Queue()

            def _reader_thread() -> None:
                try:
                    while True:
                        line = stdin.readline()
                        if not line:
                            loop.call_soon_threadsafe(reader_queue.put_nowait, None)
                            break
                        loop.call_soon_threadsafe(reader_queue.put_nowait, line)
                except Exception:
                    loop.call_soon_threadsafe(reader_queue.put_nowait, None)

            # Start reading stdin immediately so early client commands buffer in reader_queue
            # even while first-time session/config initialization takes several seconds.
            threading.Thread(target=_reader_thread, daemon=True).start()
            try:
                # Session creation reads config / store (may copy default skills on first run):
                # run in a worker thread so the asyncio loop stays responsive and stdin keeps buffering.
                self._session = await create_or_resume_session(self.opts)
                self._consent = RpcConsentProvider(self._session.ethan_session_id, send_fn=self._send)

                while not self._closed:
                    line = await reader_queue.get()
                    if line is None:
                        break
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        cmd = json.loads(line)
                    except json.JSONDecodeError as e:
                        await self._send({"type": "response", "command": "parse", "success": False, "error": f"Failed to parse command: {e}"})
                        continue
                    if not isinstance(cmd, dict):
                        continue
                    if cmd.get("type") == "extension_ui_response":
                        self._handle_extension_response(cmd)
                        continue
                    asyncio.create_task(self._handle_command_safe(cmd))
            finally:
                self._closed = True
                if self._session is not None:
                    self._session.cancel()
                if self._write_buf is not None:
                    await self._write_buf.put(None)
                if self._writer_task is not None:
                    try:
                        await asyncio.wait_for(self._writer_task, timeout=2.0)
                    except Exception:
                        pass

    def _handle_extension_response(self, msg: dict[str, Any]) -> None:
        if self._consent is None:
            return
        rid = str(msg.get("id", ""))
        if "cancelled" in msg and msg.get("cancelled"):
            self._consent.resolve(rid, False)
        elif "confirmed" in msg:
            self._consent.resolve(rid, bool(msg.get("confirmed")))
        elif "value" in msg:
            val = msg.get("value")
            if isinstance(val, str):
                self._consent.resolve(rid, val.lower() in ("y", "yes", "true", "1"))
            else:
                self._consent.resolve(rid, bool(val))
        else:
            self._consent.resolve(rid, False)

    async def _handle_command_safe(self, cmd: dict[str, Any]) -> None:
        ctype = str(cmd.get("type", ""))
        cid = cmd.get("id")
        try:
            await self._handle_command(ctype, cid, cmd)
        except Exception as e:
            logger.exception("RPC command %s failed", ctype)
            resp: dict[str, Any] = {"type": "response", "command": ctype, "success": False, "error": str(e) or e.__class__.__name__}
            if cid is not None:
                resp["id"] = cid
            await self._send(resp)

    async def _ok(self, cid, ctype: str, data: Any = None, has_data: bool = False) -> None:
        resp: dict[str, Any] = {"type": "response", "command": ctype, "success": True}
        if cid is not None:
            resp["id"] = cid
        if has_data or data is not None:
            resp["data"] = data
        await self._send(resp)

    async def _err(self, cid, ctype: str, error: str) -> None:
        resp: dict[str, Any] = {"type": "response", "command": ctype, "success": False, "error": error}
        if cid is not None:
            resp["id"] = cid
        await self._send(resp)

    # ── command dispatch ───────────────────────────────────────────────

    async def _handle_command(self, ctype: str, cid, cmd: dict[str, Any]) -> None:
        sess = self._session
        assert sess is not None

        if ctype == "get_state":
            await self._ok(cid, ctype, sess.state_dict())
        elif ctype in ("prompt", "steer", "follow_up"):
            message = str(cmd.get("message", "") or "")
            images = cmd.get("images") if isinstance(cmd.get("images"), list) else []
            ethan_images = []
            for im in images:
                if isinstance(im, dict) and im.get("data"):
                    ethan_images.append({"data": im["data"], "media_type": im.get("mimeType", "image/png")})
            if not message.strip() and not ethan_images:
                await self._err(cid, ctype, "Prompt message is empty")
                return
            if sess.is_streaming:
                # Queue behavior: if Orca sends streamingBehavior followUp/steer, accept after current turn.
                behavior = cmd.get("streamingBehavior")
                if behavior in ("steer", "followUp") or ctype in ("steer", "follow_up"):
                    await self._ok(cid, ctype)
                    sess.follow_up_messages.append(message)

                    async def _after_current(queued: str = message):
                        try:
                            if self._consent is not None:
                                await sess.run_turn(queued, images=ethan_images, consent_provider=self._consent, emit=self._send)
                        finally:
                            if queued in sess.follow_up_messages:
                                sess.follow_up_messages.remove(queued)

                    self._prompt_task = asyncio.create_task(_after_current())
                    return
                await self._err(cid, ctype, "Agent is already processing")
                return

            # Acknowledge acceptance immediately (like Pi preflightResult(true)), then stream events.
            await self._ok(cid, ctype, {"disposition": "started"})

            async def _run():
                try:
                    await sess.run_turn(message, images=ethan_images, consent_provider=self._consent, emit=self._send)
                except asyncio.CancelledError:
                    pass
                except Exception:
                    logger.exception("prompt task error")

            self._prompt_task = asyncio.create_task(_run())
        elif ctype == "abort":
            if self._prompt_task is not None and not self._prompt_task.done():
                self._prompt_task.cancel()
            sess.cancel()
            # Ensure get_state is immediately idle for any poller.
            sess.is_streaming = False
            sess.steering_messages.clear()
            sess.follow_up_messages.clear()
            await self._ok(cid, ctype)
        elif ctype == "get_available_models":
            models = await find_available_models()
            await self._ok(cid, ctype, {"models": models})
        elif ctype == "set_model":
            prov = str(cmd.get("provider", ""))
            mid = str(cmd.get("modelId", ""))
            model_dict = sess.set_model_identity(prov, mid)
            await self._ok(cid, ctype, model_dict)
        elif ctype == "cycle_model":
            models = await find_available_models()
            if not models:
                await self._ok(cid, ctype, None)
            else:
                cur = sess.pi_model_ref
                idx = next((i for i, m in enumerate(models) if (m["provider"], m["id"]) == cur), -1)
                nxt = models[(idx + 1) % len(models)]
                model_dict = sess.set_model_identity(nxt["provider"], nxt["id"])
                await self._ok(cid, ctype, {"model": model_dict, "thinkingLevel": sess.thinking_level, "isScoped": False})
        elif ctype == "set_thinking_level":
            sess.set_thinking_level(str(cmd.get("level", "off")))
            await self._ok(cid, ctype)
        elif ctype == "cycle_thinking_level":
            order = ["off", "minimal", "low", "medium", "high", "xhigh"]
            try:
                nxt = order[(order.index(sess.thinking_level) + 1) % len(order)]
            except ValueError:
                nxt = "medium"
            sess.set_thinking_level(nxt)
            await self._ok(cid, ctype, {"level": nxt})
        elif ctype in ("set_steering_mode", "set_follow_up_mode"):
            await self._ok(cid, ctype)
        elif ctype == "set_auto_compaction":
            sess.auto_compaction_enabled = bool(cmd.get("enabled", True))
            await self._ok(cid, ctype)
        elif ctype in ("set_auto_retry", "abort_retry"):
            await self._ok(cid, ctype)
        elif ctype == "compact":
            if sess.is_streaming:
                await self._err(cid, ctype, "Agent is currently streaming")
                return
            sess.is_compacting = True
            await self._send({"type": "compaction_start", "reason": "manual"})

            async def _compact():
                result: dict[str, Any] | None = None
                err: str | None = None
                try:
                    result = await sess.compact(cmd.get("customInstructions"))
                except Exception as e:
                    err = str(e)
                sess.is_compacting = False
                await self._send({
                    "type": "compaction_end",
                    "reason": "manual",
                    "result": result,
                    "aborted": False,
                    "willRetry": False,
                    **({"errorMessage": err} if err else {}),
                })
                await self._ok(cid, ctype, result)

            self._compact_task = asyncio.create_task(_compact())
        elif ctype == "get_session_stats":
            msgs = sess.pi_file.persisted_messages
            tokens = sum(
                (m.get("usage", {}).get("totalTokens", 0) or 0)
                for m in msgs if isinstance(m.get("usage"), dict)
            )
            ctx_tokens = max(1, sum(len(str(m.get("content", ""))) for m in msgs) // 4) if msgs else 0
            await self._ok(cid, ctype, {
                "messageCount": len(msgs),
                "tokens": {
                    "input": tokens,
                    "output": 0,
                    "cacheRead": 0,
                    "cacheWrite": 0,
                    "total": tokens,
                },
                "cost": 0.0,
                "contextUsage": {
                    "tokens": ctx_tokens if msgs else None,
                    "contextWindow": 128000,
                    "percent": (ctx_tokens / 128000 * 100) if msgs else None,
                },
            })
        elif ctype == "get_messages":
            await self._ok(cid, ctype, {"messages": sess.pi_file.persisted_messages})
        elif ctype == "get_last_assistant_text":
            await self._ok(cid, ctype, {"text": sess.last_assistant_text()})
        elif ctype == "get_commands":
            cmds = []
            for name in ["compact", "new", "model", "thinking"]:
                cmds.append({
                    "name": name,
                    "description": f"Ethan built-in {name}",
                    "source": "extension",
                    "sourceInfo": {"type": "builtin", "name": name, "path": ""},
                })
            await self._ok(cid, ctype, {"commands": cmds})
        elif ctype == "set_session_name":
            name = str(cmd.get("name", "")).strip()
            if not name:
                await self._err(cid, ctype, "Session name cannot be empty")
            else:
                sess.session_name = name
                if not sess.no_session_persist:
                    sess.pi_file.append_session_info(name)
                await self._ok(cid, ctype)
        elif ctype == "get_entries":
            await self._ok(cid, ctype, sess.get_entries(cmd.get("since")))
        elif ctype == "switch_session":
            path = str(cmd.get("sessionPath", ""))
            if sess.is_streaming:
                sess.cancel()
            new_opts = replace(
                self.opts,
                session=path,
                fork="",
                no_session=False,
            )
            self._session = await create_or_resume_session(new_opts, cwd=sess.pi_file.cwd)
            self._consent = RpcConsentProvider(self._session.ethan_session_id, send_fn=self._send)
            await self._ok(cid, ctype, {"cancelled": False})
        elif ctype == "new_session":
            new_opts = replace(self.opts, session="", fork="", continue_last=False, no_session=False)
            self._session = await create_or_resume_session(new_opts, cwd=sess.pi_file.cwd)
            self._consent = RpcConsentProvider(self._session.ethan_session_id, send_fn=self._send)
            await self._ok(cid, ctype, {"cancelled": False})
        elif ctype in ("fork", "clone"):
            await self._err(cid, ctype, "Fork is not supported by ethan-pi bridge")
        elif ctype == "get_fork_messages":
            await self._ok(cid, ctype, {"messages": []})
        elif ctype == "bash":
            command = str(cmd.get("command", ""))
            proc = await asyncio.create_subprocess_shell(
                command,
                cwd=sess.pi_file.cwd,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            stdout_b, stderr_b = await proc.communicate()
            out_text = (stdout_b + stderr_b).decode("utf-8", errors="replace")
            await self._ok(cid, ctype, {"output": out_text, "exitCode": proc.returncode or 0, "cancelled": False, "truncated": False})
        elif ctype == "abort_bash":
            await self._ok(cid, ctype)
        elif ctype == "export_html":
            out_p = cmd.get("outputPath") or f"{sess.pi_file.path}.html"
            with open(out_p, "w", encoding="utf-8") as f:
                f.write("<html><body><pre>" + "\n\n".join(str(m) for m in sess.pi_file.persisted_messages) + "</pre></body></html>")
            await self._ok(cid, ctype, {"path": out_p})
        else:
            await self._err(cid, ctype, f"Unknown command: {ctype}")


def serve_rpc(opts: PiCliOptions) -> None:
    """Sync entry point: configure stderr logging and run RPC server loop."""
    from ethan.acp_server.server import _configure_stderr_logging

    _configure_stderr_logging()
    server = PiRpcServer(opts)
    asyncio.run(server.serve())
