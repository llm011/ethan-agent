"""Lexical candidate reranking using query coverage and exact identifier evidence."""
import math
import re

from .chunk import keywords

# Query scaffolding is not retrieval evidence. Keep business nouns and numbers.
_SCAFFOLD = ('为什么', '怎么', '如何', '哪些', '什么', '分别', '具体', '记得', '当时',
             '这次', '那个', '有人', '后来', '是否', '有没有', '应该', '可以', '需要')


def clean_query(query):
    cleaned = query
    for word in _SCAFFOLD:
        cleaned = cleaned.replace(word, ' ')
    return cleaned


def rerank(index, query, candidates, maximum):
    cleaned = clean_query(query)
    terms = set(keywords(cleaned))
    if not terms or not candidates:
        return candidates
    weights = {}
    for term in terms:
        count = index._db.execute('SELECT COUNT(*) FROM postings WHERE term=?', (term,)).fetchone()[0]
        # Ignore nonexistent grams created by interrogative syntax. They are
        # not evidence of a missing entity and must not dilute coverage.
        if count:
            weights[term] = math.log(1 + maximum / count)
    denominator = sum(weights.values()) or 1
    entities = re.findall(r'[A-Za-z][A-Za-z0-9_.-]{2,}|\b\d{3,}\b', cleaned)
    ranked = []
    for path, ref, score in candidates:
        row = index._db.execute('SELECT embedding_text,ordinal FROM chunks WHERE ref=?', (ref,)).fetchone()
        # Adjacent evidence can carry different query conditions. Bound the
        # window rather than rewarding arbitrary full-document keyword spread.
        neighbors = index._db.execute(
            'SELECT embedding_text FROM chunks WHERE path=? AND ordinal BETWEEN ? AND ? ORDER BY ordinal',
            (path, max(0, row['ordinal'] - 1), row['ordinal'] + 1),
        ).fetchall() if row else []
        text = '\n'.join(r[0] for r in neighbors)
        present = set(keywords(text))
        coverage = sum(w for t, w in weights.items() if t in present) / denominator
        entity_coverage = sum(entity.lower() in text.lower() for entity in entities) / max(1, len(entities))
        ranked.append((path, ref, score + 0.35 * coverage + 0.2 * entity_coverage))
    return ranked
