"""Serve committed WAL snapshots while one background worker refreshes an index."""
import sqlite3
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from copy import copy

_POOL = ThreadPoolExecutor(max_workers=1, thread_name_prefix="knowledge-sync")
_GUARD = threading.Lock()
_STATES = {}
_GENERATIONS = {}


def invalidate_snapshot(index):
    with _GUARD:
        key = str(index.db_path)
        _GENERATIONS[key] = _GENERATIONS.get(key, 0) + 1


def snapshot_reader(index):
    reader = copy(index)
    reader._lock = threading.RLock()
    reader._db = sqlite3.connect(f"{index.db_path.as_uri()}?mode=ro", uri=True,
                                 timeout=1, check_same_thread=False)
    reader._db.row_factory = sqlite3.Row
    # Never invoke filesystem synchronization on the serving connection.
    reader.sync = lambda *args, **kwargs: 0
    # Caches are connection-local: data_version is not comparable across connections.
    reader.__dict__.pop("_lexical_cache", None)
    reader.__dict__.pop("_field_cache", None)
    reader.__dict__.pop("_vector_cache", None)
    return reader


def request_refresh(index):
    key = str(index.db_path)
    with _GUARD:
        state = _STATES.setdefault(key, {"running": False, "last": 0., "error": "", "revision": -1})
        # Invalidation is observed independently of the worker's last successful scan.
        revision = _GENERATIONS.get(key, 0)
        dirty = revision != state["revision"]
        retry_delay = max(60.0, index.ttl) if state["error"] else index.ttl
        if not state["running"] and (dirty or time.monotonic() - state["last"] >= retry_delay):
            state["running"] = True
            state["error"] = ""
            state["revision"] = revision
            _POOL.submit(_refresh, index, state, revision)
        return dict(state)


def _refresh(index, state, revision):
    from .index import KnowledgeIndex
    worker = None
    try:
        worker = KnowledgeIndex(index.root, index.db_path, index.parse_file,
                                ttl=index.ttl, count_tokens=index._count_tokens)
        worker.sync()
        with _GUARD:
            state["last"] = time.monotonic()
            # Invalidation during a refresh remains pending for the next query.
            state["revision"] = revision
    except Exception as exc:
        from .index import _SyncLockBusy

        with _GUARD:
            if isinstance(exc, _SyncLockBusy):
                # Another process owns the sync. Not a real failure: keep the
                # revision dirty and last=0 so the next request schedules a
                # worker that waits on the flock again.
                state["error"] = ""
                state["revision"] = -1
                state["last"] = 0.0
            else:
                state["error"] = f"{type(exc).__name__}: {exc}"
                state["last"] = time.monotonic()
    finally:
        if worker:
            worker.close()
        with _GUARD:
            state["running"] = False


def search_snapshot(index, query, limit=5, mode="keyword", **filters):
    if not index.root.is_dir():
        raise FileNotFoundError("knowledge directory is unavailable")
    # No committed document snapshot exists on a fresh database. Bootstrap once
    # rather than reporting empty results as a completed search.
    probe = snapshot_reader(index)
    try:
        empty = not probe._db.execute("SELECT 1 FROM docs LIMIT 1").fetchone()
    finally:
        probe.close()
    if empty:
        try:
            index.sync()
        except Exception as exc:
            # Another process (maintenance script) is already synchronizing
            # this same index. Do not turn bootstrap into a 500: schedule the
            # background worker (which waits on the same flock) and report
            # "building" with the empty committed snapshot.
            from .index import _SyncLockBusy

            if not isinstance(exc, _SyncLockBusy):
                raise
            # Mark the revision as unseen so request_refresh() below submits
            # our own background worker, which blocks on the same flock and
            # converges once the external holder finishes.
            with _GUARD:
                state = _STATES.setdefault(
                    str(index.db_path),
                    {"running": False, "last": 0.0, "error": "", "revision": -1})
                state["error"] = ""
                state["revision"] = -1
        else:
            with _GUARD:
                _STATES[str(index.db_path)] = {
                    "running": False, "last": time.monotonic(), "error": "",
                    "revision": _GENERATIONS.get(str(index.db_path), 0)}
    state = request_refresh(index)
    reader = snapshot_reader(index)
    try:
        count = reader._db.execute("SELECT COUNT(*) FROM docs").fetchone()[0]
        results = reader.search(query, limit=limit, mode=mode, **filters)
    finally:
        reader.close()
    status = {"state": "failed" if state["error"] else "building" if not count else
              "refreshing" if state["running"] else "ready",
              "may_be_stale": bool(state["running"] or state["error"]),
              "error": state["error"]}
    return results, status
