"""Ethan session + agent execution core for the Pi compatibility bridge.

Reuses Ethan's `create_agent`, `stream_chat`, `StreamCollector`, and
`get_session_store()` (same pattern as `ethan/acp_server/session.py`), and mirrors
each turn to a Pi v3 `.jsonl` transcript file for Orca's history scanner and
`--session` resume.
"""
from __future__ import annotations

import asyncio
import logging
import uuid
from pathlib import Path
from typing import Any, Awaitable, Callable

from ethan.core.stream_collector import StreamCollector
from ethan.pi_bridge.cli_args import (
    PiCliOptions,
    new_session_file_path,
    pi_sessions_root,
    resolve_model_spec,
)
from ethan.pi_bridge.jsonl import (
    PiSessionFile,
    build_get_entries_response,
    find_session_file_by_id,
    jsonl_entries_to_ethan_messages,
    load_jsonl,
    now_iso,
    read_ethan_session_id_from_jsonl,
    read_header,
)
from ethan.providers.base import (
    InjectEvent,
    SkillsMatchedEvent,
    ThinkingEvent,
    ToolEvent,
)

logger = logging.getLogger(__name__)

EventCallback = Callable[[dict[str, Any]], Awaitable[None]]

# Orca 启动 pi 子进程时注入的环境变量（见 Orca 的 buildPtyEnv / structured session）。
# 本体 CLI 直接跑（用户手动 `ethan-pi`）没有这些变量。
_ORCA_ENV_KEYS = (
    "ORCA_AGENT_SESSION_ID",
    "ORCA_STRUCTURED_SESSION",
    "ORCA_TERMINAL_HANDLE",
    "ORCA_PI_CODING_AGENT_DIR",
    "ORCA_PI_SOURCE_AGENT_DIR",
    "ORCA_PI_PREFILL",
    "ORCA_PI_BOT_TOOLS",
    "ORCA_PI_STATUS_OWNED",
    "ORCA_WORKSPACE_ID",
)


def detect_bridge_source(opts: PiCliOptions | None = None) -> str:
    """判定 ethan-pi 会话来源：Orca 拉起记 `orca-pi`，其余为 `pi_bridge`。"""
    import os

    if any(os.environ.get(key) for key in _ORCA_ENV_KEYS):
        return "orca-pi"
    for ext in getattr(opts, "extensions", None) or ():
        if "orca" in str(ext).lower():
            return "orca-pi"
    return "pi_bridge"


class NullConsentProviderForBridge:
    """Non-interactive consent for TUI bridge: auto-approve non-dangerous tools."""

    streamed = False
    session_id = ""

    def __init__(self, session_id: str = "") -> None:
        self.session_id = session_id

    async def request(self, description: str, tool: str = "", detail: str = "", always: bool = False) -> bool:
        return not always

    def policy_check(self, tool: str, side_effect: bool) -> str | None:
        return None


class PiBridgeSession:
    """One Pi session (identified by its `.jsonl` file) backed by an Ethan session."""

    def __init__(
        self,
        pi_file: PiSessionFile,
        *,
        model_arg: str | None,
        pi_model_ref: tuple[str, str],
        thinking_level: str = "off",
        system_prompt: str = "",
        append_system_prompt: list[str] | None = None,
        skills: list[str] | None = None,
        no_tools: bool = False,
        tools_allowlist: str | None = None,
        no_mcp: bool = False,
        no_session_persist: bool = False,
        ephemeral_history: list | None = None,
        source: str | None = None,
    ) -> None:
        self.pi_file = pi_file
        # sessions.db 里新建行时写的 source；None 时在落库时按 Orca 环境探测
        self.source = source
        self.ethan_session_id = pi_file.ethan_session_id
        self.model_arg = model_arg
        self.pi_model_ref = pi_model_ref  # (provider, id) reported to Orca
        self.thinking_level = thinking_level or "off"
        self.system_prompt = system_prompt
        self.append_system_prompt = list(append_system_prompt or [])
        self.skills = list(skills or [])
        self.no_tools = no_tools
        self.tools_allowlist = tools_allowlist
        self.no_mcp = no_mcp
        self.no_session_persist = no_session_persist
        # Imported JSONL history when the ethan session didn't previously exist in store.
        self._ephemeral_history: list = list(ephemeral_history or [])
        self.session_name: str | None = self._read_name()
        self.auto_compaction_enabled = True
        self.is_streaming = False
        self.is_compacting = False
        self.is_compact_in_progress = False
        self._run_task: asyncio.Task | None = None
        self._lock = asyncio.Lock()
        self.steering_messages: list[str] = []
        self.follow_up_messages: list[str] = []

    def _read_name(self) -> str | None:
        for e in reversed(self.pi_file.entries):
            if e.get("type") == "session_info" and isinstance(e.get("name"), str) and e["name"].strip():
                return e["name"]
        return None

    def model_dict(self) -> dict[str, Any]:
        prov, mid = self.pi_model_ref
        return {
            "id": mid,
            "provider": prov,
            "name": mid,
            "reasoning": True,
            "contextWindow": 128000,
            "input": ["text", "image"],
        }

    def state_dict(self) -> dict[str, Any]:
        msg_count = len(self.pi_file.persisted_messages)
        st: dict[str, Any] = {
            "thinkingLevel": self.thinking_level if self.thinking_level in ("off", "minimal", "low", "medium", "high", "xhigh", "max") else "off",
            "isStreaming": self.is_streaming,
            "isCompacting": self.is_compacting,
            "steeringMode": "all",
            "followUpMode": "all",
            "sessionId": self.pi_file.session_id,
            "autoCompactionEnabled": self.auto_compaction_enabled,
            "messageCount": msg_count,
            "pendingMessageCount": len(self.steering_messages) + len(self.follow_up_messages),
            "model": self.model_dict(),
        }
        if self.pi_file.path and not self.no_session_persist:
            st["sessionFile"] = str(self.pi_file.path)
        if self.session_name:
            st["sessionName"] = self.session_name
        return st

    def set_model_identity(self, provider: str, model_id: str) -> dict[str, Any]:
        # Map through ethan config to a real model arg where possible.
        model_arg, ref = resolve_model_spec(model_id, provider)
        self.model_arg = model_arg
        self.pi_model_ref = ref
        self.pi_file.record_model(ref[0], ref[1])
        return self.model_dict()

    def set_thinking_level(self, level: str) -> None:
        level = level if level in ("off", "minimal", "low", "medium", "high", "xhigh", "max") else "off"
        self.thinking_level = level
        self.pi_file.record_thinking_level(level)

    def get_entries(self, since: str | None = None) -> dict[str, Any]:
        return build_get_entries_response(self.pi_file.entries, since=since)

    def last_assistant_text(self) -> str | None:
        for m in reversed(self.pi_file.persisted_messages):
            if m.get("role") == "assistant":
                texts = [b.get("text", "") for b in m.get("content", []) if isinstance(b, dict) and b.get("type") == "text"]
                joined = "\n".join(t for t in texts if t).strip()
                return joined or None
        return None

    # ── agent / history / persistence ──────────────────────────────────

    async def _ensure_ethan_session_in_store(self, store) -> None:
        model_label = self.model_arg or self.pi_model_ref[1]
        existing = await store.load(self.ethan_session_id)
        if existing is None:
            # 只给新会话打来源标记；resume 已有会话不覆盖库里原来的 source
            await store.create_with_id(
                self.ethan_session_id, model_label, source=self.source or detect_bridge_source()
            )
        if self._ephemeral_history:
            # Persist imported JSONL messages into ethan's store once so follow-up
            # turns and Ethan's own history views have full context.
            for m in self._ephemeral_history:
                await store.save_message(self.ethan_session_id, m)
            self._ephemeral_history = []

    async def _load_store_history(self) -> list:
        from ethan.memory.session import get_session_store

        store = await get_session_store()
        session_obj = await store.load(self.ethan_session_id)
        return list(session_obj.messages) if session_obj is not None else []

    @staticmethod
    def _build_context(history: list) -> list:
        from ethan.memory.working import MemoryConfig, WorkingMemory

        memory = WorkingMemory(config=MemoryConfig(hot_size=20))
        pairs: list = []
        hist_ua = [m for m in history if m.role in ("user", "assistant")]
        i = 0
        while i < len(hist_ua) - 1:
            if hist_ua[i].role == "user" and hist_ua[i + 1].role == "assistant":
                pairs.append((hist_ua[i], hist_ua[i + 1]))
                i += 2
            else:
                i += 1
        for u, a in pairs[-memory.config.hot_size:]:
            memory.hot.append(u)
            memory.hot.append(a)
        return memory.build_context()

    def _make_runtime_context(self, skill_files: dict[str, str] | None = None) -> str:
        parts = [
            f"Working directory: {self.pi_file.cwd}\n"
            "Resolve relative file paths and run shell/search commands in this directory."
        ]
        if self.system_prompt:
            parts.append(self.system_prompt)
        for extra in self.append_system_prompt:
            p = Path(extra).expanduser()
            text = ""
            try:
                if p.is_file():
                    text = p.read_text(encoding="utf-8")
            except OSError:
                text = ""
            parts.append(text if text else extra)
        if skill_files:
            skill_block = "\n\n".join(f"[Skill: {k}]\n{v}" for k, v in skill_files.items())
            parts.append(f"Loaded Pi skills (follow their instructions when relevant):\n{skill_block}")
        if self.no_tools:
            parts.append("Do NOT call any tools for this turn; answer from text knowledge only.")
        elif self.tools_allowlist:
            allow = [t for t in self.tools_allowlist.split(",") if t and not t.startswith("!")]
            if allow:
                parts.append(
                    "Tool policy: prefer read/search tools; allowed tool names: " + ", ".join(allow)
                )
        return "\n\n".join(parts)

    def _load_skill_files(self) -> dict[str, str]:
        out: dict[str, str] = {}
        for s in self.skills:
            p = Path(s).expanduser()
            try:
                if p.is_dir():
                    for f in sorted(p.rglob("SKILL.md"))[:20]:
                        out[str(f.parent.name)] = f.read_text(encoding="utf-8")
                elif p.is_file():
                    out[p.stem] = p.read_text(encoding="utf-8")
            except OSError as e:
                logger.warning("failed to read skill %s: %s", s, e)
        return out

    def _make_agent(self, consent_provider):
        from ethan.core.agent_factory import create_agent
        from ethan.core.consent import set_consent_provider
        from ethan.core.context import set_session_id, set_working_dir

        set_working_dir(self.pi_file.cwd)
        set_session_id(self.ethan_session_id)
        agent = create_agent(model=self.model_arg, channel="repl")
        agent.session_id = self.ethan_session_id
        agent.runtime_context = self._make_runtime_context(self._load_skill_files())
        agent.is_owner = False
        if self.no_tools:
            from ethan.tools.registry import ToolRegistry
            agent._registry = ToolRegistry()
            agent._executor._registry = agent._registry
        set_consent_provider(consent_provider)
        return agent

    async def run_turn(
        self,
        text: str,
        *,
        images: list[dict] | None = None,
        consent_provider=None,
        emit: EventCallback | None = None,
        cwd: str | None = None,
    ) -> str:
        """Execute one user turn against Ethan, emitting Pi RPC events + persisting JSONL.

        Concurrent/steer prompts are serialized through `self._lock`.
        """
        async with self._lock:
            self.is_streaming = True
            self._run_task = asyncio.current_task()
            try:
                return await self._run_turn_locked(
                    text,
                    images=images,
                    consent_provider=consent_provider,
                    emit=emit,
                    cwd=cwd,
                )
            finally:
                self.is_streaming = False
                self._run_task = None

    async def _run_turn_locked(
        self,
        text: str,
        *,
        images: list[dict] | None = None,
        consent_provider=None,
        emit: EventCallback | None = None,
        cwd: str | None = None,
    ) -> str:
        if cwd:
            cwd_p = Path(cwd).expanduser().resolve()
            if cwd_p.is_dir():
                self.pi_file.cwd = str(cwd_p)

        user_images = list(images or [])
        if not self.no_session_persist:
            self.pi_file.append_user_message(text, user_images)

        from ethan.core.consent import AutoConsentProvider
        from ethan.memory.session import strip_title_decoration

        consent = consent_provider or AutoConsentProvider(session_id=self.ethan_session_id)
        from ethan.core.consent import set_consent_provider
        set_consent_provider(consent)

        full_text = ""
        thinking_text = ""
        error_message: str | None = None
        tool_calls_acc: list[dict] = []
        tool_results_acc: list[dict] = []
        aborted = False
        pi_user_msg: dict[str, Any] = {
            "role": "user",
            "content": [{"type": "text", "text": text}],
            "timestamp": int(__import__("time").time() * 1000),
        }

        try:
            from ethan.memory.session import get_session_store

            store = await get_session_store()
            await self._ensure_ethan_session_in_store(store)
            history = await self._load_store_history()
            # Drop the just-saved duplicate if _save_user_message below writes it; keep consistent:
            # We save user_msg once to store (mirroring ACPSession.run), and use store history (without it).
            # `history` above was loaded before saving user message.
            from ethan.providers.base import Message

            user_msg = Message(role="user", content=text, images=user_images)
            await store.save_message(self.ethan_session_id, user_msg)
            messages = self._build_context(history) + [user_msg]

            session_obj = await store.load(self.ethan_session_id)
            if session_obj and session_obj.title in ("", "新对话"):
                title = strip_title_decoration(text.strip().replace("\n", " "))[:40].strip()
                if title:
                    await store.update_title(self.ethan_session_id, title)

            agent = self._make_agent(consent)
            collector = StreamCollector().bind(agent)

            # Emit user message_start/message_end + agent_start (Pi emits user messages too).
            if emit is not None:
                await emit({"type": "agent_start"})
                await emit({"type": "turn_start"})
                await emit({"type": "message_start", "message": pi_user_msg})
                await emit({"type": "message_end", "message": pi_user_msg})

            asst_started = False
            asst_ts_ms = 0
            usage_acc = {"input": 0, "output": 0, "cacheRead": 0, "cacheWrite": 0}

            def make_partial(content_blocks: list[dict] | None = None) -> dict[str, Any]:
                return {
                    "role": "assistant",
                    "content": list(content_blocks) if content_blocks is not None else [
                        b for b in [
                            ({"type": "thinking", "thinking": thinking_text} if thinking_text else None),
                            ({"type": "text", "text": full_text} if full_text else None),
                        ] if b is not None
                    ],
                    "api": "openai-completions",
                    "provider": self.pi_model_ref[0],
                    "model": self.pi_model_ref[1],
                    "usage": {
                        **usage_acc,
                        "totalTokens": sum(usage_acc.values()),
                        "cost": {"input": 0.0, "output": 0.0, "cacheRead": 0.0, "cacheWrite": 0.0, "total": 0.0},
                    },
                    "stopReason": "stop",
                    "timestamp": asst_ts_ms,
                }

            async for item in agent.stream_chat(messages):
                from ethan.core.consent import ConsentEvent
                if isinstance(item, ConsentEvent):
                    if emit is not None and consent.__class__.__name__ == 'RpcConsentProvider' and hasattr(consent, 'wire_request_for'):
                        await emit(consent.wire_request_for(item.request_id) or {})
                    continue
                if isinstance(item, (InjectEvent, SkillsMatchedEvent)):
                    collector.feed(item)
                    continue
                if isinstance(item, ThinkingEvent):
                    collector.feed(item)
                    delta = item.delta or ""
                    if delta:
                        thinking_text += delta
                        if emit is not None:
                            partial = make_partial()
                            partial["content"] = [{"type": "thinking", "thinking": thinking_text}]
                            await emit({
                                "type": "message_update",
                                "message": partial,
                                "assistantMessageEvent": {
                                    "type": "thinking_delta",
                                    "contentIndex": 0,
                                    "delta": delta,
                                    "partial": partial,
                                },
                            })
                    continue
                if isinstance(item, ToolEvent):
                    collector.feed(item)
                    if emit is not None:
                        args_val: Any = item.args_summary or {}
                        try:
                            import json as _json
                            parsed = _json.loads(item.args_summary) if item.args_summary else {}
                            if isinstance(parsed, dict):
                                args_val = parsed
                        except Exception:
                            pass
                        if item.state == "start":
                            if item.tool_call_id:
                                tool_calls_acc.append({"id": item.tool_call_id, "name": item.tool_name, "arguments": args_val})
                            await emit({
                                "type": "tool_execution_start",
                                "toolCallId": item.tool_call_id or item.tool_name,
                                "toolName": item.tool_name,
                                "args": args_val,
                            })
                        else:
                            is_err = item.state == "error"
                            out_txt = item.result_detail or item.result_preview or ""
                            tr_obj = {"toolCallId": item.tool_call_id or item.tool_name, "toolName": item.tool_name, "output": out_txt, "isError": is_err}
                            tool_results_acc.append(tr_obj)
                            await emit({
                                "type": "tool_execution_end",
                                "toolCallId": item.tool_call_id or item.tool_name,
                                "toolName": item.tool_name,
                                "result": {"content": [{"type": "text", "text": out_txt}]},
                                "isError": is_err,
                            })
                    continue

                # Text delta (str or StreamChunk)
                rc = getattr(item, "reasoning", "") or ""
                if rc:
                    thinking_text += rc
                    if emit is not None:
                        partial = make_partial()
                        await emit({
                            "type": "message_update",
                            "message": partial,
                            "assistantMessageEvent": {
                                "type": "thinking_delta",
                                "contentIndex": 0,
                                "delta": rc,
                                "partial": partial,
                            },
                        })
                text_delta = collector.feed(item)
                if text_delta:
                    if not asst_started and emit is not None:
                        asst_started = True
                        asst_ts_ms = int(__import__("time").time() * 1000)
                        partial = make_partial([{"type": "text", "text": ""}])
                        partial["timestamp"] = asst_ts_ms
                        await emit({"type": "message_start", "message": partial})
                    full_text += text_delta
                    if emit is not None:
                        partial = make_partial()
                        partial["timestamp"] = asst_ts_ms or partial["timestamp"]
                        ci = 1 if thinking_text else 0
                        await emit({
                            "type": "message_update",
                            "message": partial,
                            "assistantMessageEvent": {
                                "type": "text_delta",
                                "contentIndex": ci,
                                "delta": text_delta,
                                "partial": partial,
                            },
                        })


        except asyncio.CancelledError:
            aborted = True
        except Exception as e:
            logger.exception("pi-bridge turn failed")
            error_message = str(e) or e.__class__.__name__

        if aborted:
            stop_reason = "aborted"
            error_message = error_message or None
        elif error_message:
            stop_reason = "error"
        else:
            stop_reason = "stop"

        # Save assistant message to Ethan's session DB (mirrors ACPSession).
        try:
            from ethan.memory.session import get_session_store
            from ethan.providers.base import Message

            store = await get_session_store()
            if full_text or tool_results_acc or error_message:
                asst_msg = Message(
                    role="assistant",
                    content=full_text,
                    thought=thinking_text or None,
                    usage=collector.usage_dict if collector else None,
                    tool_steps=collector.tool_steps if collector else [],
                    error=error_message,
                )
                await store.save_message(self.ethan_session_id, asst_msg)
            await store.touch(self.ethan_session_id)
        except Exception:
            logger.warning("failed to persist assistant message to ethan store", exc_info=True)

        # Persist to Pi .jsonl and emit message_end / turn_end / agent_end for assistant.
        final_msg_obj: dict[str, Any] = {}
        if not self.no_session_persist:
            _, final_msg_obj = self.pi_file.append_assistant_message(
                full_text,
                thinking=thinking_text,
                tool_calls=tool_calls_acc if not (full_text or thinking_text) else None,
                usage=collector.usage_dict if collector else None,
                stop_reason=stop_reason,
                error_message=error_message,
            )
        else:
            final_msg_obj = {
                "role": "assistant",
                "content": [{"type": "text", "text": full_text}],
                "provider": self.pi_model_ref[0],
                "model": self.pi_model_ref[1],
                "stopReason": stop_reason,
                "timestamp": int(__import__("time").time() * 1000),
            }

        if emit is not None:
            # Emit message_end for assistant (in case there was no text delta at all, or to finalize block).
            await emit({"type": "message_end", "message": final_msg_obj})
            await emit({"type": "turn_end", "message": final_msg_obj, "toolResults": []})
            await emit({"type": "agent_end", "messages": [pi_user_msg, final_msg_obj]})
            await emit({"type": "agent_settled"})

        return full_text

    def cancel(self) -> None:
        task = self._run_task
        if task is not None and not task.done():
            task.cancel()

    async def compact(self, custom_instructions: str | None = None) -> dict[str, Any]:
        """Summarize current context via ethan model and write a Pi compaction entry."""
        self.is_compacting = True
        try:
            from ethan.providers.base import Message
            from ethan.providers.manager import create_provider

            msgs = jsonl_entries_to_ethan_messages(self.pi_file.entries)
            text_join = "\n\n".join(f"{m.role}: {m.content}" for m in msgs[-30:])
            prompt = [
                Message(role="user", content=(
                    "Summarize the following conversation concisely, preserving key facts, decisions, and user goals:\n\n"
                    + (text_join or "(empty conversation)")
                    + (f"\n\nExtra instructions: {custom_instructions}" if custom_instructions else "")
                ))
            ]
            summary = ""
            try:
                provider = create_provider(self.model_arg)
                resp = await provider.chat(prompt, tools=None, system="You are a helpful conversation summarizer.")
                summary = getattr(resp, "content", "") or str(resp)
            except Exception:
                logger.warning("compact summary generation failed; using truncation", exc_info=True)
                summary = text_join[-2000:] or "(conversation compacted)"
            tokens_before = max(1, sum(len(m.content) for m in msgs) // 4)
            branch = [e for e in self.pi_file.entries if e.get("type") != "session"]
            first_kept = branch[0]["id"] if branch else ""
            self.pi_file.append_compaction(summary or "(compacted)", tokens_before, first_kept)
            return {
                "summary": summary or "(compacted)",
                "firstKeptEntryId": first_kept,
                "tokensBefore": tokens_before,
                "estimatedTokensAfter": max(1, len(summary) // 4),
            }
        finally:
            self.is_compacting = False


# ── Session factory / resume resolution ──────────────────────────────────


async def create_or_resume_session(
    opts: PiCliOptions,
    cwd: str | None = None,
    *,
    fork_source: str | None = None,
    session_arg_override: str | None = None,
) -> PiBridgeSession:
    """Build a `PiBridgeSession` from CLI options, handling `--session` / `--fork` / `--no-session`.

    Resume rules:
    - `--session <path.jsonl>` (existing): load Pi entries. If its recorded
      `ethanSessionId` still exists in Ethan's store, continue that ethan session
      directly; otherwise import messages from the `.jsonl` into a new (or mapped)
      ethan session. Continue appending to the same `.jsonl` path (matching Pi).
    - `--session <id-or-prefix>`: search Pi session files under the Pi sessions root.
    - `--fork <path>`: copy source entries into a new `.jsonl` file and new ethan session id.
    - `--no-session`: ephemeral — keep `.jsonl` only in memory (never written to disk).
    - Default new session: create `<root>/<--cwd-->/<timestamp>_<uuid>.jsonl`.
    """
    cwd_abs = str(Path(cwd or Path.cwd()).resolve())
    root = pi_sessions_root(opts)
    model_arg, pi_ref = resolve_model_spec(opts.model, opts.provider)
    thinking_level = opts.thinking or "off"

    session_target = session_arg_override if session_arg_override is not None else opts.session
    fork_arg = fork_source if fork_source is not None else opts.fork
    if opts.continue_last and not session_target:
        latest = find_most_recent_session(root, cwd_abs)
        if latest is not None:
            session_target = str(latest)

    system_prompt = opts.system_prompt
    append_prompts = list(opts.append_system_prompt)
    skills = list(opts.skills)
    no_tools = opts.no_tools
    tools_allowlist = opts.tools
    no_mcp = opts.no_mcp

    from ethan.memory.session import _generate_id

    new_ethan_id = _generate_id()
    bridge_source = detect_bridge_source(opts)

    if fork_arg:
        src_path = _resolve_session_target(fork_arg, cwd_abs, root)
        src_entries = load_jsonl(src_path) if src_path and src_path.exists() else []
        branch = [e for e in src_entries if e.get("type") != "session"]
        new_file_path = new_session_file_path(cwd_abs, root, str(uuid.uuid4()), opts, now_iso())
        pi_file = PiSessionFile(new_file_path, cwd_abs, str(uuid.uuid4()), new_ethan_id, pi_ref[0], pi_ref[1], thinking_level, create_new=True)
        # Create new session file, then copy non-header entries preserving branch.
        pi_file.entries = [pi_file.entries[0]] + [dict(e) for e in branch]
        pi_file._reindex()
        pi_file._flush_all()
        pi_file._append_entry_raw({
            "type": "custom",
            "customType": "ethan_session_id",
            "data": {"ethanSessionId": new_ethan_id},
        })
        hist = jsonl_entries_to_ethan_messages(pi_file.entries)
        return PiBridgeSession(
            pi_file,
            model_arg=model_arg,
            pi_model_ref=pi_ref,
            thinking_level=thinking_level,
            system_prompt=system_prompt,
            append_system_prompt=append_prompts,
            skills=skills,
            no_tools=no_tools,
            tools_allowlist=tools_allowlist,
            no_mcp=no_mcp,
            no_session_persist=opts.no_session,
            ephemeral_history=hist,
            source=bridge_source,
        )

    if session_target:
        resolved = _resolve_session_target(session_target, cwd_abs, root)
        if resolved is not None and resolved.exists():
            entries = load_jsonl(resolved)
            header = read_header(resolved) or {}
            pi_session_id = str(header.get("id") or Path(resolved).stem)
            ethan_id = read_ethan_session_id_from_jsonl(resolved)
            if not ethan_id:
                ethan_id = _ethan_id_for_pi_id(pi_session_id)
            existing_in_store = None
            try:
                from ethan.memory.session import get_session_store
                store = await get_session_store()
                existing_in_store = await store.load(ethan_id)
            except Exception:
                logger.debug("store lookup failed for %s", ethan_id, exc_info=True)

            if existing_in_store is not None:
                pi_file = _open_existing_pi_file(resolved, cwd_abs, pi_session_id, ethan_id, pi_ref, thinking_level, opts.no_session, write_mapping=False)
                ephemeral_hist = []
            else:
                pi_file = _open_existing_pi_file(resolved, cwd_abs, pi_session_id, ethan_id, pi_ref, thinking_level, opts.no_session, write_mapping=True)
                ephemeral_hist = jsonl_entries_to_ethan_messages(entries)
                pi_file.path.parent.mkdir(parents=True, exist_ok=True)
            if opts.no_session:
                _make_pi_file_ephemeral(pi_file)

            return PiBridgeSession(
                pi_file,
                model_arg=model_arg,
                pi_model_ref=pi_ref,
                thinking_level=thinking_level,
                system_prompt=system_prompt,
                append_system_prompt=append_prompts,
                skills=skills,
                no_tools=no_tools,
                tools_allowlist=tools_allowlist,
                no_mcp=no_mcp,
                no_session_persist=opts.no_session,
                ephemeral_history=ephemeral_hist,
                source=bridge_source,
            )
        p_target = Path(session_target).expanduser()
        if session_target.endswith(".jsonl") or "/" in session_target or "\\" in session_target:
            target_path = p_target.resolve()
        else:
            target_path = new_session_file_path(cwd_abs, root, str(uuid.uuid4()), opts, now_iso())
        pi_file = PiSessionFile(target_path, cwd_abs, str(uuid.uuid4()), new_ethan_id, pi_ref[0], pi_ref[1], thinking_level, create_new=True)
    else:
        target_path = new_session_file_path(cwd_abs, root, str(uuid.uuid4()), opts, now_iso())
        pi_file = PiSessionFile(target_path, cwd_abs, str(uuid.uuid4()), new_ethan_id, pi_ref[0], pi_ref[1], thinking_level, create_new=True)

    if opts.no_session:
        _make_pi_file_ephemeral(pi_file)

    return PiBridgeSession(
        pi_file,
        model_arg=model_arg,
        pi_model_ref=pi_ref,
        thinking_level=thinking_level,
        system_prompt=system_prompt,
        append_system_prompt=append_prompts,
        skills=skills,
        no_tools=no_tools,
        tools_allowlist=tools_allowlist,
        no_mcp=no_mcp,
        no_session_persist=opts.no_session,
        ephemeral_history=[],
        source=bridge_source,
    )


def _make_pi_file_ephemeral(pi_file: PiSessionFile) -> None:
    try:
        pi_file.path.unlink(missing_ok=True)
    except OSError:
        pass
    pi_file._append_disk = lambda e: None  # type: ignore[method-assign]
    pi_file._flush_all = lambda: None  # type: ignore[method-assign]


def _open_existing_pi_file(
    path: Path,
    cwd: str,
    pi_session_id: str,
    ethan_id: str,
    pi_ref: tuple[str, str],
    thinking_level: str,
    no_session: bool,
    *,
    write_mapping: bool = True,
) -> PiSessionFile:
    pi_file = PiSessionFile.__new__(PiSessionFile)
    pi_file.path = path
    pi_file.cwd = cwd
    pi_file.session_id = pi_session_id
    pi_file.ethan_session_id = ethan_id
    pi_file.provider = pi_ref[0]
    pi_file.model_id = pi_ref[1]
    pi_file.thinking_level = thinking_level
    pi_file.entries = load_jsonl(path)
    pi_file.by_id = {}
    pi_file.leaf_id = None
    pi_file._used_ids = set()
    pi_file._reindex()
    if no_session:
        pi_file._append_disk = lambda e: None  # type: ignore[method-assign]
        pi_file._flush_all = lambda: None  # type: ignore[method-assign]
    if write_mapping:
        pi_file._append_entry_raw({
            "type": "custom",
            "customType": "ethan_session_id",
            "data": {"ethanSessionId": ethan_id},
        })
    return pi_file


def encode_cwd_safe(cwd: str) -> str:
    from ethan.pi_bridge.cli_args import encode_cwd
    return encode_cwd(cwd)


def _ethan_id_for_pi_id(pi_id: str) -> str:
    # Deterministic valid-looking session id; uuid5 hex for uniqueness.
    return f"s_pi_{uuid.uuid5(uuid.NAMESPACE_OID, pi_id).hex[:16]}"


def _resolve_session_target(arg: str, cwd: str, root: Path) -> Path | None:
    found = find_session_file_by_id(arg, cwd, root)
    if found is not None:
        return found
    p = Path(arg).expanduser()
    return p.resolve() if p.exists() else None


def find_most_recent_session(root: Path, cwd: str | None = None) -> Path | None:
    if not root.is_dir():
        return None
    files = [p for p in root.rglob("*.jsonl") if p.is_file()]
    if not files:
        return None
    files.sort(key=lambda p: p.stat().st_mtime, reverse=True)
    if cwd:
        from ethan.pi_bridge.cli_args import encode_cwd
        pref_dir = root / encode_cwd(cwd)
        local = [p for p in files if p.parent == pref_dir]
        return local[0] if local else files[0]
    return files[0]


async def find_available_models() -> list[dict[str, Any]]:
    """Build a Pi-compatible model catalog from Ethan's config."""
    from ethan.core.config import get_config

    cfg = get_config()
    models: list[dict[str, Any]] = []
    seen: set[tuple[str, str]] = set()
    for entry in cfg.models:
        prov, mid = entry.provider, entry.id
        if not prov or "/" in prov or not mid:
            continue
        key = (prov, mid)
        if key in seen:
            continue
        seen.add(key)
        models.append({
            "id": mid,
            "provider": prov,
            "name": entry.alias[0] if entry.alias else mid,
            "reasoning": True,
            "contextWindow": 128000,
            "input": ["text", "image"],
        })
    if not models:
        dm = cfg.defaults.model
        prov, mid = resolve_model_spec(dm)[1]
        models.append({
            "id": mid,
            "provider": prov,
            "name": mid,
            "reasoning": True,
            "contextWindow": 128000,
            "input": ["text"],
        })
    return models
