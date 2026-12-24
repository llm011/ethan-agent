"""Daily structured-memory consolidation.

This is the second half of the structured-memory pipeline. Incremental
extraction runs on short turns (<3) then every three turns; the daily pass
fills gaps from any short sessions the real-time path missed, re-evaluates
pending observations across sessions, expires TTL records, and writes
general/companion daily summaries separately.
"""
from __future__ import annotations

import json
import logging
import time
from datetime import date, datetime, timedelta
from typing import Any

from ethan.core.context import get_user_id
from ethan.memory.admission import (
    PIPELINE_VERSION,
    claim_daily,
    complete_daily,
    fail_daily,
    run_daily_admission,
)
from ethan.memory.records import DailySummary, MemoryDomain, MemoryStatus
from ethan.memory.store import MemoryStore

logger = logging.getLogger(__name__)

_SUMMARY_KEYS = (
    "activities",
    "outcomes",
    "decisions",
    "personal_updates",
    "methodology_evidence",
    "skill_learnings",
    "open_loops",
)

_SUMMARY_SYSTEM = (
    "你是结构化记忆每日摘要器。只输出严格 JSON，不要 markdown 或解释文字。"
    "不得创造来源中不存在的事实，不得把单次行为或情绪升级为稳定特征。"
)

# DailySummary.summary_text 的硬上限（records._bounded_text）。渲染时按这个预算裁剪，
# 不让超长摘要把整个 daily job 炸成 failed。
SUMMARY_TEXT_MAX = 12000
_SUMMARY_TRUNCATED_NOTE = "（摘要超出长度上限，另有 {n} 条未列入）"
_SUMMARY_TRUNCATED_SHORT = "（摘要已截断）"

# 送给摘要 LLM 的候选条数上限。每条 content 最多 4000 字符，不设上限时 prompt 会
# 随当日准入量线性膨胀；超出部分不进 LLM，但仍会出现在 fallback/裁剪后的摘要里。
_SUMMARY_LLM_MAX_ITEMS = 200


def _day_bounds(d: date) -> tuple[float, float]:
    from ethan.core.timezone import get_local_timezone

    tz = get_local_timezone()
    start = datetime(d.year, d.month, d.day, tzinfo=tz)
    end = start + timedelta(days=1)
    return start.timestamp(), end.timestamp()


# 兜底扫描门槛：短会话在 12 点补一次提取
# 用 token 数而非字符数：字符数对英文形同虚设（"hello there" 才 11 字符就破门），
# token 跨中英文对齐——"我最近在研究机器人"≈9 tok，"hello"=1 tok，"hello there"=2 tok。
_BACKFILL_MIN_TOKENS = 15          # user 消息累计 token 门槛，过滤 hi/hello/嗯 等纯寒暄
_BACKFILL_MAX_USER_TURNS = 2       # 只补 user_turns <= 2 的 session（3 轮已能实时触发）


async def _backfill_short_sessions(
    target_date: date,
    start_ts: float,
    end_ts: float,
    model: str,
    user_id: str,
) -> int:
    """12 点兜底扫描：对当日 user_turns < 3 但内容有价值的 session 补一次提取。

    解决场景：实时链路对 <3 轮短会话即时触发后，这里只兜历史 session——
    尤其是本修复上线前产生的旧短会话，它们的 explicit 事实当年没被抽取，
    午夜扫描补一次。

    过滤：
    - 跳过 heartbeat / midnight 等 system session
    - user_turns >= 3 的 session 已经实时触发过，跳过
    - user 消息累计 token < _BACKFILL_MIN_TOKENS 视为闲聊，跳过（避免浪费 LLM token）
    - _run_structured_extraction 内部还有 claim_job + 水位线检查，已提取过的会自动 return

    返回本次兜底扫描尝试提取的 session 数。
    """
    from ethan.interface.routers.tasks import _run_structured_extraction
    from ethan.memory.session import get_session_store

    sess_store = await get_session_store()
    tried = 0
    sessions = await sess_store.list_in_range(
        start_ts, end_ts,
        exclude_sources=["heartbeat"],
        exclude_title_prefixes=["[心跳]", "[午夜]"],
    )
    for sess_meta in sessions:
        full_sess = await sess_store.load(sess_meta.id)
        if not full_sess:
            continue
        user_msgs = [m for m in full_sess.messages if m.role == "user" and m.content]
        if len(user_msgs) >= 3:
            continue  # 已能被实时链路触发
        if len(user_msgs) > _BACKFILL_MAX_USER_TURNS:
            continue
        from ethan.memory.embeddings import count_tokens
        total_tokens = sum(count_tokens(m.content) for m in user_msgs)
        if total_tokens < _BACKFILL_MIN_TOKENS:
            continue  # 闲聊过滤
        try:
            await _run_structured_extraction(
                full_sess, model, user_id, len(user_msgs), force=True,
            )
            tried += 1
        except Exception:
            logger.warning(
                "[StructuredConsolidation] backfill failed for session=%s",
                sess_meta.id, exc_info=True,
            )
    return tried


def _candidate_payload(candidates: list) -> list[dict[str, Any]]:
    """日摘要 LLM 的输入。

    调用方传入的是 ``MemoryRecord``（已准入的记忆），它**没有** ``source_quote`` 字段
    ——quote 只存在于 ``memory_evidence`` 行上。此前这里直接取 ``candidate.source_quote``，
    每晚必抛 ``AttributeError``，被上层吞掉后退化成模板摘要，LLM 压缩从未真正生效。
    """
    payload: list[dict[str, Any]] = []
    for candidate in candidates:
        item = {
            "id": candidate.id,
            "memory_type": candidate.memory_type,
            "dimension": candidate.dimension,
            "content": candidate.content,
            "structured_data": candidate.structured_data,
            "scope_type": candidate.scope_type,
            "scope_id": candidate.scope_id,
            "evidence_level": candidate.evidence_level,
            "source_session_id": candidate.source_session_id,
            "source_message_id": candidate.source_message_id,
        }
        # MemoryCandidate 有 source_quote；MemoryRecord 没有（quote 在 evidence 行上）。
        quote = getattr(candidate, "source_quote", None)
        if quote:
            item["source_quote"] = quote
        payload.append(item)
    return payload


def _fallback_summary(candidates: list, *, domain: str) -> dict[str, Any]:
    """Build a conservative, source-backed summary when the LLM is unavailable."""
    result: dict[str, Any] = {key: [] for key in _SUMMARY_KEYS}
    for candidate in candidates:
        item = {
            "content": candidate.content,
            "memory_type": candidate.memory_type,
            "source_session_id": candidate.source_session_id,
            "source_message_id": candidate.source_message_id,
        }
        if candidate.memory_type == "activity":
            result["activities"].append(item)
        elif candidate.memory_type == "decision":
            result["decisions"].append(item)
        elif candidate.memory_type in {"personal_information", "preference", "relationship"}:
            result["personal_updates"].append(item)
        elif candidate.memory_type == "methodology":
            result["methodology_evidence"].append(item)
        elif candidate.memory_type == "skill_experience":
            result["skill_learnings"].append(item)
        elif domain == MemoryDomain.COMPANION.value:
            result["outcomes"].append(item)
    return result


async def _summarize_candidates(candidates: list, *, domain: str) -> dict[str, Any]:
    if not candidates:
        return {key: [] for key in _SUMMARY_KEYS}
    fallback = _fallback_summary(candidates, domain=domain)
    try:
        from ethan.memory.consolidator import get_lite_model
        from ethan.providers.base import Message
        from ethan.providers.manager import create_provider

        # LLM 只压缩前 N 条，控制 prompt 体积；被截掉的条目在下面并回结果，
        # 保证「进了摘要来源的记忆一条都不丢」。
        llm_items = candidates[:_SUMMARY_LLM_MAX_ITEMS]
        overflow = candidates[_SUMMARY_LLM_MAX_ITEMS:]
        prompt = (
            "请把以下来源明确的记忆候选压缩为每日摘要。输出 JSON 对象，键必须为："
            + ", ".join(_SUMMARY_KEYS)
            + "。每个值必须为数组；每项保留 content 与 source_session_id/source_message_id。"
            + ("这是苏念 companion 域，只能总结情绪事件/支持偏好/边界。" if domain == MemoryDomain.COMPANION.value else "不得包含 companion 情感内容。")
            + "\n候选：\n"
            + json.dumps(_candidate_payload(llm_items), ensure_ascii=False)
        )
        provider = create_provider(get_lite_model())
        response = await provider.chat(
            [Message(role="user", content=prompt)],
            system=_SUMMARY_SYSTEM,
        )
        raw = (response.content or "").strip()
        if "```" in raw:
            return fallback
        data = json.loads(raw)
        if not isinstance(data, dict):
            return fallback
        normalized: dict[str, Any] = {}
        for key in _SUMMARY_KEYS:
            value = data.get(key, [])
            normalized[key] = value if isinstance(value, list) else []
        if overflow:
            # LLM 没看到的那部分按确定性规则归类后并入，不静默丢弃
            extra = _fallback_summary(overflow, domain=domain)
            for key in _SUMMARY_KEYS:
                if extra[key]:
                    normalized[key] = list(normalized[key]) + extra[key]
        return normalized
    except Exception:
        logger.warning("[StructuredConsolidation] summary LLM failed; using fallback", exc_info=True)
        return fallback


def _summary_text(data: dict[str, Any], *, max_chars: int | None = None) -> str:
    """把摘要结构渲染成 Markdown，并保证结果不超过 ``max_chars``。

    ``DailySummary.summary_text`` 上限 12000 字符，超限会在构造时 raise，把整个
    daily job 标成 failed（历史上已有整天因此没有摘要）。这里按**整条**
    裁剪：放不下的条目整条丢弃并在末尾注明条数，绝不输出半句话——半句事实比没有
    更糟。单条本身超长的（content 上限 4000，不会发生）才做硬截断。
    """
    limit = max(0, max_chars if max_chars is not None else SUMMARY_TEXT_MAX)
    labels = {
        "activities": "活动",
        "outcomes": "结果",
        "decisions": "决定",
        "personal_updates": "个人更新",
        "methodology_evidence": "方法论证据",
        "skill_learnings": "技能经验",
        "open_loops": "待继续",
    }
    dropped = 0
    # 第一遍：在「预留了注记空间」的预算内收集完整行
    note = _SUMMARY_TRUNCATED_NOTE.format(n=0)
    budget = limit - len(note) - 1
    lines: list[str] = []
    used = 0
    for key in _SUMMARY_KEYS:
        items = data.get(key) or []
        if not items:
            continue
        header = f"## {labels[key]}"
        header_cost = len(header) + (1 if lines else 0)
        if used + header_cost > budget:
            dropped += sum(1 for item in items if _item_text(item))
            continue
        section: list[str] = [header]
        used += header_cost
        for item in items:
            content = _item_text(item)
            if not content:
                continue
            line = f"- {content}"
            cost = len(line) + 1
            if used + cost > budget:
                dropped += 1
                continue
            section.append(line)
            used += cost
        if len(section) > 1:
            lines.extend(section)
        else:
            # 只有标题没有内容：撤回标题占用的预算
            used -= header_cost
    if dropped:
        lines.append(_SUMMARY_TRUNCATED_NOTE.format(n=dropped))
    text = "\n".join(lines)
    # 第二遍：硬保证。上面的预算按「每行都带一个分隔符」估算，已偏保守；这里再兜一次，
    # 应对 limit 小到连注记都放不下的极端情况——此时宁可只留一条尽量短的提示。
    if len(text) <= limit:
        return text
    if limit <= len(note):
        # 连注记都放不下：只留一条不带数字的短提示（硬截断注记会写出错误的「0 条」）
        return _SUMMARY_TRUNCATED_SHORT[:limit]
    kept: list[str] = []
    length = 0
    for line in lines:
        cost = len(line) + (1 if kept else 0)
        if length + cost > limit:
            break
        kept.append(line)
        length += cost
    return "\n".join(kept)


def _item_text(item: Any) -> str:
    if isinstance(item, dict):
        return str(item.get("content", "")).strip()
    return str(item).strip()


def _expire_memories(store: MemoryStore, now: float) -> int:
    expired = 0
    for memory in store.list_memories(status=MemoryStatus.ACTIVE.value, limit=5000):
        if memory.valid_until is not None and memory.valid_until < now:
            store.set_status(memory.id, MemoryStatus.EXPIRED.value)
            expired += 1
    return expired


def _new_result(local_date: str) -> dict[str, Any]:
    return {
        "date": local_date,
        "sessions": 0,
        "candidates": 0,
        "admitted": 0,
        "merged": 0,
        "rejected": 0,
        "disputed": 0,
        "expired": 0,
        "dormanted": 0,
        "decayed": 0,
        "forgotten": 0,
        "promoted": 0,
        "summaries": 0,
        "backfilled": 0,
        "skipped": False,
        # 分阶段执行记录：哪些阶段本次真正跑了、哪些因已完成而跳过
        "stages": {},
    }


def maintenance_stage_key(user_id: str, *, run_local_date: str) -> str:
    """全量维护阶段的幂等键。

    维护（pending 复评 / TTL / 衰减）与「整理哪一天」无关，按**运行时的本地日期**
    计键：补跑连续 3 个缺失日时，维护只在第一天做一次，不会连做三遍。
    """
    return f"nightly_maintenance:{user_id or 'default'}:{run_local_date}"


def _run_local_date(now: datetime | None = None) -> str:
    """运行时刻的本地日期（不是目标日）。"""
    from ethan.core.timezone import get_local_timezone

    tz = get_local_timezone()
    return (now or datetime.now(tz)).astimezone(tz).date().isoformat()


async def _run_maintenance(memory_store: MemoryStore, result: dict[str, Any]) -> None:
    """与日期无关的全量维护：pending 跨 session 复评 → TTL 过期 → 衰减/晋升。

    三段互相独立：一段抛错不会打断后面的段。前两段是核心维护，任何一段失败都在
    最后统一抛出，让调用方撤回这一轮的维护标记、下次重试；重跑已经成功的段是
    安全的——已处理的候选不再是 pending，已过期的记录不再是 active。

    衰减/晋升保持原有的容错语义：失败只记日志，不算维护失败。它持续失败时如果
    也触发重试，维护会在每个心跳 tick 被重跑一遍，而其中的复评要对每条候选做
    embedding，代价不小。
    """
    failed: list[str] = []

    # Re-evaluate observations from multiple sessions. 3 轮抽取产生的
    # pending candidates 在这里做跨 session 复评，observed → inferred.
    try:
        pending = memory_store.list_pending_candidates(limit=2000)
        if pending:
            admitted = run_daily_admission(memory_store, pending)
            result["admitted"] += len(admitted.admitted)
            result["merged"] += len(admitted.merged)
            result["rejected"] += len(admitted.rejected)
            result["disputed"] += len(admitted.disputed)
    except Exception:
        logger.warning("[StructuredConsolidation] pending re-admission failed", exc_info=True)
        failed.append("admission")

    try:
        result["expired"] = _expire_memories(memory_store, time.time())
    except Exception:
        logger.warning("[StructuredConsolidation] TTL expiry failed", exc_info=True)
        failed.append("expiry")

    # 记忆衰减/归档 + 强化晋升（ETHAN_MEMORY_DECAY=0 默认关；晋升走
    # ETHAN_MEMORY_PROMOTE=1 独立开关）。尽力而为：失败只记日志，明晚再试。
    try:
        from ethan.memory.decay import apply_memory_decay

        result.update(apply_memory_decay(memory_store, time.time()))
    except Exception:
        logger.warning(
            "[StructuredConsolidation] memory decay pass failed", exc_info=True
        )

    if failed:
        raise RuntimeError("maintenance segments failed: " + ", ".join(failed))


async def _write_daily_summaries(
    memory_store: MemoryStore,
    *,
    user_id: str,
    local_date: str,
    start_ts: float,
    end_ts: float,
    result: dict[str, Any],
) -> None:
    """日摘要：基于当日准入的 memories（而非重提取的 candidates）。"""
    for domain in (MemoryDomain.GENERAL.value, MemoryDomain.COMPANION.value):
        domain_memories = memory_store.list_memories(
            memory_domain=domain,
            status=MemoryStatus.ACTIVE.value,
            limit=5000,
        )
        day_memories = [
            m for m in domain_memories
            if start_ts <= (m.created_at or 0) < end_ts
        ]
        if not day_memories:
            continue
        data = await _summarize_candidates(day_memories, domain=domain)
        summary = DailySummary(
            user_id=user_id,
            local_date=local_date,
            pipeline_version=PIPELINE_VERSION,
            memory_domain=domain,
            summary_text=_summary_text(data),
            structured_data=data,
            source_from=start_ts,
            source_until=end_ts,
        )
        memory_store.upsert_daily_summary(summary)
        result["summaries"] += 1


async def run_structured_consolidation(target_date: date | None = None) -> dict[str, Any]:
    """Consolidate structured memories for one local day and current user.

    实时抽取已在对话过程中覆盖当日 session 的提取职责（<3 轮即时触发、
    每 3 轮增量），12 点任务不再重提取当日 session。

    分两类阶段，幂等粒度不同：

    - **日级阶段**（兜底扫描、日摘要）绑定 ``target_date``，由 daily job 的
      claim 保护——同一天只做一次，失败可重试，重试时已完成的子阶段不重做。
    - **全量维护**（pending 复评、TTL、衰减）与日期无关，按运行时本地日期
      单独计幂等键。它**不再**被 daily claim 挡住：以前目标日已完成/错位时
      整个函数提前 return，连带把当晚的维护也跳过了。

    执行顺序：claim → 兜底扫描（仅 claim 成功）→ 全量维护（总是）→ 日摘要
    （仅 claim 成功）。兜底排在维护之前，它产出的 pending 候选才能被同一次复评。
    """
    d = target_date or (date.today() - timedelta(days=1))
    local_date = d.isoformat()
    start_ts, end_ts = _day_bounds(d)
    user_id = get_user_id()
    result = _new_result(local_date)
    stages: dict[str, str] = result["stages"]

    memory_store = MemoryStore()
    claimed = False
    try:
        # ① 日级 claim：决定今天要不要做「绑定目标日」的阶段（兜底扫描、日摘要）。
        #    claim 不到（当天已完成 / 别的进程正在跑）只跳过这两个阶段，
        #    **不再**连带跳过下面的全量维护。
        claimed = claim_daily(
            memory_store,
            user_id=user_id,
            local_date=local_date,
            source_until=end_ts,
        )
        if not claimed:
            result["skipped"] = True

        # ② 兜底扫描：补一次 user_turns < 3 的短会话（实时链路可能漏掉的历史短会话）。
        #    必须排在跨 session 复评之前——兜底产生的 pending 候选要能被同一次维护复评。
        #    当日 session 重提取已删除：实时抽取（_run_structured_extraction，<3 轮即时 +
        #    每 3 轮增量）已在对话过程中完成提取+准入，12 点不再重复处理当日 session。
        if claimed:
            backfill_key = f"nightly_backfill:{user_id or 'default'}:{local_date}"
            if memory_store.stage_done(backfill_key):
                stages["backfill"] = "skipped_done"
            else:
                try:
                    from ethan.core.config import get_config
                    backfill_model = get_config().defaults.model
                    backfilled = await _backfill_short_sessions(
                        d, start_ts, end_ts, backfill_model, user_id,
                    )
                    result["backfilled"] = backfilled
                    if backfilled:
                        logger.info("[StructuredConsolidation] backfilled %d short sessions for %s",
                                    backfilled, local_date)
                    # 兜底内部对每个 session 有自己的 claim_job + 水位线，重跑不会重复
                    # 提取；打标记只是让重试时省掉一次 session 列表扫描。
                    memory_store.mark_stage_done(backfill_key)
                    stages["backfill"] = "ran"
                except Exception:
                    # 不打标记：重试时会再扫一遍（per-session claim 保证不重复提取）
                    logger.warning("[StructuredConsolidation] backfill scan failed for %s",
                                   local_date, exc_info=True)
                    result["backfilled"] = 0
                    stages["backfill"] = "failed"

        # ③ 全量维护：pending 复评 / TTL / 衰减。与目标日无关，按运行日单独计幂等。
        await _run_maintenance_once(memory_store, user_id=user_id, result=result, stages=stages)

        if not claimed:
            return result

        # ④ 日摘要
        summary_key = f"nightly_summary:{user_id or 'default'}:{local_date}"
        if memory_store.stage_done(summary_key):
            stages["summary"] = "skipped_done"
        else:
            await _write_daily_summaries(
                memory_store,
                user_id=user_id,
                local_date=local_date,
                start_ts=start_ts,
                end_ts=end_ts,
                result=result,
            )
            memory_store.mark_stage_done(summary_key)
            stages["summary"] = "ran"

        complete_daily(memory_store, user_id=user_id, local_date=local_date, result=result)
        return result
    except Exception as exc:
        if claimed:
            try:
                fail_daily(
                    memory_store,
                    user_id=user_id,
                    local_date=local_date,
                    error=str(exc),
                )
            except Exception:
                logger.exception("[StructuredConsolidation] failed to record job failure")
        raise
    finally:
        memory_store.close()


async def _run_maintenance_once(
    memory_store: MemoryStore,
    *,
    user_id: str,
    result: dict[str, Any],
    stages: dict[str, str],
) -> None:
    """全量维护的幂等包装：同一运行日只做一次；失败不打标记，下次可重试。"""
    run_date = _run_local_date()
    key = maintenance_stage_key(user_id, run_local_date=run_date)
    if not memory_store.claim_stage(key):
        stages["maintenance"] = "skipped_done"
        return
    try:
        await _run_maintenance(memory_store, result)
    except Exception:
        # 认领了但没做成：撤回标记，让下一次 tick/补跑能重试
        try:
            memory_store.release_stage(key)
        except Exception:
            logger.exception("[StructuredConsolidation] failed to release maintenance stage")
        stages["maintenance"] = "failed"
        logger.warning("[StructuredConsolidation] maintenance pass failed", exc_info=True)
        return
    stages["maintenance"] = "ran"
