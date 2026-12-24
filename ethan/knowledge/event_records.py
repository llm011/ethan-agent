"""通用人物事件记录规则（纯函数、无外部依赖）。

把「观察到的工作事件 → 可追溯的人物档案条目」这条链路里**与具体任务无关**的
规则固化成可测试的行为：

1. 时间归属只看事件发生时间（event time），不看记录/写入时间；
2. 归档单元是季度（``YYYY-Qn``，按事件时间落季）；
3. 同一身份 + 同一事件的多条来源报告聚类为一条，来源全部保留；
4. 「更正」与「重复」严格区分：更正不是重复，必须单独保留并指向被更正条目。

本模块刻意不做任何采集、不访问网络/知识库/定时任务，只处理调用方传入的
结构化事件。lark-chat-snapshot-monitor 之类的任务技能可以复用，也可以在
完全没有该任务时（手工记录、会话导入、其他数据源）单独使用。
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Iterable, Literal

EventKind = Literal["event", "correction"]

#: 显式更正信号（仅作提示；调用方也可以直接传 kind="correction"）。
CORRECTION_MARKERS: tuple[str, ...] = (
    "更正", "修正", "纠正", "订正", "记错", "有误", "不对", "实际上", "改为", "改成",
)

_PUNCT_RE = re.compile(
    r"[\s\u3000，。、；：！？,.!?;:（）()\[\]【】「」『』\"'`~…—–\-_/\\|*#<>]+"
)


def event_quarter(when: date | datetime | str) -> str:
    """按事件发生时间返回归档季度键，如 ``2026-Q4``。

    接受 ``date`` / ``datetime`` / ``YYYY-MM-DD``（或带时间）字符串。
    季度边界：1-3 月 Q1，4-6 月 Q2，7-9 月 Q3，10-12 月 Q4。
    """
    if isinstance(when, datetime):
        d = when.date()
    elif isinstance(when, date):
        d = when
    elif isinstance(when, str):
        text = when.strip()
        m = re.match(r"(\d{4})[-/](\d{1,2})[-/](\d{1,2})", text)
        if not m:
            raise ValueError(f"无法解析事件日期: {when!r}")
        d = date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
    else:
        raise TypeError(f"不支持的日期类型: {type(when)!r}")
    return f"{d.year}-Q{(d.month - 1) // 3 + 1}"


def normalize_event_text(text: str) -> str:
    """归一化事件描述用于指纹比对：NFKC、小写、去标点与空白。

    只保留字母/数字/CJK 字符，因此「完成支付联调」与「完成 支付 联调！」
    会得到相同键。归一化**不**做同义词替换——语义近似由 :func:`similarity`
    兜底，且模糊命中只应提示合并、不应自动覆盖。
    """
    if not text:
        return ""
    text = unicodedata.normalize("NFKC", text).lower()
    text = _PUNCT_RE.sub("", text)
    return text


def _bigrams(text: str) -> set[str]:
    """字符二元组集合（CJK 友好，无需分词器）。"""
    if len(text) < 2:
        return {text} if text else set()
    return {text[i : i + 2] for i in range(len(text) - 1)}


def text_similarity(a: str, b: str) -> float:
    """归一化文本的字符二元组 Jaccard 相似度，范围 [0, 1]。"""
    na, nb = normalize_event_text(a), normalize_event_text(b)
    if not na or not nb:
        return 0.0
    if na == nb:
        return 1.0
    ga, gb = _bigrams(na), _bigrams(nb)
    if not ga or not gb:
        return 0.0
    inter = len(ga & gb)
    union = len(ga | gb)
    return inter / union if union else 0.0


def containment(a: str, b: str) -> float:
    """短文本被长文本包含的比例（二元组重叠系数），范围 [0, 1]。

    对「同一事件的详略两种表述」（如「完成 HTML 评论方案评审」与
    「HTML 评论方案评审通过」）比 Jaccard 更敏感：重叠系数只看较小集合
    有多少落在较大集合里，不会因长文本多出的字而被稀释。
    """
    na, nb = normalize_event_text(a), normalize_event_text(b)
    if not na or not nb:
        return 0.0
    if na == nb:
        return 1.0
    ga, gb = _bigrams(na), _bigrams(nb)
    if not ga or not gb:
        return 0.0
    inter = len(ga & gb)
    return inter / min(len(ga), len(gb))


def event_match_score(a: str, b: str) -> float:
    """综合匹配分：取 Jaccard 与包含度的较大值。

    精确/近重复事件得高分；动词替换型的语义改写（如「完成联调」vs
    「搞定对接」）通常仍低分——这类只进人工复核候选，不自动合并。
    """
    return max(text_similarity(a, b), containment(a, b))


def looks_like_correction(text: str) -> bool:
    """启发式判断一条事件是否在更正此前记录（仅提示，不做权威判定）。"""
    return any(marker in text for marker in CORRECTION_MARKERS)


@dataclass(frozen=True)
class EventRecord:
    """一条待归档的人物事件（调用方负责脱敏与授权判断）。"""

    person: str
    text: str
    event_date: date | datetime | str
    source: str = ""
    kind: EventKind = "event"
    event_time: str = ""  # HH:MM，仅展示用；季度/日期一律以 event_date 为准
    event_key: str = ""  # 可选：外部身份/事件稳定键（如 message_id / 文档 token）
    tag: str = ""  # 可选：档案时间线标签（亮点/问题/进展…），不含括号
    scope: str = ""  # 可选：适用范围（项目/团队/时间段），随条目留存

    def quarter(self) -> str:
        return event_quarter(self.event_date)

    def is_correction(self) -> bool:
        return self.kind == "correction" or looks_like_correction(self.text)


@dataclass
class EventCluster:
    """同一身份、同一事件的聚类结果。

    - ``events``：归入本簇的全部原始事件（含不同来源表述）；
    - ``sources``：去重后的来源标识，**多来源全部保留**；
    - ``corrections``：簇内被识别为更正的条目，单独留存、不与重复混同；
    - ``quarters``：各事件按事件时间算出的季度；跨季度时不为空且
      ``quarter_conflict=True``，提示需要人工确认归属。
    """

    person: str
    events: list[EventRecord] = field(default_factory=list)
    sources: list[str] = field(default_factory=list)
    corrections: list[EventRecord] = field(default_factory=list)
    quarters: set[str] = field(default_factory=set)
    quarter_conflict: bool = False

    @property
    def canonical_text(self) -> str:
        """信息最全的表述：归一化后最长的一条原文。"""
        if not self.events:
            return ""
        return max((e.text for e in self.events), key=lambda t: len(normalize_event_text(t)))

    def add(self, event: EventRecord) -> None:
        self.events.append(event)
        if event.source and event.source not in self.sources:
            self.sources.append(event.source)
        if event.is_correction():
            self.corrections.append(event)
        self.quarters.add(event.quarter())
        self.quarter_conflict = len(self.quarters) > 1


def cluster_events(
    events: Iterable[EventRecord],
    *,
    similarity_threshold: float = 0.72,
) -> list[EventCluster]:
    """按「身份 + 同一事件」聚类。

    规则：

    - 不同 ``person`` 永不合并（身份是去重第一键，避免跨人误并）；
    - ``correction`` 条目不参与重复聚类，单独挂到同身份最近的相关簇
      （按相似度匹配），匹配不到则自成一簇并保留在 ``corrections``；
    - 普通事件：归一化文本完全相同直接同簇；否则二元组相似度达到阈值
      才同簇（模糊命中是「建议合并」语义，调用方/人工仍可拆分）；
    - 同一簇的来源去重合并、全部保留；季度按各自事件时间计算。

    返回顺序按首次出现顺序稳定排列。
    """
    clusters: list[EventCluster] = []
    index: dict[str, list[EventCluster]] = {}

    for event in events:
        person_key = event.person.strip()
        if event.is_correction():
            match = _find_cluster(
                person_key, event, clusters, index, threshold=0.0,
                match_key=False,
            )
            if match is None:
                match = EventCluster(person=person_key)
                clusters.append(match)
                index.setdefault(person_key, []).append(match)
            match.add(event)
            continue

        match = _find_cluster(
            person_key, event, clusters, index, threshold=similarity_threshold,
            match_key=True,
        )
        if match is None:
            match = EventCluster(person=person_key)
            clusters.append(match)
            index.setdefault(person_key, []).append(match)
        match.add(event)

    return clusters


def _find_cluster(
    person: str,
    event: EventRecord,
    clusters: list[EventCluster],
    index: dict[str, list[EventCluster]],
    *,
    threshold: float,
    match_key: bool,
) -> EventCluster | None:
    """在同身份簇中找最匹配的一个。

    ``threshold=0`` 用于更正挂接：退化为同身份最近的普通事件簇。
    """
    candidates = index.get(person, [])
    best: EventCluster | None = None
    best_score = -1.0
    for cluster in candidates:
        normal_events = [e for e in cluster.events if not e.is_correction()]
        if not normal_events:
            continue
        if match_key and event.event_key:
            for e in normal_events:
                if e.event_key and e.event_key == event.event_key:
                    return cluster
        score = max((event_match_score(event.text, e.text) for e in normal_events), default=0.0)
        if score > best_score:
            best, best_score = cluster, score
    if best is not None and best_score >= threshold:
        return best
    return None


def clusters_to_report(clusters: Iterable[EventCluster]) -> dict:
    """序列化为可聚合的报告结构（不含任何原文，只给计数与键）。"""
    cluster_list = list(clusters)
    return {
        "cluster_count": len(cluster_list),
        "duplicate_clusters": sum(1 for c in cluster_list if len(c.events) > 1),
        "correction_count": sum(len(c.corrections) for c in cluster_list),
        "multi_source_clusters": sum(1 for c in cluster_list if len(c.sources) > 1),
        "quarter_conflicts": sum(1 for c in cluster_list if c.quarter_conflict),
    }
