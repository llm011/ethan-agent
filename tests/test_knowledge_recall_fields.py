from ethan.knowledge.index import KnowledgeIndex
from ethan.knowledge.lexical_fields import field_scores


def test_title_fields_invalidate_after_rename(tmp_path):
    root = tmp_path / 'vault'
    root.mkdir()
    p = root / 'a.md'
    p.write_text('# precise navigation title\n\ncontent')
    index = KnowledgeIndex(root, tmp_path / 'index.db', ttl=0)
    index.sync()
    path = str(p)
    first = field_scores(index, 'precise navigation title', {path})
    assert first[path] == 2
    p.write_text('# unrelated\n\ncontent')
    index.sync()
    second = field_scores(index, 'precise navigation title', {path})
    assert second[path] == 0
    index.close()


def test_strong_lexical_hit_not_suppressed_by_partial_vectors(tmp_path):
    root = tmp_path / 'vault'
    root.mkdir()
    for name in ['original', 'unrelated']:
        (root / f'{name}.md').write_text(f'# {name}\n\ncontents')
    index = KnowledgeIndex(root, tmp_path / 'index.db')
    index.sync()
    from ethan.knowledge.ranking import document_ranking
    rows = index._db.execute('SELECT ref,path FROM chunks ORDER BY path').fetchall()
    refs = [r['ref'] for r in rows]
    docs = {r['path']: {} for r in rows}
    results = document_ranking(index, 'original', {refs[0]: 100, refs[1]: 1}, {refs[1]: 0.99}, docs)
    assert results[0][0] == refs[0]
    index.close()
