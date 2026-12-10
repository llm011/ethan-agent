import threading
import time
from unittest.mock import patch

from ethan.knowledge.background_sync import _STATES, search_snapshot
from ethan.knowledge.index import KnowledgeIndex


def test_reader_returns_snapshot_while_writer_blocked(tmp_path):
    root = tmp_path / 'vault'
    root.mkdir()
    p = root / 'a.md'
    p.write_text('# Example\n\noriginal evidence')
    index = KnowledgeIndex(root, tmp_path / 'index.db', ttl=0)
    index.sync()
    p.write_text('# Example\n\nupdated evidence')
    entered = threading.Event()
    release = threading.Event()
    original = KnowledgeIndex.sync
    def blocked(self, *a, **kw):
        # Hold the actual writer transaction and process lock, not merely sleep.
        with self._lock, self._db:
            self._db.execute('BEGIN IMMEDIATE')
            entered.set()
            release.wait(5)
        return original(self, *a, **kw)
    with patch.object(KnowledgeIndex, 'sync', blocked):
        start = time.monotonic()
        hits, status = search_snapshot(index, 'original', mode='keyword')
        assert time.monotonic() - start < 1
        assert hits and status['may_be_stale']
        assert entered.wait(1)
        release.set()
        deadline = time.monotonic() + 5
        while _STATES[str(index.db_path)]['running'] and time.monotonic() < deadline:
            time.sleep(.01)
    assert not _STATES[str(index.db_path)]['running']
    # Don't schedule another refresh in this assertion.
    index.ttl = 60
    hits, status = search_snapshot(index, 'updated', mode='keyword')
    assert hits and status['state'] == 'ready'
    index.close()


def test_refresh_failure_is_visible_and_backed_off(tmp_path):
    root = tmp_path / 'vault'
    root.mkdir()
    (root / 'a.md').write_text('# first\n\nold evidence')
    index = KnowledgeIndex(root, tmp_path / 'index.db', ttl=60)
    index.sync()
    with patch.object(KnowledgeIndex, 'sync', side_effect=OSError('unavailable')):
        hits, _ = search_snapshot(index, 'old')
        assert hits
        deadline = time.monotonic() + 5
        while _STATES[str(index.db_path)]['running'] and time.monotonic() < deadline:
            time.sleep(.01)
        hits, status = search_snapshot(index, 'old')
        assert hits and status['state'] == 'failed' and status['may_be_stale']
    index.close()


def test_invalidation_generation_shared_between_instances(tmp_path):
    from ethan.knowledge.background_sync import _GENERATIONS

    root = tmp_path / 'vault'
    root.mkdir()
    (root / 'a.md').write_text('# first\n\nold evidence')
    a = KnowledgeIndex(root, tmp_path / 'index.db', ttl=60)
    b = KnowledgeIndex(root, tmp_path / 'index.db', ttl=60)
    a.invalidate()
    first = _GENERATIONS[str(a.db_path)]
    b.invalidate()
    assert _GENERATIONS[str(a.db_path)] == first + 1
    a.close()
    b.close()


def test_empty_index_bootstraps_before_search(tmp_path):
    root = tmp_path / 'vault'
    root.mkdir()
    (root / 'a.md').write_text('# first\n\nnew evidence')
    index = KnowledgeIndex(root, tmp_path / 'index.db')
    hits, status = search_snapshot(index, 'new', mode='keyword')
    assert hits
    deadline = time.monotonic() + 5
    while _STATES[str(index.db_path)]['running'] and time.monotonic() < deadline:
        time.sleep(.01)
    index.close()
