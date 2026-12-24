"""夜间统一沉淀（做梦）— run_nightly_consolidation。

做梦（daily_consolidation 的 insight 挖掘）与结构化每日沉淀
（structured_consolidation）本是同一职责的两个 job：都在午夜跑、都扫当日
session、都调 LLM、都写 memory.db。合并为单一编排入口：

1. **结构化每日沉淀**：当日 session 重提取 → 准入 → pending 跨 session 复评 →
   TTL 过期 → 按域日摘要
2. **做梦（insight 挖掘）**：同步最新 memories 为向量去重底库 → 当日信号
   LLM 精炼 → embedding 去重 → insight 入向量库 → 反写（结构化候选走准入 /
   success_path 走 playbook）
3. **存量对账预览（只读）**：对已生效的 active 记忆做有界扫描，报告疑似重复 /
   有明确新证据的更新 / 冲突。不合并、不删除、不改状态。

顺序有意为之：结构化先跑，当日新准入的记忆会进入第 2 步的去重底库，
insight 不会与刚提取的长期记忆重复反写。

两步各自保留独立的 consolidation_jobs 记录（幂等粒度不变），本入口只做编排；
单步失败不影响另一步，失败 job 下一夜自动重试。

第三步是**只读**的存量对账预览（``stock_reconcile``）：把「两条都已生效」的记录
分成疑似重复 / 有明确新证据的更新 / 冲突，只出报告，不合并、不删除。
"""
from __future__ import annotations

import logging
from datetime import date, timedelta
from typing import Any

from ethan.memory.store import MemoryStore

logger = logging.getLogger(__name__)


async def run_nightly_consolidation(target_date: date | None = None) -> dict[str, Any]:
    """对当前用户（ETHAN_USER_ID）执行一次完整的夜间沉淀。

    target_date 默认昨天（0 点触发时信号都是昨天白天产生的）。调度方应在 arm 时
    把目标日固定下来再传入（见 ``nightly_schedule.arm_midnight``），不要依赖这个默认值。
    返回 {"date", "structured": {...}, "insights_added": int, "reconcile": {...}}。
    """
    from ethan.memory.daily_consolidation import run_daily_consolidation
    from ethan.memory.structured_consolidation import run_structured_consolidation

    d = target_date or (date.today() - timedelta(days=1))
    result: dict[str, Any] = {"date": d.isoformat(), "structured": {}, "insights_added": 0}

    # ① 结构化每日沉淀（重提取/复评/过期/日摘要）
    try:
        result["structured"] = await run_structured_consolidation(d)
    except Exception:
        logger.exception("[Nightly] structured consolidation failed for %s", d)
        result["structured"] = {"error": True}

    # ② 做梦：insight 挖掘（去重底库含 ① 刚准入的记忆）
    #     先全量重建 memory 向量索引（自愈迁移/手工编辑/forget 漂移），
    #     保证准入语义配对与混合召回的索引新鲜。
    #     重建与目标日无关，按**运行日**只做一次：补跑连续几个缺失日时，第 2 天起
    #     的新准入记录由 AdmissionPolicy 精确同步向量，不需要再全量重建
    #     （线上每次重建要对全部 active 记录各做一次 embedding）。
    result["reindexed"] = _reindex_once_per_run_day()

    try:
        result["insights_added"] = await run_daily_consolidation(d)
    except Exception:
        logger.exception("[Nightly] dream/insight consolidation failed for %s", d)

    # ③ 存量对账预览（只读）：放在最后，此时 ①② 的写入都已落库、向量索引最新。
    #    只出报告，不合并、不删除、不改任何记录状态。同样按运行日只做一次。
    result["reconcile"] = _reconcile_preview_once_per_run_day()

    logger.info(
        "[Nightly] %s done: structured=%s insights_added=%d reconcile=%s",
        d,
        {k: v for k, v in result["structured"].items() if k in ("candidates", "admitted", "skipped", "error")},
        result["insights_added"],
        result["reconcile"].get("summary"),
    )
    return result


def _run_day_stage_key(name: str) -> str:
    """按运行日计的阶段键（与目标日无关）。"""
    from ethan.core.context import get_user_id
    from ethan.memory.structured_consolidation import _run_local_date

    return f"nightly_{name}:{get_user_id() or 'default'}:{_run_local_date()}"


def _claim_run_day_stage(name: str) -> tuple[MemoryStore, str] | None:
    """认领一个「每个运行日一次」的阶段。返回 (store, key)；今天已做过则返回 None。"""
    store = MemoryStore()
    key = _run_day_stage_key(name)
    if store.claim_stage(key):
        return store, key
    store.close()
    return None


def _reindex_once_per_run_day() -> str:
    """全量重建向量索引，每个运行日最多一次。返回 ran / skipped_done / failed。"""
    from ethan.memory.memory_vectors import reindex_all

    claimed = _claim_run_day_stage("reindex")
    if claimed is None:
        return "skipped_done"
    store, key = claimed
    try:
        reindex_all()
    except Exception:
        logger.exception("[Nightly] memory vector reindex failed")
        # 没做成：撤回标记，让同一天的后续补跑可以重试
        store.release_stage(key)
        return "failed"
    finally:
        store.close()
    return "ran"


def _reconcile_preview_once_per_run_day() -> dict[str, Any]:
    """存量对账预览，每个运行日最多一次（只读，重复扫描只是浪费）。"""
    claimed = _claim_run_day_stage("reconcile")
    if claimed is None:
        return {"written": False, "summary": {}, "skipped": "done_earlier_today"}
    store, key = claimed
    try:
        report = run_stock_reconcile_preview()
        if report.get("error"):
            # 预览失败：撤回标记，允许同一天重试
            store.release_stage(key)
    finally:
        store.close()
    return report


def run_stock_reconcile_preview() -> dict[str, Any]:
    """夜间存量对账预览：有界、只读。失败只记日志，绝不影响夜间任务其余部分。

    返回 ``{"written": False, "summary": {各分类的计数}}``；出错时返回
    ``{"error": True, "written": False}``。报告只进日志与返回值，不落库——是否合并由人
    看过报告后决定。
    """
    try:
        from ethan.core.paths import user_vectors_db_path
        from ethan.memory.stock_reconcile import preview_stock_reconcile

        db_path = user_vectors_db_path()
        if not db_path.exists():
            return {"written": False, "summary": {}, "skipped": "no_db"}
        report = preview_stock_reconcile(db_path)
        summary = report.summary
        if summary.get("suspected_duplicate_pairs") or summary.get("conflict_pairs") or summary.get("evidenced_update_pairs"):
            logger.info(
                "[Nightly] stock reconcile preview (read-only): suspected_duplicates=%d "
                "evidenced_updates=%d conflicts=%d scanned=%d",
                summary.get("suspected_duplicate_pairs", 0),
                summary.get("evidenced_update_pairs", 0),
                summary.get("conflict_pairs", 0),
                summary.get("active_scanned", 0),
            )
        # 只返回计数，不带逐条明细：这个返回值会经 POST /memory/consolidate 原样返回给
        # 调用方，逐条明细里含有记忆记录 ID，而且可能有上千条。需要明细时直接调用
        # ``stock_reconcile.preview_stock_reconcile``。
        return {"written": False, "summary": summary}
    except Exception:
        logger.warning("[Nightly] stock reconcile preview failed", exc_info=True)
        return {"error": True, "written": False}
