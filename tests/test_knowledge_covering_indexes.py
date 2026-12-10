from ethan.knowledge.index import KnowledgeIndex


def test_lightweight_queries_use_covering_indexes(tmp_path):
    root = tmp_path / 'vault'
    root.mkdir()
    (root / 'a.md').write_text('# Example\n\nproduct document')
    index = KnowledgeIndex(root, tmp_path / 'index.db')
    index.sync()
    queries = {
        'docs_scan': 'SELECT path,doc_id,copy_id,hash,mtime,size,ctime,identity FROM docs',
        'docs_title': "SELECT path,json_extract(item,'$.title') FROM docs",
        'chunks_metadata': 'SELECT ref,path,length FROM chunks',
        'postings_lookup': "SELECT ref,tf FROM postings WHERE term='product'",
        'chunks_neighbors': "SELECT embedding_text FROM chunks WHERE path='x' AND ordinal BETWEEN 0 AND 2 ORDER BY ordinal",
    }
    for name, query in queries.items():
        plan = ' '.join(str(row[3]) for row in index._db.execute('EXPLAIN QUERY PLAN ' + query))
        assert name in plan, (name, plan)
    assert index.search('product', mode='keyword')[0].title == 'Example'
    index.close()


def test_indexes_survive_reopen_and_changes(tmp_path):
    root = tmp_path / 'vault'
    root.mkdir()
    path = root / 'a.md'
    path.write_text('# Original\n\nfirstword')
    db = tmp_path / 'index.db'
    index = KnowledgeIndex(root, db, ttl=0)
    assert index.search('firstword', mode='keyword')
    index.close()
    path.write_text('# Updated\n\nsecondword')
    index = KnowledgeIndex(root, db, ttl=0)
    assert index.search('secondword', mode='keyword')[0].title == 'Updated'
    path.unlink()
    assert index.search('secondword', mode='keyword') == []
    index.close()
