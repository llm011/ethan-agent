"""存量 active 记忆只读对账预览的回归测试（全部使用脱敏合成数据）。

验证三件事：
- **分类正确**：疑似重复 / 有明确新证据的更新 / 冲突，三者互不混淆；
- **不靠年龄判断**：一条很旧、一条很新、事实值不同且无纠正证据 → 冲突（不是「更新」）；
- **只读**：扫描前后库文件字节级不变，报告 ``written=False``，重复运行结果稳定。

向量使用确定性 hash embedding（conftest 已全局强制），不依赖 BGE/网络。
"""
from __future__ import annotations

import hashlib
import time

import pytest

from ethan.memory.records import (
    EvidenceLevel,
    MemoryEvidence,
    MemoryRecord,
    MemoryStatus,
)
from ethan.memory.stock_reconcile import (
    CLASS_CONFLICT,
    CLASS_EVIDENCED_UPDATE,
    CLASS_SUSPECTED_DUPLICATE,
    preview_stock_reconcile,
)
from ethan.memory.store import MemoryStore
from ethan.memory.vector_store import VectorStore

BASE = 1_700_000_000.0  # 2023-11，固定合成时间
DAY = 86400.0


def _add(
    store: MemoryStore,
    vecs: VectorStore,
    *,
    mem_id: str,
    key: str,
    content: str,
    session: str,
    created_at: float,
    dimension: str = "identity.organization",
    scope_type: str = "user",
    scope_id: str = "self",
    level: str = EvidenceLevel.EXPLICIT.value,
    evidence_levels: list[str] | None = None,
    with_vector: bool = True,
    force_same_key: bool = False,
) -> None:
    record = MemoryRecord(
        id=mem_id,
        memory_type="personal_information",
        dimension=dimension,
        memory_key=key,
        content=content,
        scope_type=scope_type,
        scope_id=scope_id,
        memory_domain="general",
        status=MemoryStatus.ACTIVE.value,
        evidence_level=level,
        confidence=0.95,
        importance=0.8,
        source_session_id=session,
        source_message_id="1",
        created_at=created_at,
        updated_at=created_at,
    )
    levels = evidence_levels or [level]
    evidence = [
        MemoryEvidence(
            memory_id=mem_id,
            candidate_id=f"cand_{mem_id}_{idx}",
            evidence_level=lv,
            source_session_id=f"{session}_{idx}",
            source_message_id=str(idx + 1),
            source_role="user",
            source_quote=content[:200],
            observed_at=created_at + idx,
        )
        for idx, lv in enumerate(levels)
    ]
    if force_same_key:
        # 正常 API 的精确键约束会拒绝「同 key 第二条 active」。现实中的同键重复是
        # 历史/竞态遗留（绕过了约束），这里直接走底层插入来复现那种遗留状态。
        with store.transaction() as conn:
            store._insert_record(conn, record)
            for item in evidence:
                store._insert_evidence(conn, item)
    else:
        store.create_memory_with_evidence(record, evidence)
    if with_vector:
        from ethan.memory.embeddings import embed_sync

        vecs.add(id=mem_id, text=content, embedding=embed_sync(content), metadata={"type": "memory"})


@pytest.fixture
def synthetic_db(tmp_path):
    """合成库：覆盖三类 + 跨主体 + 缺向量 + 非 canonical 维度。"""
    db_path = tmp_path / "synthetic_memory.db"
    store = MemoryStore(db_path)
    vecs = VectorStore(db_path=db_path)

    # ① 疑似重复：同一任职组织、不同历史 key、不同写法
    _add(store, vecs, mem_id="mem_org_plain", key="organization_acme",
         content="用户就职于星澜科技", session="s_old", created_at=BASE)
    _add(store, vecs, mem_id="mem_org_detail", key="user_organization_acme",
         content="用户所在组织为星澜科技（使用内部工具协作）", session="s_new",
         created_at=BASE + 10 * DAY)

    # ② 冲突：事实值不同（前雇主 vs 现雇主），都没有纠正证据。
    #    一条比另一条旧 400 天——预览不得因此把旧的判成「失效/被更新」。
    _add(store, vecs, mem_id="mem_prev_employer", key="old_org_key",
         content="用户曾经在云枢网络工作", session="s_prev", created_at=BASE - 400 * DAY)
    _add(store, vecs, mem_id="mem_cur_employer", key="new_org_key",
         content="用户现在就职于星澜科技", session="s_cur", created_at=BASE + 200 * DAY)

    # ③ 有明确新证据的更新：同一 key 下内容不一致，其中一条带 corrected 证据
    _add(store, vecs, mem_id="mem_name_before", key="identity.preferred_name",
         content="用户叫李明", session="s_name1", created_at=BASE,
         dimension="identity.preferred_name")
    _add(store, vecs, mem_id="mem_name_corrected", key="identity.preferred_name",
         content="用户叫李鸣（更正：是鸣不是明）", session="s_name2",
         created_at=BASE + 5 * DAY, dimension="identity.preferred_name",
         evidence_levels=[EvidenceLevel.CORRECTED.value], force_same_key=True)

    # ④ 跨主体：另一个 scope 的同一事实，不得与 user/self 的任何记录配对
    _add(store, vecs, mem_id="mem_other_scope", key="organization_acme",
         content="用户就职于星澜科技", session="s_other", created_at=BASE + DAY,
         scope_id="alice")

    # ⑤ 缺向量：文本与 ① 的第一条完全相同，应靠归一化文本相等被判定为疑似重复
    _add(store, vecs, mem_id="mem_no_vector", key="organization_acme_copy",
         content="用户就职于星澜科技", session="s_copy", created_at=BASE + 2 * DAY,
         with_vector=False)

    store.close()
    vecs.close()
    return db_path


def _pairs(report, classification: str) -> list[frozenset[str]]:
    return [
        frozenset({p.left_id, p.right_id})
        for p in report.pairs
        if p.classification == classification
    ]


def test_same_fact_different_keys_is_suspected_duplicate(synthetic_db):
    report = preview_stock_reconcile(synthetic_db, scanned_at=BASE + 300 * DAY)
    dups = _pairs(report, CLASS_SUSPECTED_DUPLICATE)
    # 两条不同 key、同一任职组织 → 疑似重复
    assert frozenset({"mem_org_plain", "mem_org_detail"}) in dups
    # 缺向量的那条与文本相同的那条 → 仍靠文本相等判定
    assert frozenset({"mem_org_plain", "mem_no_vector"}) in dups


def test_different_fact_values_without_correction_is_conflict_not_update(synthetic_db):
    report = preview_stock_reconcile(synthetic_db, scanned_at=BASE + 300 * DAY)
    pair = frozenset({"mem_prev_employer", "mem_cur_employer"})
    # 事实值不同、无纠正证据 → 冲突
    assert pair in _pairs(report, CLASS_CONFLICT)
    # 绝不能被归为「有明确新证据的更新」——那需要 corrected 证据
    assert pair not in _pairs(report, CLASS_EVIDENCED_UPDATE)
    # 也绝不能被当成重复
    assert pair not in _pairs(report, CLASS_SUSPECTED_DUPLICATE)
    note = next(p.note for p in report.pairs if frozenset({p.left_id, p.right_id}) == pair)
    assert "不因某条更旧就判定它失效" in note


def test_corrected_evidence_marks_evidenced_update(synthetic_db):
    report = preview_stock_reconcile(synthetic_db, scanned_at=BASE + 300 * DAY)
    pair = frozenset({"mem_name_before", "mem_name_corrected"})
    assert pair in _pairs(report, CLASS_EVIDENCED_UPDATE)
    assert pair not in _pairs(report, CLASS_CONFLICT)
    note = next(p.note for p in report.pairs if frozenset({p.left_id, p.right_id}) == pair)
    assert "mem_name_corrected" in note and "纠正证据" in note


def test_cross_scope_never_paired(synthetic_db):
    report = preview_stock_reconcile(synthetic_db, scanned_at=BASE + 300 * DAY)
    for p in report.pairs:
        assert "mem_other_scope" not in {p.left_id, p.right_id}


def test_scan_is_read_only_and_stable(synthetic_db):
    before = hashlib.sha256(synthetic_db.read_bytes()).hexdigest()
    report1 = preview_stock_reconcile(synthetic_db, scanned_at=BASE + 300 * DAY)
    after1 = hashlib.sha256(synthetic_db.read_bytes()).hexdigest()
    report2 = preview_stock_reconcile(synthetic_db, scanned_at=BASE + 300 * DAY)
    after2 = hashlib.sha256(synthetic_db.read_bytes()).hexdigest()

    assert before == after1 == after2, "只读扫描改变了库文件"
    assert report1.written is False
    d1, d2 = report1.to_dict(), report2.to_dict()
    d1.pop("db_path"), d2.pop("db_path")
    assert d1 == d2


def test_scan_does_not_change_memory_status(synthetic_db):
    """只读的更强保证：扫描后所有记录仍是 active，证据行数不变。"""
    preview_stock_reconcile(synthetic_db, scanned_at=BASE + 300 * DAY)
    store = MemoryStore(synthetic_db)
    try:
        active = store.list_memories(status=MemoryStatus.ACTIVE.value)
        assert len(active) == 8
        for m in active:
            assert m.superseded_by is None
            assert len(store.list_evidence(m.id)) >= 1
    finally:
        store.close()


def test_bounded_limit(synthetic_db):
    report = preview_stock_reconcile(synthetic_db, limit=2, scanned_at=BASE + 300 * DAY)
    assert report.active_scanned == 2
    assert report.scan_limit == 2


def test_global_threshold_not_relaxed(synthetic_db, monkeypatch):
    monkeypatch.setattr("ethan.memory.memory_vectors.MERGE_L2_THRESHOLD", 0.7)
    report = preview_stock_reconcile(synthetic_db, strict_l2=1.5, scanned_at=BASE + 300 * DAY)
    assert report.strict_duplicate_l2 <= 0.7
    assert report.global_pair_l2 == 0.7


def test_missing_db_raises_instead_of_creating(tmp_path):
    """路径不存在时必须报错，不能悄悄新建一个空库（那会掩盖配置错误）。"""
    missing = tmp_path / "nope" / "memory.db"
    with pytest.raises(FileNotFoundError):
        preview_stock_reconcile(missing, scanned_at=time.time())
    assert not missing.exists()


def test_summary_counts_match_findings(synthetic_db):
    report = preview_stock_reconcile(synthetic_db, scanned_at=BASE + 300 * DAY)
    s = report.summary
    assert s["suspected_duplicate_pairs"] == len(_pairs(report, CLASS_SUSPECTED_DUPLICATE))
    assert s["evidenced_update_pairs"] == len(_pairs(report, CLASS_EVIDENCED_UPDATE))
    assert s["conflict_pairs"] == len(_pairs(report, CLASS_CONFLICT))
    assert s["active_scanned"] == 8
    assert s["missing_vectors"] == 1


# ── 有界性：键失去区分度时不能按平方膨胀 ──────────────────────────────────


def _db_with_shared_key(tmp_path, n: int, *, same_key: bool = True):
    """n 条同维度的 active 记忆，共用一个 memory_key（模拟键失去区分度的遗留数据）。"""

    db_path = tmp_path / f"shared_{n}_{same_key}.db"
    store = MemoryStore(db_path)
    vecs = VectorStore(db_path=db_path)
    for i in range(n):
        _add(
            store, vecs,
            mem_id=f"mem_{i:05d}",
            key="shared_key" if same_key else f"key_{i}",
            content=f"用户偏好第{i}项的独特内容编号{i}",
            session=f"s{i}",
            created_at=BASE + i,
            dimension="preference.tool",
            force_same_key=True,
        )
    store.close()
    vecs.close()
    return db_path


def test_huge_shared_key_bucket_is_skipped_not_quadratic(tmp_path):
    """2000 条共用一个键：不能做 200 万次两两比较，应跳过并计数。"""
    import time as _time

    from ethan.memory.stock_reconcile import MAX_BUCKET_PAIRWISE

    db = _db_with_shared_key(tmp_path, MAX_BUCKET_PAIRWISE * 50)
    t0 = _time.time()
    report = preview_stock_reconcile(db, scanned_at=BASE + 300 * DAY)
    elapsed = _time.time() - t0
    assert report.skipped_large_groups >= 1, "过大的桶应被跳过并计入 skipped_large_groups"
    assert elapsed < 3.0, f"有界扫描不应耗时 {elapsed:.1f}s"
    assert len(report.pairs) == 0


def test_report_is_capped_and_truncation_is_reported(tmp_path):
    """明细有上限；被截掉的数量要如实写进 summary，不能让人误以为报告完整。"""
    from ethan.memory.stock_reconcile import MAX_BUCKET_PAIRWISE, MAX_REPORT_PAIRS

    # 若干组「文本完全相同」的记录，每组刚好不超桶上限：每组 C(40,2)=780 对，
    # 三组共 2340 对，超过报告上限 2000。
    db_path = tmp_path / "capped.db"
    store = MemoryStore(db_path)
    vecs = VectorStore(db_path=db_path)
    per_group = MAX_BUCKET_PAIRWISE
    for g in range(3):
        for i in range(per_group):
            _add(
                store, vecs,
                mem_id=f"mem_g{g}_{i:03d}",
                key=f"key_g{g}_{i}",
                content=f"第{g}组的完全相同内容",
                session=f"s_g{g}_{i}",
                created_at=BASE + g * 10 * DAY + i,
                dimension="preference.tool",
                force_same_key=False,
            )
    store.close()
    vecs.close()

    report = preview_stock_reconcile(db_path, scanned_at=BASE + 300 * DAY)
    total = 3 * (per_group * (per_group - 1) // 2)
    assert report.summary["suspected_duplicate_pairs"] == total
    assert len(report.pairs) == MAX_REPORT_PAIRS
    assert report.summary["pairs_truncated"] == total - MAX_REPORT_PAIRS


def test_normal_sized_shared_key_group_is_still_reported(tmp_path):
    """上限不能误伤正常规模：十几条同键记录仍要逐对报告。"""
    db = _db_with_shared_key(tmp_path, 12)
    report = preview_stock_reconcile(db, scanned_at=BASE + 300 * DAY)
    assert len(report.pairs) == 12 * 11 // 2
    assert report.summary["pairs_truncated"] == 0
