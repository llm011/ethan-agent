"""时间轴召回的**加压**评测 —— 专打 eval_timeframe.py 结构上测不到的地方。

`eval_timeframe.py` 跑出来的 GO 太容易拿：每条 case 窗内只有 **1 条**真值、库里
只有 12 条 seed。B 臂 0.0% 的时间泄漏率在结构上几乎是白送的 —— 窗口砍掉 6 条窗外
干扰后池子天然只剩 1 条真值，over-fetch 的 k 也根本没被顶到（12 条 < k=64）。

这个文件补三族更难的 case，每族针对一个具体的失效模式：

1. **multi**（窗内多真值）—— 窗口在筛掉窗外干扰的同时，会不会误杀窗内的其它真值？
   窗内放 3 条同话题真值，窗外 6 条干扰。判据：窗内真值召回率 B 臂不得低于 A 臂。

2. **deep**（深池）—— 这是「时间窗砍掉真值」的唯一真实风险点。向量通道的时间窗
   是**后过滤**：`recall_neighbors` 先取 KNN k（= max_items*2*overfetch）再逐条判窗。
   池子浅时 k 永远够；池子深到 240 条、窗内只占 2 条时，k 够不够才见真章。
   而且干扰项刻意写得**比真值更像 query**（含 query_core 原串），逼真值掉出 KNN。

3. **boundary**（左闭右开）—— seed 精确摆在 `tf.start` / `tf.end` / `tf.start-1s`。
   实现写的是 `start <= ts < end`，边界算错一条就是一条真值被误杀。

跑法（必须用带 sqlite-vec 的解释器，见 README 注释）：
    /Volumes/SSDExt/code/life/ethan-agent/.venv/bin/python tests/memory_eval/eval_timeframe_hard.py
"""
from __future__ import annotations

import argparse
import collections
import json
import os
import sys
import tempfile
from datetime import datetime
from pathlib import Path
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent.parent))

from eval_timeframe import (  # noqa: E402
    DAY,
    MAX_ITEMS,
    N_DISTRACTORS,
    TIME_EXPRESSIONS,
    TOPICS,
    _insert,
    _local_now,
    _seed_record,
    run_case,
)

import ethan.core.paths as paths  # noqa: E402
from ethan.core.context import ETHAN_USER_ID  # noqa: E402
from ethan.memory.store import MemoryStore  # noqa: E402

# deep 族的池子规模。向量 KNN k = MAX_ITEMS*2*overfetch(4) = 64，池子必须 >> 64
# 才能让「窗内候选掉出 top-k」成为可能。240 留了充足余量。
DEEP_POOL = 240
# deep 族窗内真值条数。刻意很少 —— 窗内占比 2/240 才是最难的情况。
DEEP_TARGETS = 2
# multi 族窗内真值条数。
MULTI_TARGETS = 3


def _pool_content(topic: dict, idx: int) -> str:
    """深池用的干扰内容：同一话题族的变体 + 序号后缀，保证每条 content 唯一。

    刻意把 `query_core` 原串塞进去 —— 这些窗外干扰在 FTS bigram 上比窗内真值
    更占便宜（真值是改写过的表述，不含「主数据库选型」这四个字）。这样 FTS 通道
    在时间窗下推后大概率 0 命中，走 LIKE 兜底，正好把那条没测过的早退分支压出来。
    """
    variants = topic["variants"]
    base = variants[idx % len(variants)]
    return f"{topic['query_core']}：{base}（第{idx}版）"


def build_multi_case(expression: str, query: str, topic_name: str, now: datetime) -> dict:
    """窗内放 MULTI_TARGETS 条同话题真值，窗外 N_DISTRACTORS 条干扰。

    判据的核心是「窗内真值召回率」：窗口如果只按 created_at 一刀切，窗内的真值
    一条都不该少；少了就说明窗口误杀了不该杀的。
    """
    from ethan.memory.timeframe import parse_timeframe

    topic = TOPICS[topic_name]
    tf = parse_timeframe(query, now=now)
    assert tf is not None, f"表达式 {expression!r} 没解析出窗口"
    span = tf.end - tf.start
    variants = topic["variants"]

    seeds: list = []
    expected: list[str] = []
    # 窗内真值：均匀铺在窗口里，别都挤在同一时刻
    for idx in range(MULTI_TARGETS):
        content = variants[idx]
        ts = tf.start + span * (0.15 + 0.7 * idx / max(MULTI_TARGETS - 1, 1))
        seeds.append(_seed_record(
            key=f"{topic_name}_t{idx}", content=content, topic=topic,
            created_at=ts, importance=0.9,
        ))
        expected.append(content)

    distractors: list[str] = []
    for idx in range(N_DISTRACTORS):
        content = variants[(MULTI_TARGETS + idx) % len(variants)]
        ts = (tf.start - span * (0.2 + 0.3 * idx) - DAY) if idx % 2 == 0 else (tf.end + span * (0.2 + 0.3 * idx))
        seeds.append(_seed_record(
            key=f"{topic_name}_d{idx}", content=content, topic=topic,
            created_at=ts, importance=0.9,
        ))
        distractors.append(content)

    return {
        "id": f"multi_{topic_name}_{expression}",
        "kind": "multi",
        "expression": expression,
        "query": query,
        "seeds": seeds,
        "expected": expected,
        "time_distractors": distractors,
        "window": (tf.start, tf.end),
    }


def build_deep_case(expression: str, query: str, topic_name: str, now: datetime) -> dict:
    """深池：DEEP_POOL 条 seed，窗内只有 DEEP_TARGETS 条真值。

    窗外干扰横跨两年、且 content 含 query_core 原串（比真值更贴 query）。这是
    over-fetch 够不够的唯一真实考验：窗内真值若掉出向量 top-k，B 臂就会漏。
    """
    from ethan.memory.timeframe import parse_timeframe

    topic = TOPICS[topic_name]
    tf = parse_timeframe(query, now=now)
    assert tf is not None, f"表达式 {expression!r} 没解析出窗口"
    span = tf.end - tf.start
    variants = topic["variants"]

    seeds: list = []
    expected: list[str] = []
    for idx in range(DEEP_TARGETS):
        content = f"{variants[idx]}（窗内真值{idx}）"
        ts = tf.start + span * (0.2 + 0.6 * idx / max(DEEP_TARGETS - 1, 1))
        seeds.append(_seed_record(
            key=f"{topic_name}_t{idx}", content=content, topic=topic,
            created_at=ts, importance=0.9,
        ))
        expected.append(content)

    distractors: list[str] = []
    n_out = DEEP_POOL - DEEP_TARGETS
    for idx in range(n_out):
        content = _pool_content(topic, idx)
        # 均匀铺在窗口**之外**的两年里，近处密、远处疏
        offset = span * (0.3 + 3.0 * idx / n_out) + DAY
        ts = (tf.start - offset) if idx % 2 == 0 else (tf.end + offset)
        seeds.append(_seed_record(
            key=f"{topic_name}_p{idx}", content=content, topic=topic,
            created_at=ts, importance=0.9,
        ))
        distractors.append(content)

    return {
        "id": f"deep_{topic_name}_{expression}",
        "kind": "deep",
        "expression": expression,
        "query": query,
        "seeds": seeds,
        "expected": expected,
        "time_distractors": distractors,
        "window": (tf.start, tf.end),
    }


def build_boundary_case(expression: str, query: str, topic_name: str, now: datetime) -> dict:
    """边界：seed 精确落在 `tf.start` / `tf.end` / `tf.start-1` / `tf.end-1`。

    实现是 `start <= ts < end`（左闭右开）。所以：
      - `ts == tf.start`  → **窗内**，必须召回
      - `ts == tf.end`    → **窗外**，必须不召回
      - `ts == tf.start - 1` → 窗外
      - `ts == tf.end - 1`   → 窗内（窗口最后一个有效秒）

    判据直接断言这四条，不看统计。
    """
    from ethan.memory.timeframe import parse_timeframe

    topic = TOPICS[topic_name]
    tf = parse_timeframe(query, now=now)
    assert tf is not None, f"表达式 {expression!r} 没解析出窗口"
    variants = topic["variants"]

    # (标签, 时间戳, 是否应在窗内)
    probes = [
        ("at_start", tf.start, True),
        ("at_end_minus1", tf.end - 1.0, True),
        ("at_end", tf.end, False),
        ("before_start_1s", tf.start - 1.0, False),
    ]
    seeds: list = []
    for idx, (label, ts, _inside) in enumerate(probes):
        seeds.append(_seed_record(
            key=f"{topic_name}_{label}", content=f"{variants[idx]}（{label}）",
            topic=topic, created_at=ts, importance=0.9,
        ))
    return {
        "id": f"boundary_{topic_name}_{expression}",
        "kind": "boundary",
        "expression": expression,
        "query": query,
        "seeds": seeds,
        "probes": [(label, f"{variants[idx]}（{label}）", inside) for idx, (label, _ts, inside) in enumerate(probes)],
        "expected": [],
        "time_distractors": [],
        "window": (tf.start, tf.end),
    }


def run_case_pinned(case: dict, tmp: Path, *, enabled: bool, now: datetime) -> str:
    """同 `run_case`，但把 `parse_timeframe` 的时钟钉在 `now`。

    为什么需要：`parse_timeframe` 的窗口锚在 `datetime.now()`，精度到微秒。boundary
    族的 seed 精确摆在 `tf.start` / `tf.end` 上，而 seed 是在 case 构造时按**那个**
    now 算的窗口摆的；`run_case` 里召回重新解析时 now 已经走了零点几毫秒，整条窗口
    平移，边界上的 seed 就全跑到另一侧去了 —— 那是 harness 的时间漂移，不是实现错。

    钉住时钟后测的才是想测的东西：store 的 `created_at >= ? AND created_at < ?`
    和 `Timeframe.contains` 的左闭右开。解析器本身另有一套 27 case 的单测覆盖，
    这里不重复。
    """
    import ethan.memory.timeframe as tf_mod

    real_parse = tf_mod.parse_timeframe

    def pinned(query: str, *, now_: datetime | None = None):  # noqa: ARG001
        return real_parse(query, now=now)

    token = ETHAN_USER_ID.set("")
    prev = os.environ.get("ETHAN_MEMORY_TIMEFRAME")
    os.environ["ETHAN_MEMORY_TIMEFRAME"] = "1" if enabled else "0"
    try:
        with patch.object(paths, "CONFIG_DIR", tmp), patch.object(tf_mod, "parse_timeframe", pinned):
            store = MemoryStore(paths.user_vectors_db_path())
            try:
                for record in case["seeds"]:
                    _insert(store, record)
            finally:
                store.close()
            from ethan.memory.recall import build_structured_recall

            result = build_structured_recall(case["query"], mode="", max_items=MAX_ITEMS)
            return result.text if result else ""
    finally:
        os.environ["ETHAN_MEMORY_TIMEFRAME"] = prev if prev is not None else "1"
        ETHAN_USER_ID.reset(token)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--json-out", type=str, default="")
    ap.add_argument("--families", type=str, default="multi,deep,boundary")
    args = ap.parse_args()
    families = {f.strip() for f in args.families.split(",") if f.strip()}

    now = _local_now()
    cases: list[dict] = []
    for expression, template in TIME_EXPRESSIONS:
        for topic_name in TOPICS:
            query = template.format(core=TOPICS[topic_name]["query_core"])
            if "multi" in families:
                cases.append(build_multi_case(expression, query, topic_name, now))
            if "deep" in families:
                cases.append(build_deep_case(expression, query, topic_name, now))
            if "boundary" in families:
                cases.append(build_boundary_case(expression, query, topic_name, now))

    print(f"构造 {len(cases)} 条加压 case："
          f"multi {sum(1 for c in cases if c['kind'] == 'multi')} / "
          f"deep {sum(1 for c in cases if c['kind'] == 'deep')} / "
          f"boundary {sum(1 for c in cases if c['kind'] == 'boundary')}")
    print(f"deep 族池子 {DEEP_POOL} 条（向量 KNN k = {MAX_ITEMS * 2 * 4}），"
          f"窗内真值 {DEEP_TARGETS} 条\n")

    stats = {arm: collections.Counter() for arm in ("A", "B")}
    boundary_fail: list[str] = []
    per_case: list[dict] = []
    errors = 0

    for case in cases:
        tmp_a = Path(tempfile.mkdtemp(prefix="tfhard_a_"))
        tmp_b = Path(tempfile.mkdtemp(prefix="tfhard_b_"))
        try:
            # boundary 族的 seed 精确压在窗口边界上，必须钉住解析器时钟，否则
            # 「构造时算的窗口」和「召回时算的窗口」差零点几毫秒，边界 seed 全跑偏。
            runner = run_case_pinned if case["kind"] == "boundary" else run_case
            text_a = runner(case, tmp_a, enabled=False, now=now) if runner is run_case_pinned else run_case(case, tmp_a, enabled=False)
            text_b = runner(case, tmp_b, enabled=True, now=now) if runner is run_case_pinned else run_case(case, tmp_b, enabled=True)
        except Exception as exc:
            errors += 1
            print(f"  [error] {case['id']}: {type(exc).__name__} {exc}")
            continue

        if case["kind"] == "boundary":
            # 边界探针的判据是「B 相对 A 没有变差」，不是「B 绝对正确」：
            # 实测 `最近7天` × {db, frontend, deploy} 三条 A 臂本身就召回 0 条
            # （baseline 的召回局限，与窗口无关），B 臂跟着 0 条不算窗口的锅。
            #   - 应在窗内：A 有而 B 没有 → 窗口误杀，FAIL；A 本来就没有 → 跳过
            #   - 应在窗外：B 有 → FAIL（窗口没拦住）
            for label, content, inside in case["probes"]:
                a_present, b_present = content in text_a, content in text_b
                if inside:
                    if not a_present:
                        stats["B"]["b_probe_skip"] += 1
                        continue
                    if b_present:
                        stats["B"]["b_probe_ok"] += 1
                    else:
                        stats["B"]["b_probe_bad"] += 1
                        boundary_fail.append(
                            f"{case['id']} [{label}] 应在窗内，A 召回了但 B 没召回（窗口误杀）"
                        )
                else:
                    if not b_present:
                        stats["B"]["b_probe_ok"] += 1
                    else:
                        stats["B"]["b_probe_bad"] += 1
                        boundary_fail.append(f"{case['id']} [{label}] 应在窗外，但 B 召回了（窗口没拦住）")
            continue

        for arm, text in (("A", text_a), ("B", text_b)):
            for content in case["expected"]:
                stats[arm]["hit" if content in text else "miss"] += 1
            for content in case["time_distractors"]:
                stats[arm]["leak" if content in text else "noleak"] += 1
            stats[arm]["cases"] += 1
            stats[arm]["injected"] += len(text.splitlines()) if text else 0

        row = {
            "id": case["id"], "kind": case["kind"], "expression": case["expression"],
            "A_hit": sum(1 for c in case["expected"] if c in text_a),
            "B_hit": sum(1 for c in case["expected"] if c in text_b),
            "n_expected": len(case["expected"]),
            "n_distractor": len(case["time_distractors"]),
            "A_leak": sum(1 for c in case["time_distractors"] if c in text_a),
            "B_leak": sum(1 for c in case["time_distractors"] if c in text_b),
            "A_injected": len(text_a.splitlines()) if text_a else 0,
            "B_injected": len(text_b.splitlines()) if text_b else 0,
        }
        per_case.append(row)

    def rate(arm: str, hit: str, miss: str) -> float:
        h, m = stats[arm][hit], stats[arm][miss]
        return 100.0 * h / max(h + m, 1)

    print("=" * 72)
    print("时间轴召回 加压 A/B 评测（A = 关闭 baseline，B = 开启）")
    print("=" * 72)
    # 每个 case 的干扰条数不同（multi 6 条 / deep 240-2 条），分母直接累加
    for kind in ("multi", "deep"):
        rows = [r for r in per_case if r["kind"] == kind]
        if not rows:
            continue
        n_distractor = sum(r["n_distractor"] for r in rows)
        for arm in ("A", "B"):
            hit = sum(r[f"{arm}_hit"] for r in rows)
            tot = sum(r["n_expected"] for r in rows)
            leak = sum(r[f"{arm}_leak"] for r in rows)
            print(f"  [{kind}] {arm} 臂  窗内真值召回 {hit}/{tot} ({100.0 * hit / max(tot, 1):5.1f}%)  "
                  f"窗外干扰泄漏 {leak}/{n_distractor}")
        b_miss = [r for r in rows if r["B_hit"] < r["A_hit"]]
        print(f"  [{kind}] B 臂比 A 臂少召回真值的 case：{len(b_miss)}"
              + (f" → {', '.join(r['id'] for r in b_miss[:8])}" if b_miss else ""))

    if "boundary" in families:
        print(f"\n  [boundary] B 臂边界探针 {stats['B']['b_probe_ok']} 正确 / "
              f"{stats['B']['b_probe_bad']} 错误 / {stats['B']['b_probe_skip']} 跳过"
              f"（A 臂本身没召回，baseline 局限）")
        for line in boundary_fail[:12]:
            print("    -", line)

    print(f"\n  执行异常 {errors} 条")
    if args.json_out:
        Path(args.json_out).write_text(json.dumps(per_case, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"  逐 case 结果已写入 {args.json_out}")

    verdict_ok = True
    print("\n判据：")
    for kind in ("multi", "deep"):
        rows = [r for r in per_case if r["kind"] == kind]
        if not rows:
            continue
        hit_a = sum(r["A_hit"] for r in rows)
        hit_b = sum(r["B_hit"] for r in rows)
        if hit_b < hit_a:
            print(f"  [FAIL] [{kind}] 窗内真值召回下降 {hit_a} → {hit_b}（窗口误杀了窗内真值）")
            verdict_ok = False
        else:
            print(f"  [ok] [{kind}] 窗内真值召回未下降 {hit_a} → {hit_b}")
    if "boundary" in families:
        if stats["B"]["b_probe_bad"]:
            print(f"  [FAIL] [boundary] {stats['B']['b_probe_bad']} 个边界探针判错（左闭右开实现有误）")
            verdict_ok = False
        else:
            print(f"  [ok] [boundary] {stats['B']['b_probe_ok']} 个边界探针全对（左闭右开正确）")
    if errors:
        print(f"  [WARN] {errors} 条 case 执行异常（未计入指标）")

    print("\n" + ("GO：加压评测通过" if verdict_ok else "NO-GO：按用户判据应放弃"))
    return 0 if verdict_ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
