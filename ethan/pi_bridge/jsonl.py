"""Pi `.jsonl` session file reader/writer (version 3 format).

Format reference (real Pi session files + `session-manager.js`):
  line 1: {"type": "session", "version": 3, "id": "<uuid>", "timestamp": "<iso>", "cwd": "<cwd>"}
  entries: {"type": "message"|"model_change"|"thinking_level_change"|..., "id": "...", "parentId": ..., "timestamp": "...", ...}

Each message entry's `message` field matches Pi's `AgentMessage`:
  user:      {"role": "user", "content": [{"type": "text", "text": "..."}], "timestamp": <ms>}
  assistant: {"role": "assistant", "content": [{"type": "thinking", "thinking": ...}, {"type": "text", "text": ...}, {"type": "toolCall", "id": ..., "name": ..., "arguments": {...}}],
              "api": ..., "provider": ..., "model": ..., "usage": {"input", "output", "cacheRead", "cacheWrite", "totalTokens"}, "stopReason": "stop", "timestamp": <ms>}
"""
from __future__ import annotations

import json
import time
import uuid
from pathlib import Path
from typing import Any


def now_iso() -> str:
    from datetime import datetime, timezone
    dt = datetime.now(timezone.utc)
    return dt.strftime("%Y-%m-%dT%H:%M:%S.") + f"{dt.microsecond // 1000:03d}Z"


def short_entry_id(used: set[str]) -> str:
    for _ in range(100):
        cand = uuid.uuid4().hex[:8]
        if cand not in used:
            used.add(cand)
            return cand
    cand = uuid.uuid4().hex
    used.add(cand)
    return cand


def load_jsonl(path: str | Path) -> list[dict[str, Any]]:
    p = Path(path)
    if not p.exists():
        return []
    out: list[dict[str, Any]] = []
    for line in p.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            obj = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(obj, dict):
            out.append(obj)
    return out


def read_header(path: str | Path) -> dict[str, Any] | None:
    for obj in load_jsonl(path):
        return obj if obj.get("type") == "session" else None
    return None


def active_branch_entries(entries: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Walk from the last entry along `parentId` back to root (Pi tree model).

    Falls back to file order when parent links are missing (e.g. hand-edited file).
    """
    non_header = [e for e in entries if e.get("type") != "session" and isinstance(e.get("id"), str)]
    if not non_header:
        return []
    by_id = {e["id"]: e for e in non_header}
    leaf = non_header[-1]
    chain: list[dict[str, Any]] = []
    seen: set[str] = set()
    cur: dict[str, Any] | None = leaf
    while cur is not None and cur["id"] not in seen:
        seen.add(cur["id"])
        chain.append(cur)
        pid = cur.get("parentId")
        cur = by_id.get(pid) if isinstance(pid, str) else None
    if chain[0] is leaf and len(chain) <= len(non_header):
        # If chain covers all reachable nodes in order, return it; otherwise use linear list.
        if len(chain) >= sum(1 for e in non_header if e.get("parentId") is None or e["parentId"] in by_id) and not _is_branchy(non_header):
            chain.reverse()
            return chain
    return non_header


def _is_branchy(non_header: list[dict[str, Any]]) -> bool:
    ids = {e["id"] for e in non_header}
    for e in non_header:
        pid = e.get("parentId")
        if pid is not None and isinstance(pid, str) and pid in ids:
            return False
    return False


def extract_text_content(content: Any) -> str:
    if isinstance(content, str):
        return content
    if not isinstance(content, list):
        return ""
    parts: list[str] = []
    for block in content:
        if not isinstance(block, dict):
            continue
        btype = block.get("type")
        if btype == "text" and isinstance(block.get("text"), str):
            parts.append(block["text"])
        elif btype == "image":
            parts.append("[图片]")
    return "\n".join(parts)


def jsonl_entries_to_ethan_messages(entries: list[dict[str, Any]]):
    """Convert Pi session message entries to ethan `Message` objects."""
    from ethan.providers.base import Message

    branch = active_branch_entries(entries)
    msgs: list[Message] = []
    for entry in branch:
        etype = entry.get("type")
        if etype == "compaction":
            summary = entry.get("summary")
            if isinstance(summary, str) and summary.strip():
                msgs.append(Message(role="user", content=f"[之前的对话摘要] {summary}"))
                msgs.append(Message(role="assistant", content="好的，我了解了之前的对话内容。"))
            continue
        if etype != "message":
            continue
        m = entry.get("message")
        if not isinstance(m, dict):
            continue
        role = m.get("role")
        ts_ms = m.get("timestamp")
        created_at = (ts_ms / 1000.0) if isinstance(ts_ms, (int, float)) else None
        if role == "user":
            content = extract_text_content(m.get("content")).strip()
            if content:
                msgs.append(Message(role="user", content=content, created_at=created_at))
        elif role == "assistant":
            content = extract_text_content(m.get("content"))
            content = content.strip()
            if content or m.get("stopReason") == "aborted":
                thought = ""
                blocks = m.get("content")
                if isinstance(blocks, list):
                    thought = "\n".join(
                        b.get("thinking", "") for b in blocks
                        if isinstance(b, dict) and b.get("type") == "thinking" and isinstance(b.get("thinking"), str)
                    ).strip()
                u = m.get("usage") if isinstance(m.get("usage"), dict) else {}
                usage = {
                    "input": u.get("input", 0) or 0,
                    "output": u.get("output", 0) or 0,
                    "cache": (u.get("cacheRead", 0) or 0) + (u.get("cacheWrite", 0) or 0),
                } if u else None
                msgs.append(Message(role="assistant", content=content, thought=thought or None, usage=usage, created_at=created_at))
        elif role == "toolResult":
            # Pair tool results into the preceding assistant turn context lightly.
            txt = extract_text_content(m.get("content")).strip()
            if txt:
                msgs.append(Message(role="user", content=f"[工具结果 {m.get('toolName', '')}] {txt[:4000]}", created_at=created_at))
    # Ensure valid user/assistant alternation pairs for context builders.
    clean: list[Message] = []
    for m in msgs:
        if clean and clean[-1].role == m.role:
            clean[-1].content = f"{clean[-1].content}\n\n{m.content}"
        else:
            clean.append(m)
    if clean and clean[-1].role == "user":
        clean.pop()
    return clean


class PiSessionFile:
    """Manages one Pi `.jsonl` session file with tree-linked entries."""

    def __init__(
        self,
        path: Path,
        cwd: str,
        session_id: str,
        ethan_session_id: str,
        provider: str,
        model_id: str,
        thinking_level: str = "off",
        create_new: bool = False,
        parent_session: str | None = None,
        fork_of: str | None = None,
    ) -> None:
        self.path = Path(path)
        self.cwd = cwd
        self.session_id = session_id
        self.ethan_session_id = ethan_session_id
        self.provider = provider
        self.model_id = model_id
        self.thinking_level = thinking_level
        self.entries: list[dict[str, Any]] = []
        self.by_id: dict[str, dict[str, Any]] = {}
        self.leaf_id: str | None = None
        self._used_ids: set[str] = set()

        if not create_new and self.path.exists():
            loaded = load_jsonl(self.path)
            if loaded and loaded[0].get("type") == "session":
                self.entries = loaded
                header = self.entries[0]
                self.session_id = str(header.get("id") or session_id)
                if isinstance(header.get("cwd"), str) and header["cwd"]:
                    # Keep header cwd for directory consistency unless explicit cwd differs
                    pass
                self._reindex()
                return

        self.path.parent.mkdir(parents=True, exist_ok=True)
        header: dict[str, Any] = {
            "type": "session",
            "version": 3,
            "id": self.session_id,
            "timestamp": now_iso(),
            "cwd": self.cwd,
        }
        if parent_session:
            header["parentSession"] = parent_session
        self.entries = [header]
        self._append_entry_raw({
            "type": "model_change",
            "provider": self.provider,
            "modelId": self.model_id,
        })
        self._append_entry_raw({
            "type": "thinking_level_change",
            "thinkingLevel": self.thinking_level,
        })
        self._flush_all()
        # Persist ethan_session_id in a custom metadata entry (ignored by Pi LLM context & Orca history).
        self._append_entry_raw({
            "type": "custom",
            "customType": "ethan_session_id",
            "data": {"ethanSessionId": ethan_session_id},
        })
        if fork_of:
            self._append_entry_raw({
                "type": "custom",
                "customType": "forked_from",
                "data": {"source": fork_of},
            })

    def _reindex(self) -> None:
        self.by_id.clear()
        self._used_ids.clear()
        self.leaf_id = None
        for e in self.entries:
            if e.get("type") == "session":
                continue
            eid = e.get("id")
            if isinstance(eid, str):
                self.by_id[eid] = e
                self._used_ids.add(eid)
                self.leaf_id = eid

    @property
    def persisted_messages(self) -> list[dict[str, Any]]:
        return [e["message"] for e in active_branch_entries(self.entries) if e.get("type") == "message" and isinstance(e.get("message"), dict)]

    def _next_parent(self) -> str | None:
        return self.leaf_id

    def _append_entry_raw(self, partial: dict[str, Any]) -> dict[str, Any]:
        eid = short_entry_id(self._used_ids)
        entry = {
            **partial,
            "id": eid,
            "parentId": self.leaf_id,
            "timestamp": now_iso(),
        }
        # Pi orders keys type, id, parentId, timestamp, ... — dict order doesn't affect parsers.
        self.entries.append(entry)
        self.by_id[eid] = entry
        self.leaf_id = eid
        self._append_disk(entry)
        return entry

    def _append_disk(self, entry: dict[str, Any]) -> None:
        with open(self.path, "a", encoding="utf-8") as f:
            f.write(json.dumps(entry, ensure_ascii=False) + "\n")

    def _flush_all(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with open(self.path, "w", encoding="utf-8") as f:
            for e in self.entries:
                f.write(json.dumps(e, ensure_ascii=False) + "\n")

    def set_ethan_session_id(self, ethan_session_id: str) -> None:
        self.ethan_session_id = ethan_session_id
        self._append_entry_raw({
            "type": "custom",
            "customType": "ethan_session_id",
            "data": {"ethanSessionId": ethan_session_id},
        })

    def record_model(self, provider: str, model_id: str) -> None:
        if provider != self.provider or model_id != self.model_id:
            self.provider, self.model_id = provider, model_id
            self._append_entry_raw({"type": "model_change", "provider": provider, "modelId": model_id})

    def record_thinking_level(self, level: str) -> None:
        if level != self.thinking_level:
            self.thinking_level = level
            self._append_entry_raw({"type": "thinking_level_change", "thinkingLevel": level})

    def append_session_info(self, name: str) -> None:
        if name:
            self._append_entry_raw({"type": "session_info", "name": name})

    def append_compaction(self, summary: str, tokens_before: int, first_kept_entry_id: str | None = None) -> str:
        if not first_kept_entry_id:
            first_kept_entry_id = self.leaf_id or ""
        entry = self._append_entry_raw({
            "type": "compaction",
            "summary": summary or "(compacted)",
            "firstKeptEntryId": first_kept_entry_id,
            "tokensBefore": max(0, int(tokens_before)),
        })
        return entry["id"]

    def append_user_message(self, text: str, images: list[dict] | None = None) -> tuple[str, dict[str, Any]]:
        content: list[dict[str, Any]] = [{"type": "text", "text": text}]
        for img in images or []:
            data = img.get("data", "")
            if data:
                content.append({"type": "image", "data": data, "mimeType": img.get("mimeType") or img.get("media_type") or "image/png"})
        msg = {"role": "user", "content": content, "timestamp": int(time.time() * 1000)}
        entry = self._append_entry_raw({"type": "message", "message": msg})
        return entry["id"], msg

    def append_assistant_message(
        self,
        text: str,
        thinking: str = "",
        tool_calls: list[dict] | None = None,
        tool_results: list[dict] | None = None,
        usage: dict | None = None,
        stop_reason: str = "stop",
        error_message: str | None = None,
        provider: str | None = None,
        model: str | None = None,
    ) -> tuple[str, dict[str, Any]]:
        content: list[dict[str, Any]] = []
        if thinking:
            content.append({"type": "thinking", "thinking": thinking})
        if text:
            content.append({"type": "text", "text": text})
        for tc in tool_calls or []:
            args = tc.get("arguments", {})
            if isinstance(args, str):
                try:
                    args = json.loads(args)
                except json.JSONDecodeError:
                    args = {"raw": args}
            content.append({"type": "toolCall", "id": tc.get("id") or short_entry_id(set()), "name": tc.get("name", "tool"), "arguments": args})
        u = usage or {}
        inp = int(u.get("input", u.get("input_tokens", 0)) or 0)
        out = int(u.get("output", u.get("output_tokens", 0)) or 0)
        cr = int(u.get("cache_read", u.get("cacheRead", u.get("cache", 0))) or 0)
        cw = int(u.get("cache_write", u.get("cacheWrite", 0)) or 0)
        msg: dict[str, Any] = {
            "role": "assistant",
            "content": content,
            "api": "openai-completions",
            "provider": provider or self.provider,
            "model": model or self.model_id,
            "usage": {
                "input": inp,
                "output": out,
                "cacheRead": cr,
                "cacheWrite": cw,
                "totalTokens": inp + out + cr + cw,
                "cost": {"input": 0.0, "output": 0.0, "cacheRead": 0.0, "cacheWrite": 0.0, "total": 0.0},
            },
            "stopReason": stop_reason,
            "timestamp": int(time.time() * 1000),
        }
        if error_message:
            msg["errorMessage"] = error_message
        entry = self._append_entry_raw({"type": "message", "message": msg})
        last_tool_results: list[tuple[str, dict[str, Any]]] = []
        for tr in tool_results or []:
            tr_msg = {
                "role": "toolResult",
                "toolCallId": tr.get("toolCallId") or tr.get("id") or "",
                "toolName": tr.get("toolName") or tr.get("name") or "",
                "content": [{"type": "text", "text": str(tr.get("output", tr.get("content", "")))}],
                "isError": bool(tr.get("isError", False)),
                "timestamp": int(time.time() * 1000),
            }
            tr_entry = self._append_entry_raw({"type": "message", "message": tr_msg})
            last_tool_results.append((tr_entry["id"], tr_msg))
        return entry["id"], msg


def find_session_file_by_id(session_arg: str, cwd: str, root: Path) -> Path | None:
    """Resolve `--session <id-or-prefix-or-path>` to an existing `.jsonl` file."""
    arg = session_arg.strip()
    p = Path(arg).expanduser()
    if arg.endswith(".jsonl") or "/" in arg or "\\" in arg:
        if p.exists() and p.is_file():
            return p.resolve()
        # If user passed a non-existent .jsonl path, keep it as an explicit target path.
        if arg.endswith(".jsonl"):
            return None
        return None
    # 1) Prefer jsonl header ethan_session_id match or session_id match in current project dir
    from ethan.pi_bridge.cli_args import encode_cwd

    candidates: list[Path] = []
    local_dir = root / encode_cwd(cwd)
    if local_dir.is_dir():
        candidates.extend(sorted(local_dir.glob("*.jsonl"), key=lambda x: x.stat().st_mtime, reverse=True))
    # Also check root directly (explicit session_dir) and recursive under root
    candidates.extend(sorted(root.glob("*.jsonl"), key=lambda x: x.stat().st_mtime, reverse=True) if root.is_dir() else [])
    if root.is_dir():
        all_jsonl = sorted(root.rglob("*.jsonl"), key=lambda x: x.stat().st_mtime, reverse=True)
        candidates.extend(all_jsonl)

    seen: set[Path] = set()
    exact: list[Path] = []
    prefix: list[Path] = []
    for f in candidates:
        if f in seen:
            continue
        seen.add(f)
        hdr = read_header(f)
        hid = str(hdr.get("id", "")) if hdr else ""
        stem = f.stem
        tail_id = stem.split("_", 1)[1] if "_" in stem else stem
        if arg in (hid, tail_id) or (hdr and hdr.get("ethanSessionId") == arg):
            exact.append(f)
        elif hid.startswith(arg) or tail_id.startswith(arg):
            prefix.append(f)
    return exact[0] if exact else (prefix[0] if prefix else None)


def read_ethan_session_id_from_jsonl(path: Path) -> str | None:
    for e in load_jsonl(path):
        if e.get("type") == "custom" and e.get("customType") == "ethan_session_id":
            data = e.get("data") or {}
            if isinstance(data.get("ethanSessionId"), str):
                return data["ethanSessionId"]
        if e.get("type") == "session":
            for key in ("ethanSessionId", "ethan_session_id"):
                if isinstance(e.get(key), str):
                    return e[key]
    return None


def build_get_entries_response(entries: list[dict[str, Any]], since: str | None = None) -> dict[str, Any]:
    """Build Pi RPC `get_entries` response `{entries: [{id, parentId, type}], leafId}`."""
    non_header = [e for e in active_branch_entries(entries)]
    if since is not None:
        idx = next((i for i, e in enumerate(non_header) if e.get("id") == since), -1)
        if idx == -1:
            raise ValueError(f"Entry not found: {since}")
        non_header = non_header[idx + 1:]
    rows = [
        {
            "type": e.get("type", "message"),
            "id": str(e["id"]),
            "parentId": e.get("parentId") if isinstance(e.get("parentId"), str) and e.get("parentId") else None,
        }
        for e in non_header if "id" in e
    ]
    all_ids = [str(e["id"]) for e in active_branch_entries(entries) if "id" in e]
    return {"entries": rows, "leafId": all_ids[-1] if all_ids else None}
