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


def test_question_words_remain_searchable(tmp_path):
    root = tmp_path / 'vault'
    root.mkdir()
    (root / 'a.md').write_text('# 为什么是否需要\n\n有没有为什么')
    index = KnowledgeIndex(root, tmp_path / 'index.db')
    for query in ['为什么', '是否', '需要', '有没有']:
        assert index.search(query, mode='keyword'), query
    index.close()


def test_real_sqlite_rows_deduplicate_before_reranking(tmp_path):
    from ethan.knowledge.ranking import document_ranking

    root = tmp_path / 'vault'
    root.mkdir()
    for i in range(101):
        (root / f'a{i:03}.md').write_text('# topic\n\nidentical content')
    (root / 'z.md').write_text('# topic\n\nrare evidence')
    index = KnowledgeIndex(root, tmp_path / 'index.db')
    index.sync()
    docs = {row['path']: row for row in index._db.execute('SELECT path,hash FROM docs')}
    rows = index._db.execute('SELECT ref,path FROM chunks').fetchall()
    lexical = {row['ref']: 0.9 if row['path'].endswith('z.md') else 1.0 for row in rows}
    results = document_ranking(index, 'rare', lexical, {}, docs)
    assert len(results) == 2
    assert index._db.execute('SELECT path FROM chunks WHERE ref=?', (results[0][0],)).fetchone()[0].endswith('z.md')
    index.close()


def test_duplicate_hashes_cannot_exhaust_candidates(tmp_path):
    root = tmp_path / 'vault'
    root.mkdir()
    for i in range(101):
        (root / f'a{i:03}.md').write_text('# topic\n\nidentical content')
    (root / 'z.md').write_text('# topic\n\ndifferent content')
    index = KnowledgeIndex(root, tmp_path / 'index.db')
    assert len(index.search('topic', limit=5, mode='keyword')) == 2
    index.close()
