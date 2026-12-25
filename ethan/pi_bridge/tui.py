"""TUI / one-shot CLI mode for `ethan-pi` (non-RPC).

Supports:
- `ethan-pi "<prompt>"` — runs one turn in the terminal and exits (Pi's `-p`/print-like)
  or runs and enters interactive prompt loop when no prompt is given.
- `ethan-pi` (no prompt) — simple interactive terminal loop backed by Ethan, without
  launching Ethan's Web UI (unlike `ethan` default which calls `_launch_web()`).
- `ethan-pi --session <path-or-id>` — resumes the session (used by Orca's resume command).
"""
from __future__ import annotations

import asyncio
import logging
import sys

from ethan.pi_bridge.cli_args import PiCliOptions
from ethan.pi_bridge.consent import StdinConsentProvider
from ethan.pi_bridge.session import create_or_resume_session

logger = logging.getLogger(__name__)

HELP_TEXT = """ethan-pi — Ethan speaking Pi's CLI / JSONL / RPC protocol (for Pi-compatible clients)

Usage:
  ethan-pi [options] [messages...]

Options:
  --mode <mode>                  Output mode: rpc (JSON-lines RPC on stdio), text
  --session <path|id>            Resume a Pi .jsonl session file or session id
  --fork <path|id>               Fork a session into a new session file
  --model, -m <model>            Model id (provider/id or ethan model id)
  --provider <name>              Provider name
  --thinking <level>             off | minimal | low | medium | high | xhigh | max
  --system-prompt <text>         Extra system instruction
  --append-system-prompt <text|path>  Additional system prompt (file or inline text)
  --skill <path>                 Skill directory or SKILL.md file
  --tools, -t <list>             Tool allowlist hint
  --no-tools                     Disable tool usage for the session
  --no-session                   Ephemeral session (do not write .jsonl)
  --continue, -c                 Continue the most recent session
  --list-models                  Print available models and exit
  --version, -v                  Print bridge version and exit
  --help, -h                     Show this help and exit

This entry point is separate from `ethan` so Ethan's default CLI is unchanged.
"""


async def _run_turn_with_print(sess, prompt: str, show_thinking: bool = False) -> str:
    printed_any = False

    async def on_event(ev: dict) -> None:
        nonlocal printed_any
        et = ev.get("type")
        if et == "message_update":
            aev = ev.get("assistantMessageEvent") or {}
            delta = aev.get("delta") or ""
            if not delta:
                return
            if aev.get("type") == "text_delta":
                sys.stdout.write(delta)
                sys.stdout.flush()
                printed_any = True
            elif show_thinking and aev.get("type") == "thinking_delta":
                sys.stderr.write(delta)
                sys.stderr.flush()

    text = await sess.run_turn(prompt, emit=on_event, consent_provider=StdinConsentProvider(sess.ethan_session_id))
    if printed_any:
        sys.stdout.write("\n")
        sys.stdout.flush()
    elif text:
        sys.stdout.write(text + "\n")
        sys.stdout.flush()
    return text


def _create_session_sync(opts: PiCliOptions):
    return asyncio.run(create_or_resume_session(opts))


async def _run_print(opts: PiCliOptions, sess=None) -> int:
    if sess is None:
        sess = await create_or_resume_session(opts)
    print(f"[ethan-pi] session file: {sess.pi_file.path}", file=sys.stderr)
    code = 0
    prompt = opts.prompt_text
    if prompt:
        try:
            await _run_turn_with_print(sess, prompt)
        except Exception as e:
            print(f"[ethan-pi] error: {e}", file=sys.stderr)
            code = 1
    if opts.mode == "json":
        import json
        print(json.dumps({"sessionId": sess.pi_file.session_id, "sessionFile": str(sess.pi_file.path)}, ensure_ascii=False))
    return code


async def _run_interactive(opts: PiCliOptions, sess=None) -> int:
    if sess is None:
        sess = await create_or_resume_session(opts)
    print(f"ethan-pi (Ethan × Pi protocol bridge) — session {sess.pi_file.session_id}")
    print(f"会话文件: {sess.pi_file.path}")
    print("输入消息直接回车发送；输入 /exit 或 Ctrl-D 退出。\n")
    while True:
        try:
            prompt = await asyncio.get_running_loop().run_in_executor(None, lambda: input("> "))
        except (EOFError, KeyboardInterrupt):
            print()
            break
        prompt = prompt.strip()
        if not prompt:
            continue
        if prompt in ("/exit", "/quit"):
            break
        try:
            await _run_turn_with_print(sess, prompt)
        except Exception as e:
            print(f"[ethan-pi] error: {e}", file=sys.stderr)
        print()
    return 0


async def _list_models() -> None:
    from ethan.pi_bridge.session import find_available_models
    for m in await find_available_models():
        print(f"{m['provider']}/{m['id']}")


def run_cli(opts: PiCliOptions) -> int:
    if opts.help:
        print(HELP_TEXT)
        return 0
    if opts.list_models:
        asyncio.run(_list_models())
        return 0
    if opts.mode == "rpc":
        from ethan.pi_bridge.rpc import serve_rpc
        serve_rpc(opts)
        return 0
    # TUI / non-RPC modes: route logging to stderr only.
    from ethan.acp_server.server import _configure_stderr_logging
    _configure_stderr_logging()
    try:
        if opts.prompt_text:
            sess = _create_session_sync(opts)
            code = asyncio.run(_run_print(opts, sess=sess))
            if code == 0 and sys.stdin.isatty() and sys.stdout.isatty():
                return asyncio.run(_run_interactive(opts, sess=sess))
            return code
        return asyncio.run(_run_interactive(opts))
    except KeyboardInterrupt:
        return 130
