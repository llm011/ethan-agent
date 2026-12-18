"""创建定时任务时的相关性提示。

纯启发式：命中只会在工具返回值里附一段「先后 / 合并」建议，不阻止创建。
宁可漏报不乱报——命中要求同 scene 下标题或正文有实词重合，或有共同标签；
只靠「每天 / 提醒 / 任务」这类高频词不算相关。
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

# 高频但没有区分度的词：几乎每个任务提示里都有。先从中文片段里整段剔除再切 bigram，
# 否则「任务提醒」会切出「务提」这种跨词边界的假重合。
_STOP_PHRASES = (
    "提醒我", "每天", "每周", "每月", "任务", "提醒", "一下", "帮我", "定时", "执行", "一个",
    "这个", "那个", "以及", "或者", "然后", "需要", "进行", "处理", "生成", "发送", "通知",
    "检查", "今天", "明天", "上午", "下午", "晚上", "早上", "自动", "用户", "内容", "结果",
    "整理", "的", "了", "我", "你", "他", "和", "与", "在", "是", "有", "把", "给",
)
_STOP_WORDS = frozenset({
    "the", "a", "an", "to", "and", "of", "for", "in", "on", "at", "is", "are", "with", "my", "me",
})
_TOKEN_RE = re.compile(r"[\u4e00-\u9fff]+|[a-z0-9_]+")

# 重合度阈值：重合词数 / 两边较短一方的词数；至少两个词，避免单词偶合。
_TITLE_OVERLAP = 0.34
_TEXT_OVERLAP = 0.18
_MIN_SHARED = 2


def tokens(text: str) -> set[str]:
    """中文按相邻两字切（单字保留），英文数字按整词；高频词先剔除。"""
    out: set[str] = set()
    for run in _TOKEN_RE.findall((text or "").lower()):
        if "\u4e00" <= run[0] <= "\u9fff":
            for phrase in _STOP_PHRASES:
                run = run.replace(phrase, "")
            if not run:
                continue
            if len(run) == 1:
                out.add(run)
            else:
                out.update(run[i:i + 2] for i in range(len(run) - 1))
        elif run not in _STOP_WORDS:
            out.add(run)
    return out


def _overlap(a: set[str], b: set[str]) -> tuple[float, set[str]]:
    shared = a & b
    if not shared or not a or not b:
        return 0.0, shared
    return len(shared) / min(len(a), len(b)), shared


def cron_clock(cron: str) -> tuple[int, int] | None:
    """只认「每天 / 每周同一时刻」这种可比较的 cron，返回 (时, 分)。"""
    parts = (cron or "").split()
    if len(parts) != 5:
        return None
    minute, hour, dom, month, _dow = parts
    if not (minute.isdigit() and hour.isdigit()) or dom != "*" or month != "*":
        return None
    if not 0 <= int(hour) <= 23 or not 0 <= int(minute) <= 59:
        return None
    return int(hour), int(minute)


def _dow_compatible(a: str, b: str) -> bool:
    return a == "*" or b == "*" or a == b


def describe_when(job: dict) -> str:
    cron = job.get("cron") or ""
    if not cron:
        return str(job.get("trigger") or "时间未知")
    # 多段 cron 用换行拼接展示为 'a' / 'b'，避免提示里出现裸换行
    display = " / ".join(part.strip() for part in cron.splitlines() if part.strip())
    return f"cron '{display}'"


@dataclass
class Related:
    job_id: str
    title: str
    when: str
    reasons: list[str] = field(default_factory=list)
    gap_minutes: int | None = None  # 新任务相对它的分钟差，正数 = 新任务更晚
    score: float = 0.0


def find_related(new: dict, jobs: list[dict], limit: int = 3) -> list[Related]:
    """new 是待创建任务（job_id/title/prompt/cron/scene/tags），jobs 来自 /api/schedule。"""
    job_id = str(new.get("job_id") or "")
    if any(str(job.get("id") or "") == job_id for job in jobs):
        return []  # 同 id 是覆盖更新，不是新建：不给重复提示
    new_scene = new.get("scene") or "work"
    new_tags = set(new.get("tags") or [])
    new_title = tokens(new.get("title"))
    new_text = tokens(f"{new.get('title') or ''} {new.get('prompt') or ''}")
    new_cron = new.get("cron") or ""
    new_clock = cron_clock(new_cron)
    new_dow = new_cron.split()[4] if len(new_cron.split()) == 5 else "*"

    found: list[Related] = []
    for job in jobs:
        other_id = str(job.get("id") or "")
        if not other_id:
            continue
        same_scene = (job.get("scene") or "work") == new_scene
        shared_tags = new_tags & set(job.get("tags") or [])
        title_overlap, shared_title = _overlap(new_title, tokens(job.get("title")))
        text_overlap, shared_text = _overlap(
            new_text, tokens(f"{job.get('title') or ''} {job.get('prompt') or ''}"),
        )
        text_hit = text_overlap >= _TEXT_OVERLAP and len(shared_text) >= _MIN_SHARED
        title_hit = title_overlap >= _TITLE_OVERLAP and len(shared_title) >= _MIN_SHARED
        if not shared_tags and not (same_scene and (title_hit or text_hit)):
            continue

        reasons = []
        if shared_tags:
            reasons.append("共同标签：" + "、".join(sorted(shared_tags)))
        words = sorted(shared_title | shared_text)[:6]
        if words:
            reasons.append("重合词：" + "、".join(words))

        gap = None
        other_cron = job.get("cron") or ""
        other_clock = cron_clock(other_cron)
        if new_clock and other_clock and len(other_cron.split()) == 5:
            if _dow_compatible(new_dow, other_cron.split()[4]):
                gap = (new_clock[0] * 60 + new_clock[1]) - (other_clock[0] * 60 + other_clock[1])

        found.append(Related(
            job_id=other_id, title=job.get("title") or other_id, when=describe_when(job),
            reasons=reasons, gap_minutes=gap,
            score=2 * len(shared_tags) + title_overlap + text_overlap,
        ))
    found.sort(key=lambda item: (-item.score, item.job_id))
    return found[:limit]


def format_hint(new: dict, related: list[Related]) -> str:
    """给模型看的一段提示；没有相关任务时返回空串。"""
    if not related:
        return ""
    lines = ["", "⚠️ 发现可能相关的已有定时任务："]
    for item in related:
        gap = ""
        if item.gap_minutes is not None:
            if abs(item.gap_minutes) <= 30:
                gap = f"；与本任务几乎同时（相差 {abs(item.gap_minutes)} 分钟）"
            elif item.gap_minutes > 0:
                gap = f"；比本任务早 {item.gap_minutes} 分钟"
            else:
                gap = f"；比本任务晚 {-item.gap_minutes} 分钟"
        lines.append(f"- {item.job_id}（{item.when}，标题「{item.title}」）：{'；'.join(item.reasons)}{gap}")
    lines.append(
        "建议：若本任务依赖它的结果，把本任务改到它之后并留出余量"
        "（用同一 job_id 再调一次 schedule_create 会覆盖）；"
        "若两者做的是一件事，考虑合并；否则向用户说明这个先后关系。"
    )
    return "\n".join(lines)
