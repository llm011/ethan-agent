from ethan.knowledge.index import KnowledgeIndex
from ethan.knowledge.ranking import chunk_metadata, document_ranking


def test_document_collapse_avoids_long_document_rank_penalty(tmp_path):
    root = tmp_path / 'vault'
    root.mkdir()
    (root / 'a.md').write_text('# alpha\n\n' + '\n\n'.join('keyword ' + str(i) for i in range(15)))
    (root / 'b.md').write_text('# beta\n\nkeyword answer')
    index = KnowledgeIndex(root, tmp_path / 'index.db', count_tokens=lambda s: len(s))
    index.sync()
    metadata, _ = chunk_metadata(index)
    refs = list(metadata)
    a = [r for r in refs if metadata[r][0].endswith('a.md')]
    b = [r for r in refs if metadata[r][0].endswith('b.md')]
    docs = {path: {} for path, _ in metadata.values()}
    lexical = {r: 100-i for i, r in enumerate(a)} | {b[0]: 1}
    ranking = document_ranking(index, 'keyword', lexical, {}, docs)
    assert len(ranking) == 2
    assert ranking[1][0] == b[0]
    index.close()


def test_partial_vectors_do_not_overrule_clear_lexical_leader(tmp_path):
    root = tmp_path / 'vault'
    root.mkdir()
    for name in ['a', 'b', 'c']:
        (root / f'{name}.md').write_text(f'# {name}\n\nanswer {name}')
    index = KnowledgeIndex(root, tmp_path / 'index.db')
    index.sync()
    metadata, _ = chunk_metadata(index)
    refs = list(metadata)
    docs = {path: {} for path, _ in metadata.values()}
    ranking = document_ranking(index, 'answer', {refs[0]: 9, refs[1]: 5, refs[2]: 1}, {refs[2]: 1}, docs)
    # Semantic remains able to promote candidates, but gets no chunk-count votes.
    assert len(ranking) == 3
    assert ranking[0][0] == refs[0]
    index.close()


def test_semantic_only_does_not_load_full_lexical_metadata(tmp_path):
    root = tmp_path / 'vault'
    root.mkdir()
    (root / 'a.md').write_text('# a\n\nanswer')
    index = KnowledgeIndex(root, tmp_path / 'index.db')
    index.sync()
    ref, path = index._db.execute('SELECT ref,path FROM chunks LIMIT 1').fetchone()
    docs = {path: {}}
    assert document_ranking(index, 'answer', {}, {}, docs) == []
    assert not hasattr(index, '_lexical_cache')
    assert document_ranking(index, 'answer', {}, {ref: 1}, docs)
    assert not hasattr(index, '_lexical_cache')
    index.close()


def test_keyword_metadata_invalidates_after_edit(tmp_path):
    root = tmp_path / 'vault'
    root.mkdir()
    p = root / 'a.md'
    p.write_text('# first\n\noriginal')
    index = KnowledgeIndex(root, tmp_path / 'index.db', ttl=0)
    assert index.search('original', mode='keyword')
    before = chunk_metadata(index)[0]
    p.write_text('# changed\n\nreplacement')
    assert index.search('replacement', mode='keyword')
    after = chunk_metadata(index)[0]
    assert set(before).isdisjoint(after)
    index.close()
