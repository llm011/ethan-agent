"""通用人物事件写入服务（不依赖飞书任务或任何具体采集来源）。

把 :mod:`ethan.knowledge.event_records` 的纯规则接到真实知识库写入路径上：

- ``build_people_event_plan``：授权闸门（显式名单 / 当次点名）→ 聚类 →
  与档案已有锚点/文本去重 → 生成**只含计划、不落盘**的预览；
- ``commit_people_event_plan``：按计划把事件写进 ``人物 - {name}`` 档案，
  锚点存进档案的 ``people-events`` frontmatter，保证幂等；
- 预览（默认）与提交共用同一份计划，避免「预览一套、写入另一套」。

安全边界：

- 无显式关注名单且未当次授权时，``authorized=False``，调用方不得写入；
- 含敏感信号（薪资/评级/排名…）的条目默认拦截，``allow_sensitive`` 显式
  放开也只允许写进具备访问隔离的本地后端（filesystem/obsidian 本地目录），
  external/notion 等可能共享的后端一律拒绝；
- 本模块只写本地知识库，不访问网络、不发消息、不碰飞书任务。
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, field
from datetime import date, datetime
from pathlib import Path
from typing import Any, Iterable

from ethan.knowledge.event_records import (
    EventRecord,
    cluster_events,
    event_quarter,
    normalize_event_text,
)
from ethan.knowledge.people_event_ledger import (
    has_anchor,
    ledger_key,
    load_ledger,
    record_anchors,
)

#: 事件条目写入档案时挂的稳定锚点字段（frontmatter）。
ANCHOR_FIELD = "people-events"

#: 敏感人事信号：绩效结论/薪酬/健康隐私等，默认不进共享库。
SENSITIVE_MARKERS: tuple[str, ...] = (
    "薪资",
    "工资",
    "薪酬",
    "年薪",
    "总包",
    "奖金",
    "绩效评级",
    "绩效等级",
    "评级",
    "评分",
    "排名",
    "排序",
    "末位",
    "裁员",
    "辞退",
    "开除",
    "健康",
    "病历",
    "怀孕",
    "孕",
    "抑郁",
    "心理疾病",
)

#: 可写敏感资料的后端：纯本地、访问隔离由本机文件系统保证。
LOCAL_ISOLATED_BACKENDS = {"filesystem", "obsidian"}

_NAME_RE = re.compile(r"^[\w一-鿿][\w一-鿿\s·.\-]{0,30}[\w一-鿿]$")


class PeopleEventError(ValueError):
    """人物事件写入的可预期错误（参数/授权/边界），消息可直接回给模型。"""


@dataclass
class PeopleEventInput:
    """一条待写入事件的调用方输入（与工具参数一一对应）。"""

    person: str
    text: str
    event_date: str = ""  # YYYY-MM-DD；缺省由调用方显式传，不允许静默用今天
    source: str = ""
    kind: str = "event"  # event / correction
    event_time: str = ""
    event_key: str = ""
    tag: str = ""
    scope: str = ""

    def to_record(self) -> EventRecord:
        return EventRecord(
            person=self.person.strip(),
            text=self.text.strip(),
            event_date=self.event_date,
            source=self.source.strip(),
            kind="correction" if self.kind == "correction" else "event",
            event_time=self.event_time.strip(),
            event_key=self.event_key.strip(),
            tag=self.tag.strip(),
            scope=self.scope.strip(),
        )


@dataclass
class PlannedEntry:
    """计划写入档案的一条事件（已通过去重/授权/敏感检查）。"""

    person: str
    text: str
    event_date: str
    quarter: str
    source: str
    kind: str
    event_time: str
    event_key: str
    tag: str
    scope: str
    anchor: str  # 幂等锚点（稳定 key 优先，否则内容指纹）
    sources: list[str] = field(default_factory=list)  # 多来源全部保留
    correction: bool = False
    linked_anchor: str = ""  # 更正指向的原条目锚点（若档案中能匹配到）
    augment_only: bool = False  # 事件已存在，仅补记新来源到原条目


@dataclass
class SkippedEntry:
    """不写入的条目及原因（幂等重复 / 敏感拦截 / 参数问题）。"""

    person: str
    text: str
    reason: str
    anchor: str = ""


@dataclass
class PeopleEventPlan:
    """一次写入的完整计划（预览与提交共用）。"""

    authorized: bool
    auth_reason: str
    scene: str
    entries: list[PlannedEntry] = field(default_factory=list)
    skipped: list[SkippedEntry] = field(default_factory=list)
    persons: list[str] = field(default_factory=list)
    quarter_conflicts: list[dict[str, Any]] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    backend: str = ""
    isolation_ok: bool = True

    def to_preview(self) -> dict[str, Any]:
        """小范围预览结构：只含计数与条目摘要，不含档案全文。"""
        return {
            "authorized": self.authorized,
            "auth_reason": self.auth_reason,
            "scene": self.scene,
            "backend": self.backend,
            "isolation_ok": self.isolation_ok,
            "write_count": len(self.entries),
            "skip_count": len(self.skipped),
            "persons": self.persons,
            "entries": [
                {
                    "person": e.person,
                    "date": e.event_date,
                    "quarter": e.quarter,
                    "kind": e.kind,
                    "text": e.text,
                    "source": e.source,
                    "tag": e.tag,
                    "scope": e.scope,
                    "correction": e.correction,
                    "linked_anchor": e.linked_anchor,
                    "anchor": e.anchor,
                    "all_sources": e.sources,
                    "augment_only": e.augment_only,
                }
                for e in self.entries
            ],
            "skipped": [
                {"person": s.person, "text": s.text, "reason": s.reason, "anchor": s.anchor} for s in self.skipped
            ],
            "quarter_conflicts": self.quarter_conflicts,
            "warnings": self.warnings,
        }


def normalize_person_name(name: str) -> str:
    name = (name or "").strip().strip("　").strip()
    if not name:
        raise PeopleEventError("缺少人物名字（person 不能为空）")
    if len(name) > 40 or not _NAME_RE.match(name):
        raise PeopleEventError(f"人物名字不合法：{name!r}（1-40 字，不含路径/符号）")
    if "/" in name or "\\" in name or ".." in name:
        raise PeopleEventError(f"人物名字含非法字符：{name!r}")
    return name


def content_anchor(record: EventRecord) -> str:
    """无稳定事件键时的内容指纹锚点（同人+归一化事件文本）。"""
    digest = hashlib.sha1(
        f"{record.person.strip()}\x1f{normalize_event_text(record.text)}".encode("utf-8")
    ).hexdigest()[:16]
    return f"fp:{digest}"


def event_anchor(record: EventRecord) -> str:
    """幂等锚点：稳定事件键优先，否则内容指纹。"""
    if record.event_key:
        return f"key:{record.event_key.strip()}"
    return content_anchor(record)


def load_roster_members(team_yaml: str | Path | None = None) -> set[str]:
    """读取显式关注名单（``~/.ethan/work/team.yaml`` 的 members[].name）。

    文件不存在 / 没配名单 → 空集合（调用方据此走「无名单」闸门）。
    解析失败不猜名单，返回空集合并由调用方给出提示。
    """
    from pathlib import Path

    path = Path(team_yaml) if team_yaml else _default_team_yaml()
    if not path.exists():
        return set()
    try:
        import yaml

        raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    except Exception:
        return set()
    members = raw.get("members") if isinstance(raw, dict) else None
    names: set[str] = set()
    if isinstance(members, list):
        for m in members:
            if isinstance(m, dict):
                name = str(m.get("name") or "").strip()
            elif isinstance(m, str):
                name = m.strip()
            else:
                name = ""
            # 模板里的占位说明不算真实名单（示例条目 name 本身为空）
            if name and name not in {"你的姓名", "成员姓名", "成员名字", "姓名"}:
                names.add(name)
    return names


def _default_team_yaml() -> "Path":
    from ethan.core.config import CONFIG_DIR

    return CONFIG_DIR / "work" / "team.yaml"


def resolve_authorization(
    persons: Iterable[str],
    *,
    roster: set[str] | None = None,
    authorized_persons: Iterable[str] | None = None,
) -> tuple[bool, str, list[str]]:
    """判定这批人是否在可建档范围内。

    规则：显式名单（team.yaml members）∪ 当次点名授权；任一被拒则整批不写入
    （不做「挑着写」，避免范围漂移）。返回 (ok, reason, allowed)。
    """
    roster_names = roster if roster is not None else load_roster_members()
    granted = {p.strip() for p in (authorized_persons or []) if p and p.strip()}
    requested = [normalize_person_name(p) for p in persons]
    allowed: list[str] = []
    unknown: list[str] = []
    for name in requested:
        if name in roster_names or name in granted:
            allowed.append(name)
        else:
            unknown.append(name)
    if not requested:
        return False, "没有可处理的人物", []
    if unknown:
        if not roster_names and not granted:
            reason = (
                "未配置显式关注名单（~/.ethan/work/team.yaml 的 members），"
                "且本次没有当次点名授权；按通用规则不推断汇报关系、不扩大采集。"
                "如确需记录，请在 authorized_persons 中当次点名授权，或先把该人加入 team.yaml 名单。"
            )
        else:
            reason = (
                f"以下人物不在显式关注名单内、也未在本次点名授权中：{'、'.join(unknown)}；"
                "不扩大采集范围。需要记录请当次显式授权或加入 team.yaml。"
            )
        return False, reason, allowed
    return True, "ok", allowed


def looks_sensitive(text: str) -> list[str]:
    """返回命中的敏感信号（空列表 = 不敏感）。"""
    return [m for m in SENSITIVE_MARKERS if m in text]


def _backend_name(kb: Any) -> str:
    return type(kb).__name__.replace("KnowledgeBase", "").lower() or "unknown"


def _is_local_isolated(kb: Any) -> bool:
    name = _backend_name(kb)
    if name in LOCAL_ISOLATED_BACKENDS:
        return True
    # 测试/自定义后端：带本地目录且不是 remote 类型时按本地处理由调用方显式传参，
    # 这里对未知后端保守拒绝敏感写入。
    return False


def _parse_frontmatter_anchors(item: Any) -> dict[str, str]:
    """从档案 frontmatter 读已存锚点。

    锚点以 ``people-events:`` YAML 字符串列表存储。注意 Obsidian 后端解析出的
    ``item.content`` 已剥掉 frontmatter，因此优先按 ``item.source`` 读原始文件。
    """
    raw_text = ""
    source = getattr(item, "source", "") or ""
    if source and Path(source).exists():
        try:
            raw_text = Path(source).read_text(encoding="utf-8")
        except OSError:
            raw_text = ""
    content = raw_text or (getattr(item, "content", "") or "")
    if not content.startswith("---"):
        return {}
    try:
        parts = content.split("---", 2)
        if len(parts) < 3:
            return {}
        import yaml

        fm = yaml.safe_load(parts[1]) or {}
    except Exception:
        return {}
    raw = fm.get(ANCHOR_FIELD)
    anchors: dict[str, str] = {}
    if isinstance(raw, list):
        for row in raw:
            if isinstance(row, str) and row:
                anchors[row] = row
            elif isinstance(row, dict) and row.get("anchor"):
                anchors[str(row["anchor"])] = str(row.get("text", ""))
    elif isinstance(raw, dict):
        for k, v in raw.items():
            anchors[str(k)] = str(v)
    return anchors


def _profile_item(kb: Any, person: str, scene: str) -> Any | None:
    """在指定 scene 后端里找 ``人物 - {person}`` 档案。"""
    title = f"人物 - {person}"
    try:
        items = kb.list_all()
    except Exception:
        return None
    for item in items:
        if (item.title or "").strip() == title:
            return item
    # 兜底：文件名匹配（slug 可能把中文保留，title 已足够；再按 source 精确找）
    for item in items:
        if Path(item.source).stem in {title, _slug_title(title)}:
            return item
    return None


def _slug_title(title: str) -> str:
    return re.sub(r"[^\w]+", "-", title.lower())[:50].strip("-")


def build_people_event_plan(
    inputs: Iterable[PeopleEventInput | dict[str, Any]],
    *,
    kb: Any | None = None,
    scene: str = "work",
    roster: set[str] | None = None,
    authorized_persons: Iterable[str] | None = None,
    allow_sensitive: bool = False,
    ledger_path: str | Path | None = None,
) -> PeopleEventPlan:
    """构建写入计划（纯计算 + 只读 KB；不写任何文件）。"""
    raw_inputs = list(inputs)
    parsed: list[PeopleEventInput] = []
    for raw in raw_inputs:
        if isinstance(raw, PeopleEventInput):
            parsed.append(raw)
        elif isinstance(raw, dict):
            parsed.append(
                PeopleEventInput(**{k: v for k, v in raw.items() if k in PeopleEventInput.__dataclass_fields__})
            )
        else:
            raise PeopleEventError("events 必须是对象列表")
    if not parsed:
        raise PeopleEventError("events 不能为空")

    # 日期校验：必须显式给事件日期（防止用写入时间顶替事件时间）。
    for p in parsed:
        normalize_person_name(p.person)
        if not p.text.strip():
            raise PeopleEventError(f"{p.person}: event 文本为空")
        if not p.event_date:
            raise PeopleEventError(f"{p.person}: 缺少 event_date（事件发生日期 YYYY-MM-DD），不能用写入时间顶替")
        try:
            event_quarter(p.event_date)
        except ValueError as exc:
            raise PeopleEventError(str(exc)) from exc

    persons = sorted({p.person.strip() for p in parsed})
    ok, auth_reason, allowed = resolve_authorization(persons, roster=roster, authorized_persons=authorized_persons)
    plan = PeopleEventPlan(
        authorized=ok,
        auth_reason=auth_reason,
        scene=scene or "work",
        persons=persons,
    )
    if kb is not None:
        plan.backend = _backend_name(kb)
        plan.isolation_ok = _is_local_isolated(kb)

    if not ok:
        # 未授权：全部进 skipped，不做任何档案读取以外的动作（kb 仍可读以给出更准提示，
        # 但这里直接返回，避免在无权范围下继续处理）。
        for p in parsed:
            plan.skipped.append(SkippedEntry(p.person.strip(), p.text, auth_reason))
        return plan

    # 聚类（身份 + 事件；更正单独留存）。
    records = [p.to_record() for p in parsed]
    clusters = cluster_events(records)

    # 读已有档案锚点（幂等）与正文（用于无 key 时文本去重 + 更正指向）。
    existing: dict[str, tuple[Any, dict[str, str], str]] = {}
    if kb is not None:
        for person in allowed:
            item = _profile_item(kb, person, scene)
            if item is not None:
                existing[person] = (item, _parse_frontmatter_anchors(item), item.content or "")

    # 独立锚点账本：Filesystem 后端不保留 frontmatter，账本是跨后端稳定的幂等来源。
    ledger = load_ledger(ledger_path)

    seen_anchors: set[str] = set()
    for cluster in clusters:
        person = cluster.person
        # 簇内普通事件按「事件日期」再分桶：同事件多来源（同日期）合并为一条；
        # 不同日期（含跨季度）各自保留，避免去重吞掉不同时间的事实。
        normal = [e for e in cluster.events if not e.is_correction()]
        corrections = cluster.corrections
        base_events = normal or list(cluster.events)
        distinct_dates = sorted({_date_str(e.event_date) for e in base_events})
        multi_date = len(distinct_dates) > 1

        # 跨季度冲突提示（不阻止：事件各归其季，冲突仅提示人工确认）。
        if cluster.quarter_conflict:
            plan.quarter_conflicts.append(
                {
                    "person": person,
                    "text": cluster.canonical_text,
                    "quarters": sorted(cluster.quarters),
                }
            )
            plan.warnings.append(
                f"{person} 同一事件出现多个事件日期 {distinct_dates}（季度 {sorted(cluster.quarters)}），"
                "已按各事件时间分别归档，请人工确认归属"
            )

        item_info = existing.get(person)
        stored_anchors = item_info[1] if item_info else {}
        profile_text = item_info[2] if item_info else ""

        for day in distinct_dates:
            day_events = [e for e in base_events if _date_str(e.event_date) == day]
            primary = max(day_events, key=lambda e: len(normalize_event_text(e.text)))
            anchor = event_anchor(primary)
            if multi_date:
                anchor = f"{anchor}@{day}"
            if anchor in seen_anchors:
                continue

            # 敏感边界（按实际要写的主文本判定）。
            hits = looks_sensitive(primary.text)
            if hits and (not allow_sensitive or not plan.isolation_ok):
                if not allow_sensitive:
                    reason = (
                        f"含敏感人事信号（{'、'.join(hits[:4])}），默认不写入；"
                        "如确属本地受控管理用途，请显式 allow_sensitive=true 且确认存储隔离"
                    )
                else:
                    reason = f"含敏感信号但后端 {plan.backend or '未知'} 不保证访问隔离，拒绝写入共享/远程库"
                plan.skipped.append(SkippedEntry(person, primary.text, reason, anchor))
                continue

            incoming_sources = list(dict.fromkeys([s for s in [primary.source, *cluster.sources] if s]))
            ledger_rec = ledger.get(ledger_key(scene, anchor)) if anchor else None
            known_sources = set((ledger_rec or {}).get("sources") or [])
            # 幂等：锚点已在独立账本或档案 frontmatter。
            if has_anchor(ledger, scene, anchor) or anchor in stored_anchors:
                new_sources = [s for s in incoming_sources if s not in known_sources and s not in profile_text]
                if new_sources:
                    # 事件已存在，但带来了新佐证来源：不新建事件，只补来源。
                    aug = _make_entry(primary, anchor, correction=False, cluster_sources=cluster.sources)
                    aug.sources = new_sources
                    aug.augment_only = True
                    plan.entries.append(aug)
                else:
                    plan.skipped.append(SkippedEntry(person, primary.text, "已记录过（锚点命中）", anchor))
            else:
                matched_line = _find_matching_event_line(primary.text, profile_text)
                if matched_line is not None:
                    new_sources = [s for s in incoming_sources if s not in matched_line]
                    if new_sources:
                        aug = _make_entry(primary, anchor, correction=False, cluster_sources=cluster.sources)
                        aug.sources = new_sources
                        aug.augment_only = True
                        plan.entries.append(aug)
                    else:
                        plan.skipped.append(
                            SkippedEntry(person, primary.text, "档案已有相同/高度相同条目（文本去重）", anchor)
                        )
                else:
                    seen_anchors.add(anchor)
                    plan.entries.append(_make_entry(primary, anchor, correction=False, cluster_sources=cluster.sources))

        # 更正条目：单独成行、单独锚点，绝不与原事件合并。
        for corr in corrections:
            c_anchor = event_anchor(corr)
            if c_anchor in seen_anchors:
                continue
            hits = looks_sensitive(corr.text)
            if hits and (not allow_sensitive or not plan.isolation_ok):
                if not allow_sensitive:
                    reason = (
                        f"更正含敏感人事信号（{'、'.join(hits[:4])}），默认不写入；"
                        "如确属本地受控用途请显式 allow_sensitive=true"
                    )
                else:
                    reason = f"更正含敏感信号但后端 {plan.backend or '未知'} 不保证隔离，拒绝写入"
                plan.skipped.append(SkippedEntry(person, corr.text, reason, c_anchor))
                continue
            linked = _find_linked_anchor(corr, item_info, cluster)
            if (
                has_anchor(ledger, scene, c_anchor)
                or c_anchor in stored_anchors
                or _text_already_in_profile(corr.text, profile_text)
            ):
                plan.skipped.append(SkippedEntry(person, corr.text, "更正已记录过（幂等）", c_anchor))
                continue
            seen_anchors.add(c_anchor)
            entry = _make_entry(corr, c_anchor, correction=True, cluster_sources=cluster.sources)
            entry.linked_anchor = linked
            plan.entries.append(entry)

    # 去重后若没有可写条目，保持 authorized=True 但 write_count=0。
    return plan


def _make_entry(record: EventRecord, anchor: str, *, correction: bool, cluster_sources: list[str]) -> PlannedEntry:
    sources = list(dict.fromkeys([s for s in [record.source, *cluster_sources] if s]))
    return PlannedEntry(
        person=record.person,
        text=record.text,
        event_date=_date_str(record.event_date),
        quarter=record.quarter(),
        source=record.source,
        kind=record.kind,
        event_time=record.event_time,
        event_key=record.event_key,
        tag=record.tag,
        scope=record.scope,
        anchor=anchor,
        sources=sources,
        correction=correction,
    )


def _date_str(value: date | datetime | str) -> str:
    if isinstance(value, datetime):
        return value.date().isoformat()
    if isinstance(value, date):
        return value.isoformat()
    return str(value).strip()[:10]


def _strip_line_meta(raw_line: str) -> str:
    """去掉 bullet 符号、[标签] 与「｜来源…」元数据尾巴，只留事件正文。"""
    line = raw_line.split("｜", 1)[0]
    line = re.sub(r"^\s*[-*]\s*", "", line)
    line = re.sub(r"^\s*\[[^\]]{1,6}\]\s*", "", line)
    return line.lstrip("># ").strip()


def _same_event_text(a: str, b: str) -> bool:
    """跨运行判重的保守判定：只有精确归一化相同、或足够长且近乎一致才判同事件。

    短文本（<6 个归一化字符）只认精确相同——「1月事件」是「11月事件」的
    子串，但二者是不同事件，模糊包含会错误吞掉事实。
    """
    na, nb = normalize_event_text(a), normalize_event_text(b)
    if not na or not nb:
        return False
    if na == nb:
        return True
    if min(len(na), len(nb)) < 6:
        return False
    from ethan.knowledge.event_records import event_match_score

    length_ratio = min(len(na), len(nb)) / max(len(na), len(nb))
    return event_match_score(a, b) >= 0.9 and length_ratio >= 0.7


def _text_already_in_profile(text: str, profile_text: str) -> bool:
    """档案正文是否已有同一事件（保守判重，避免吞掉不同事件）。"""
    if not profile_text:
        return False
    for raw_line in profile_text.splitlines():
        if not raw_line.strip().startswith("-"):
            continue
        if _same_event_text(text, _strip_line_meta(raw_line)):
            return True
    return False


def _find_matching_event_line(text: str, profile_text: str) -> str | None:
    """返回档案中与该事件近乎相同的条目原文行（用于补来源），无则 None。"""
    if not profile_text:
        return None
    best_line, best_score = None, 0.0
    from ethan.knowledge.event_records import event_match_score

    for raw_line in profile_text.splitlines():
        if not raw_line.strip().startswith("-"):
            continue
        body = _strip_line_meta(raw_line)
        if min(len(normalize_event_text(text)), len(normalize_event_text(body))) < 6:
            if normalize_event_text(text) == normalize_event_text(body):
                return raw_line
            continue
        score = event_match_score(text, body)
        if score > best_score:
            best_line, best_score = raw_line, score
    # 补来源允许稍宽于自动判重（只改来源段、不新建事件），但仍需高相似。
    return best_line if best_score >= 0.8 else None


def _find_linked_anchor(correction: EventRecord, item_info: tuple | None, cluster: Any) -> str:
    """尽量找更正指向的原条目锚点（同簇普通事件的锚点）。"""
    normal = [e for e in cluster.events if not e.is_correction()]
    if normal:
        return event_anchor(max(normal, key=lambda e: len(normalize_event_text(e.text))))
    if item_info is not None:
        # 档案里按相似度找原条目（保守：高相似才关联；锚点无法从正文行可靠反推，
        # 这里只给一个稳定的行指纹供展示，不参与幂等）。
        from ethan.knowledge.event_records import event_match_score

        _, _anchors, content = item_info
        best_line, best_score = "", 0.0
        for line in content.splitlines():
            if not line.strip().startswith("-"):
                continue
            score = event_match_score(correction.text, line)
            if score > best_score:
                best_line, best_score = line, score
        if best_score >= 0.72 and best_line:
            return f"line:{hashlib.sha1(best_line.encode('utf-8')).hexdigest()[:12]}"
    return ""


# ── 提交（真正写 KB） ────────────────────────────────────────────────


def commit_people_event_plan(
    plan: PeopleEventPlan,
    *,
    kb: Any,
    scene: str = "work",
    ledger_path: str | Path | None = None,
) -> dict[str, Any]:
    """按计划落库。调用前必须已经过用户预览确认（工具层负责 preview=false）。

    返回写入报告（路径/锚点/跳过）。逐人读-改-写，锚点写入独立账本 + 档案
    frontmatter（后端支持时）保证幂等；单个人失败不影响其他人，错误收集后返回。
    """
    if not plan.authorized:
        raise PeopleEventError(f"计划未授权，拒绝写入：{plan.auth_reason}")
    if not plan.entries:
        return {"written": [], "errors": [], "note": "没有需要写入的新事件（可能全部幂等跳过）"}

    written: list[dict[str, Any]] = []
    errors: list[dict[str, str]] = []
    ledger_records: list[dict[str, Any]] = []
    by_person: dict[str, list[PlannedEntry]] = {}
    for entry in plan.entries:
        by_person.setdefault(entry.person, []).append(entry)

    for person, entries in by_person.items():
        try:
            source = _append_entries_to_profile(kb, person, entries, scene)
            for e in entries:
                written.append({"person": person, "anchor": e.anchor, "source": source, "quarter": e.quarter})
                ledger_records.append(
                    {
                        "scene": scene,
                        "anchor": e.anchor,
                        "person": person,
                        "event_date": e.event_date,
                        "quarter": e.quarter,
                        "sources": e.sources or ([e.source] if e.source else []),
                        "kind": e.kind,
                    }
                )
        except Exception as exc:  # noqa: BLE001 - 单人失败隔离，报告给调用方
            errors.append({"person": person, "error": str(exc)[:300]})

    # 只有档案写入成功的锚点才记账；账本自身失败不应让已成功的写入看起来失败，
    # 但要在报告里提示（下次可能靠文本去重兜底）。
    ledger_error = ""
    if ledger_records:
        try:
            record_anchors(ledger_records, path=ledger_path)
        except Exception as exc:  # noqa: BLE001
            ledger_error = f"锚点账本写入失败：{str(exc)[:200]}"

    return {
        "written": written,
        "errors": errors,
        "ledger_error": ledger_error,
        "skipped": [s.__dict__ for s in plan.skipped],
    }


def _append_entries_to_profile(kb: Any, person: str, entries: list[PlannedEntry], scene: str) -> str:
    """把一个人的若干条目按月份/日期合并进档案，保留锚点与来源。"""
    title = f"人物 - {person}"
    item = _profile_item(kb, person, scene)
    tags = ["people", person, "colleague" if scene == "work" else "friend"]
    new_anchors = [e.anchor for e in entries]

    if item is None:
        new_entries = [e for e in entries if not e.augment_only]
        content = _render_new_profile(person, new_entries or entries)
        path = kb.add(title, content, tags=tags)
        _stamp_anchors(kb, path, title, tags, new_anchors, created=True)
        return str(path)

    existing_content = item.content or ""
    merged = _merge_entries_into_profile(existing_content, entries)
    anchors = _parse_frontmatter_anchors(item)
    for a in new_anchors:
        anchors.setdefault(a, a)
    frontmatter = {ANCHOR_FIELD: sorted(anchors.keys())}
    kb.update(item.source, item.title or title, merged, tags=item.tags or tags, frontmatter=frontmatter)
    return str(item.source)


def _stamp_anchors(kb: Any, source: str, title: str, tags: list[str], anchors: list[str], *, created: bool) -> None:
    """新建档案后补 frontmatter 锚点（filesystem 后端忽略 frontmatter，无害）。"""
    item = kb.get(source)
    if item is None:
        return
    kb.update(source, title, item.content, tags=tags, frontmatter={ANCHOR_FIELD: sorted(set(anchors))})


def _render_entry_line(e: PlannedEntry) -> str:
    """渲染 profile-format 时间线条目：标签 + 一事一句 + 时间 + 来源/范围。"""
    prefix = ""
    if e.tag and re.fullmatch(r"[一-鿿A-Za-z0-9]{1,6}", e.tag):
        prefix = f"[{e.tag}] "
    if e.correction:
        prefix = "[更正] " + prefix
    when = f"（{e.event_time}）" if e.event_time else ""
    meta: list[str] = []
    # sources 已包含主条目来源（_make_entry 合并了 record.source 与簇来源）
    sources = list(dict.fromkeys(e.sources or ([e.source] if e.source else [])))
    if sources:
        meta.append("来源：" + " / ".join(sources))
    if e.scope:
        meta.append(f"范围：{e.scope}")
    if e.linked_anchor:
        meta.append(f"更正指向：{e.linked_anchor}")
    suffix = f"｜{'；'.join(meta)}" if meta else ""
    return f"- {prefix}{e.text}{when}{suffix}"


def _render_new_profile(person: str, entries: list[PlannedEntry]) -> str:
    """按 profile-format 模板渲染新档案（画像头留空待补，时间线倒序）。"""
    lines = [
        "> 关系：（待补充）",
        "",
        "## 画像",
        "- （待补充）",
        "",
        "---",
        "",
    ]
    lines.extend(_render_timeline_sections(entries))
    return "\n".join(lines).rstrip() + "\n"


def _render_timeline_sections(entries: list[PlannedEntry]) -> list[str]:
    """按 月→日 组织条目，月份/日期倒序（新在上）。"""
    grouped: dict[tuple[str, str], list[PlannedEntry]] = {}
    for e in entries:
        d = e.event_date
        month = d[:7]  # YYYY-MM
        day = d[5:10]  # MM-DD
        grouped.setdefault((month, day), []).append(e)
    out: list[str] = []
    for month in sorted({m for m, _ in grouped}, reverse=True):
        out.append(f"# {month}")
        out.append("")
        for day in sorted({d for m, d in grouped if m == month}, reverse=True):
            out.append(f"## {day}")
            out.append("")
            for e in grouped[(month, day)]:
                out.append(_render_entry_line(e))
            out.append("")
        out.append("---")
        out.append("")
    # 去掉末尾多余分隔线/空行，保留单个换行
    while out and out[-1] == "":
        out.pop()
    if out and out[-1] == "---":
        out.pop()
        if out and out[-1] == "":
            out.pop()
    return out


def _merge_entries_into_profile(content: str, entries: list[PlannedEntry]) -> str:
    """把新条目按日期插入既有档案的对应月/日小节；不存在则新建顶部小节。

    采用文本级最小插入，保留档案其余内容与既有顺序。
    """
    # 按日期分组
    additions: dict[tuple[str, str], list[PlannedEntry]] = {}
    for e in entries:
        additions.setdefault((e.event_date[:7], e.event_date[5:10]), []).append(e)

    lines = content.splitlines()
    for (month, day), day_entries in sorted(additions.items(), reverse=True):
        # 仅补来源的条目：直接把新来源追加到档案中已有的同事件行，不新增 bullet。
        for e in day_entries:
            if e.augment_only:
                _augment_existing_source(lines, e)
        insert_entries = [e for e in day_entries if not e.augment_only]
        bullet_lines = [_render_entry_line(e) for e in insert_entries]
        if not bullet_lines:
            continue
        month_header = f"# {month}"
        day_header = f"## {day}"

        # 找月份标题
        month_idx = _find_header(lines, month_header, level=1)
        if month_idx is None:
            # 新月块按月份倒序插入：比它新的月份在前、更旧的在后。
            insert_at = _month_insert_index(lines, month)
            block = [month_header, "", day_header, ""] + bullet_lines + ["", "---", ""]
            # 与前一个（更新的）月份块之间补分隔线，除非前面已有 ---。
            prev = insert_at - 1
            while prev >= 0 and lines[prev].strip() == "":
                prev -= 1
            if prev >= 0 and lines[prev].strip() != "---":
                block = ["", "---", ""] + block
            lines[insert_at:insert_at] = block
            continue

        # 月份区块边界：下一个 # 月份标题，或月份间的 --- 分隔线（取更早者）。
        next_month = _find_next_level1(lines, month_idx + 1)
        sep = _find_separator(lines, month_idx + 1, next_month or len(lines))
        boundaries = [b for b in (next_month, sep) if b is not None]
        end = min(boundaries) if boundaries else len(lines)
        day_idx = None
        for i in range(month_idx + 1, end):
            if lines[i].strip() == day_header:
                day_idx = i
                break
        if day_idx is None:
            # 月份存在但日期不存在：按月内日期倒序（新在上）找到插入位置——
            # 插到第一个比新日期更早的既有日期小节之前；若新日期最早则追加到月块尾。
            block = [day_header, ""] + bullet_lines + [""]
            insert_at = _day_insert_index(lines, month_idx + 1, end, day)
            lines[insert_at:insert_at] = block
            continue

        # 日期存在：在该日小节末尾（下一个 ## / # 标题 / --- 分隔线前）追加。
        section_end = end
        for i in range(day_idx + 1, end):
            s = lines[i].strip()
            if s.startswith("## ") or s.startswith("# ") or s == "---":
                section_end = i
                break
        insert_at = section_end
        # 跳过尾部空行，插在最后一条 bullet 后
        while insert_at > day_idx + 1 and lines[insert_at - 1].strip() == "":
            insert_at -= 1
        lines[insert_at:insert_at] = bullet_lines
    # 去掉文件末尾多余的分隔线/空行（月份间分隔线保留在月份块之间）。
    while lines and lines[-1].strip() in {"", "---"}:
        lines.pop()
    return "\n".join(lines).rstrip() + "\n"


def _augment_existing_source(lines: list[str], entry: PlannedEntry) -> None:
    """把新来源追加到档案中匹配的既有事件行（原地改一行，不新增条目）。

    调用方已通过幂等锚点确认是同一事件，故行匹配用较低相似度取最佳行，
    容忍「完成支付联调」vs「支付联调已完成」这类语序/详略差异。
    """
    from ethan.knowledge.event_records import event_match_score

    best_i, best_score = -1, 0.0
    for i, raw in enumerate(lines):
        if not raw.strip().startswith("-"):
            continue
        body = _strip_line_meta(raw)
        nb = normalize_event_text(body)
        if len(nb) < 6:
            if normalize_event_text(entry.text) == nb:
                best_i, best_score = i, 1.0
                break
            continue
        score = event_match_score(entry.text, body)
        if score > best_score:
            best_i, best_score = i, score
    if best_i < 0 or best_score < 0.8:
        return
    i = best_i
    raw = lines[i]
    existing_sources: list[str] = []
    if "｜" in raw:
        meta_part = raw.split("｜", 1)[1]
        m = re.search(r"来源：(.+?)(?:；|$)", meta_part)
        if m:
            existing_sources = [s.strip() for s in re.split(r"\s*/\s*", m.group(1)) if s.strip()]
    merged = list(dict.fromkeys([*existing_sources, *entry.sources]))
    if merged == existing_sources:
        return
    prefix = raw.split("｜", 1)[0].rstrip()
    # 保留原行除来源外的其它元信息（范围/更正指向），重建来源段。
    extra_meta = []
    if "｜" in raw:
        for chunk in raw.split("｜", 1)[1].split("；"):
            if chunk.strip().startswith("来源："):
                continue
            if chunk.strip():
                extra_meta.append(chunk.strip())
    meta = [f"来源：{' / '.join(merged)}", *extra_meta]
    lines[i] = f"{prefix}｜{'；'.join(meta)}"


def _month_insert_index(lines: list[str], month: str) -> int:
    """新月块在时间线中的插入位置：按月份倒序（新在上）。

    插到第一个更旧的月份标题前；若所有既有月份都更新，则插到时间线末尾
    （最后一个月份块的分隔线之前）。没有任何时间线时落到画像分隔线之后。
    """
    first_month: int | None = None
    last_boundary = len(lines)
    for i, line in enumerate(lines):
        m = re.match(r"^# (\d{4}-\d{2})\s*$", line)
        if m:
            if first_month is None:
                first_month = i
            if m.group(1) < month:
                return i
            last_boundary = i  # 持续推进到最后一个月份标题
    if first_month is None:
        return _timeline_insert_point(lines)
    # 全部既有月份都比新月份新：插到最后一个月份块结束处（其 --- 前）。
    sep = _find_separator(lines, last_boundary, len(lines))
    insert_at = sep if sep is not None else len(lines)
    while insert_at > last_boundary and lines[insert_at - 1].strip() == "":
        insert_at -= 1
    return insert_at


def _day_insert_index(lines: list[str], start: int, end: int, day: str) -> int:
    """月内新日期小节的插入位置：日（MM-DD）倒序，插到第一个更旧日标题前。"""
    for i in range(start, end):
        m = re.match(r"^## (\d{2}-\d{2})\s*$", lines[i])
        if m and m.group(1) < day:
            return i
    # 新日期最早：放到月块末尾（分隔线/下月标题前），跳过空行。
    insert_at = end
    while insert_at > start and lines[insert_at - 1].strip() == "":
        insert_at -= 1
    return insert_at


def _find_header(lines: list[str], header: str, *, level: int) -> int | None:
    prefix = "#" * level + " "
    for i, line in enumerate(lines):
        if line.startswith(prefix) and line.strip() == header:
            return i
    return None


def _find_next_level1(lines: list[str], start: int) -> int | None:
    for i in range(start, len(lines)):
        if lines[i].startswith("# ") and not lines[i].startswith("## "):
            return i
    return None


def _find_separator(lines: list[str], start: int, end: int) -> int | None:
    """月份块之间的独立 ``---`` 分隔线位置（用于把插入挡在分隔线之前）。"""
    for i in range(start, min(end, len(lines))):
        if lines[i].strip() == "---":
            return i
    return None


def _find_first_level2(lines: list[str], start: int, end: int) -> int | None:
    for i in range(start, end):
        if lines[i].startswith("## "):
            return i
    return None


def _timeline_insert_point(lines: list[str]) -> int:
    """新月块应插入的位置：第一条 ``# YYYY-MM`` 时间线标题之前。"""
    for i, line in enumerate(lines):
        if re.match(r"^# \d{4}-\d{2}\s*$", line):
            return i
    # 没有时间线：插到第一个独立 --- 分隔线之后（画像段结束）
    for i, line in enumerate(lines):
        if line.strip() == "---":
            return i + 1
    return len(lines)
