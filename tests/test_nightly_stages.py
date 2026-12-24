"""夜间记忆整理的分阶段执行、阶段幂等与日摘要（全部使用合成数据，不触碰真实库）。

- **分阶段**：重试时不重做已完成的阶段；claim 不到当天也仍然执行全量维护；
- **阶段幂等原语**：认领 / 撤回；
- **按运行日只做一次的步骤**：向量重建与只读预览，补跑多个缺失日时各只做一次；
- **日摘要**：不再对 ``MemoryRecord`` 取不存在的字段；超长输入按整条裁剪。

调度（午夜临界、漏跑补偿、claim）的测试在 ``test_nightly_schedule.py``。
"""
from __future__ import annotations

import asyncio
from datetime import date

import pytest

from ethan.memory.records import MemoryCandidate, MemoryStatus
from ethan.memory.store import MemoryStore

# ── 阶段级幂等原语 ────────────────────────────────────────────────────────


def test_claim_stage_is_atomic_and_releasable(tmp_path):
    store = MemoryStore(tmp_path / "memory.db")
    key = "nightly_maintenance:default:2026-12-24"
    assert store.claim_stage(key) is True
    assert store.claim_stage(key) is False
    assert store.stage_done(key) is True
    # 失败后撤回 → 可重试
    store.release_stage(key)
    assert store.stage_done(key) is False
    assert store.claim_stage(key) is True
    store.close()


def test_maintenance_key_is_per_run_day_not_target_day():
    from ethan.memory.structured_consolidation import maintenance_stage_key

    # 补跑 3 个历史日期时，维护键只跟「运行日」走 → 三次补跑只做一次维护
    assert maintenance_stage_key("", run_local_date="2026-12-24") == "nightly_maintenance:default:2026-12-24"
    assert maintenance_stage_key("alice", run_local_date="2026-12-24") == "nightly_maintenance:alice:2026-12-24"
    assert maintenance_stage_key("", run_local_date="2026-12-25") != maintenance_stage_key("", run_local_date="2026-12-24")


# ── 分阶段执行：用合成库跑真实的 run_structured_consolidation ──────────────


@pytest.fixture
def isolated_store(monkeypatch, tmp_path):
    """让不带路径的 MemoryStore() 落在临时库（与 conftest 的进程级隔离双保险）。"""
    import ethan.core.paths as paths

    monkeypatch.setattr(paths, "CONFIG_DIR", tmp_path)
    paths._vectors_db_migrated = False
    yield tmp_path / "db" / "memory.db"
    paths._vectors_db_migrated = False


def _no_llm(monkeypatch):
    """摘要 LLM 与兜底扫描都不联网：兜底返回 0，摘要走 fallback。"""
    import ethan.memory.structured_consolidation as sc

    async def _no_backfill(*_a, **_k):
        return 0

    monkeypatch.setattr(sc, "_backfill_short_sessions", _no_backfill)
    # create_provider 不可用 → _summarize_candidates 走 fallback（不联网）
    monkeypatch.setattr("ethan.memory.consolidator.get_lite_model", lambda: "no-such-model")


@pytest.mark.anyio
async def test_maintenance_runs_even_when_daily_claim_fails(isolated_store, monkeypatch):
    """claim 不到当天时，全量维护不应被连带跳过。"""
    _no_llm(monkeypatch)
    import ethan.memory.structured_consolidation as sc

    calls: list[str] = []
    real = sc._run_maintenance

    async def spy(store, result):
        calls.append("maintenance")
        return await real(store, result)

    monkeypatch.setattr(sc, "_run_maintenance", spy)

    # 先让 12-23 当天「已完成」
    first = await sc.run_structured_consolidation(date(2026, 12, 23))
    assert first["skipped"] is False
    assert calls == ["maintenance"]

    # 再次跑同一天：claim 失败 → skipped，但维护仍应执行（换一个运行日才会再做一次）
    monkeypatch.setattr(sc, "_run_local_date", lambda now=None: "2026-12-25")
    second = await sc.run_structured_consolidation(date(2026, 12, 23))
    assert second["skipped"] is True
    assert calls == ["maintenance", "maintenance"], "claim 失败不应跳过全量维护"


@pytest.mark.anyio
async def test_maintenance_runs_once_per_run_day_across_catchup(isolated_store, monkeypatch):
    """补跑 3 个缺失日：维护只做一次（按运行日计幂等），日级阶段各做各的。"""
    _no_llm(monkeypatch)
    import ethan.memory.structured_consolidation as sc

    calls: list[str] = []
    real = sc._run_maintenance

    async def spy(store, result):
        calls.append("maintenance")
        return await real(store, result)

    monkeypatch.setattr(sc, "_run_maintenance", spy)
    monkeypatch.setattr(sc, "_run_local_date", lambda now=None: "2026-12-24")

    for day in (date(2026, 12, 21), date(2026, 12, 22), date(2026, 12, 23)):
        r = await sc.run_structured_consolidation(day)
        assert r["skipped"] is False
    assert calls == ["maintenance"], "同一运行日的多次补跑只应做一次维护"


@pytest.mark.anyio
async def test_retry_does_not_redo_completed_stages(isolated_store, monkeypatch):
    """摘要阶段失败 → job failed；重试时兜底阶段不重做，摘要重做并成功。"""
    _no_llm(monkeypatch)
    import ethan.memory.structured_consolidation as sc

    backfill_calls: list[int] = []

    async def counting_backfill(*_a, **_k):
        backfill_calls.append(1)
        return 0

    monkeypatch.setattr(sc, "_backfill_short_sessions", counting_backfill)

    real_write = sc._write_daily_summaries
    state = {"fail": True}

    async def flaky_write(*_a, **_k):
        if state["fail"]:
            raise RuntimeError("simulated summary failure")
        return await real_write(*_a, **_k)

    monkeypatch.setattr(sc, "_write_daily_summaries", flaky_write)

    with pytest.raises(RuntimeError):
        await sc.run_structured_consolidation(date(2026, 12, 23))
    assert backfill_calls == [1]

    store = MemoryStore(isolated_store)
    row = store._get_conn().execute(
        "SELECT status FROM consolidation_jobs WHERE job_key=?", ("daily:default:2026-12-23:v1",)
    ).fetchone()
    assert row["status"] == "failed"
    store.close()

    state["fail"] = False
    result = await sc.run_structured_consolidation(date(2026, 12, 23))
    assert result["stages"]["backfill"] == "skipped_done", "已完成的兜底阶段不应重做"
    assert result["stages"]["summary"] == "ran"
    assert backfill_calls == [1], "兜底扫描只应真正执行一次"

    store = MemoryStore(isolated_store)
    row = store._get_conn().execute(
        "SELECT status FROM consolidation_jobs WHERE job_key=?", ("daily:default:2026-12-23:v1",)
    ).fetchone()
    assert row["status"] == "completed"
    store.close()


@pytest.mark.anyio
async def test_backfill_failure_does_not_mark_stage_done(isolated_store, monkeypatch):
    """兜底扫描失败不打完成标记，重试时会再扫（per-session claim 保证不重复提取）。"""
    _no_llm(monkeypatch)
    import ethan.memory.structured_consolidation as sc

    async def failing_backfill(*_a, **_k):
        raise RuntimeError("session store unavailable")

    monkeypatch.setattr(sc, "_backfill_short_sessions", failing_backfill)
    result = await sc.run_structured_consolidation(date(2026, 12, 23))
    assert result["stages"]["backfill"] == "failed"
    # 兜底失败不阻塞：job 仍然完成（与旧行为一致）
    assert result["skipped"] is False

    store = MemoryStore(isolated_store)
    assert store.stage_done("nightly_backfill:default:2026-12-23") is False
    store.close()


@pytest.mark.anyio
async def test_maintenance_failure_is_retried_next_run(isolated_store, monkeypatch):
    """维护失败 → 撤回标记；下一次可以重试并成功。"""
    _no_llm(monkeypatch)
    import ethan.memory.structured_consolidation as sc

    real = sc._run_maintenance
    state = {"fail": True}

    async def flaky(store, result):
        if state["fail"]:
            raise RuntimeError("simulated maintenance failure")
        return await real(store, result)

    monkeypatch.setattr(sc, "_run_maintenance", flaky)
    monkeypatch.setattr(sc, "_run_local_date", lambda now=None: "2026-12-24")

    first = await sc.run_structured_consolidation(date(2026, 12, 23))
    assert first["stages"]["maintenance"] == "failed"

    store = MemoryStore(isolated_store)
    assert store.stage_done("nightly_maintenance:default:2026-12-24") is False
    store.close()

    state["fail"] = False
    # 换一天，让 daily claim 成功，从而再次进入维护
    second = await sc.run_structured_consolidation(date(2026, 12, 22))
    assert second["stages"]["maintenance"] == "ran"


# ── 摘要修复 ──────────────────────────────────────────────────────────────


def test_summary_payload_no_longer_crashes_on_memory_record():
    """对 MemoryRecord 取不存在的 source_quote 会抛 AttributeError，这里不应再抛。"""
    from ethan.memory.records import MemoryRecord
    from ethan.memory.structured_consolidation import _candidate_payload

    record = MemoryRecord(
        memory_type="personal_information", dimension="identity.organization",
        memory_key="k", content="用户就职于星澜科技", status=MemoryStatus.ACTIVE.value,
    )
    payload = _candidate_payload([record])
    assert payload[0]["content"] == "用户就职于星澜科技"
    assert "source_quote" not in payload[0], "MemoryRecord 没有 quote，不应凭空出现"


def test_summary_text_respects_limit_and_never_cuts_a_line():
    """超长摘要不应让整个 daily job failed：按整条裁剪，绝不输出半句。"""
    from ethan.memory.structured_consolidation import SUMMARY_TEXT_MAX, _summary_text

    items = [{"content": f"第{i}条记忆内容" * 20} for i in range(400)]
    text = _summary_text({"activities": items})
    assert len(text) <= SUMMARY_TEXT_MAX
    assert "未列入" in text
    # 每一行都是完整的一条（以完整的结尾收尾），没有被拦腰截断
    lines = [ln for ln in text.split("\n") if ln.startswith("- ")]
    assert lines
    assert all(ln[2:].endswith("记忆内容") for ln in lines)


def test_summary_text_exact_boundary():
    from ethan.memory.structured_consolidation import _summary_text

    text = _summary_text({"activities": [{"content": "短内容"}]}, max_chars=10)
    assert len(text) <= 10


def test_summary_text_keeps_structured_data_intact():
    """裁剪只影响渲染文本；structured_data（LLM 的完整输出）不受影响。"""
    from ethan.memory.structured_consolidation import _summary_text

    items = [{"content": f"第{i}条" * 50} for i in range(300)]
    data = {"decisions": items}
    text = _summary_text(data)
    assert len(text) <= 12000
    assert len(data["decisions"]) == 300


def test_daily_summary_construct_succeeds_with_long_input():
    """端到端：超长输入不再让 DailySummary 构造失败。"""
    from ethan.memory.records import DailySummary
    from ethan.memory.structured_consolidation import _summary_text

    items = [{"content": "很长的内容" * 100} for _ in range(200)]
    summary = DailySummary(
        user_id="", local_date="2026-01-15", pipeline_version="v1", memory_domain="general",
        summary_text=_summary_text({"activities": items}), structured_data={"activities": items},
    )
    assert len(summary.summary_text) <= 12000


# ── 与运行日绑定的阶段：向量重建 / 对账预览每个运行日只做一次 ──────────────


@pytest.fixture
def isolated_run_day(monkeypatch, tmp_path):
    """CONFIG_DIR 指向临时库；运行日固定，便于断言幂等键。"""
    import ethan.core.paths as paths
    import ethan.memory.structured_consolidation as sc

    monkeypatch.setattr(paths, "CONFIG_DIR", tmp_path)
    paths._vectors_db_migrated = False
    monkeypatch.setattr(sc, "_run_local_date", lambda now=None: "2026-12-24")
    yield tmp_path / "db" / "memory.db"
    paths._vectors_db_migrated = False


def _stub_nightly(monkeypatch, *, reindex_impl=None):
    """把夜间编排里会联网/写库的步骤换成计数桩，只保留阶段幂等逻辑。"""
    import ethan.memory.nightly_consolidation as nc

    calls = {"reindex": 0, "reconcile": 0, "structured": 0, "daily": 0}

    async def fake_structured(target_date=None):
        calls["structured"] += 1
        return {}

    async def fake_daily(target_date=None):
        calls["daily"] += 1
        return 0

    def fake_reindex(*_a, **_k):
        calls["reindex"] += 1
        if reindex_impl:
            return reindex_impl()
        return 0

    def fake_preview():
        calls["reconcile"] += 1
        return {"written": False, "summary": {}}

    monkeypatch.setattr("ethan.memory.structured_consolidation.run_structured_consolidation", fake_structured)
    monkeypatch.setattr("ethan.memory.daily_consolidation.run_daily_consolidation", fake_daily)
    monkeypatch.setattr("ethan.memory.memory_vectors.reindex_all", fake_reindex)
    monkeypatch.setattr(nc, "run_stock_reconcile_preview", fake_preview)
    return calls


@pytest.mark.anyio
async def test_catchup_reindexes_and_previews_once_per_run_day(isolated_run_day, monkeypatch):
    """补跑 3 个缺失日：向量重建与只读预览各只做 1 次，日级步骤各做 3 次。"""
    from ethan.memory.nightly_consolidation import run_nightly_consolidation

    calls = _stub_nightly(monkeypatch)
    for day in (date(2026, 12, 21), date(2026, 12, 22), date(2026, 12, 23)):
        r = await run_nightly_consolidation(day)
        assert r["reindexed"] in ("ran", "skipped_done")
    assert calls["structured"] == 3
    assert calls["daily"] == 3
    assert calls["reindex"] == 1, "全量重建向量索引应按运行日只做一次"
    assert calls["reconcile"] == 1, "只读预览应按运行日只做一次"


@pytest.mark.anyio
async def test_reindex_failure_is_retried_same_day(isolated_run_day, monkeypatch):
    """向量重建失败不打标记，同一天的后续补跑可以重试。"""
    from ethan.memory.nightly_consolidation import run_nightly_consolidation

    state = {"fail": True}

    def flaky():
        if state["fail"]:
            raise RuntimeError("embedding backend down")
        return 0

    calls = _stub_nightly(monkeypatch, reindex_impl=flaky)
    first = await run_nightly_consolidation(date(2026, 12, 22))
    assert first["reindexed"] == "failed"
    assert calls["reindex"] == 1

    state["fail"] = False
    second = await run_nightly_consolidation(date(2026, 12, 23))
    assert second["reindexed"] == "ran", "失败后同一天应可重试"
    assert calls["reindex"] == 2

    third = await run_nightly_consolidation(date(2026, 12, 21))
    assert third["reindexed"] == "skipped_done"
    assert calls["reindex"] == 2, "成功过后同一天不再重建"


@pytest.mark.anyio
async def test_reindex_runs_after_structured_step(isolated_run_day, monkeypatch):
    """重建必须在结构化步骤之后：当天新准入的记忆要先落库，重建才能给它们建向量。"""
    import ethan.memory.nightly_consolidation as nc

    order: list[str] = []

    async def fake_structured(target_date=None):
        order.append("structured")
        return {}

    async def fake_daily(target_date=None):
        order.append("daily")
        return 0

    monkeypatch.setattr("ethan.memory.structured_consolidation.run_structured_consolidation", fake_structured)
    monkeypatch.setattr("ethan.memory.daily_consolidation.run_daily_consolidation", fake_daily)
    monkeypatch.setattr("ethan.memory.memory_vectors.reindex_all", lambda *_a, **_k: order.append("reindex") or 0)
    monkeypatch.setattr(nc, "run_stock_reconcile_preview", lambda: order.append("reconcile") or {"written": False})

    await nc.run_nightly_consolidation(date(2026, 12, 23))
    assert order == ["structured", "reindex", "daily", "reconcile"]


# ── 维护各段互相独立 ──────────────────────────────────────────────────────


@pytest.mark.anyio
async def test_maintenance_segments_are_isolated(isolated_store, monkeypatch):
    """pending 复评失败不应打断后面的 TTL 过期；但这一轮维护要算失败，以便重试。"""
    _no_llm(monkeypatch)
    import ethan.memory.structured_consolidation as sc

    expired_calls: list[int] = []
    real_expire = sc._expire_memories

    def counting_expire(store, now):
        expired_calls.append(1)
        return real_expire(store, now)

    def boom(*_a, **_k):
        raise RuntimeError("admission backend down")

    # 库里要先有一条 pending 候选，复评才会真正被调用
    seed = MemoryStore(isolated_store)
    seed.create_candidate_batch([
        MemoryCandidate(
            memory_type="personal_information", dimension="identity.preferred_name",
            memory_key="k", content="用户叫李明", scope_type="user", scope_id="self",
            memory_domain="general", evidence_level="observed", source_session_id="s1",
            source_message_id="1", source_role="user", source_quote="用户叫李明",
        )
    ])
    seed.close()

    monkeypatch.setattr(sc, "run_daily_admission", boom)
    monkeypatch.setattr(sc, "_expire_memories", counting_expire)
    monkeypatch.setattr(sc, "_run_local_date", lambda now=None: "2026-12-24")

    result = await sc.run_structured_consolidation(date(2026, 12, 23))
    assert expired_calls == [1], "复评失败后，TTL 过期仍应执行"
    assert result["stages"]["maintenance"] == "failed"

    store = MemoryStore(isolated_store)
    assert store.stage_done("nightly_maintenance:default:2026-12-24") is False, "失败后标记应被撤回"
    store.close()


@pytest.mark.anyio
async def test_decay_failure_is_best_effort_and_not_retried(isolated_store, monkeypatch):
    """衰减/晋升失败只记日志：维护仍算完成，不会因此每个 tick 都重跑。"""
    _no_llm(monkeypatch)
    import ethan.memory.decay as decay
    import ethan.memory.structured_consolidation as sc

    def boom(*_a, **_k):
        raise RuntimeError("decay backend down")

    monkeypatch.setattr(decay, "apply_memory_decay", boom)
    monkeypatch.setattr(sc, "_run_local_date", lambda now=None: "2026-12-24")

    result = await sc.run_structured_consolidation(date(2026, 12, 23))
    assert result["stages"]["maintenance"] == "ran"
    assert result["skipped"] is False

    store = MemoryStore(isolated_store)
    assert store.stage_done("nightly_maintenance:default:2026-12-24") is True
    store.close()


@pytest.mark.anyio
async def test_concurrent_runs_for_the_same_date_claim_once(isolated_store, monkeypatch):
    """午夜循环与补跑可能同时处理同一天：只能有一个拿到日级 claim，维护只做一次。"""
    _no_llm(monkeypatch)
    import ethan.memory.structured_consolidation as sc

    async def yielding_backfill(*_a, **_k):
        await asyncio.sleep(0.02)  # 让出控制权，使并发调用交错执行
        return 0

    real_maintenance = sc._run_maintenance
    maintenance_runs: list[int] = []

    async def counting_maintenance(store, result):
        maintenance_runs.append(1)
        await asyncio.sleep(0.01)
        return await real_maintenance(store, result)

    monkeypatch.setattr(sc, "_backfill_short_sessions", yielding_backfill)
    monkeypatch.setattr(sc, "_run_maintenance", counting_maintenance)
    monkeypatch.setattr(sc, "_run_local_date", lambda now=None: "2026-12-24")

    results = await asyncio.gather(
        *[sc.run_structured_consolidation(date(2026, 12, 23)) for _ in range(5)]
    )

    claimed = [r for r in results if not r["skipped"]]
    assert len(claimed) == 1, "同一天只能有一个调用拿到日级 claim"
    assert len(maintenance_runs) == 1, "同一运行日的全量维护只应执行一次"

    store = MemoryStore(isolated_store)
    row = store._get_conn().execute(
        "SELECT status, attempt_count FROM consolidation_jobs WHERE job_key=?",
        ("daily:default:2026-12-23:v1",),
    ).fetchone()
    store.close()
    assert row["status"] == "completed"
    assert row["attempt_count"] == 1
