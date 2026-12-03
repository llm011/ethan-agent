"""Knowledge retrieval integration never touches the real vault/profile."""
import asyncio

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from ethan.interface.routers import knowledge as routes
from ethan.knowledge.filesystem import FilesystemKnowledgeBase
from ethan.tools.builtin import knowledge as tools


@pytest.fixture
def kb(tmp_path, monkeypatch):
    from ethan.core import paths
    monkeypatch.setattr(paths, "user_data_dir", lambda: tmp_path / "profile")
    return FilesystemKnowledgeBase(tmp_path / "vault")


def test_obsidian_edit_preserves_identity(tmp_path, monkeypatch):
    from pathlib import Path

    from ethan.core import paths
    from ethan.knowledge.index import _frontmatter
    from ethan.knowledge.obsidian import ObsidianKnowledgeBase
    monkeypatch.setattr(paths, "user_data_dir", lambda: tmp_path / "profile")
    backend = ObsidianKnowledgeBase(tmp_path / "vault")
    source = backend.add("协议", "旧内容", frontmatter={"ethan_doc_id": "persistent-id", "source": "https://example.com/doc/1"})
    backend.append(source, "补充内容")
    metadata = _frontmatter(Path(source).read_text())
    assert metadata["ethan_doc_id"] == "persistent-id"
    assert metadata["source"] == "https://example.com/doc/1"


def test_parser_keeps_subheadings(kb):
    source = kb.add("Header", "intro\n\n# Body Heading\n\nbody evidence", tags=["work"])
    item = kb.get(source)
    assert "intro" in item.content and "# Body Heading" in item.content


def test_crud_search_and_move(kb):
    from pathlib import Path
    source = kb.add("评论插件", "三端使用 Chromium 扩展。\n\n## 侧栏\n不能取 active tabs 第一项。")
    hits = kb.search("侧栏 active tabs")
    assert hits and hits[0].doc_id and hits[0].ref
    ref = hits[0].ref
    stable_ref = f"kb:{kb._get_index().scope}:{hits[0].doc_id}"
    moved = Path(source).with_name("moved.md")
    Path(source).rename(moved)
    kb._get_index().sync(force=True)
    assert kb.read(ref, full=True).source == str(moved)
    kb.update(ref, "评论插件", "新版本使用 extension 协议。")
    with pytest.raises(ValueError, match="expired"):
        kb.read(ref, full=True)
    assert "新版本" in kb.read(stable_ref, full=True).content
    kb.delete(stable_ref)
    assert kb.read(stable_ref) is None


def test_tools_bounded_and_no_compression(kb, monkeypatch):
    source = kb.add("长资料", "协议细节\n" + "中文正文内容。" * 2000)
    monkeypatch.setattr(tools, "_kb_for", lambda *args, **kwargs: kb)
    assert tools.KnowledgeSearchTool.no_compress
    assert tools.KnowledgeReadTool.no_compress
    output = asyncio.run(tools.KnowledgeReadTool().run(source, full=True, max_chars=100))
    assert len(output) < 1000 and "内容未完" in output
    output2 = asyncio.run(tools.KnowledgeReadTool().run(source, full=True, max_chars=100, offset=100))
    assert "内容未完" in output2


def test_http_search_read_and_errors(kb, monkeypatch):
    source = kb.add("评论协议", "网页评论使用扩展 API。")
    monkeypatch.setattr(routes, "get_knowledge_manager", lambda *args: kb)
    app = FastAPI()
    app.include_router(routes.router)
    app.dependency_overrides[routes.verify_token] = lambda: ""
    with TestClient(app) as client:
        response = client.get("/knowledge/search", params={"q": "评论", "mode": "keyword"})
        assert response.status_code == 200
        item = response.json()["results"][0]
        assert item["doc_id"] and item["ref"]
        response = client.get("/knowledge/read", params={"source": item["ref"], "full": True})
        assert response.status_code == 200
        assert response.json()["item"]["content"] == kb.get(source).content
        assert client.get("/knowledge/search", params={"q": "评论", "limit": 100}).status_code == 422
        assert client.get("/knowledge/read", params={"source": "../escape.md"}).status_code == 400
        assert client.get("/knowledge/read", params={"source": "missing.md"}).status_code == 404
