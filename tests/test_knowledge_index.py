"""Knowledge index tests: temporary roots only; embeddings are deterministic mocks."""
import hashlib
import math
import os
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

from ethan.knowledge.chunk import chunk_markdown, keywords
from ethan.knowledge.contracts import KnowledgeItem
from ethan.knowledge.index import KnowledgeIndex, StaleChunkError
from ethan.knowledge.index_vectors import EmbeddingUnavailable


def mock_embed(text):
    values = [0.0] * 16
    for term, count in keywords(text).items():
        index = hashlib.sha256(term.encode()).digest()[0] % 16
        values[index] += count
    return values if any(values) else [1.0] + [0.0] * 15


class KnowledgeIndexTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.base = Path(self.temp.name).resolve()
        self.root = self.base / "vault"
        self.root.mkdir()
        self.db = self.base / "index.sqlite"
        self.index = KnowledgeIndex(self.root, self.db, ttl=0, embedder=mock_embed,
                                    model_id="test:hash16:v1", count_tokens=len)

    def tearDown(self):
        self.index.close()
        self.temp.cleanup()

    def write(self, filename, text):
        path = self.root / filename
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        return path

    def test_cold_keywords_and_limit(self):
        for i in range(15):
            self.write(f"{i}.md", f"# 内置浏览器 {i}\n\n内置的浏览器支持页面导航")
        with patch.object(self.index._encoder, "prepare", side_effect=AssertionError("cold embedding")):
            hits = self.index.search("浏览器", limit=50)
        self.assertEqual(len(hits), 10)
        self.assertIsInstance(hits[0], KnowledgeItem)
        self.assertTrue(hits[0].ref.startswith("kbc:"))
        self.assertTrue(hits[0].chunk_refs)
        self.assertGreater(hits[0].score, 0)
        self.assertEqual(self.index.search("不存在的词", mode="keyword"), [])
        self.assertEqual(self.index._db.execute("SELECT COUNT(*) FROM vectors").fetchone()[0], 0)

    def test_bm25_length_normalization(self):
        self.write("short.md", "# 笔记\n\n浏览器")
        self.write("long.md", "# 笔记\n\n浏览器 " + "noise " * 70)
        result = self.index.search("浏览器", mode="keyword")
        self.assertTrue(result[0].source.endswith("short.md"))

    def test_incremental_force_same_mtime_and_size(self):
        path = self.write("a.md", "# 测试\n\n浏览器")
        self.index.sync()
        original = self.index.read(str(path), full=True)
        stat = path.stat()
        path.write_text("# 测试\n\n导航栏", encoding="utf-8")
        os.utime(path, ns=(stat.st_atime_ns, stat.st_mtime_ns))
        self.index.sync(force=True)
        current = self.index.read(str(path), full=True)
        self.assertEqual(original.doc_id, current.doc_id)
        self.assertIn("导航栏", current.content)
        self.assertEqual(self.index.search("浏览器", mode="keyword"), [])

    def test_move_same_content_restart_and_delete(self):
        path = self.write("a.md", "# 浏览器\n\n页面导航")
        item = self.index.search("页面")[0]
        ref = item.chunk_refs[0]
        moved = self.root / "nested" / "b.md"
        moved.parent.mkdir()
        path.rename(moved)
        self.index.sync()
        self.assertEqual(self.index.read(f"kb:{self.index.scope}:{item.doc_id}").doc_id, item.doc_id)
        self.assertEqual(self.index.read(ref).source, str(moved))
        self.index.close()
        self.index = KnowledgeIndex(self.root, self.db, ttl=0, embedder=mock_embed,
                                    model_id="test:hash16:v1", count_tokens=len)
        self.assertEqual(self.index.read(f"kb:{self.index.scope}:{item.doc_id}").doc_id, item.doc_id)
        moved.unlink()
        self.index.sync()
        self.assertIsNone(self.index.read(f"kb:{self.index.scope}:{item.doc_id}"))
        with self.assertRaises(StaleChunkError):
            self.index.read(ref)
        for table in ("chunks", "postings", "vectors"):
            self.assertEqual(self.index._db.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0], 0)

    def test_move_and_modify_without_stable_id_not_tracked(self):
        path = self.write("a.md", "# 浏览器\n\n页面导航")
        old = self.index.search("页面")[0]
        new = self.root / "b.md"
        path.rename(new)
        new.write_text("# 浏览器\n\n修改页面导航", encoding="utf-8")
        self.index.sync()
        self.assertIsNone(self.index.read(f"kb:{self.index.scope}:{old.doc_id}"))
        self.assertNotEqual(old.doc_id, self.index.read(str(new)).doc_id)

    def test_ambiguous_hash_move_is_not_guessed(self):
        a = self.write("a.md", "同样内容浏览器")
        self.write("b.md", "同样内容浏览器")
        self.index.sync()
        old_a = self.index.read(str(a))
        (self.root / "b.md").unlink()
        a.rename(self.root / "c.md")
        self.index.sync()
        self.assertIsNone(self.index.read(old_a.ref))
        self.assertNotEqual(old_a.doc_id, self.index.read("c.md").doc_id)

    def test_stable_ids_ambiguity_and_move_edit(self):
        text = "---\nethan_doc_id: reliable-id\nsource: https://example.org/doc?id=1\n---\n# 内容\n\n浏览器"
        a = self.write("a.md", text)
        original = self.index.search("浏览器")[0]
        a.rename(self.root / "moved.md")
        self.write("moved.md", text + "新增内容")
        self.index.sync()
        self.assertEqual(self.index.read(f"kb:{self.index.scope}:{original.doc_id}").doc_id, original.doc_id)
        self.write("copy.md", text)
        self.index.sync()
        with self.assertRaisesRegex(ValueError, "ambiguous"):
            self.index.read(f"kb:{self.index.scope}:{original.doc_id}")
        with self.assertRaisesRegex(ValueError, "ambiguous"):
            self.index.read("https://example.org/doc?id=1")
        local = self.index.read("copy.md")
        self.assertEqual(local.doc_id, original.doc_id)
        self.assertIsNotNone(self.index.read(local.chunk_refs[0]))

    def test_url_identity_and_query_not_dropped(self):
        self.write("a.md", "---\nurl: https://example.org/doc?id=1\n---\n浏览器")
        self.write("b.md", "---\nurl: https://example.org/doc?id=2\n---\n浏览器")
        self.index.sync()
        first = self.index.read("https://example.org/doc?id=1#anchor")
        second = self.index.read("https://example.org/doc?id=2")
        self.assertNotEqual(first.doc_id, second.doc_id)

    def test_callback_obeys_existing_constructor(self):
        path = self.write("a.md", "---\nethan_doc_id: parser-id\n---\n原文")
        self.index.close()
        calls = []

        def parser(p):
            calls.append(p)
            return KnowledgeItem("解析标题", "保留 wikilink [[导航]] 正文", str(p), ["工作"])

        self.index = KnowledgeIndex(self.root, self.db, parser, ttl=0, count_tokens=len)
        item = self.index.search("导航")[0]
        self.assertEqual(item.title, "解析标题")
        self.assertIn("[[导航]]", item.content)
        self.index.sync()
        self.assertEqual(calls, [path])

    def test_stale_chunk_and_read_detects_edit_inside_ttl(self):
        path = self.write("a.md", "# 浏览器\n\n第一段导航\n\n第二段设置\n\n第三段连接\n\n第四段远程")
        item = self.index.search("设置")[0]
        chunk = item.chunk_refs[0]
        self.index.ttl = 3600
        path.write_text("# 浏览器\n\n替换内容", encoding="utf-8")
        with self.assertRaises(StaleChunkError):
            self.index.read(chunk)
        self.assertIn("替换内容", self.index.read(f"kb:{self.index.scope}:{item.doc_id}").content)

    def test_read_limits_neighbor_and_full_offset(self):
        path = self.write("a.md", "# 章一\n\n第一段\n\n第二段\n\n第三段\n\n第四段\n\n第五段")
        self.index.sync()
        item = self.index.read(str(path), query="第三段")
        self.assertIn("第二段", item.content)
        self.assertIn("第三段", item.content)
        self.assertIn("第四段", item.content)
        self.assertNotIn("第一段", item.content)
        self.assertTrue(item.truncated)
        full = self.index.read(str(path), full=True, offset=3, max_chars=8)
        raw = self.index.read(str(path), full=True).content
        self.assertEqual(full.content, raw)
        self.assertFalse(full.truncated)
        self.assertLessEqual(len(self.index.read(str(path), max_chars=5).content), 5)

    def test_permissions_foreign_scope_and_missing_root(self):
        outside = self.base / "outside.md"
        outside.write_text("秘密浏览器", encoding="utf-8")
        (self.root / "link.md").symlink_to(outside)
        self.assertEqual(self.index.search("秘密"), [])
        with self.assertRaises(ValueError):
            self.index.read("../outside.md")
        with self.assertRaises(ValueError):
            self.index.read("link.md")
        with self.assertRaises(ValueError):
            self.index.read("kb:foreign:abc")
        with self.assertRaises(ValueError):
            KnowledgeIndex(self.root, self.root / "index.sqlite")
        with self.assertRaises(ValueError):
            KnowledgeIndex(self.root, self.base / "memory.db")
        other = self.base / "other"
        other.mkdir()
        with self.assertRaises(ValueError):
            KnowledgeIndex(other, self.db)
        self.root.rename(self.base / "missing")
        with self.assertRaises(FileNotFoundError):
            self.index.sync(force=True)

    def test_filters_and_invalid_modes(self):
        self.write("a.md", "---\ncreated: '2026-03-01'\ntype: article\n---\n浏览器")
        self.write("b.md", "---\ncreated: '2026-04-01'\ntype: note\n---\n浏览器")
        hits = self.index.search("浏览器", before="2026-03-15", after="2026-02-01", source_type="article")
        self.assertEqual(len(hits), 1)
        self.assertTrue(hits[0].source.endswith("a.md"))
        with self.assertRaises(ValueError):
            self.index.search("浏览器", mode="invalid")

    def test_explicit_budget_vectors_hybrid_and_model_switch(self):
        self.write("a.md", "# 浏览器\n\n页面导航\n\n网络连接\n\n设置入口")
        self.assertEqual(self.index.build_vectors(limit=1), 1)
        self.assertEqual(self.index._db.execute("SELECT COUNT(*) FROM vectors").fetchone()[0], 1)
        self.assertEqual(self.index.build_vectors(limit=10), 2)
        self.assertTrue(self.index.search("页面导航", mode="semantic"))
        self.assertTrue(self.index.search("页面导航", mode="hybrid"))
        self.index._encoder.model_id = "test:hash16:v2"
        self.assertEqual(self.index.search("页面导航", mode="semantic"), [])
        self.assertEqual(self.index.build_vectors(limit=1), 1)
        self.assertEqual(self.index._meta("vector_model"), "test:hash16:v2")
        self.assertEqual(self.index._db.execute("SELECT COUNT(*) FROM vectors").fetchone()[0], 1)

    def test_embedding_dimensions_invalid_and_model_id_required(self):
        with self.assertRaises(ValueError):
            KnowledgeIndex(self.root, self.base / "other.sqlite", embedder=mock_embed)
        self.write("a.md", "浏览器\n\n页面导航")
        self.index.build_vectors(limit=1)
        self.index._encoder.embedder = lambda _: [1.0, 0.0]
        with self.assertRaisesRegex(EmbeddingUnavailable, "dimensions"):
            self.index.build_vectors(limit=1)
        self.index._encoder.embedder = lambda _: [math.nan] * 16
        with self.assertRaises(EmbeddingUnavailable):
            self.index.build_vectors(limit=1)

    def test_no_local_model_does_not_download(self):
        self.write("a.md", "浏览器")
        self.index._encoder = __import__("ethan.knowledge.index_vectors", fromlist=["VectorEncoder"]).VectorEncoder()
        with patch("ethan.memory.embeddings._resolve_tokenizer_path", return_value=None), patch(
                "ethan.memory.embeddings._try_get_encoder", side_effect=AssertionError("download")):
            self.assertTrue(self.index.search("浏览器"))
            with self.assertRaises(EmbeddingUnavailable):
                self.index.build_vectors()

    def test_concurrent_connections_and_ttl(self):
        self.write("a.md", "浏览器页面导航")
        self.index.ttl = 3600
        self.index.sync()
        with patch.object(Path, "read_bytes", side_effect=AssertionError("full body scan")):
            self.assertTrue(self.index.search("浏览器"))
        second = KnowledgeIndex(self.root, self.db, ttl=0, embedder=mock_embed,
                                model_id="test:hash16:v1", count_tokens=len)
        try:
            with ThreadPoolExecutor(max_workers=4) as pool:
                futures = [pool.submit((self.index if i % 2 else second).search, "浏览器") for i in range(20)]
                self.assertTrue(all(f.result() for f in futures))
        finally:
            second.close()

    def test_vector_inference_outside_lock_and_stale_batch_rejected(self):
        import threading
        path = self.write("a.md", "浏览器页面导航")
        entered, release = threading.Event(), threading.Event()

        def slow_embed(text):
            entered.set()
            self.assertTrue(release.wait(5))
            return mock_embed(text)

        self.index._encoder.embedder = slow_embed
        second = KnowledgeIndex(self.root, self.db, ttl=0, count_tokens=len)
        try:
            with ThreadPoolExecutor(max_workers=2) as pool:
                building = pool.submit(self.index.build_vectors)
                self.assertTrue(entered.wait(5))
                # Search and sync acquire the SAME DB-path lock while inference waits.
                searching = pool.submit(second.search, "浏览器", mode="keyword")
                self.assertTrue(searching.result(timeout=3))
                path.write_text("修改浏览器内容", encoding="utf-8")
                second.sync(force=True)
                release.set()
                self.assertEqual(building.result(timeout=5), 0)
            self.assertEqual(self.index._db.execute("SELECT COUNT(*) FROM vectors").fetchone()[0], 0)
        finally:
            release.set()
            second.close()

    def test_search_reads_only_selected_document_payloads(self):
        import json
        for n in range(30):
            self.write(f"{n}.md", f"# 浏览器 {n}\n\n正文 {n} " + "无关内容" * 1000)
        self.index.sync()
        self.index.ttl = 3600
        statements = []
        self.index._db.set_trace_callback(statements.append)
        try:
            with patch("ethan.knowledge.index.json.loads", wraps=json.loads) as decode:
                hits = self.index.search("浏览器", limit=3, mode="keyword")
                self.assertEqual(len(hits), 3)
                self.assertEqual(decode.call_count, 3)
            queries = [sql for sql in statements if "FROM docs" in sql]
            self.assertEqual(sum(sql.startswith("SELECT item FROM docs WHERE path=") for sql in queries), 3)
            self.assertIn("SELECT path,doc_id,hash,date,source_type FROM docs", queries)
            self.assertFalse(any("SELECT * FROM docs" in sql for sql in queries))
        finally:
            self.index._db.set_trace_callback(None)

    def test_vector_cache_reuse_and_cross_connection_invalidation(self):
        import json

        from ethan.knowledge.index_vectors import vector_scores
        path = self.write("a.md", "浏览器页面导航")
        self.index.build_vectors()
        allowed = {str(path)}
        with self.index._lock:
            first = vector_scores(self.index, "浏览器", allowed)
            matrix = self.index._vector_cache[1]
            with patch("ethan.knowledge.index_vectors.json.loads", side_effect=AssertionError("decode")):
                self.assertEqual(vector_scores(self.index, "浏览器", allowed), first)
            self.assertIs(self.index._vector_cache[1], matrix)
        second = KnowledgeIndex(self.root, self.db, ttl=0, embedder=mock_embed,
                                model_id="test:hash16:v1", count_tokens=len)
        try:
            self.write("b.md", "浏览器新增文档")
            second.build_vectors()
            with self.index._lock, patch("ethan.knowledge.index_vectors.json.loads", wraps=json.loads) as decode:
                vector_scores(self.index, "浏览器", {str(path), str(self.root / "b.md")})
                self.assertEqual(decode.call_count, 2)
                self.assertIsNot(self.index._vector_cache[1], matrix)
            path.unlink()
            second.sync(force=True)
            with self.index._lock:
                scores = vector_scores(self.index, "浏览器", {str(path), str(self.root / "b.md")})
                self.assertEqual(len(scores), 1)
        finally:
            second.close()

    def test_duplicate_content_merged_and_ranked_ref_reads_concrete_copy(self):
        text = "---\nurl: https://example.org/duplicate\n---\n浏览器页面导航"
        self.write("a.md", text)
        self.write("b.md", text)
        self.write("c.md", "不同的浏览器页面")
        self.index.build_vectors(limit=256)
        for mode in ("keyword", "hybrid", "semantic"):
            hits = self.index.search("浏览器", mode=mode)
            duplicates = [hit for hit in hits if hit.source.endswith(("a.md", "b.md"))]
            self.assertEqual(len(duplicates), 1)
            self.assertTrue(duplicates[0].ref.startswith("kbc:"))
            self.assertEqual(self.index.read(duplicates[0].ref).source, duplicates[0].source)

    def test_full_ignores_paging_and_date_bounds_include_day(self):
        body = "浏览器\n\n" + "完整正文内容" * 3000
        self.write("a.md", "---\ncreated: '2026-03-01T14:30:00'\n---\n" + body)
        hit = self.index.search("浏览器", before="2026-03-01", after="2026-03-01")[0]
        full = self.index.read(hit.ref, full=True, max_chars=2, offset=100)
        self.assertEqual(full.content, body)
        self.assertFalse(full.truncated)
        for value in ("2026-2-01", "2026-02-30", "junk", "2026-03-01T12:00:00"):
            with self.assertRaises(ValueError):
                self.index.search("浏览器", before=value)

    def test_tokenizer_budget_sections_and_adjacency(self):
        text = "# 大章\n\n" + "超长段落" * 250 + "\n\n## 子章\n\n短段落\n\n下一段"
        chunks = chunk_markdown(text, count_tokens=len)
        self.assertGreater(len(chunks), 3)
        self.assertTrue(all(len(c.embedding_text) + 2 <= 512 for c in chunks))
        self.assertEqual(chunks[0].paragraph, chunks[1].paragraph)
        self.assertEqual(chunks[-1].section, ("大章", "子章"))
        self.assertEqual([c.ordinal for c in chunks], list(range(len(chunks))))
        self.assertEqual("".join(c.text for c in chunks if c.paragraph == 0), "超长段落" * 250)
        fallback = chunk_markdown("x" * 1500, count_tokens=lambda s: len(s.encode()))
        self.assertGreater(len(fallback), 1)
        code = chunk_markdown("# 外章\n\n```md\n# not a heading\n\ncode\n```", count_tokens=len)
        self.assertEqual(code[0].section, ("外章",))
        self.assertIn("# not a heading", code[0].text)


if __name__ == "__main__":
    unittest.main()
