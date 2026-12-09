"""Bounded document metadata fields for navigation, without reading document bodies."""
import math
import re

from .chunk import keywords


def field_scores(index, query, paths):
    key = (index._meta('vector_version'), index._db.execute('PRAGMA data_version').fetchone()[0])
    cache = getattr(index, '_field_cache', None)
    if cache is None or cache[0] != key:
        fields = {}
        # Extract only lightweight JSON fields inside SQLite, not the full content.
        for row in index._db.execute("SELECT path,json_extract(item,'$.title') AS title FROM docs"):
            fields[row['path']] = (row['title'] or '', set(keywords(row['title'] or '')))
        frequency = {}
        for _, terms in fields.values():
            for term in terms:
                frequency[term] = frequency.get(term, 0) + 1
        cache = (key, fields, frequency)
        index._field_cache = cache
    _, fields, frequency = cache
    query_terms = set(keywords(query))
    weights = {t: math.log(1 + (len(fields) + 1) / (frequency.get(t, 0) + 1)) for t in query_terms}
    denominator = sum(weights.values()) or 1
    def normalize(s):
        return re.sub(r'[\W_]+', '', s.lower())
    normalized = normalize(query)
    scores = {}
    for path in paths:
        title, terms = fields.get(path, ('', set()))
        coverage = sum(weights[t] for t in query_terms & terms) / denominator
        exact = len(normalized) >= 4 and normalized == normalize(title)
        scores[path] = coverage + (1 if exact else 0)
    return scores
