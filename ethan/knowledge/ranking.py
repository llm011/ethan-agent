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
    terms = list(keywords(query))[:256]
    if not terms or not allowed:
        return {}
    metadata, average = chunk_metadata(index)
    total = len(metadata)
    scores = {}
    for term in terms:
        rows = index._db.execute("SELECT ref,tf FROM postings WHERE term=?", (term,)).fetchall()
        idf = math.log(1 + (total - len(rows) + 0.5) / (len(rows) + 0.5))
        for row in rows:
            path, length = metadata[row["ref"]]
            if path in allowed:
                norm = 1.2 * (0.25 + 0.75 * length / max(1, average))
                scores[row["ref"]] = scores.get(row["ref"], 0) + idf * row["tf"] * 2.2 / (row["tf"] + norm)
    return scores


def document_ranking(index, query, lexical, semantic, docs):
    """Collapse each retriever BEFORE fusion: long docs must not consume ranks.

    Lexical leads personal-library navigation. Semantic remains a secondary
    recall path rather than giving partial-vector documents an equal advantage.
    Each document uses its best evidence chunk, never a sum over chunk counts.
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
    ranked = {}
    weights = (1.0, 0.25) if lex else (0.0, 1.0)
    for best, weight in zip((lex, sem), weights):
        for rank, (path, _) in enumerate(sorted(best.items(), key=lambda x: (-x[1][1], x[0])), 1):
            ranked[path] = ranked.get(path, 0) + weight / (60 + rank)
    return [(lex.get(path, sem.get(path))[0], score)
            for path, score in sorted(ranked.items(), key=lambda x: (-x[1], x[0]))]
