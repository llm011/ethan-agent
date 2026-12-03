"""Explicit, budgeted vector construction for the independent knowledge index."""
import hashlib
import json
import math
from pathlib import Path
from typing import Callable


class EmbeddingUnavailable(RuntimeError):
    """No verified embedding model is locally available, or inference fell back."""


class VectorEncoder:
    """Never auto-download or silently substitute hash vectors for BGE vectors.

    Tests/alternative encoders must supply a stable model_id covering model,
    weights, preprocessing and dimensions. Default BGE identity hashes weights
    and tokenizer. Initialization happens ONLY in build_vectors or vector query
    against an already populated index, never in sync/keyword search.
    """

    def __init__(self, embedder: Callable[[str], list[float]] | None = None,
                 model_id: str = ""):
        if embedder is not None and not model_id:
            raise ValueError("an injected embedder requires an explicit model_id")
        self.embedder = embedder
        self.model_id = model_id
        self._ready = False

    def prepare(self) -> str:
        if self._ready:
            return self.model_id
        if self.embedder is None:
            from ethan.memory import embeddings
            tokenizer = embeddings._resolve_tokenizer_path()
            model = tokenizer.parent / "model_quant.onnx" if tokenizer else None
            if model is None or not model.is_file():
                raise EmbeddingUnavailable("BGE weights are not installed locally")
            fingerprint = hashlib.sha256()
            for path in (model, tokenizer):
                with Path(path).open("rb") as stream:
                    for block in iter(lambda: stream.read(1024 * 1024), b""):
                        fingerprint.update(block)
            # _try_get_encoder is safe now: a local complete model is present.
            encoder = embeddings._try_get_encoder()
            if encoder is None:
                raise EmbeddingUnavailable("local BGE encoder could not initialize")
            actual = encoder._resolve_model_dir()
            if actual is None or actual.resolve() != model.parent.resolve():
                raise EmbeddingUnavailable("BGE weights and tokenizer paths disagree")
            self.model_id = "bge-small-zh-v1.5:cls-l2:" + fingerprint.hexdigest()
            self.embedder = embeddings.embed_sync
        self._ready = True
        return self.model_id

    def encode(self, text: str) -> list[float]:
        self.prepare()
        assert self.embedder is not None
        values = self.embedder(text)
        from ethan.memory.embeddings import _hash_embed, embed_sync
        if self.embedder is embed_sync and values == _hash_embed(text):
            raise EmbeddingUnavailable("BGE inference returned hash fallback; vector rejected")
        if not values or any(not math.isfinite(float(v)) for v in values):
            raise EmbeddingUnavailable("embedding contains invalid values")
        norm = math.sqrt(sum(float(v) ** 2 for v in values))
        if not norm:
            raise EmbeddingUnavailable("embedding has zero norm")
        return [float(v) / norm for v in values]


def build_vectors(index, limit: int = 256) -> int:
    """Compute outside the DB lock; reject a stale batch before atomic commit.

    Any sync/build from any connection advances the persistent generation.
    Another process is covered by BEGIN IMMEDIATE plus the same generation
    check. A rejected batch returns zero; the worker can retry later.
    """
    if limit < 1:
        return 0
    index.sync()
    model = index._encoder.prepare()  # initialization/weight hashing outside lock
    with index._lock:
        # A read transaction gives a coherent generation + rows across processes.
        index._db.execute("BEGIN")
        try:
            version = index._meta("vector_version")
            switching = index._meta("vector_model") != model
            rows = index._db.execute(
                "SELECT c.ref,c.embedding_text FROM chunks c LEFT JOIN vectors v ON c.ref=v.ref "
                "WHERE ? OR v.ref IS NULL ORDER BY c.path,c.ordinal LIMIT ?", (switching, limit)
            ).fetchall()
            expected_dim = "" if switching else index._meta("vector_dim")
        finally:
            index._db.rollback()
    computed = [(row["ref"], index._encoder.encode(row["embedding_text"])) for row in rows]
    dimensions = {len(vector) for _, vector in computed}
    if len(dimensions) > 1 or (expected_dim and dimensions and int(expected_dim) not in dimensions):
        raise EmbeddingUnavailable("embedding dimensions changed without a model_id change")
    if index._encoder.model_id != model:
        raise EmbeddingUnavailable("model changed while computing vector batch")
    if not computed and not switching:
        return 0
    with index._lock, index._db:
        index._db.execute("BEGIN IMMEDIATE")
        if index._meta("vector_version") != version:
            return 0
        if switching:
            index._db.execute("DELETE FROM vectors")
            index._set_meta("vector_model", model)
            index._set_meta("vector_dim", "")
        if dimensions:
            index._set_meta("vector_dim", str(next(iter(dimensions))))
        index._db.executemany("INSERT INTO vectors VALUES (?,?)",
                              [(ref, json.dumps(vector)) for ref, vector in computed])
        index._set_meta("vector_version", str(int(version or "0") + 1))
        return len(computed)


def vector_scores(index, query: str, allowed: set[str], top: int = 256) -> dict[str, float]:
    """Caller holds DB lock. Cache float32 matrix; return only bounded top hits.

    Persistent generation handles our own writes; data_version detects commits
    on other SQLite connections. JSON parsing occurs only on cache rebuild.
    numpy is part of the existing embedding extra; without it hybrid remains
    keyword-only instead of reverting to an expensive Python vector loop.
    """
    model = index._meta("vector_model")
    if not model or not allowed:
        return {}
    if index._encoder.prepare() != model:
        return {}
    try:
        import numpy as np
    except ImportError:
        raise EmbeddingUnavailable("vector search requires numpy") from None
    key = (index._meta("vector_version"),
           index._db.execute("PRAGMA data_version").fetchone()[0], model)
    cache = getattr(index, "_vector_cache", None)
    if cache is None or cache[0] != key:
        # Reuse search's snapshot; direct callers own their read transaction.
        owns_snapshot = not index._db.in_transaction
        if owns_snapshot:
            index._db.execute("BEGIN")
        try:
            key = (index._meta("vector_version"),
                   index._db.execute("PRAGMA data_version").fetchone()[0],
                   index._meta("vector_model"))
            dimension = int(index._meta("vector_dim") or "0")
            count = index._db.execute("SELECT COUNT(*) FROM vectors").fetchone()[0]
            matrix = np.empty((count, dimension), dtype=np.float32)
            refs, paths = [], []
            for i, row in enumerate(index._db.execute(
                    "SELECT v.ref,v.vector,c.path FROM vectors v JOIN chunks c ON c.ref=v.ref")):
                matrix[i] = json.loads(row["vector"])
                refs.append(row["ref"])
                paths.append(row["path"])
            cache = (key, matrix, refs, paths)
        finally:
            if owns_snapshot:
                index._db.rollback()
        index._vector_cache = cache
    _, matrix, refs, paths = cache
    if not refs or cache[0][2] != index._encoder.model_id:
        return {}
    query_vector = np.asarray(index._encoder.encode(query), dtype=np.float32)
    if matrix.shape[1] != len(query_vector):
        raise EmbeddingUnavailable("query embedding dimensions changed")
    scores = matrix @ query_vector
    eligible = np.fromiter((path in allowed for path in paths), dtype=bool, count=len(paths))
    scores[~eligible] = -np.inf
    candidates = np.flatnonzero(scores > 0)
    if len(candidates) > top:
        candidates = candidates[np.argpartition(scores[candidates], -top)[-top:]]
    return {refs[int(i)]: float(scores[i]) for i in candidates}
