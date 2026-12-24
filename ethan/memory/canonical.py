"""Conservative deterministic canonical keys for facts with a definite value.

为什么存在
----------
``memory_key`` 一直由抽取模型自由生成（prompt 只要求「稳定标识」），同一事实会
得到多个不同的键，例如 ``organization_acme`` / ``user_organization_acme`` /
``identity.organization.acme``。精确键查找因此配不上，只能靠写入时一次性的语义
配对补救；配对错过就永久并存。

本模块为「能确定事实值」的维度给出一个确定性的 canonical key。设计红线：

1. **只在能确定事实值时返回 canonical key**；任何不确定都返回 ``None``。
2. **不同事实值绝不同键**。归一化保留公司区分度；只做高置信的别名/后缀归一，
   不做模糊相似度归并（相似归并是 ``stock_reconcile`` 预览 + 人工复核的职责）。
3. 纯函数、无 IO、无 embedding、无外部依赖，便于单测与审计。

当前用途与边界
--------------
**目前只被只读预览使用**（``ethan.memory.stock_reconcile``）：它用 canonical key
判断两条存量记录是不是「同一事实值」，从而区分疑似重复与冲突。

它**没有**接入写入侧——抽取候选（``extractors``）与 ``memory_write`` 工具仍然使用
模型生成的原始 key，新候选的落键行为与以前完全一致。把 canonical key 用于写入
（让同一事实的新候选天然落到同一 key）是独立的后续改动，需要单独评估它与
语义配对自动 supersede 的交互后再做。

一期只覆盖 ``identity.organization``（任职组织）。后续维度按同一模式扩展
（``canonical_key_for`` 的 dispatch 表）。
"""

from __future__ import annotations

import re
import unicodedata
from typing import Any

CANONICAL_PREFIX = "canonical:"

# 强别名表：只有「同一法人/品牌的不同写法」才允许映射到同一 slug。
# 刻意保守——不把母子公司/部门混为一谈（产品名 ≠ 公司名，部门名也不是雇主）。
_ORG_ALIASES: dict[str, str] = {
    # ByteDance
    "bytedance": "bytedance",
    "byte dance": "bytedance",
    "字节跳动": "bytedance",
    "字节跳動": "bytedance",
    "字节": "bytedance",
    # Tencent
    "tencent": "tencent",
    "腾讯": "tencent",
    "騰訊": "tencent",
    # Alibaba
    "alibaba": "alibaba",
    "ali baba": "alibaba",
    "阿里巴巴": "alibaba",
    "阿里": "alibaba",
    # 其他常见雇主（演示规则可扩展；只放高置信强别名）
    "microsoft": "microsoft",
    "微软": "microsoft",
    "google": "google",
    "谷歌": "google",
    "apple": "apple",
    "苹果": "apple",
    "meta": "meta",
    "facebook": "meta",
    "亚马逊": "amazon",
    "amazon": "amazon",
}

# 法定/组织后缀：只在字符串结尾剥离一次，避免把名字本身的一部分删掉。
_ORG_SUFFIXES = (
    "有限责任公司",
    "股份有限公司",
    "集团有限公司",
    "有限公司",
    "有限公詞",
    "集团",
    "incorporated",
    "corporation",
    "company",
    "limited",
    "co.,ltd",
    "co.ltd",
    "co",
    "ltd",
    "llc",
    "inc",
    "corp",
    "gmbh",
)

# 明显不是公司名的捕获结果（泛指/代词/噪声）。
_ORG_STOPWORDS = {
    "公司",
    "组织",
    "单位",
    "这里",
    "那里",
    "某公司",
    "一家公司",
    "那个公司",
    "这个公司",
    "大厂",
    "外企",
    "国企",
}

# structured_data 里可能携带组织值的键（保守白名单，只认常见命名）。
_ORG_STRUCTURED_KEYS = (
    "organization",
    "organisation",
    "company",
    "employer",
    "org",
    "company_name",
    "organization_name",
    "employer_name",
)

# 捕获值的右边界：标点/空白/结尾，或常见任职动词。没有右边界时非贪婪匹配
# 只会吞下一个字（「在字节跳动工作」会抓成「字」），所以必须显式环视。
_CN_BOUNDARY = r"(?=[，。；、,;：:（）()\s]|$|的|工作|上班|任职|就职|入职|供职|效力|实习|担任|负责|做)"
_CN_VALUE = r"([一-龥A-Za-z0-9][一-龥A-Za-z0-9·\-]{1,28}?)"

# 顺序敏感：更具体的「所在公司/组织为 X」放在单字「在 X」之前。
# 裸名词「公司/组织/单位」必须带判断词（是/为/：），否则会命中「创业公司」
# 这类泛指（"在一家创业公司做工程师"）。
_CN_PATTERNS = (
    re.compile(
        r"(?:所在(?:公司|组织|单位|机构)|雇主)"
        r"(?:是|为|：|:)?\s*" + _CN_VALUE + _CN_BOUNDARY
    ),
    re.compile(r"(?:公司|组织|单位)(?:是|为|：|:)\s*" + _CN_VALUE + _CN_BOUNDARY),
    re.compile(r"(?:就职于|任职于|供职于|效力于|入职了?|加入了?|在)\s*" + _CN_VALUE + _CN_BOUNDARY),
)

_EN_PATTERNS = (
    re.compile(
        r"\bwork(?:s|ed|ing)?\s+(?:at|for)\s+([A-Za-z0-9][A-Za-z0-9.&\- ]{1,40}?)"
        r"(?=[.,;，。；\n]|\s+(?:as|in|on|and|using|with)\b|$)",
        re.IGNORECASE,
    ),
    re.compile(
        r"\b(?:employee|staff|engineer)\s+of\s+([A-Za-z0-9][A-Za-z0-9.&\- ]{1,40}?)"
        r"(?=[.,;，。；\n]|$)",
        re.IGNORECASE,
    ),
)

# 机构特征词：不在强别名表时，只有带这类词的捕获结果才当作确定组织名。
_ORG_STRONG_MARKERS = (
    "科技",
    "技术",
    "网络",
    "信息",
    "智能",
    "数字",
    "数据",
    "控股",
    "集团",
    "有限",
    "银行",
    "证券",
    "保险",
    "基金",
    "研究院",
    "研究所",
    "实验室",
    "工作室",
    "大学",
    "学院",
    "医院",
    "事务所",
    "传媒",
    "文化",
    "软件",
    "互联网",
    "电子",
    "通信",
)
_GENERIC_PREFIXES = ("一家", "某个", "某家", "某", "这个", "那个", "该")


def _looks_like_org(raw: str) -> bool:
    """对不在强别名表的候选做保守的「像不像组织名」校验。"""
    compact = _strip_punct(raw)
    if any(compact.startswith(p) for p in _GENERIC_PREFIXES):
        return False
    if compact in _ORG_STOPWORDS or "工程师" in compact or "程序员" in compact:
        return False
    if any(marker in raw for marker in _ORG_STRONG_MARKERS):
        return True
    # 纯拉丁字母专名（无中文）接受；短中文无名号不猜。
    if re.search(r"[A-Za-z]", raw) and not re.search(r"[一-龥]", raw):
        return True
    return False


def _strip_punct(text: str) -> str:
    """NFKC 归一 + 去所有标点/空白，得到用于比较的紧凑串。"""
    text = unicodedata.normalize("NFKC", text)
    # 保留中英文与数字，其余（含空白、括号、标点）全部去掉
    return re.sub(r"[^\u4e00-\u9fa5A-Za-z0-9]", "", text).lower()


def normalize_org_name(raw: str | None, *, trust_raw: bool = False) -> str | None:
    """把一个组织写法归一为稳定 slug；无法高置信归一时返回 None。

    返回的 slug 仍保留公司区分度（腾讯 → ``tencent``，不会变成空串或泛化值）。

    ``trust_raw=True`` 用于模型已显式写入 structured_data 的值：不再要求机构
    特征词；文本正则抽取路径保持 ``False`` 的保守校验。
    """
    if not raw:
        return None
    text = unicodedata.normalize("NFKC", str(raw)).strip()
    if not text:
        return None

    compact = _strip_punct(text)
    if not compact or compact in _ORG_STOPWORDS:
        return None

    # 1) 强别名直接命中（先整体匹配，再尝试去后缀后的匹配）
    if compact in _ORG_ALIASES:
        return _ORG_ALIASES[compact]

    # 2) 去结尾法定后缀后再查别名 / 作为 slug
    stripped = compact
    changed = True
    while changed:
        changed = False
        for suffix in _ORG_SUFFIXES:
            suf = _strip_punct(suffix)
            if len(stripped) > len(suf) + 1 and stripped.endswith(suf):
                stripped = stripped[: -len(suf)]
                changed = True
                break
    if not stripped or stripped in _ORG_STOPWORDS:
        return None
    if stripped in _ORG_ALIASES:
        return _ORG_ALIASES[stripped]

    # 3) 长度护栏：归一后至少 2 个字符，避免「阿」「某」之类噪声成键
    if len(stripped) < 2:
        return None
    # 纯泛称拦截
    if stripped in {"公司", "组织", "单位"}:
        return None
    # 4) 文本抽取路径：无名号的中文短名不猜（如「前端」「做工程师」）
    if not trust_raw and not _looks_like_org(text):
        return None
    return f"org-{stripped}"


def _detect_ambiguous_employers(text: str) -> bool:
    """同一句里出现两个不同的强别名雇主（如「曾在阿里，现在字节」）→ 歧义。

    这种句子可能同时包含历史与当前事实，canonical 不能只取第一个，
    交回模型键 + stock_dedup 的「可能更新」分类处理。
    """
    compact = _strip_punct(text)
    hits: set[str] = set()
    for alias, slug in _ORG_ALIASES.items():
        if len(alias) >= 2 and alias in compact:
            hits.add(slug)
    return len(hits) > 1


# 捕获值开头可能残留的时间副词/任职引导词（「现在就职于 X」里「在」会被
# 「现在」的「在」误匹配，捕获到「就职于 X」）。循环剥离。
_LEADING_NOISE = (
    "现在",
    "目前",
    "当前",
    "最近",
    "近来",
    "近期",
    "已经",
    "就职于",
    "任职于",
    "供职于",
    "效力于",
    "职于",
    "入职了",
    "入职",
    "加入了",
    "加入",
    "已",
    "就",
    "在",
    "于",
)


def _clean_candidate(raw: str) -> str:
    text = raw.strip().strip("：:，,。；;（）() ")
    changed = True
    while changed:
        changed = False
        for noise in _LEADING_NOISE:
            if text.startswith(noise) and len(text) > len(noise):
                text = text[len(noise) :].strip()
                changed = True
                break
    return text


def _org_from_structured(structured: dict[str, Any] | None) -> str | None:
    if not isinstance(structured, dict):
        return None
    for key in _ORG_STRUCTURED_KEYS:
        value = structured.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    # 嵌套一层常见结构：{"identity": {"organization": "..."}}
    identity = structured.get("identity")
    if isinstance(identity, dict):
        for key in _ORG_STRUCTURED_KEYS:
            value = identity.get(key)
            if isinstance(value, str) and value.strip():
                return value.strip()
    return None


def extract_organization_value(content: str, structured: dict[str, Any] | None = None) -> str | None:
    """从 structured_data / 文本中保守抽取任职组织的原始写法。

    优先信任模型结构化字段；文本正则只做高置信句式匹配。抽不到返回 None，
    绝不猜测。
    """
    raw = _org_from_structured(structured)
    if raw:
        # 模型显式结构化字段可信度更高，但仍拒绝纯泛称。
        if normalize_org_name(raw, trust_raw=True) is not None:
            return raw

    text = content or ""
    if _detect_ambiguous_employers(text):
        return None
    for pattern in _CN_PATTERNS:
        match = pattern.search(text)
        if match:
            candidate = _clean_candidate(match.group(1))
            if normalize_org_name(candidate) is not None:
                return candidate
    for pattern in _EN_PATTERNS:
        match = pattern.search(text)
        if match:
            candidate = match.group(1).strip(" .,&-")
            if normalize_org_name(candidate) is not None:
                return candidate
    return None


def canonical_key_for(
    dimension: str,
    structured: dict[str, Any] | None = None,
    content: str = "",
) -> str | None:
    """返回某维度事实的 canonical key；维度无确定值规则或无法确定时返回 None。"""
    if dimension == "identity.organization":
        raw = extract_organization_value(content, structured)
        slug = normalize_org_name(raw)
        if slug is None:
            return None
        return f"{CANONICAL_PREFIX}org:{slug}"
    # 后续维度在此 dispatch，例如 identity.location / identity.preferred_name。
    return None


def canonical_fact_value(
    dimension: str,
    structured: dict[str, Any] | None = None,
    content: str = "",
) -> str | None:
    """返回某维度事实的**值**（不含 ``canonical:<family>:`` 前缀）；无法确定时返回 None。

    预览用它比较两条记录说的是不是同一件事：值相等 = 同一事实，值不等 = 事实冲突。
    """
    key = canonical_key_for(dimension, structured, content)
    if key is None:
        return None
    return key.split(":", 2)[2] if key.count(":") >= 2 else key
