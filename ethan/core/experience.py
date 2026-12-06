"""工具经验沉淀 — 独立目录按需检索，替代往 tools.md 全量追加。

背景：~/.ethan/system/tools.md 里的「工具经验沉淀」区块从 14K 涨到 25K（三周），
因为每条踩坑记录都被全文注入每轮 system prompt。本模块把经验挪到
~/.ethan/experience/*.md，仅在用户 query 命中条目关键词时才注入对应小节，
纯聊天对话零开销。

与记忆系统（ethan/memory/）的区别：经验按工具名/关键词精确命中，
不进语义召回池，不参与 decay/consolidation，不做 embedding。
"""
from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field

from ethan.core.paths import experience_dir

logger = logging.getLogger(__name__)

# 标题里出现这些词不构成「查询信号」——它们几乎出现在每条经验标题里。
_STOPWORDS = {
    "实测", "定案", "验证", "实战", "重要", "加固", "定稿", "踩坑", "复现", "演练",
    "坑", "记录", "问题", "机制", "闭环", "正确姿势", "铁律", "假象",
}

# 最多注入的经验小节数 / 总字符上限。超了说明命中太宽泛，宁可少给。
_MAX_ENTRIES = 3
_MAX_CHARS = 2000

# 目录快照缓存：经验文件变更频率极低（几天一次），按 mtime 失效即可。
# 注意：只比 max(mtime) 不够——删掉不是最新的那个文件时 max 不变，缓存不会失效，
# 已删除的经验会继续被召回。所以缓存键要带上文件名列表。
_cache: dict = {"signature": None, "sections": []}


@dataclass
class _Section:
    heading: str
    body: str
    keywords: set[str] = field(default_factory=set)


def _heading_keywords(heading: str) -> set[str]:
    """从小节标题提取检索关键词：英文标识符（lark-cli/gws/ethan-tts）+ 中文词。

    英文标识符是最强的匹配信号（用户问「用 lark-cli 发条消息」必然含 lark-cli）。
    中文按 2-6 字滑窗提取会降低精度，这里只保留连续的英文/数字/连字符 token
    和少量中文专有名词（如「汽水音乐」「书房风扇灯」用整段中文匹配标题重叠词）。
    """
    tokens = set()
    for m in re.finditer(r"[a-zA-Z][a-zA-Z0-9_.\-]+", heading):
        tok = m.group(0).lower().strip("-.")
        if len(tok) >= 2 and tok not in _STOPWORDS:
            tokens.add(tok)
    # 去掉括号内的日期，再取标题中的中文连续段（≥2 字）作为候选
    cleaned = re.sub(r"[（(][^）)]*[）)]", "", heading)
    for m in re.finditer(r"[一-鿿]{2,}", cleaned):
        seg = m.group(0)
        if seg not in _STOPWORDS and len(seg) >= 2:
            tokens.add(seg)
    return tokens


def _load_sections() -> list[_Section]:
    """扫描 experience_dir 下所有 .md，按二级标题切分小节，带 mtime 缓存。"""
    directory = experience_dir()
    try:
        files = sorted(directory.glob("*.md"))
    except OSError:
        return []
    if not files:
        return []
    # 文件名 + mtime 一起做缓存键：增删文件或改内容都能正确失效
    signature = tuple((f.name, f.stat().st_mtime_ns) for f in files)
    if _cache["signature"] == signature and len(_cache["sections"]):
        return _cache["sections"]

    sections: list[_Section] = []
    for f in files:
        try:
            text = f.read_text(encoding="utf-8")
        except OSError:
            continue
        # 无二级标题的文件整体视为一条
        chunks = re.split(r"\n(?=## )", text)
        for chunk in chunks:
            if not chunk.strip():
                continue
            lines = chunk.strip().splitlines()
            heading = lines[0].lstrip("#").strip() if lines else ""
            sections.append(_Section(
                heading=heading,
                body=chunk.strip(),
                keywords=_heading_keywords(heading),
            ))
    _cache["signature"] = signature
    _cache["sections"] = sections
    return sections


def recall_experience(query: str, max_entries: int = _MAX_ENTRIES) -> str:
    """按 query 中的关键词命中经验小节，返回可注入的文本；无命中返回空串。

    纯字符串包含匹配，无 LLM/embedding 开销。每个英文 token 命中计 2 分，
    中文段命中计 1 分，取分数最高的前 N 条。
    """
    if not query or not query.strip():
        return ""
    sections = _load_sections()
    if not sections:
        return ""
    lowered = query.lower()
    scored: list[tuple[int, _Section]] = []
    for sec in sections:
        score = 0
        for kw in sec.keywords:
            if kw in lowered:
                # 长 token（lark-cli/ethan-tts）区分度高，泛化 token（cli/web）只给低分
                score += 2 if len(kw) >= 5 else 1
        if score:
            scored.append((score, sec))
    if not scored:
        return ""
    scored.sort(key=lambda t: -t[0])
    out: list[str] = []
    total = 0
    for _, sec in scored[:max_entries]:
        if total + len(sec.body) > _MAX_CHARS and out:
            break
        out.append(sec.body)
        total += len(sec.body)
    return "\n\n".join(out)


def clear_cache() -> None:
    """测试/外部更新经验文件后调用。"""
    _cache["signature"] = None
    _cache["sections"] = []
