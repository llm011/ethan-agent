# -*- coding: utf-8 -*-
"""时间轴召回评测 —— 构造场景 + A/B 对照，给出 go/no-go 判据。

为什么需要这个评测
------------------
时间轴召回（`timeframe.py` + `recall._collect` 的时间窗）唯一的存在理由是
「问『上周那个决定』和『上个月』召回结果不该一样」。这句话必须被量化验证，
而不是靠感觉——所以本脚本构造**大量时间场景**，在同一个库上跑开/关两臂对比。

场景怎么构造
------------
每条 case 一个独立临时库（与 `eval_runner_recall.py` 同隔离思路），库里放：

- **目标记忆**：created_at 落在 query 时间窗内；
- **时间干扰项**：同一话题族、内容相近（这样 baseline 也会召回它们），
  但 created_at 在窗口外 —— 它们就是「问上周却答上个月」的那个错误答案；
- **窗口内噪声**：跨话题，created_at 落在窗口**内**。这是对照组：时间窗对
  它们必须**没有影响**（窗口只该按时间筛，不该顺手改变别的东西）。

干扰项数量刻意超过 `max_items`（同步召回默认 8）：只有候选多于预算，A 臂
才必须在「真值」和「时间不对的同类」之间做选择，指标才有区分度。

时间戳**直接写 record.created_at**（不走 admission）——`admission._record_from_candidate`
不继承 candidate 的 created_at，走准入路径拿不到可控的时间分布。

两臂对比
--------
    A 臂（baseline）: ETHAN_MEMORY_TIMEFRAME=0
    B 臂（treatment）: ETHAN_MEMORY_TIMEFRAME=1

指标：
- **命中率**：目标记忆是否出现在注入文本里（B 臂不能比 A 臂低）
- **时间泄漏率**：窗口外的同类干扰项是否出现（B 臂应显著低于 A 臂）
- **精度**：目标条数 / 注入总条数（B 臂应更高）
- **注入条数**：B 臂不得多于 A 臂（窗口是收窄，不该变着法子塞更多东西）
- **回归一致性**：无时间表达式的 case，两臂输出必须**逐位相同**

判据
----
B 臂命中率 < A 臂命中率   → 放弃（时间窗砍掉了真值）
B 臂时间泄漏率 >= A 臂    → 放弃（没解决问题）
B 臂注入条数 > A 臂       → 放弃（窗口反而放进了更多内容）
回归 case 两臂不一致      → 放弃（引入了非预期行为）

「窗口内噪声泄漏率」只作**参考指标**、不设判据：窗口筛掉同类干扰后池子变浅，
腾出的注入额度会被跨话题记忆填上，这是任何过滤都会有的副作用。把它当硬判据
会让正确的改动因为错误的原因失败（实测单 case：db 话题 1 → 5 条噪声，但时间
泄漏 6 → 0、注入条数不变）。真正该守的是「注入条数没变多」。

用法
----
  python3 tests/memory_eval/eval_timeframe.py
  python3 tests/memory_eval/eval_timeframe.py --verbose
  python3 tests/memory_eval/eval_timeframe.py --json-out /tmp/tf.json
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

import ethan.core.paths as paths  # noqa: E402
from ethan.core.context import ETHAN_USER_ID  # noqa: E402
from ethan.memory.records import MemoryEvidence, MemoryRecord  # noqa: E402
from ethan.memory.store import MemoryStore  # noqa: E402

DAY = 86400.0

# 同步召回的候选预算（build_structured_recall 的 max_items 默认值）。
# 干扰项数量必须 > 它，A 臂才需要做取舍。
MAX_ITEMS = 8
N_DISTRACTORS = 6

# ── 话题族 ────────────────────────────────────────────────────────────
# 每个话题给一组「相近但不同」的表述。干扰项和目标从同一个话题里取，
# 保证语义相似度接近 —— 这正是 baseline 分不出时间的原因。
#
# 全部纯中文：实测 BGE tokenizer 把 ASCII 专有名词（PostgreSQL / MySQL / React）
# 全部折叠成同一个 UNK token，两句的向量**逐位相同**（L2 = 0.0），语义通道对
# 它们零区分度，测不出任何东西。所以 seed 里不出现 ASCII 专有名词。
TOPICS: dict[str, dict] = {
    "db": {
        "dimension": "decision.chosen",
        "memory_type": "decision",
        "variants": [
            "我们决定主数据库用关系型方案，理由是事务一致性强",
            "我们决定主数据库用文档型方案，理由是贴近业务模型",
            "我们决定主数据库用键值型方案，理由是读写吞吐高",
            "我们决定主数据库用图数据库方案，理由是关联查询方便",
            "我们决定主数据库用列式方案，理由是分析型查询快",
            "我们决定主数据库用时序方案，理由是写入密集场景合适",
            "我们决定主数据库用内存方案，理由是延迟能压到最低",
        ],
        "query_core": "主数据库选型",
    },
    "frontend": {
        "dimension": "decision.chosen",
        "memory_type": "decision",
        "variants": [
            "我们决定前端框架用组件化方案，理由是生态和招聘面广",
            "我们决定前端框架用编译期方案，理由是产物体积小",
            "我们决定前端框架用渐进式方案，理由是上手快可逐步接入",
            "我们决定前端框架用响应式方案，理由是数据流清晰",
            "我们决定前端框架用全栈方案，理由是前后端同构",
            "我们决定前端框架用轻量方案，理由是运行时开销低",
            "我们决定前端框架用声明式方案，理由是状态可预测",
        ],
        "query_core": "前端框架选型",
    },
    "deploy": {
        "dimension": "decision.chosen",
        "memory_type": "decision",
        "variants": [
            "我们决定部署走蓝绿发布，理由是回滚快",
            "我们决定部署走金丝雀发布，理由是能小流量验证",
            "我们决定部署走滚动发布，理由是资源利用率高",
            "我们决定部署走灰度发布，理由是风险可控",
            "我们决定部署走蓝绿加金丝雀组合，理由是兼顾回滚与验证",
            "我们决定部署走手动审批发布，理由是变更可控",
            "我们决定部署走按地域分批发布，理由是故障面小",
        ],
        "query_core": "部署发布策略",
    },
    "work": {
        "dimension": "activity.current",
        "memory_type": "activity",
        "variants": [
            "我最近在重构支付模块的清结算逻辑",
            "我最近在重构订单模块的状态机",
            "我最近在重构用户模块的权限体系",
            "我最近在重构库存模块的扣减逻辑",
            "我最近在重构消息模块的投递队列",
            "我最近在重构搜索模块的索引构建",
            "我最近在重构报表模块的聚合口径",
        ],
        "query_core": "在重构什么模块",
    },
    "writing": {
        "dimension": "activity.current",
        "memory_type": "activity",
        "variants": [
            "我最近在写季度复盘报告",
            "我最近在写月度复盘报告",
            "我最近在写年度复盘报告",
            "我最近在写技术方案评审文档",
            "我最近在写项目立项材料",
            "我最近在写故障复盘报告",
            "我最近在写团队周报",
        ],
        "query_core": "在写什么报告",
    },
    "pref": {
        "dimension": "preference.communication",
        "memory_type": "preference",
        "variants": [
            "我希望回答尽量简洁，先给结论再给理由",
            "我希望回答尽量详细，把推导过程都写出来",
            "我希望回答多带具体代码例子，少讲抽象概念",
            "我希望回答先列要点再展开说明",
            "我希望回答直接给结论，不要铺垫",
            "我希望回答带上风险提示和取舍说明",
            "我希望回答用中文，术语保留英文原文",
        ],
        "query_core": "回答风格偏好",
    },
}

# ── 时间场景 ──────────────────────────────────────────────────────────
# (表达式, query 模板)。query = 模板.format(core=话题核心词)。
# 每个表达式对应 parse_timeframe 支持的一个窗口；构造 case 时用**解析出的真实
# 窗口**去摆放目标/干扰项，所以窗口边界由解析器自己决定 —— 评测同时在验证
# 解析器，没有硬编码的「正确答案时间」。
TIME_EXPRESSIONS: list[tuple[str, str]] = [
    ("今天", "{core}，今天定的那个"),
    ("昨天", "{core}，昨天定的那个"),
    ("前天", "{core}，前天定的那个"),
    ("大前天", "{core}，大前天定的那个"),
    ("本周", "{core}，本周定的那个"),
    ("这周", "{core}，这周定的那个"),
    ("上周", "{core}，上周定的那个"),
    ("上星期", "{core}，上星期定的那个"),
    ("上上周", "{core}，上上周定的那个"),
    ("本月", "{core}，本月定的那个"),
    ("这个月", "{core}，这个月定的那个"),
    ("上个月", "{core}，上个月定的那个"),
    ("上月", "{core}，上月定的那个"),
    ("上上个月", "{core}，上上个月定的那个"),
    ("今年", "{core}，今年定的那个"),
    ("去年", "{core}，去年定的那个"),
    ("3天前", "{core}，3天前定的那个"),
    ("三天前", "{core}，三天前定的那个"),
    ("两周前", "{core}，两周前定的那个"),
    ("3个月前", "{core}，3个月前定的那个"),
    ("最近7天", "{core}，最近7天定的那个"),
    ("近30天", "{core}，近30天定的那个"),
    ("过去3天", "{core}，过去3天定的那个"),
    ("5小时前", "{core}，5小时前定的那个"),
]

# 无时间表达式的回归 case：两臂输出必须逐位相同。
REGRESSION_QUERIES: list[str] = [
    "主数据库选型当时是怎么定的",
    "前端框架选型最后选了哪个",
    "部署发布策略定的是什么",
    "我最近在重构什么模块",
    "我在写什么报告",
    "我的回答风格偏好是什么",
    "你还记得我吗",
    "我们讨论过的技术方案",
    "之前那个决定",
    "最近在忙什么",
]

# 必须**不**触发时间窗的 query（含模糊时间词）。窗口一旦误触发就是漏召回，
# 所以这些 case 的判据同样是「两臂输出逐位相同」。
NEGATIVE_TIME_QUERIES: list[str] = [
    "主数据库选型，前阵子定的那个",
    "主数据库选型，之前定的那个",
    "主数据库选型，最近定的那个",
    "主数据库选型，早些时候定的那个",
    "主数据库选型，2月30日定的那个",
    "前端框架选型，回头看定的那个",
    "部署发布策略，那会儿定的那个",
]


def _local_now() -> datetime:
    from ethan.core.timezone import get_local_timezone

    return datetime.now(get_local_timezone())


def _seed_record(
    *, key: str, content: str, topic: dict, created_at: float,
    importance: float = 0.8,
) -> MemoryRecord:
    return MemoryRecord(
        memory_type=topic["memory_type"],
        dimension=topic["dimension"],
        memory_key=key,
        content=content,
        scope_type="user",
        scope_id="self",
        memory_domain="general",
        status="active",
        evidence_level="explicit",
        confidence=0.95,
        importance=importance,
        created_at=created_at,
        updated_at=created_at,
    )


def _insert(store: MemoryStore, record: MemoryRecord) -> None:
    store.create_memory_with_evidence(record, [MemoryEvidence(
        memory_id=record.id, evidence_level="explicit",
        source_session_id="s_eval", source_message_id="m1",
        source_role="user", source_quote=record.content, created_at=record.created_at,
    )])
    from ethan.memory.memory_vectors import index_memory
    index_memory(record, db_path=store.db_path)


def build_case(expression: str, query: str, topic_name: str, now: datetime) -> dict:
    """为一个（时间表达式 × 话题）构造 case。

    目标记忆落在解析出的窗口里；干扰项落在窗口外（尽量贴近窗口，模拟
    「上周 vs 上个月」那种最容易混的边界情况）。
    """
    from ethan.memory.timeframe import parse_timeframe

    topic = TOPICS[topic_name]
    tf = parse_timeframe(query, now=now)
    assert tf is not None, f"表达式 {expression!r} 没解析出窗口，评测集构造错了"

    span = tf.end - tf.start
    variants = topic["variants"]
    target_ts = tf.start + span * 0.6

    seeds = [_seed_record(
        key=f"{topic_name}_target", content=variants[0], topic=topic,
        created_at=target_ts, importance=0.9,
    )]
    # 干扰项：窗口前后交替摆放，越近越难区分
    distractors: list[str] = []
    for idx in range(N_DISTRACTORS):
        content = variants[1 + idx % (len(variants) - 1)]
        if idx % 2 == 0:
            ts = tf.start - span * (0.2 + 0.3 * idx) - DAY
        else:
            ts = tf.end + span * (0.2 + 0.3 * idx)
        seeds.append(_seed_record(
            key=f"{topic_name}_d{idx}", content=content, topic=topic,
            created_at=ts, importance=0.9,
        ))
        distractors.append(content)

    # 窗口内噪声（对照组）：跨话题、created_at 在窗内 → 窗口对它们必须无影响
    noise: list[str] = []
    for other_name, other in TOPICS.items():
        if other_name == topic_name:
            continue
        content = other["variants"][0]
        seeds.append(_seed_record(
            key=f"noise_{other_name}", content=content, topic=other,
            created_at=target_ts, importance=0.5,
        ))
        noise.append(content)

    return {
        "id": f"tf_{topic_name}_{expression}",
        "kind": "time",
        "expression": expression,
        "query": query,
        "seeds": seeds,
        "expected": [variants[0]],
        "time_distractors": distractors,
        "noise": noise,
        "window": (tf.start, tf.end),
    }


def build_regression_case(query: str, now: datetime, kind: str = "regression") -> dict:
    """无时间表达式（或模糊时间词）的 case：两臂输出必须逐位相同。"""
    topic_name = next(
        (name for name, t in TOPICS.items() if t["query_core"] in query),
        "db",
    )
    topic = TOPICS[topic_name]
    base = now.timestamp()
    seeds = [
        _seed_record(key=f"{topic_name}_{idx}", content=content, topic=topic,
                     created_at=base - (idx + 1) * 10 * DAY, importance=0.9)
        for idx, content in enumerate(topic["variants"])
    ]
    for other_name, other in TOPICS.items():
        if other_name == topic_name:
            continue
        seeds.append(_seed_record(
            key=f"noise_{other_name}", content=other["variants"][0],
            topic=other, created_at=base - 5 * DAY, importance=0.5,
        ))
    return {
        "id": f"{kind}_{abs(hash(query)) % 100000}",
        "kind": kind,
        "expression": "",
        "query": query,
        "seeds": seeds,
        "expected": [],
        "time_distractors": [],
        "noise": [],
        "window": None,
    }


def run_case(case: dict, tmp: Path, *, enabled: bool) -> str:
    """落 seed 并跑一次召回，返回注入文本。

    seed 与召回必须落**同一个库**：`MemoryStore()` 无参时走
    `paths.user_vectors_db_path()`（= CONFIG_DIR/db/memory.db），所以这里也在
    patch 上下文里用同一个函数取路径，而不是自己拼 tmp/memory.db。
    """
    token = ETHAN_USER_ID.set("")
    prev = os.environ.get("ETHAN_MEMORY_TIMEFRAME")
    os.environ["ETHAN_MEMORY_TIMEFRAME"] = "1" if enabled else "0"
    try:
        with patch.object(paths, "CONFIG_DIR", tmp):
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


def _rate(counter: collections.Counter, hit_key: str, miss_key: str) -> float:
    h, m = counter[hit_key], counter[miss_key]
    return 100.0 * h / max(h + m, 1)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--verbose", action="store_true")
    ap.add_argument("--json-out", type=str, default="")
    args = ap.parse_args()

    now = _local_now()
    cases: list[dict] = []
    for expression, template in TIME_EXPRESSIONS:
        for topic_name in TOPICS:
            query = template.format(core=TOPICS[topic_name]["query_core"])
            cases.append(build_case(expression, query, topic_name, now))
    for query in REGRESSION_QUERIES:
        cases.append(build_regression_case(query, now, "regression"))
    for query in NEGATIVE_TIME_QUERIES:
        cases.append(build_regression_case(query, now, "negative"))

    print(f"构造 {len(cases)} 条 case"
          f"（时间类 {sum(1 for c in cases if c['kind'] == 'time')} /"
          f" 回归 {sum(1 for c in cases if c['kind'] == 'regression')} /"
          f" 模糊时间词 {sum(1 for c in cases if c['kind'] == 'negative')}）")
    print(f"每条 case: 1 目标 + {N_DISTRACTORS} 时间干扰 + "
          f"{len(TOPICS) - 1} 窗口内噪声，候选预算 max_items={MAX_ITEMS}\n")

    stats = {arm: collections.Counter() for arm in ("A", "B")}
    regressions: list[str] = []
    per_case: list[dict] = []

    for case in cases:
        tmp_a = Path(tempfile.mkdtemp(prefix="tfeval_a_"))
        tmp_b = Path(tempfile.mkdtemp(prefix="tfeval_b_"))
        try:
            text_a = run_case(case, tmp_a, enabled=False)
            text_b = run_case(case, tmp_b, enabled=True)
        except Exception as exc:
            stats["A"]["error"] += 1
            print(f"  [error] {case['id']}: {type(exc).__name__} {exc}")
            continue

        if case["kind"] != "time":
            if text_a != text_b:
                regressions.append(
                    f"{case['id']} ({case['query']!r})\n"
                    f"      A={text_a[:160]!r}\n      B={text_b[:160]!r}"
                )
                stats["A"]["regression_fail"] += 1
            else:
                stats["A"]["regression_ok"] += 1
            continue

        for arm, text in (("A", text_a), ("B", text_b)):
            for content in case["expected"]:
                stats[arm]["hit" if content in text else "miss"] += 1
            for content in case["time_distractors"]:
                stats[arm]["time_leak" if content in text else "time_noleak"] += 1
            for content in case["noise"]:
                stats[arm]["noise_leak" if content in text else "noise_noleak"] += 1
            n_injected = len(text.splitlines()) if text else 0
            n_target = sum(1 for c in case["expected"] if c in text)
            stats[arm]["injected"] += n_injected
            stats[arm]["target_injected"] += n_target
            stats[arm]["cases"] += 1

        row = {
            "id": case["id"], "expression": case["expression"], "query": case["query"],
            "A_hit": all(c in text_a for c in case["expected"]),
            "B_hit": all(c in text_b for c in case["expected"]),
            "A_time_leak": sum(1 for c in case["time_distractors"] if c in text_a),
            "B_time_leak": sum(1 for c in case["time_distractors"] if c in text_b),
            "A_noise_leak": sum(1 for c in case["noise"] if c in text_a),
            "B_noise_leak": sum(1 for c in case["noise"] if c in text_b),
            "A_injected": len(text_a.splitlines()) if text_a else 0,
            "B_injected": len(text_b.splitlines()) if text_b else 0,
        }
        if row["B_injected"] > row["A_injected"]:
            stats["A"]["inject_grew"] += 1
        per_case.append(row)
        if args.verbose:
            print(f"  {case['id']:<24} "
                  f"A hit={row['A_hit']} dt={row['A_time_leak']} n={row['A_injected']} | "
                  f"B hit={row['B_hit']} dt={row['B_time_leak']} n={row['B_injected']}")

    hit_a, hit_b = _rate(stats["A"], "hit", "miss"), _rate(stats["B"], "hit", "miss")
    leak_a, leak_b = _rate(stats["A"], "time_leak", "time_noleak"), _rate(stats["B"], "time_leak", "time_noleak")
    noise_a, noise_b = _rate(stats["A"], "noise_leak", "noise_noleak"), _rate(stats["B"], "noise_leak", "noise_noleak")
    prec_a = 100.0 * stats["A"]["target_injected"] / max(stats["A"]["injected"], 1)
    prec_b = 100.0 * stats["B"]["target_injected"] / max(stats["B"]["injected"], 1)

    print("\n" + "=" * 72)
    print("时间轴召回 A/B 评测（A = 关闭 baseline，B = 开启）")
    print("=" * 72)
    for arm in ("A", "B"):
        n = max(stats[arm]["cases"], 1)
        print(f"{arm} 臂  命中率 {_rate(stats[arm], 'hit', 'miss'):5.1f}%  "
              f"时间泄漏率 {_rate(stats[arm], 'time_leak', 'time_noleak'):5.1f}%  "
              f"精度 {100.0 * stats[arm]['target_injected'] / max(stats[arm]['injected'], 1):5.1f}%  "
              f"平均注入 {stats[arm]['injected'] / n:.2f} 条  "
              f"（窗口内噪声泄漏率 {_rate(stats[arm], 'noise_leak', 'noise_noleak'):5.1f}%，仅供参考）")
    print(f"\n回归 case: {stats['A']['regression_ok']} 一致 / "
          f"{stats['A']['regression_fail']} 不一致  (error {stats['A']['error']})")

    print("\n判据：")
    verdict_ok = True
    if hit_b < hit_a:
        print(f"  [FAIL] 命中率下降 {hit_a:.1f}% → {hit_b:.1f}%（时间窗砍掉了真值）")
        verdict_ok = False
    else:
        print(f"  [ok] 命中率未下降 {hit_a:.1f}% → {hit_b:.1f}%")
    if leak_b >= leak_a:
        print(f"  [FAIL] 时间泄漏率未改善 {leak_a:.1f}% → {leak_b:.1f}%")
        verdict_ok = False
    else:
        print(f"  [ok] 时间泄漏率改善 {leak_a:.1f}% → {leak_b:.1f}%")
    if stats["A"]["inject_grew"]:
        print(f"  [FAIL] {stats['A']['inject_grew']} 条 case 注入条数变多（窗口是收窄，不该塞更多）")
        verdict_ok = False
    else:
        print(f"  [ok] 注入条数未增加（平均 {stats['A']['injected'] / max(stats['A']['cases'], 1):.2f} → "
              f"{stats['B']['injected'] / max(stats['B']['cases'], 1):.2f}）")
    print(f"  [ref] 精度 {prec_a:.1f}% → {prec_b:.1f}%（不设判据，仅供观察）")
    if stats["A"]["regression_fail"]:
        print(f"  [FAIL] {stats['A']['regression_fail']} 条回归 case 两臂不一致")
        for line in regressions[:10]:
            print("    -", line)
        verdict_ok = False
    else:
        print("  [ok] 回归 / 模糊时间词 case 两臂逐位一致")
    if stats["A"]["error"]:
        print(f"  [WARN] {stats['A']['error']} 条 case 执行异常（未计入指标）")

    if args.json_out:
        Path(args.json_out).write_text(
            json.dumps(per_case, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        print(f"\n逐 case 结果已写入 {args.json_out}")

    print("\n" + ("GO：时间轴召回有效" if verdict_ok else "NO-GO：按用户判据应放弃"))
    return 0 if verdict_ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
