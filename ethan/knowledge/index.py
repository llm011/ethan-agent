"""Independent, read-only-to-vault SQLite knowledge retrieval.

API: KnowledgeIndex(root, db_path, parse_file), sync(), search(), read(),
build_vectors(). Cold sync builds keywords only; embeddings are explicit work.
All operations share a process-local DB-path RLock plus SQLite transactions;
sync additionally takes a cross-process flock so concurrent full scans cannot
race identity assignment. The DB is bound to one canonical root, never the
shared memory database.

Sync is deliberately resumable and bounded: the vault is scanned completely
first (no write transaction held), then documents are replaced one-by-one in
small committed batches. A scan that fails never reaches the deletion phase,
so an interrupted/incomplete scan cannot purge the index. Interrupting a batch
commits only the batches already durable; re-running sync converges.
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import sqlite3
import threading
import time
import uuid
from collections import Counter
from contextlib import contextmanager
from dataclasses import asdict
from pathlib import Path
from typing import Callable
from urllib.parse import urlsplit, urlunsplit

from .chunk import chunk_markdown, keywords
from .contracts import KnowledgeItem
from .index_vectors import EmbeddingUnavailable, VectorEncoder, build_vectors, vector_scores

_LOCKS: dict[str, threading.RLock] = {}
_LOCKS_GUARD = threading.Lock()

#: Per-document work stays atomic; these bounds only cap how many documents /
#: postings share one SQLite transaction and how large the WAL can grow
#: between commits. A single oversized document is never split.
_SYNC_DOC_BATCH = 128
_SYNC_POSTING_BATCH = 50_000
_DELETE_DOC_BATCH = 64
_STAT_BATCH = 500
#: How long a sync waits for another process's full scan to finish. Bounded
#: batches keep a normal cold sync well under this; a crashed holder releases
#: the kernel flock immediately. Callers already serve stale snapshots while
#: waiting, so a timeout only matters under genuinely stuck writers.
_SYNC_LOCK_TIMEOUT = 300.0


class _SyncLockBusy(RuntimeError):
    """Another process is synchronizing this same index."""


@contextmanager
def _cross_process_sync_lock(db_path: Path, timeout: float | None = None):
    """Serialize whole sync scans across processes with a flock sidecar.

    The process-local RLock only covers threads in one process; two ethan
    processes (the launchd service + maintenance script, or two worktrees)
    could otherwise both scan and assign identities. Wait for the holder:
    skipping the scan entirely would let a second process delete/move rows
    based on a snapshot taken before the first process committed. The kernel
    releases the lock on crash/exit, so an interrupted run never leaves a
    stale lock.

    On platforms without fcntl we degrade to the previous behavior (SQLite
    ``BEGIN IMMEDIATE`` still serializes writers, though identity resolution
    may race).
    """
    if timeout is None:
        timeout = _SYNC_LOCK_TIMEOUT
    try:
        import fcntl
    except ImportError:  # pragma: no cover - Windows
        yield
        return
    lock_path = db_path.with_name(db_path.name + ".sync-lock")
    try:
        fd = os.open(lock_path, os.O_RDWR | os.O_CREAT, 0o644)
    except OSError:
        logging.getLogger(__name__).warning(
            "cannot create knowledge sync lock %s; falling back to SQLite locking", lock_path,
            exc_info=True)
        yield
        return
    deadline = time.monotonic() + max(0.0, timeout)
    acquired = False
    try:
        while True:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                acquired = True
                break
            except OSError:
                if time.monotonic() >= deadline:
                    raise _SyncLockBusy(
                        f"another sync is still running for {db_path} after {timeout:.0f}s"
                    ) from None
                time.sleep(0.2)
        try:
            os.ftruncate(fd, 0)
            os.lseek(fd, 0, os.SEEK_SET)
            os.write(fd, f"{os.getpid()}\n".encode("ascii"))
        except OSError:
            pass
        yield
    finally:
        if acquired:
            try:
                fcntl.flock(fd, fcntl.LOCK_UN)
            except OSError:
                pass
        os.close(fd)


class StaleChunkError(ValueError):
    """The document changed or disappeared since this chunk ref was issued."""


def _url(value) -> str:
    if not isinstance(value, str):
        return ""
    try:
        parts = urlsplit(value.strip())
        if parts.scheme not in ("http", "https") or not parts.hostname or parts.username:
            return ""
        # Preserve query: it may be the document ID. Fragment is not identity.
        return urlunsplit((parts.scheme.lower(), parts.netloc.lower(), parts.path or "/",
                           parts.query, ""))
    except ValueError:
        return ""


def _frontmatter(text: str) -> dict:
    if not re.match(r"\A---\s*\n", text):
        return {}
    parts = re.split(r"(?m)^---\s*$", text, maxsplit=2)
    if len(parts) < 3:
        return {}
    import yaml
    try:
        value = yaml.safe_load(parts[1])
        return value if isinstance(value, dict) else {}
    except yaml.YAMLError:
        return {}


def _default_parser(path: Path) -> KnowledgeItem:
    text = path.read_text(encoding="utf-8")
    fm = _frontmatter(text)
    if fm:
        text = re.split(r"(?m)^---\s*$", text, maxsplit=2)[-1].strip()
    title = str(fm.get("title") or path.stem)
    heading = re.search(r"(?m)^#\s+(.+)$", text)
    if heading and not fm.get("title"):
        title = heading.group(1).strip()
    tags = fm.get("tags", [])
    if isinstance(tags, str):
        tags = [t.strip() for t in tags.split(",") if t.strip()]
    return KnowledgeItem(title=title, content=text, source=str(path),
                         tags=[str(t) for t in tags] if isinstance(tags, list) else [])


class KnowledgeIndex:
    def __init__(self, root: Path, db_path: Path,
                 parse_file: Callable[[Path], KnowledgeItem | None] | None = None,
                 *, ttl: float = 5.0, embedder=None, model_id: str = "",
                 count_tokens=None):
        self.root = Path(root).resolve()
        self.db_path = Path(db_path).resolve()
        if self.db_path.name in {"memory.db", "sessions.db"}:
            raise ValueError("knowledge index requires a dedicated database")
        if self.db_path.is_relative_to(self.root):
            raise ValueError("index DB must be outside the read-only vault")
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        with _LOCKS_GUARD:
            self._lock = _LOCKS.setdefault(str(self.db_path), threading.RLock())
        self.parse_file = parse_file or _default_parser
        self.ttl = max(0.0, ttl)
        self._last_sync = float("-inf")
        self._count_tokens = count_tokens
        self._encoder = VectorEncoder(embedder, model_id)
        self._db = sqlite3.connect(self.db_path, timeout=30, check_same_thread=False)
        self._db.row_factory = sqlite3.Row
        with self._lock, self._db:
            self._db.execute("PRAGMA foreign_keys=ON")
            self._db.execute("PRAGMA journal_mode=WAL")
            self._db.executescript("""
                CREATE TABLE IF NOT EXISTS meta(key TEXT PRIMARY KEY,value TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS docs(
                    path TEXT PRIMARY KEY,doc_id TEXT NOT NULL,copy_id TEXT NOT NULL,
                    hash TEXT NOT NULL,mtime INTEGER,size INTEGER,ctime INTEGER,
                    identity TEXT,url TEXT,date TEXT,source_type TEXT,item TEXT);
                CREATE INDEX IF NOT EXISTS docs_id ON docs(doc_id);
                CREATE INDEX IF NOT EXISTS docs_scan ON docs(path,doc_id,copy_id,hash,mtime,size,ctime,identity,date,source_type);
                CREATE INDEX IF NOT EXISTS docs_title ON docs(path,json_extract(item,'$.title'));
                CREATE TABLE IF NOT EXISTS chunks(
                    ref TEXT PRIMARY KEY,path TEXT REFERENCES docs(path) ON DELETE CASCADE,
                    ordinal INTEGER,paragraph INTEGER,section TEXT,text TEXT,
                    embedding_text TEXT,length INTEGER);
                CREATE INDEX IF NOT EXISTS chunks_path ON chunks(path);
                CREATE INDEX IF NOT EXISTS chunks_metadata ON chunks(ref,path,length);
                CREATE INDEX IF NOT EXISTS chunks_neighbors ON chunks(path,ordinal);
                CREATE TABLE IF NOT EXISTS postings(
                    term TEXT,ref TEXT REFERENCES chunks(ref) ON DELETE CASCADE,tf INTEGER,
                    PRIMARY KEY(term,ref));
                CREATE INDEX IF NOT EXISTS postings_ref ON postings(ref);
                CREATE INDEX IF NOT EXISTS postings_lookup ON postings(term,ref,tf);
                CREATE TABLE IF NOT EXISTS vectors(
                    ref TEXT PRIMARY KEY REFERENCES chunks(ref) ON DELETE CASCADE,
                    vector TEXT);
            """)
            bound = self._meta("root")
            if bound and bound != str(self.root):
                raise ValueError("database is bound to another knowledge root")
            self._set_meta("root", str(self.root))
            self.scope = hashlib.sha256(str(self.root).encode()).hexdigest()[:16]

    def _meta(self, key: str) -> str:
        row = self._db.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
        return row[0] if row else ""

    def _set_meta(self, key: str, value: str) -> None:
        self._db.execute("INSERT OR REPLACE INTO meta VALUES (?,?)", (key, value))

    def close(self) -> None:
        with self._lock:
            self._db.close()

    def _safe(self, source: str | Path) -> Path:
        path = Path(source)
        if not path.is_absolute():
            path = self.root / path
        if not path.resolve().is_relative_to(self.root):
            raise ValueError("path outside knowledge root")
        # Do not index symlinks, including parent directories, even internal ones.
        current = path
        while current != self.root and current.is_relative_to(self.root):
            if current.is_symlink():
                raise ValueError("symlink knowledge paths are not permitted")
            current = current.parent
        return path.resolve()

    @staticmethod
    def _signature(path: Path) -> tuple[int, int, int]:
        stat = path.stat()
        return stat.st_mtime_ns, stat.st_size, stat.st_ctime_ns

    def invalidate(self) -> None:
        """Bypass the next scan TTL without forcing a full-vault hash pass."""
        with self._lock:
            self._last_sync = float("-inf")
            from .background_sync import invalidate_snapshot

            invalidate_snapshot(self)

    def sync(self, force: bool = False) -> int:
        """Stat scan per TTL; hash only changed stats, or every file with force.

        ctime catches same-size rewrites with restored mtime. force additionally
        detects edits on filesystems with insufficient timestamp granularity.

        Durability model (bounded batches):
        * The whole vault is scanned *before* any deletion. A scan error or a
          file changing during parsing raises and never reaches the removal
          phase, so an incomplete/unreadable scan cannot purge the index.
        * Writes commit in small batches; each document's docs/chunks/postings
          rows commit atomically. Killing the process mid-sync leaves only
          committed batches, and the next run resumes idempotently because
          unchanged signatures are skipped.
        * A cross-process flock serializes scans of the same DB; SQLite
          ``BEGIN IMMEDIATE`` remains the in-DB guard.
        Missing/unreadable root fails rather than purging the whole index.
        """
        started = time.perf_counter()
        with self._lock:
            if not force and time.monotonic() - self._last_sync < self.ttl:
                return 0
            if not self.root.is_dir():
                raise FileNotFoundError(f"knowledge root unavailable: {self.root}")
            # Block (not fail) when another process is syncing this same index:
            # waiting outside the SQLite transaction keeps WAL small.
            with _cross_process_sync_lock(
                    self.db_path, _SYNC_LOCK_TIMEOUT):
                old = self._load_docs_snapshot()
                scanned_started = time.perf_counter()
                paths: set[str] = set()
                stat_updates: list[tuple[tuple[int, int, int], str]] = []
                changed: list[tuple] = []
                for candidate in sorted(self.root.rglob("*")):
                    if candidate.suffix.lower() != ".md":
                        continue
                    try:
                        path = self._safe(candidate)
                    except ValueError:
                        # Symlinks/outside-root are intentionally not indexed;
                        # they count as absent so stale rows are retired.
                        continue
                    if not path.is_file():
                        continue
                    key = str(path)
                    # Present on disk for this complete scan; parser failure
                    # must NOT make the path look deleted (see below).
                    paths.add(key)
                    signature = self._signature(path)
                    previous = old.get(key)
                    if not force and previous and signature == (
                            previous["mtime"], previous["size"], previous["ctime"]):
                        continue
                    raw = path.read_bytes()
                    digest = hashlib.sha256(raw).hexdigest()
                    if previous and digest == previous["hash"]:
                        stat_updates.append((signature, key))
                        continue
                    item = self.parse_file(path)
                    if self._signature(path) != signature:
                        raise RuntimeError(f"knowledge file changed during parsing: {path}")
                    if item is None:
                        # The parser could not read/interpret an existing file.
                        # Keep its previous document rather than treating a
                        # transient read/parse failure as a deletion.
                        continue
                    fm = _frontmatter(raw.decode("utf-8"))
                    explicit = fm.get("ethan_doc_id")
                    url = _url(fm.get("source")) or _url(fm.get("url")) or _url(item.source)
                    identity = "id:" + str(explicit).strip() if explicit else (
                        "url:" + url if url else "")
                    changed.append((key, signature, digest, item, fm, identity, url))
                parsed_done = time.perf_counter()

                # Only now, after a complete scan, may absent paths be removed.
                removed = {key: row for key, row in old.items() if key not in paths}
                new_hashes = Counter(entry[2] for entry in changed if entry[0] not in old)
                prepared = [self._prepare_document(
                    entry, old, removed, new_hashes) for entry in changed]

                self._commit_stat_updates(stat_updates)
                changed_count, moved_keys = self._commit_changed_documents(prepared)
                removed_count = self._commit_removals(removed, moved_keys)
                if changed_count or removed_count:
                    self._bump_vector_version()
                # Let SQLite checkpoint committed frames so a long cold sync
                # does not leave a multi-GB WAL behind. PASSIVE never blocks on
                # readers and only reclaims what is safe.
                try:
                    self._db.execute("PRAGMA wal_checkpoint(PASSIVE)")
                except sqlite3.DatabaseError:
                    logging.getLogger(__name__).debug("wal checkpoint skipped", exc_info=True)
                finished = time.perf_counter()
                self._last_sync = time.monotonic()
                logging.getLogger(__name__).info(
                    "Knowledge sync files=%d changed=%d removed=%d setup=%.3fs scan_parse=%.3fs index_write=%.3fs total=%.3fs batches=%d",
                    len(paths), len(changed), len(removed), scanned_started - started,
                    parsed_done - scanned_started, finished - parsed_done, finished - started,
                    max(1, (len(prepared) + len(removed)) // max(1, _SYNC_DOC_BATCH)),
                )
                return len(changed) + len(removed)

    def _load_docs_snapshot(self) -> dict[str, sqlite3.Row]:
        """Read the committed document snapshot in a short transaction."""
        self._db.execute("BEGIN")
        try:
            rows = self._db.execute(
                "SELECT path,doc_id,copy_id,hash,mtime,size,ctime,identity FROM docs"
            ).fetchall()
        finally:
            self._db.commit()
        return {row["path"]: row for row in rows}

    def _prepare_document(self, entry, old, removed, new_hashes) -> dict:
        key, signature, digest, item, fm, identity, url = entry
        previous = old.get(key)
        move_matches = [row for row in removed.values() if row["hash"] == digest]
        # Never claim move+edit support without explicit identity.
        moved = (move_matches[0] if len(move_matches) == 1
                 and new_hashes[digest] == 1 else None)
        if identity:
            doc_id = str(uuid.uuid5(uuid.NAMESPACE_URL, identity))
        elif previous and not previous["identity"]:
            doc_id = previous["doc_id"]
        elif moved and not moved["identity"]:
            doc_id = moved["doc_id"]
        else:
            doc_id = str(uuid.uuid4())
        copy_id = (previous or moved)["copy_id"] if previous or moved else str(uuid.uuid4())
        date = str(fm.get("created") or fm.get("date") or "")
        source_type = str(fm.get("source_type") or fm.get("type") or "")
        payload = {k: asdict(item)[k] for k in ("title", "content", "source", "tags")}
        chunks = chunk_markdown(item.content, count_tokens=self._count_tokens)
        return {
            "key": key, "signature": signature, "digest": digest, "doc_id": doc_id,
            "copy_id": copy_id, "identity": identity, "url": url, "date": date,
            "source_type": source_type,
            "payload": json.dumps(payload, ensure_ascii=False),
            "chunks": chunks, "item_title": item.title, "item_tags": list(item.tags),
            "moved_key": moved["path"] if moved else None,
        }

    def _commit_stat_updates(self, updates) -> int:
        """Persist timestamp-only changes in bounded batches."""
        if not updates:
            return 0
        done = 0
        for start in range(0, len(updates), _STAT_BATCH):
            batch = updates[start:start + _STAT_BATCH]
            self._db.execute("BEGIN IMMEDIATE")
            try:
                self._db.executemany(
                    "UPDATE docs SET mtime=?,size=?,ctime=? WHERE path=?",
                    [(*signature, key) for signature, key in batch])
                self._db.commit()
            except Exception:
                self._db.rollback()
                raise
            done += len(batch)
        return done

    def _commit_changed_documents(self, prepared) -> tuple[int, set[str]]:
        """Commit documents in batches; each document's child rows are atomic."""
        moved_keys: set[str] = set()
        count = 0
        for start in range(0, len(prepared), _SYNC_DOC_BATCH):
            batch = prepared[start:start + _SYNC_DOC_BATCH]
            self._db.execute("BEGIN IMMEDIATE")
            try:
                for doc in batch:
                    # A moved path is a removed row in the same scan. Delete it
                    # inside this batch so the move + replacement commits as
                    # one unit together with the new document.
                    if doc["moved_key"]:
                        self._db.execute("DELETE FROM docs WHERE path=?", (doc["moved_key"],))
                        moved_keys.add(doc["moved_key"])
                    self._db.execute("DELETE FROM docs WHERE path=?", (doc["key"],))
                    self._db.execute(
                        "INSERT INTO docs VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                        (doc["key"], doc["doc_id"], doc["copy_id"], doc["digest"],
                         *doc["signature"], doc["identity"], doc["url"], doc["date"],
                         doc["source_type"], doc["payload"]))
                    posting_rows: list[tuple[str, str, int]] = []
                    chunk_rows = []
                    for chunk in doc["chunks"]:
                        ref = (f"kbc:{self.scope}:{doc['doc_id']}:{doc['copy_id']}:"
                               f"{doc['digest']}:{chunk.ordinal}")
                        terms = keywords(
                            doc["item_title"] + " " + " ".join(doc["item_tags"])
                            + " " + chunk.embedding_text)
                        chunk_rows.append(
                            (ref, doc["key"], chunk.ordinal, chunk.paragraph,
                             json.dumps(chunk.section), chunk.text,
                             chunk.embedding_text, sum(terms.values())))
                        posting_rows.extend(
                            (term, ref, tf) for term, tf in terms.items())
                    # One executemany per table per document keeps the document
                    # atomic while avoiding a SQLite statement call per chunk.
                    self._db.executemany(
                        "INSERT INTO chunks VALUES (?,?,?,?,?,?,?,?)", chunk_rows)
                    for offset in range(0, len(posting_rows), _SYNC_POSTING_BATCH):
                        self._db.executemany(
                            "INSERT INTO postings VALUES (?,?,?)",
                            posting_rows[offset:offset + _SYNC_POSTING_BATCH])
                    count += 1
                self._db.commit()
            except Exception:
                self._db.rollback()
                raise
        return count, moved_keys

    def _commit_removals(self, removed, skip_keys: set[str]) -> int:
        """Delete absent documents in small batches; FK cascades children."""
        keys = [key for key in removed if key not in skip_keys]
        count = 0
        for start in range(0, len(keys), _DELETE_DOC_BATCH):
            batch = keys[start:start + _DELETE_DOC_BATCH]
            self._db.execute("BEGIN IMMEDIATE")
            try:
                for key in batch:
                    self._db.execute("DELETE FROM docs WHERE path=?", (key,))
                self._db.commit()
            except Exception:
                self._db.rollback()
                raise
            count += len(batch)
        return count

    def _bump_vector_version(self) -> None:
        self._db.execute("BEGIN IMMEDIATE")
        try:
            self._set_meta("vector_version",
                           str(int(self._meta("vector_version") or "0") + 1))
            self._db.commit()
        except Exception:
            self._db.rollback()
            raise

    def build_vectors(self, limit: int = 256) -> int:
        return build_vectors(self, limit)

    def _keyword_scores(self, query: str, allowed: set[str]) -> dict[str, float]:
        from .ranking import keyword_scores

        return keyword_scores(self, query, allowed)

    @staticmethod
    def _decorate(row, content: str, refs: list[str], score=None, truncated=False) -> KnowledgeItem:
        payload = json.loads(row["item"])
        payload["content"] = content
        item = KnowledgeItem(**payload)
        # Coordinator extends contracts; dynamic fields keep older constructors compatible.
        item.doc_id = row["doc_id"]
        item.ref = "kb:" + row["scope"] + ":" + row["doc_id"]
        item.chunk_refs = refs
        item.score = score
        item.truncated = truncated
        return item

    def _scoped(self, row) -> dict:
        return dict(row) | {"scope": self.scope}

    def search(self, query: str, limit: int = 5, mode: str = "hybrid",
               before: str = "", after: str = "", source_type: str = "") -> list[KnowledgeItem]:
        from datetime import date
        for boundary in (before, after):
            if boundary:
                if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", boundary):
                    raise ValueError("date filters must be YYYY-MM-DD")
                try:
                    date.fromisoformat(boundary)
                except ValueError:
                    raise ValueError("invalid calendar date") from None
        if mode not in {"hybrid", "keyword", "semantic"}:
            raise ValueError("mode must be hybrid, keyword, or semantic")
        if not query.strip() or limit <= 0:
            return []
        started = time.perf_counter()
        self.sync()
        synced = time.perf_counter()
        with self._lock, self._db:
            locked = time.perf_counter()
            # Keep document metadata, scores, chunks and payloads in one WAL
            # snapshot even if another process synchronizes during retrieval.
            self._db.execute("BEGIN")
            docs = {row["path"]: row for row in self._db.execute(
                    "SELECT path,doc_id,hash,date,source_type FROM docs")
                    if (not before or row["date"] and row["date"][:10] <= before)
                    and (not after or row["date"] and row["date"][:10] >= after)
                    and (not source_type or row["source_type"] == source_type)}
            allowed = set(docs)
            lexical_started = time.perf_counter()
            lexical = self._keyword_scores(query, allowed) if mode != "semantic" else {}
            lexical_done = time.perf_counter()
            semantic = {}
            if mode != "keyword":
                try:
                    semantic = vector_scores(self, query, allowed)
                except EmbeddingUnavailable:
                    if mode == "semantic":
                        raise
            if mode == "semantic" and not semantic and not self._meta("vector_model"):
                raise EmbeddingUnavailable("vectors not built; schedule build_vectors first")
            semantic_done = time.perf_counter()
            from .ranking import document_ranking

            ranking = document_ranking(self, query, lexical, semantic, docs)
            results = []
            seen: set[str] = set()
            seen_hashes: set[str] = set()
            for ref, score in ranking:
                chunk = self._db.execute("SELECT * FROM chunks WHERE ref=?", (ref,)).fetchone()
                path = chunk["path"]
                row = docs[path]
                if path in seen or row["hash"] in seen_hashes:
                    continue
                seen.add(path)
                seen_hashes.add(row["hash"])
                neighbors = self._db.execute(
                    "SELECT * FROM chunks WHERE path=? AND ordinal BETWEEN ? AND ? ORDER BY ordinal",
                    (path, max(0, chunk["ordinal"] - 1), chunk["ordinal"] + 1)).fetchall()
                content = "\n\n".join(c["embedding_text"] for c in neighbors)
                # Load full JSON only for final selected hits, never candidates.
                payload = self._db.execute("SELECT item FROM docs WHERE path=?", (path,)).fetchone()
                if payload is None:
                    continue  # another process removed this document
                selected_row = self._scoped(row) | {"item": payload["item"]}
                item = self._decorate(selected_row, content[:6000],
                                      [c["ref"] for c in neighbors], score, True)
                # Keep the ranked, concrete copy addressable even when doc_id
                # corresponds to several local copies. Doc ref remains useful
                # for callers that intentionally want ambiguity detection.
                item.ref = ref
                results.append(item)
                if len(results) >= min(10, limit):
                    break
            logging.getLogger(__name__).info(
                "Knowledge search mode=%s query_chars=%d docs=%d hits=%d sync=%.3fs lock=%.3fs lexical=%.3fs semantic=%.3fs total=%.3fs",
                mode, len(query), len(docs), len(results), synced - started, locked - synced,
                lexical_done - lexical_started, semantic_done - lexical_done, time.perf_counter() - started,
            )
            return results

    def _resolve(self, source: str):
        chunk = None
        if source.startswith("kbc:"):
            parts = source.split(":")
            if len(parts) != 6 or parts[1] != self.scope:
                raise ValueError("invalid or foreign chunk reference")
            chunk = self._db.execute("SELECT * FROM chunks WHERE ref=?", (source,)).fetchone()
            if chunk is None:
                raise StaleChunkError("chunk reference expired; search again")
            rows = self._db.execute("SELECT * FROM docs WHERE path=?", (chunk["path"],)).fetchall()
        elif source.startswith("kb:"):
            parts = source.split(":")
            if len(parts) != 3 or parts[1] != self.scope:
                raise ValueError("invalid or foreign document reference")
            rows = self._db.execute("SELECT * FROM docs WHERE doc_id=?", (parts[2],)).fetchall()
        elif _url(source):
            rows = self._db.execute("SELECT * FROM docs WHERE url=?", (_url(source),)).fetchall()
        else:
            path = self._safe(source)
            rows = self._db.execute("SELECT * FROM docs WHERE path=?", (str(path),)).fetchall()
        if len(rows) > 1:
            raise ValueError("ambiguous document: multiple local copies; use a local path or chunk ref")
        return (rows[0] if rows else None), chunk

    def read(self, source: str, query: str = "", max_chars: int = 6000,
             full: bool = False, offset: int = 0) -> KnowledgeItem | None:
        if max_chars < 1 or offset < 0:
            raise ValueError("max_chars must be positive and offset nonnegative")
        max_chars = min(max_chars, 100000)
        self.sync()
        with self._lock, self._db:
            self._db.execute("BEGIN")
            row, selected = self._resolve(source)
            if row is None:
                return None
            path = self._safe(row["path"])
            try:
                digest = hashlib.sha256(path.read_bytes()).hexdigest()
            except FileNotFoundError:
                if selected:
                    raise StaleChunkError("chunk document disappeared")
                return None
            if digest != row["hash"]:
                self._db.rollback()
                self.sync(force=True)
                self._db.execute("BEGIN")
                if selected:
                    raise StaleChunkError("chunk document changed; search again")
                row, selected = self._resolve(source)
                if row is None:
                    return None
            chunks = self._db.execute("SELECT * FROM chunks WHERE path=? ORDER BY ordinal",
                                      (row["path"],)).fetchall()
            total = json.loads(row["item"])["content"]
            if full:
                return self._decorate(self._scoped(row), total, [], truncated=False)
            if selected is None and query:
                scores = self._keyword_scores(query, {row["path"]})
                selected = max(chunks, key=lambda c: scores.get(c["ref"], 0), default=None)
            center = selected["ordinal"] if selected else 0
            evidence = [c for c in chunks if max(0, center - 1) <= c["ordinal"] <= center + 1]
            # Only expose refs whose evidence is actually present in the bounded output.
            text = ""
            refs = []
            for chunk in evidence:
                addition = ("\n\n" if text else "") + chunk["embedding_text"]
                if len(text) >= offset + max_chars:
                    break
                text += addition
                refs.append(chunk["ref"])
            content = text[offset:offset + max_chars]
            return self._decorate(self._scoped(row), content, refs,
                                  truncated=len(evidence) < len(chunks) or offset > 0 or len(text) > max_chars)
