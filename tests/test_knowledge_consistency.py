"""Cross-process retrieval snapshots and remote semantic compatibility."""
import multiprocessing
from pathlib import Path
from unittest.mock import patch

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from ethan.interface.routers import knowledge as routes
from ethan.knowledge.index import KnowledgeIndex, _default_parser
from ethan.knowledge.index_vectors import VectorEncoder


def _cold_sync(root, db, entered, release, ready, start, results):
    def parser(path):
        entered.set()
        if not release.wait(10):
            raise RuntimeError("cold sync release timed out")
        return _default_parser(path)

    index = KnowledgeIndex(Path(root), Path(db), parser, ttl=0, count_tokens=len)
    try:
        ready.set()
        if not start.wait(10):
            raise RuntimeError("cold sync start timed out")
        index.sync()
        index.ttl = 3600
        results.put(index.search("needle", mode="keyword")[0].ref)
    finally:
        index.close()


def _delete_document(root, db, go, done):
    index = KnowledgeIndex(Path(root), Path(db), ttl=0, count_tokens=len)
    try:
        if not go.wait(10):
            raise RuntimeError("delete trigger timed out")
        (Path(root) / "a.md").unlink()
        index.sync(force=True)
        done.set()
    finally:
        index.close()


def _finish(process):
    process.join(10)
    if process.is_alive():
        process.terminate()
        process.join(5)
        pytest.fail("worker did not finish")
    assert process.exitcode == 0


def test_concurrent_cold_sync_preserves_issued_ref(tmp_path):
    root = tmp_path / "vault"
    root.mkdir()
    (root / "a.md").write_text("needle", encoding="utf-8")
    db = tmp_path / "index.db"
    KnowledgeIndex(root, db, count_tokens=len).close()
    ctx = multiprocessing.get_context("spawn")
    entered1, entered2, release1, release2, ready1, ready2, start1, start2 = [
        ctx.Event() for _ in range(8)]
    results1, results2 = ctx.Queue(), ctx.Queue()
    first = ctx.Process(target=_cold_sync, args=(root, db, entered1, release1, ready1, start1, results1))
    second = ctx.Process(target=_cold_sync, args=(root, db, entered2, release2, ready2, start2, results2))
    first.start()
    second.start()
    try:
        assert ready1.wait(10) and ready2.wait(10)
        start1.set()
        assert entered1.wait(10)
        start2.set()
        # The second process must not parse a stale empty snapshot while the
        # first owns the write transaction. Before the fix this event fires.
        assert not entered2.wait(0.5)
        release1.set()
        ref1 = results1.get(timeout=10)
        release2.set()
        ref2 = results2.get(timeout=10)
        assert ref1 == ref2
        index = KnowledgeIndex(root, db, ttl=0, count_tokens=len)
        try:
            assert index.read(ref1) is not None
        finally:
            index.close()
    finally:
        start1.set()
        start2.set()
        release1.set()
        release2.set()
        _finish(first)
        if second.pid is not None:
            _finish(second)


@pytest.mark.parametrize("mode", ["keyword", "hybrid", "semantic"])
def test_search_snapshot_survives_cross_process_delete(tmp_path, mode):
    root = tmp_path / "vault"
    root.mkdir()
    (root / "a.md").write_text("needle", encoding="utf-8")
    db = tmp_path / "index.db"
    index = KnowledgeIndex(root, db, ttl=0, count_tokens=len,
                           embedder=lambda _: [1.0, 0.0], model_id="test:fixed:v1")
    index.build_vectors()
    index.ttl = 3600
    ctx = multiprocessing.get_context("spawn")
    go, done = ctx.Event(), ctx.Event()
    worker = ctx.Process(target=_delete_document, args=(root, db, go, done))
    worker.start()
    original = index._keyword_scores
    triggered = False

    def delete_after_scores(*args):
        nonlocal triggered
        scores = original(*args)
        if not triggered:
            triggered = True
            go.set()
            assert done.wait(10)
        return scores

    def delete_after_encode(_):
        go.set()
        assert done.wait(10)
        return [1.0, 0.0]

    try:
        with patch.object(index, "_keyword_scores", side_effect=delete_after_scores):
            if mode == "semantic":
                index._encoder = VectorEncoder(delete_after_encode, "test:fixed:v1")
            hits = index.search("needle", mode=mode)
        assert len(hits) == 1
        assert hits[0].content == "needle"
        assert not index._db.in_transaction
        assert index.search("needle", mode=mode) == []
    finally:
        go.set()
        _finish(worker)
        index.close()


@pytest.mark.parametrize("endpoint,params", [
    ("/knowledge/search", {"q": "车辆", "semantic": "true"}),
    ("/knowledge/search", {"q": "车辆", "mode": "semantic"}),
    ("/knowledge", {"q": "车辆", "mode": "semantic"}),
    ("/knowledge/search", {"q": "车辆", "mode": "semantic", "before": "2026-03-01"}),
])
def test_remote_semantic_routes_keep_backend_protocol(monkeypatch, endpoint, params):
    from ethan.knowledge.external import ExternalKnowledgeBase

    requests = []

    def handle(request):
        requests.append(request)
        items = ([{"title": "汽车", "content": "汽车", "source": "remote-id", "tags": []}]
                 if request.url.params.get("semantic") == "true" else [])
        return httpx.Response(200, json={"items": items})

    backend = ExternalKnowledgeBase("http://mock.invalid")
    transport = httpx.MockTransport(handle)
    monkeypatch.setattr(backend, "_client", lambda: httpx.Client(
        base_url="http://mock.invalid", transport=transport))
    monkeypatch.setattr(backend, "_async_client", lambda: httpx.AsyncClient(
        base_url="http://mock.invalid", transport=transport))
    monkeypatch.setattr(routes, "get_knowledge_manager", lambda *args: backend)
    app = FastAPI()
    app.include_router(routes.router)
    app.dependency_overrides[routes.verify_token] = lambda: ""
    with TestClient(app) as client:
        response = client.get(endpoint, params=params)
    assert response.status_code == 200
    key = "items" if endpoint == "/knowledge" else "results"
    assert response.json()[key][0]["source"] == "remote-id"
    assert len(requests) == 1
    assert requests[0].url.params["semantic"] == "true"
