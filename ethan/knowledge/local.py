"""Local backend integration: independent index and background vector batches."""
import asyncio
import hashlib
import logging
import threading
from pathlib import Path

from .write_lock import local_write

logger = logging.getLogger(__name__)


class LocalIndexMixin:
    @local_write
    def append(self, source: str, content: str) -> str:
        # The root lock must include get(), not only the delegated update().
        return super().append(source, content)

    def _get_index(self):
        from ethan.core.paths import user_data_dir

        from .index import KnowledgeIndex
        root = self._dir.resolve()
        scope = hashlib.sha256(str(root).encode()).hexdigest()[:24]
        # Include profile in cache key even for globally configured Obsidian vaults.
        path = user_data_dir() / "db" / "knowledge" / f"{scope}.db"
        lock = getattr(self, "_index_init_lock", None)
        if lock is None:
            lock = self._index_init_lock = threading.RLock()
        with lock:
            if not hasattr(self, "_indexes"):
                self._indexes = {}
            if path not in self._indexes:
                parser = getattr(self, "_parse_obsidian_file", None) or self._parse_file
                self._indexes[path] = KnowledgeIndex(root, path, parser)
            return self._indexes[path]

    def _invalidate_index(self):
        # Writes must not cold-build an index or reread the entire vault. Existing
        # indexes bypass their TTL on the next retrieval and sync changed stats.
        lock = getattr(self, "_index_init_lock", None)
        if lock is not None:
            with lock:
                for index in getattr(self, "_indexes", {}).values():
                    index.invalidate()

    def search_with_status(self, query: str, limit: int = 5, mode: str = "keyword", **filters):
        from .background_sync import search_snapshot

        return search_snapshot(self._get_index(), query, limit=limit, mode=mode, **filters)

    def search(self, query: str, limit: int = 5):
        results, _ = self.search_with_status(query, limit)
        return results

    async def hybrid_search(self, query: str, limit: int = 5, **filters):
        # Opening an old DB may build FK indexes; keep migration off the loop.
        results, _ = await asyncio.to_thread(self.search_with_status, query, limit=limit, mode="hybrid", **filters)
        return results

    async def semantic_search(self, query: str, limit: int = 5):
        # Hybrid has lexical fallback while vectors are being built or unavailable.
        return await self.hybrid_search(query, limit)

    def _schedule_vectors(self, index):
        if not hasattr(self, "_vector_jobs"):
            self._vector_jobs = set()
        key = str(index.db_path) if hasattr(index, "db_path") else str(self._index_path)
        if key in self._vector_jobs:
            return
        self._vector_jobs.add(key)

        async def build():
            try:
                # Bounded batch; subsequent searches continue building incrementally.
                await asyncio.to_thread(index.build_vectors, limit=256)
            except Exception:
                logger.warning("Knowledge vectors unavailable; keyword search remains active", exc_info=True)
            finally:
                self._vector_jobs.discard(key)
        task = asyncio.create_task(build())
        # Retain tasks until completion; they never alter Markdown source files.
        if not hasattr(self, "_vector_tasks"):
            self._vector_tasks = set()
        self._vector_tasks.add(task)
        task.add_done_callback(self._vector_tasks.discard)

    def read(self, source: str, *, query: str = "", max_chars: int = 6000,
             full: bool = False, offset: int = 0):
        index = self._get_index()
        index.sync()
        return index.read(source, query=query, max_chars=max_chars, full=full, offset=offset)

    def _resolve_item_path(self, source: str) -> Path:
        if source.startswith(("kb:", "kbc:")):
            item = self.read(source, full=True)
            if item is None:
                raise FileNotFoundError(f"Knowledge item not found: {source}")
            source = item.source
        return self._resolve_in_dir(source)
