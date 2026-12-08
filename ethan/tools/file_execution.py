"""Deterministic local file write harness; receipts describe evidence, not model claims."""
from __future__ import annotations

import hashlib
import json
import threading
from pathlib import Path

_LOCK = threading.RLock()


def digest(data: bytes | None) -> str:
    return hashlib.sha256(data).hexdigest() if data is not None else "missing"


def receipt(status: str, path: Path, **fields) -> str:
    return json.dumps({"status": status, "path": str(path), **fields}, ensure_ascii=False)


def execute_file_change(
    path: Path, content: str, *, append: bool = False, preview: bool = False,
    expected_sha256: str | None = None, original_sha256: str | None = None,
    cancel_event: threading.Event | None = None,
) -> str:
    """Validate before mutation and reread exact bytes after closing the writer.

    The process-local lock serializes these tool writes, not external editors. Optional
    expected_sha256 binds execution to the preview's observed file version; callers
    doing read/modify/write also supply original_sha256 to prevent stale edits.
    """
    if not isinstance(append, bool) or not isinstance(preview, bool):
        return receipt("rejected", path, executed=False, verified=False, reason="invalid_boolean_parameter")
    with _LOCK:
        if cancel_event is not None and cancel_event.is_set():
            return receipt("rejected", path, executed=False, verified=False, reason="cancelled_before_write")
        try:
            before = path.read_bytes() if path.exists() else None
            before_hash = digest(before)
            for expected in (expected_sha256, original_sha256):
                if expected is not None and expected != before_hash:
                    return receipt("rejected", path, reason="file_version_changed", executed=False,
                                   expected_sha256=expected, actual_sha256=before_hash)
            payload = content.encode("utf-8")
            intended = (before or b"") + payload if append else payload
            plan = {"before_sha256": before_hash, "expected_sha256": before_hash,
                    "after_sha256": digest(intended), "bytes": len(intended),
                    "operation": "append" if append else "write"}
            if preview:
                return receipt("preview", path, executed=False, verified=False, **plan)
            # Recheck immediately before opening. External processes are not locked.
            current = path.read_bytes() if path.exists() else None
            if digest(current) != before_hash:
                return receipt("rejected", path, reason="file_version_changed", executed=False)
            if cancel_event is not None and cancel_event.is_set():
                return receipt("rejected", path, executed=False, verified=False, reason="cancelled_before_write")
            path.parent.mkdir(parents=True, exist_ok=True)
            # Append must never truncate previously persisted bytes on failure.
            mode = "ab" if append else "xb" if before is None else "wb"
            with path.open(mode) as writer:
                writer.write(payload if append else intended)
        except Exception as exc:
            # Opening/truncation may already have happened; don't assert no write.
            return receipt("failed", path, verified=False, reason=str(exc))
        try:
            observed = path.read_bytes()
        except Exception as exc:
            return receipt("unverified", path, executed=True, verified=False,
                           reason="readback_failed", detail=str(exc), **plan)
        if observed != intended:
            return receipt("unverified", path, executed=True, verified=False,
                           reason="readback_mismatch", observed_sha256=digest(observed), **plan)
        return receipt("verified", path, executed=True, verified=True,
                       evidence="exact_byte_readback", **plan)
