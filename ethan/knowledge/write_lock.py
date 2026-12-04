"""Serialize local writes across backend instances in this process.

Locks are keyed by canonical root (the whole vault for Obsidian). They are
reentrant because append delegates to update. Other processes/editors do not
participate; add additionally uses exclusive creation to avoid overwriting them.
"""
import threading
from functools import wraps
from pathlib import Path

_LOCKS: dict[Path, threading.RLock] = {}
_GUARD = threading.Lock()


def local_write(method):
    """Hold the root lock around the complete read-modify-write operation."""
    @wraps(method)
    def wrapped(self, *args, **kwargs):
        root = Path(getattr(self, "_vault", self._dir)).resolve()
        with _GUARD:
            lock = _LOCKS.setdefault(root, threading.RLock())
        with lock:
            return method(self, *args, **kwargs)
    return wrapped


def create_note(directory: Path, slug: str, text: str) -> Path:
    """Reserve a filename atomically, retrying collisions without truncation."""
    number = 0
    while True:
        suffix = f"-{number}" if number else ""
        path = directory / f"{slug}{suffix}.md"
        try:
            stream = path.open("x", encoding="utf-8")
        except FileExistsError:
            number += 1
            continue
        with stream:
            stream.write(text)
        return path
