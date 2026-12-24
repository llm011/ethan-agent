"""存量 active 记忆的有界、只读对账预览。

写入时的防线（精确键 + 语义配对）只在**候选落地那一刻**生效，错过一次就永久并存。
本模块回头检查「两条都已生效」的存量，但**只出报告，不做任何合并、删除或状态变更**。

每对记录归入三类之一：

- ``suspected_duplicate``  疑似重复：同一事实的两种写法。判定依据是**内容证据**——
                          归一化后文本相等、或向量距离极近。只标记「疑似」，合并与否
                          由人决定。
- ``evidenced_update``     有明确新证据的更新：两条事实值不同，且其中一条带有
                          ``corrected`` 级证据（用户明确纠正过）。这是唯一带「更新」
                          字样的类别，因为它有正向证据支撑，而不是靠新旧推断。
- ``conflict``             冲突：事实值不同，又没有纠正证据说明哪条作数。可能是换
                          工作、可能是抽取矛盾——**无法从数据判定**，必须人工处理。

刻意**不做**的事
----------------
- 不按年龄判失效：不因为一条「更旧」就把它归为过时。旧记录可能仍然正确（用户在
  同一家公司待了很多年），新记录也可能是抽取错误。年龄只作为展示信息附带。
- 不自动合并、不 supersede、不改 status、不迁移证据、不动向量索引。
- 不触发 embedding：只复用 ``vec_index`` 里已有的向量；缺向量的记录跳过距离信号。

安全保证
--------
- 数据库以 ``mode=ro`` URI 打开，全程只有 SELECT；不实例化 ``MemoryStore`` /
  ``VectorStore``（它们的构造会 CREATE TABLE / 建目录），因此对正在运行的真实库
  也不会产生写入或 schema 变更。
- 扫描有界（``limit`` + 维度内分组 + 组内两两比较上限），比较只在同
  ``(scope_type, scope_id, memory_domain, dimension)`` 内进行，跨主体天然不配对。
- 全局语义阈值 ``MERGE_L2_THRESHOLD`` 只用作「疑似重复」的距离上界，本模块不放宽它。

重复运行稳定：输出按确定性键排序，不含随机 id/时间戳（``scanned_at`` 除外）。
"""
from __future__ import annotations

import json
import logging
import re
import sqlite3
import unicodedata
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

# 无精确文本证据时，认定「疑似同一事实」的向量距离门槛。
# 刻意严于 admission 的 MERGE_L2_THRESHOLD(0.7)：预览的误报会浪费人工复核时间。
STRICT_DUPLICATE_L2 = 0.55

DEFAULT_SCAN_LIMIT = 5000
# 单个 (scope, domain, dimension) 分组超过这个条数时不再做两两比较（O(n²) 护栏），
# 只按精确键/归一化文本分组——后者是 O(n)，仍然有界。
MAX_PAIRWISE_GROUP = 400
# 单个桶（同文本 / 同键 / 同事实值）做两两比较的成员数上限。桶内是 O(k²)，而且一个桶
# 里有很多条本身就说明这个键或文本已经失去区分度，逐对报告没有意义。现实中的同键
# 重复是个位到十几条的规模，40 足够覆盖，对应最多 780 对。
MAX_BUCKET_PAIRWISE = 40
# 同一维度内不同事实值的个数上限；超过则跳过「事实值不同」的组间比较。
MAX_FACT_VALUES = 50
# 报告里最多保留多少对。这是最后一道护栏：无论哪条比较路径，报告都不该无限膨胀。
# 超出时按排序保留前 N 对，并在 summary 的 pairs_truncated 里如实记下截掉了多少。
MAX_REPORT_PAIRS = 2000

CLASS_SUSPECTED_DUPLICATE = "suspected_duplicate"
CLASS_EVIDENCED_UPDATE = "evidenced_update"
CLASS_CONFLICT = "conflict"

# 用户明确纠正过的证据级别（records.EvidenceLevel.CORRECTED）
_CORRECTED_LEVEL = "corrected"


@dataclass
class EvidenceItem:
    session_id: str
    level: str
    observed_at: float | None


@dataclass
class MemberReport:
    id: str
    memory_key: str
    dimension: str
    content: str
    confidence: float
    evidence_level: str
    created_at: float
    updated_at: float
    scope_type: str
    scope_id: str
    memory_domain: str
    evidence_count: int
    corrected_evidence_count: int
    distinct_sessions: int
    canonical_value: str | None = None
    evidence: list[EvidenceItem] = field(default_factory=list)


@dataclass
class PairFinding:
    classification: str
    dimension: str
    scope_type: str
    scope_id: str
    left_id: str
    right_id: str
    l2_distance: float | None
    basis: str
    note: str


@dataclass
class ReconcileReport:
    db_path: str
    scanned_at: float
    scan_limit: int
    active_scanned: int
    missing_vectors: int
    skipped_large_groups: int
    strict_duplicate_l2: float
    global_pair_l2: float
    written: bool
    pairs: list[PairFinding]
    summary: dict[str, int]

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _connect_readonly(db_path: Path | str) -> sqlite3.Connection:
    """以只读 URI 打开库；路径不存在时 sqlite 会抛错而不是新建空库。"""
    path = Path(db_path).resolve()
    if not path.exists():
        raise FileNotFoundError(f"memory db not found: {path}")
    uri = f"file:{path.as_posix()}?mode=ro"
    conn = sqlite3.connect(uri, uri=True, timeout=30.0)
    conn.row_factory = sqlite3.Row
    try:
        import sqlite_vec

        conn.enable_load_extension(True)
        sqlite_vec.load(conn)
        conn.enable_load_extension(False)
    except Exception:
        # 没有 sqlite-vec 扩展时仍可做文本/键分组，只是没有距离信号。
        logger.debug("sqlite-vec unavailable for stock reconcile read", exc_info=True)
    return conn


def _normalize(text: str) -> str:
    """NFKC 归一 + 去标点/空白 + 小写，用于「同一事实的不同写法」的保守比对。"""
    text = unicodedata.normalize("NFKC", text or "")
    return re.sub(r"[^\w\u4e00-\u9fff]+", "", text).lower()


def _load_active(conn: sqlite3.Connection, limit: int, now: float) -> list[dict[str, Any]]:
    # 最新更新优先，保证有界扫描覆盖最近仍在被强化的记录
    rows = conn.execute(
        "SELECT * FROM memories WHERE status='active' AND (valid_until IS NULL OR valid_until >= ?) "
        "ORDER BY updated_at DESC, id ASC LIMIT ?",
        (now, int(limit)),
    ).fetchall()
    return [dict(r) for r in rows]


def _load_evidence(conn: sqlite3.Connection, memory_id: str) -> list[EvidenceItem]:
    rows = conn.execute(
        "SELECT evidence_level, source_session_id, observed_at FROM memory_evidence "
        "WHERE memory_id=? ORDER BY observed_at ASC, created_at ASC",
        (memory_id,),
    ).fetchall()
    return [
        EvidenceItem(
            session_id=r["source_session_id"] or "",
            level=r["evidence_level"] or "",
            observed_at=r["observed_at"],
        )
        for r in rows
    ]


def _vector_map(conn: sqlite3.Connection, ids: list[str]) -> dict[str, Any]:
    """读取 vec_index 中已有向量；扩展/依赖缺失时返回空映射（调用方降级为纯文本比对）。"""
    if not ids:
        return {}
    try:
        import numpy as np
    except Exception:
        logger.warning("numpy unavailable; distance signals disabled", exc_info=True)
        return {}
    out: dict[str, Any] = {}
    for mid in ids:
        try:
            row = conn.execute("SELECT embedding FROM vec_index WHERE id=?", (mid,)).fetchone()
        except sqlite3.Error:
            return {}
        if row is None or row[0] is None:
            continue
        try:
            vec = np.frombuffer(row[0], dtype=np.float32)
            if vec.size:
                out[mid] = vec
        except Exception:
            continue
    return out


def _l2(a: Any, b: Any) -> float | None:
    try:
        import numpy as np

        return float(np.linalg.norm(a - b))
    except Exception:
        return None


def _member(row: dict[str, Any], conn: sqlite3.Connection) -> MemberReport:
    evidence = _load_evidence(conn, row["id"])
    return MemberReport(
        id=row["id"],
        memory_key=row["memory_key"] or "",
        dimension=row["dimension"] or "",
        content=row["content"] or "",
        confidence=float(row.get("confidence") or 0.0),
        evidence_level=row.get("evidence_level") or "",
        created_at=float(row.get("created_at") or 0.0),
        updated_at=float(row.get("updated_at") or 0.0),
        scope_type=row.get("scope_type") or "user",
        scope_id=row.get("scope_id") or "self",
        memory_domain=row.get("memory_domain") or "general",
        evidence_count=len(evidence),
        corrected_evidence_count=sum(1 for e in evidence if e.level == _CORRECTED_LEVEL),
        distinct_sessions=len({e.session_id for e in evidence if e.session_id}),
        canonical_value=_canonical_value(row),
        evidence=evidence,
    )


def _canonical_value(row: dict[str, Any]) -> str | None:
    """该记录的确定性事实值（如任职组织）；维度无规则或无法确定时为 None。"""
    from ethan.memory.canonical import canonical_fact_value

    structured: dict[str, Any] = {}
    try:
        parsed = json.loads(row.get("structured_data") or "{}")
        if isinstance(parsed, dict):
            structured = parsed
    except (json.JSONDecodeError, TypeError):
        structured = {}
    try:
        return canonical_fact_value(row.get("dimension") or "", structured, row.get("content") or "")
    except Exception:
        return None


def _classify(left: MemberReport, right: MemberReport, distance: float | None, strict_l2: float) -> str | None:
    """给一对同主体、同维度的记录分类；不足以认定有关系时返回 None（不报告）。

    判定顺序——先看**内容证据**，再看距离，最后才落到「事实值不同」的两个分支：

    1. 归一化文本相等，或确定性事实值相等 → 疑似重复（最硬的证据）。
    2. 向量距离 ≤ 严门槛 → 疑似重复。
    3. 确定性事实值**不同**（两条都能提取出值且不相等），或同一 ``memory_key``
       下内容不一致：带用户纠正证据 → 有明确新证据的更新；否则 → 冲突。
    4. 其余（距离在严门槛与全局阈值之间，或无距离信号且文本不同）→ 不报告。

    「事实值不同」的判定**不看年龄**：不会因为某条更旧就把它归为过时。
    """
    if _normalize(left.content) == _normalize(right.content):
        return CLASS_SUSPECTED_DUPLICATE
    lv, rv = left.canonical_value, right.canonical_value
    if lv is not None and rv is not None:
        if lv == rv:
            return CLASS_SUSPECTED_DUPLICATE
        return _classify_divergent(left, right)
    if distance is not None and distance <= strict_l2:
        return CLASS_SUSPECTED_DUPLICATE
    if left.memory_key == right.memory_key:
        # 同一个键下两条 active 内容却不同：精确键约束本应阻止，这是历史/竞态遗留。
        return _classify_divergent(left, right)
    return None


def _classify_divergent(left: MemberReport, right: MemberReport) -> str:
    """事实值不同：有用户纠正证据才算「更新」，否则是「冲突」。"""
    if left.corrected_evidence_count or right.corrected_evidence_count:
        return CLASS_EVIDENCED_UPDATE
    return CLASS_CONFLICT


def _note(classification: str, left: MemberReport, right: MemberReport) -> str:
    if classification == CLASS_SUSPECTED_DUPLICATE:
        return "疑似同一事实的两种写法；是否合并需人工确认，本预览不执行合并。"
    if classification == CLASS_EVIDENCED_UPDATE:
        corrected = left if left.corrected_evidence_count else right
        other = right if corrected is left else left
        return (
            f"事实值不同，且 {corrected.id} 带有用户纠正证据（corrected），"
            f"可能是对 {other.id} 的更正。请人工核对后决定是否 supersede；预览不自动替换。"
        )
    return (
        "两条生效记录的事实值不同，且都没有用户纠正证据——无法判断哪条代表当前事实"
        "（可能是真实变更，也可能是抽取矛盾）。需人工确认；预览不合并、不删除，"
        "也不因某条更旧就判定它失效。"
    )


def preview_stock_reconcile(
    db_path: Path | str,
    *,
    limit: int = DEFAULT_SCAN_LIMIT,
    strict_l2: float = STRICT_DUPLICATE_L2,
    global_l2: float | None = None,
    scanned_at: float | None = None,
) -> ReconcileReport:
    """对已生效 active 记忆做有界只读对账预览。

    ``global_l2`` 默认取 ``memory_vectors.MERGE_L2_THRESHOLD``；调用方不得传更大的值
    来放宽判定——这里会钳制到全局阈值。
    """
    import time

    from ethan.memory.memory_vectors import MERGE_L2_THRESHOLD

    if global_l2 is None:
        global_l2 = MERGE_L2_THRESHOLD
    strict = min(float(strict_l2), float(global_l2))
    scan_at = scanned_at if scanned_at is not None else time.time()

    conn = _connect_readonly(db_path)
    try:
        rows = _load_active(conn, int(limit), scan_at)
        vecs = _vector_map(conn, [r["id"] for r in rows])
        members = {row["id"]: _member(row, conn) for row in rows}
        missing_vectors = sum(1 for mid in members if mid not in vecs)

        # 按「主体作用域 + 域 + 维度」分组：跨 scope / 跨维度不比较
        groups: dict[tuple[str, str, str, str], list[MemberReport]] = {}
        for m in members.values():
            groups.setdefault((m.scope_type, m.scope_id, m.memory_domain, m.dimension), []).append(m)

        findings: list[PairFinding] = []
        skipped_large = 0
        for (_scope_type, _scope_id, _domain, _dimension), group in groups.items():
            group.sort(key=lambda m: m.id)
            # 桶 = 可能相关的记录集合。按三种精确信号分桶，只在桶内两两比较：
            #   - 归一化文本相同
            #   - memory_key 相同
            #   - 确定性事实值相同（canonical）
            # 再加上「事实值不同」的跨桶比较（见下）。分桶让比较次数与真正相关的
            # 记录数成正比，而不是与整个维度的规模平方成正比。
            buckets: dict[tuple[str, str], list[MemberReport]] = {}
            for m in group:
                buckets.setdefault(("text", _normalize(m.content)), []).append(m)
                buckets.setdefault(("key", m.memory_key), []).append(m)
                if m.canonical_value:
                    buckets.setdefault(("fact", m.canonical_value), []).append(m)
            reported: set[tuple[str, str]] = set()

            for bucket in buckets.values():
                # 桶内是两两比较：大量记录共用同一个 memory_key 时，一个桶就能有上千条，
                # 比较次数按平方增长（实测 2000 条共用一键 → 200 万对、7 秒多）。这样的桶
                # 本身也说明键已经失去区分度，逐对报告没有意义，直接跳过并计数。
                if len(bucket) > MAX_BUCKET_PAIRWISE:
                    skipped_large += 1
                    continue
                for i in range(len(bucket)):
                    for j in range(i + 1, len(bucket)):
                        a, b = bucket[i], bucket[j]
                        distance = _l2(vecs[a.id], vecs[b.id]) if a.id in vecs and b.id in vecs else None
                        cls = _classify(a, b, distance, strict)
                        if cls is None:
                            continue
                        pair = (a.id, b.id) if a.id <= b.id else (b.id, a.id)
                        if pair in reported:
                            continue
                        reported.add(pair)
                        findings.append(_finding(cls, a, b, vecs, "exact_signal"))

            # 「事实值不同」：同一维度里带不同 canonical 值的记录两两比较。
            # 值的个数通常很少（一家公司一个值），所以按值分组后组间两两比较是有界的。
            fact_groups: dict[str, list[MemberReport]] = {}
            for m in group:
                if m.canonical_value:
                    fact_groups.setdefault(m.canonical_value, []).append(m)
            values = sorted(fact_groups)
            if len(values) <= MAX_FACT_VALUES:
                for i in range(len(values)):
                    for j in range(i + 1, len(values)):
                        for a in fact_groups[values[i]]:
                            for b in fact_groups[values[j]]:
                                pair = (a.id, b.id) if a.id <= b.id else (b.id, a.id)
                                if pair in reported:
                                    continue
                                reported.add(pair)
                                # 走同一个 _classify：分类规则只在一个地方定义。
                                # a、b 的 canonical 值必然不同，所以结果只会是更新或冲突。
                                cls = _classify(a, b, None, strict)
                                assert cls in (CLASS_EVIDENCED_UPDATE, CLASS_CONFLICT)
                                findings.append(_finding(cls, a, b, vecs, "fact_value_differs"))
            else:
                skipped_large += 1

            # 纯向量近邻（没有精确信号、只是写得像）：只对不太大的组做 O(n²)，
            # 避免大维度把预览拖成分钟级。
            if len(group) <= MAX_PAIRWISE_GROUP:
                for i in range(len(group)):
                    for j in range(i + 1, len(group)):
                        a, b = group[i], group[j]
                        pair = (a.id, b.id) if a.id <= b.id else (b.id, a.id)
                        if pair in reported:
                            continue
                        if a.id not in vecs or b.id not in vecs:
                            continue
                        distance = _l2(vecs[a.id], vecs[b.id])
                        if distance is None or distance > strict:
                            continue
                        reported.add(pair)
                        findings.append(
                            _finding(CLASS_SUSPECTED_DUPLICATE, a, b, vecs, "vector_distance")
                        )
            else:
                skipped_large += 1

        findings.sort(key=lambda p: (p.classification, p.dimension, p.scope_type, p.scope_id, p.left_id, p.right_id))
        # 计数按截断前的全量算：摘要反映的是「发现了多少」，明细只是取前 N 条。
        summary = {
            "active_scanned": len(rows),
            "suspected_duplicate_pairs": sum(1 for p in findings if p.classification == CLASS_SUSPECTED_DUPLICATE),
            "evidenced_update_pairs": sum(1 for p in findings if p.classification == CLASS_EVIDENCED_UPDATE),
            "conflict_pairs": sum(1 for p in findings if p.classification == CLASS_CONFLICT),
            "missing_vectors": missing_vectors,
            "skipped_large_groups": skipped_large,
            "pairs_truncated": max(0, len(findings) - MAX_REPORT_PAIRS),
        }
        findings = findings[:MAX_REPORT_PAIRS]
        return ReconcileReport(
            db_path=str(Path(db_path).resolve()),
            scanned_at=scan_at,
            scan_limit=int(limit),
            active_scanned=len(rows),
            missing_vectors=missing_vectors,
            skipped_large_groups=skipped_large,
            strict_duplicate_l2=strict,
            global_pair_l2=float(global_l2),
            written=False,
            pairs=findings,
            summary=summary,
        )
    finally:
        conn.close()


def _finding(
    classification: str, left: MemberReport, right: MemberReport, vecs: dict[str, Any], basis: str
) -> PairFinding:
    distance = _l2(vecs[left.id], vecs[right.id]) if left.id in vecs and right.id in vecs else None
    a, b = (left, right) if left.id <= right.id else (right, left)
    return PairFinding(
        classification=classification,
        dimension=a.dimension,
        scope_type=a.scope_type,
        scope_id=a.scope_id,
        left_id=a.id,
        right_id=b.id,
        l2_distance=round(distance, 4) if distance is not None else None,
        basis=basis,
        note=_note(classification, a, b),
    )
