"""人物档案时间线的渲染与文本级合并（people_event_writer 的展示层）。

职责单一：把 :class:`~ethan.knowledge.people_event_writer.PlannedEntry`
按 ``people-kb/references/profile-format.md`` 的月/日小节格式渲染，并以
最小文本插入合并进既有档案，保留用户/模型手写的其余内容与顺序。

本模块不访问知识库、不做授权判定；输入是已通过计划层检查的条目。
"""

from __future__ import annotations

import re
from typing import TYPE_CHECKING

from ethan.knowledge.event_records import event_match_score, normalize_event_text

if TYPE_CHECKING:
    from ethan.knowledge.people_event_writer import PlannedEntry


def strip_line_meta(raw_line: str) -> str:
    """去掉 bullet 符号、[标签] 与「｜来源…」元数据尾巴，只留事件正文。"""
    line = raw_line.split("｜", 1)[0]
    line = re.sub(r"^\s*[-*]\s*", "", line)
    line = re.sub(r"^\s*\[[^\]]{1,6}\]\s*", "", line)
    return line.lstrip("># ").strip()


def render_entry_line(e: "PlannedEntry") -> str:
    """渲染 profile-format 时间线条目：标签 + 一事一句 + 时间 + 来源/范围。"""
    prefix = ""
    if e.tag and re.fullmatch(r"[一-鿿A-Za-z0-9]{1,6}", e.tag):
        prefix = f"[{e.tag}] "
    if e.correction:
        prefix = "[更正] " + prefix
    when = f"（{e.event_time}）" if e.event_time else ""
    meta: list[str] = []
    # sources 已包含主条目来源（计划层合并了 record.source 与簇来源）
    sources = list(dict.fromkeys(e.sources or ([e.source] if e.source else [])))
    if sources:
        meta.append("来源：" + " / ".join(sources))
    if e.scope:
        meta.append(f"范围：{e.scope}")
    if e.linked_anchor:
        meta.append(f"更正指向：{e.linked_anchor}")
    suffix = f"｜{'；'.join(meta)}" if meta else ""
    return f"- {prefix}{e.text}{when}{suffix}"


def render_new_profile(person: str, entries: list["PlannedEntry"]) -> str:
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
    lines.extend(render_timeline_sections(entries))
    return "\n".join(lines).rstrip() + "\n"


def render_timeline_sections(entries: list["PlannedEntry"]) -> list[str]:
    """按 月→日 组织条目，月份/日期倒序（新在上）。"""
    grouped: dict[tuple[str, str], list["PlannedEntry"]] = {}
    for e in entries:
        month = e.event_date[:7]  # YYYY-MM
        day = e.event_date[5:10]  # MM-DD
        grouped.setdefault((month, day), []).append(e)
    out: list[str] = []
    for month in sorted({m for m, _ in grouped}, reverse=True):
        out.append(f"# {month}")
        out.append("")
        for day in sorted({d for m, d in grouped if m == month}, reverse=True):
            out.append(f"## {day}")
            out.append("")
            for e in grouped[(month, day)]:
                out.append(render_entry_line(e))
            out.append("")
        out.append("---")
        out.append("")
    while out and out[-1] == "":
        out.pop()
    if out and out[-1] == "---":
        out.pop()
        if out and out[-1] == "":
            out.pop()
    return out


def merge_entries_into_profile(content: str, entries: list["PlannedEntry"]) -> str:
    """把新条目按日期插入既有档案的对应月/日小节；不存在则新建小节。

    文本级最小插入，保留档案其余内容与既有顺序。
    """
    additions: dict[tuple[str, str], list["PlannedEntry"]] = {}
    for e in entries:
        additions.setdefault((e.event_date[:7], e.event_date[5:10]), []).append(e)

    lines = content.splitlines()
    for (month, day), day_entries in sorted(additions.items(), reverse=True):
        # 仅补来源的条目：把新来源追加到既有同事件行，不新增 bullet。
        for e in day_entries:
            if e.augment_only:
                augment_existing_source(lines, e)
        insert_entries = [e for e in day_entries if not e.augment_only]
        bullet_lines = [render_entry_line(e) for e in insert_entries]
        if not bullet_lines:
            continue
        month_header = f"# {month}"
        day_header = f"## {day}"

        month_idx = find_header(lines, month_header, level=1)
        if month_idx is None:
            insert_at = month_insert_index(lines, month)
            block = [month_header, "", day_header, ""] + bullet_lines + ["", "---", ""]
            # 与前一个（更新的）月份块之间补空行+分隔线，除非前面已有 ---。
            prev = insert_at - 1
            while prev >= 0 and lines[prev].strip() == "":
                prev -= 1
            if prev >= 0 and lines[prev].strip() != "---":
                block = ["", "---", ""] + block
            lines[insert_at:insert_at] = block
            continue

        # 月份区块边界：下一个 # 月份标题，或月份间 --- 分隔线（取更早者）。
        next_month = find_next_level1(lines, month_idx + 1)
        sep = find_separator(lines, month_idx + 1, next_month or len(lines))
        boundaries = [b for b in (next_month, sep) if b is not None]
        end = min(boundaries) if boundaries else len(lines)
        day_idx = None
        for i in range(month_idx + 1, end):
            if lines[i].strip() == day_header:
                day_idx = i
                break
        if day_idx is None:
            block = [day_header, ""] + bullet_lines + [""]
            insert_at = day_insert_index(lines, month_idx + 1, end, day)
            lines[insert_at:insert_at] = block
            continue

        # 日期存在：在该日小节末尾（下一个 ## / # 标题 / --- 前）追加。
        section_end = end
        for i in range(day_idx + 1, end):
            s = lines[i].strip()
            if s.startswith("## ") or s.startswith("# ") or s == "---":
                section_end = i
                break
        insert_at = section_end
        while insert_at > day_idx + 1 and lines[insert_at - 1].strip() == "":
            insert_at -= 1
        lines[insert_at:insert_at] = bullet_lines
    # 文件末尾不留多余分隔线/空行（月份间分隔线保留）。
    while lines and lines[-1].strip() in {"", "---"}:
        lines.pop()
    return "\n".join(lines).rstrip() + "\n"


def augment_existing_source(lines: list[str], entry: "PlannedEntry") -> None:
    """把新来源追加到匹配的既有事件行（原地改一行，不新增条目）。

    调用方已通过幂等锚点确认是同一事件，故允许较低相似度取最佳行，
    容忍「完成支付联调」vs「支付联调已完成」这类语序/详略差异。
    """
    best_i, best_score = -1, 0.0
    for i, raw in enumerate(lines):
        if not raw.strip().startswith("-"):
            continue
        body = strip_line_meta(raw)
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
    raw = lines[best_i]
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
    extra_meta = []
    if "｜" in raw:
        for chunk in raw.split("｜", 1)[1].split("；"):
            if chunk.strip().startswith("来源："):
                continue
            if chunk.strip():
                extra_meta.append(chunk.strip())
    meta = [f"来源：{' / '.join(merged)}", *extra_meta]
    lines[best_i] = f"{prefix}｜{'；'.join(meta)}"


def month_insert_index(lines: list[str], month: str) -> int:
    """新月块插入位置：按月份倒序（新在上），落到第一个更旧月份前。"""
    first_month: int | None = None
    last_boundary = len(lines)
    for i, line in enumerate(lines):
        m = re.match(r"^# (\d{4}-\d{2})\s*$", line)
        if m:
            if first_month is None:
                first_month = i
            if m.group(1) < month:
                return i
            last_boundary = i
    if first_month is None:
        return timeline_insert_point(lines)
    sep = find_separator(lines, last_boundary, len(lines))
    insert_at = sep if sep is not None else len(lines)
    while insert_at > last_boundary and lines[insert_at - 1].strip() == "":
        insert_at -= 1
    return insert_at


def day_insert_index(lines: list[str], start: int, end: int, day: str) -> int:
    """月内新日期小节插入位置：日（MM-DD）倒序，插到第一个更旧日标题前。"""
    for i in range(start, end):
        m = re.match(r"^## (\d{2}-\d{2})\s*$", lines[i])
        if m and m.group(1) < day:
            return i
    insert_at = end
    while insert_at > start and lines[insert_at - 1].strip() == "":
        insert_at -= 1
    return insert_at


def find_header(lines: list[str], header: str, *, level: int) -> int | None:
    prefix = "#" * level + " "
    for i, line in enumerate(lines):
        if line.startswith(prefix) and line.strip() == header:
            return i
    return None


def find_next_level1(lines: list[str], start: int) -> int | None:
    for i in range(start, len(lines)):
        if lines[i].startswith("# ") and not lines[i].startswith("## "):
            return i
    return None


def find_separator(lines: list[str], start: int, end: int) -> int | None:
    """月份块之间独立 ``---`` 分隔线位置（把插入挡在分隔线之前）。"""
    for i in range(start, min(end, len(lines))):
        if lines[i].strip() == "---":
            return i
    return None


def timeline_insert_point(lines: list[str]) -> int:
    """新月块插入位置：第一条 ``# YYYY-MM`` 时间线标题之前。"""
    for i, line in enumerate(lines):
        if re.match(r"^# \d{4}-\d{2}\s*$", line):
            return i
    for i, line in enumerate(lines):
        if line.strip() == "---":
            return i + 1
    return len(lines)
