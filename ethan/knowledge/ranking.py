"""Lightweight lexical metadata cache and document-level retrieval fusion."""
import math

from .chunk import keywords


def chunk_metadata(index):
    # sync and vector construction both change vector_version; data_version also
    # catches external writers. This cache stays within the caller's read snapshot.
    key = (index._meta("vector_version"), index._db.execute("PRAGMA data_version").fetchone()[0])
    cache = getattr(index, "_lexical_cache", None)
    if cache is None or cache[0] != key:
        rows = index._db.execute("SELECT ref,path,length FROM chunks").fetchall()
        metadata = {row["ref"]: (row["path"], row["length"]) for row in rows}
        average = sum(row["length"] for row in rows) / max(1, len(rows))
        cache = (key, metadata, average)
        index._lexical_cache = cache
    return cache[1], cache[2]


def keyword_scores(index, query, allowed):
    from .candidate_rerank import clean_query

    original_terms = keywords(query)
    focused_terms = keywords(clean_query(query))
    terms = list(original_terms)[:256]
    if not terms or not allowed:
        return {}
    metadata, average = chunk_metadata(index)
    total = len(metadata)
    scores = {}
    for term in terms:
        rows = index._db.execute("SELECT ref,tf FROM postings WHERE term=?", (term,)).fetchall()
        idf = math.log(1 + (total - len(rows) + 0.5) / (len(rows) + 0.5))
        if focused_terms and term not in focused_terms:
            idf *= 0.15  # Downweight scaffolding, never delete original recall terms.
        for row in rows:
            path, length = metadata[row["ref"]]
            if path in allowed:
                norm = 1.2 * (0.25 + 0.75 * length / max(1, average))
                scores[row["ref"]] = scores.get(row["ref"], 0) + idf * row["tf"] * 2.2 / (row["tf"] + norm)
    return scores


def document_ranking(index, query, lexical, semantic, docs):
    """Collapse per-document evidence and preserve lexical score separation.

    Experimental title/coverage reranking is bounded; semantic adds a weak boost
    without penalizing documents whose vectors have not yet been built.
    """
    if not lexical and not semantic:
        return []
    if lexical:
        metadata, _ = chunk_metadata(index)
    else:
        # Semantic-only queries need metadata for candidates, not all chunks.
        refs = list(semantic)
        placeholders = ",".join("?" for _ in refs)
        metadata = {row["ref"]: (row["path"], row["length"]) for row in index._db.execute(
            f"SELECT ref,path,length FROM chunks WHERE ref IN ({placeholders})", refs)}
    def collapse(scores):
        best = {}
        for ref, score in scores.items():
            path = metadata[ref][0]
            if path not in docs:
                continue
            if path not in best or (score, ref) > (best[path][1], best[path][0]):
                best[path] = (ref, score)
        return best
    lex, sem = collapse(lexical), collapse(semantic)
    from .lexical_fields import field_scores

    fields = field_scores(index, query, set(lex) | set(sem))
    # Normalize scores instead of flattening large lexical relevance gaps to
    # near-identical reciprocal ranks. Missing vectors never penalize a document.
    maximum = max((v[1] for v in lex.values()), default=1) or 1
    ranked = {path: value[1] / maximum + 0.7 * fields.get(path, 0) for path, value in lex.items()}
    if not lex:
        ranked = {path: value[1] for path, value in sem.items()}
    else:
        for path, (_, score) in sem.items():
            ranked[path] = ranked.get(path, 0) + 0.08 * max(0, score)
    from .candidate_rerank import rerank

    candidates = []
    seen_hashes = set()
    for path, score in sorted(ranked.items(), key=lambda x: (-x[1], x[0])):
        digest = docs[path]['hash'] if 'hash' in docs[path].keys() else path
        if digest in seen_hashes:
            continue
        seen_hashes.add(digest)
        candidates.append((path, lex.get(path, sem.get(path))[0], score))
    if lex:
        # Bound expensive reranking only; do not discard tail recall candidates.
        head = rerank(index, query, candidates[:100], len(metadata))
        candidates = sorted(head, key=lambda x: (-x[2], x[0])) + candidates[100:]
    return [(ref, score) for path, ref, score in candidates]
