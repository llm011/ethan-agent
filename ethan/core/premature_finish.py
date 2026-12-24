"""保守识别「模型宣布了即时动作，却以纯文本收尾且未发出工具调用」。

线上 badcase：模型连续两轮输出
「我读一下档案就落笔」「没中断，继续」之类的**即时动作承诺**，但
`tool_calls` 为空，agent loop 按普通文本答案正常定稿——用户看到的就是
「话说到一半停了」，形态与中断完全一样，而服务端没有任何取消。

设计约束（对应任务要求）：
- 只做**高置信**识别，宁可漏判也不误伤正常纯文本答案；
- 判定不依赖模型自述，只看「文本形态 + 紧邻上下文」的结构性信号；
- 调用方（agent_loop）最多给一次定向续执行机会，第二次仍只承诺不执行
  就落 ``incomplete`` 终态，绝不伪装成 stopped / network drop / completed。

本模块无 IO、无全局状态，便于用合成对话做单元测试。
"""

from __future__ import annotations

import re

# 承诺词：句首/句中出现「这就 / 马上 / 现在 / 先…再…」等即时执行措辞。
# 刻意不收「可以 / 建议 / 应该 / 后续 / 以后 / 回头」这类未来建议语气——
# 那些是正常答案或建议，不应触发续跑。
# 注意「我先」不能单独收：「我先说明/解释/回答一下」是正常作答，不涉及工具。
_IMMEDIATE_MARKERS = (
    "这就",
    "这就去",
    "马上",
    "立刻",
    "立即",
    "现在就",
    "先去",
    "我先去",
    "我先读",
    "我先查",
    "我先看",
    "我先搜",
    "我先找",
    "我先翻",
    "我先核实",
    "我先核对",
    "我先确认",
    "我先打开",
    "我先运行",
    "我先调用",
    "我先写入",
    "我先更新",
    "我先修改",
    "我先补",
    "我先整理",
    "我先梳理",
    "我来读",
    "我来查",
    "我来看",
    "我来搜",
    "我来核实",
    "我来确认",
    "我来打开",
    "我来写入",
    "我来更新",
    "我来处理",
    "我这就",
    "这就开始",
    "开始读",
    "开始查",
    "去读",
    "去查",
    "读一下",
    "查一下",
    "看一下",
    "搜一下",
    "找一下",
    "翻一下",
    "核实一下",
    "核对一下",
    "调用工具",
    "打开文件",
    "写入文件",
    "更新档案",
    "补上",
    "落笔",
    "接下来我读",
    "接下来我查",
    "下一步我读",
    "下一步我查",
    "然后我读",
    "然后我查",
)

# 纯言语行为：后面接的是「直接给答案」而非工具动作，出现这些搭配不算承诺。
# 注意「回复你」不单独收录——「我先核实口径再回复你」里核实才是动作。
_SPEECH_ACT_RE = re.compile(r"(说明|解释|介绍|阐述|回答|讲一下|讲讲|回顾|总结一下|概括|澄清|分析一下背景)")
# 强工具/动作动词：句中出现这些时，即使带「说明/解释」字样也按动作承诺处理。
_STRONG_ACTION_RE = re.compile(
    r"(读|查阅|查看|查一下|查询|搜索|检索|找一下|核实|核对|确认|打开|运行|执行|"
    r"调用|写入|更新|修改|编辑|创建|保存|追加|补录|评论|导出|下载|抓取|梳理|整理)"
)

# 明确的动作动词 + 宾语：即使没有上面的承诺词，只要句子在描述一个
# 「即将对外部世界做的具体动作」也算。要求带动作性动词，避免「这个问题
# 怎么算」这类讨论句被误判。
_ACTION_PATTERN = re.compile(
    r"(我|咱|助手)?\s*"
    r"(先|马上|立刻|这就|现在|接下来|然后|随后)?"
    r"\s*(去|来|开始|着手|继续)?"
    r"\s*(读|读取|看|查看|查阅|翻|查|查询|搜索|搜|检索|找|核实|核对|确认|"
    r"打开|运行|执行|调用|写入|写|更新|修改|编辑|创建|新建|保存|追加|补|"
    r"发|提交|评论|回复|导出|下载|上传|抓取|抓取一下|分析|梳理|整理|记录|落)"
)

# 句末是疑问 / 请求用户输入 / 澄清：这是合法的「待确认」收尾，不能判。
_QUESTION_RE = re.compile(r"[？?]\s*$")
_CLARIFY_RE = re.compile(
    r"(需要你|请你|麻烦你|你希望|你想|你看(要|想)|告诉我|确认一下(你|是否|要不要)|"
    r"是否需要|要不要我|可以吗|行吗|对吧|对吗|是不是这样)"
)

# 明确的拒绝 / 无法执行：合法终态。
_REFUSAL_RE = re.compile(r"(无法|不能|没办法|不支持|没有权限|无权|拒绝|做不到|无法访问|找不到(?!.*(?:档案|文件|记录)))")

# 未来建议 / 计划语气：句子主语是「你 / 建议 / 可以 / 应当」而非「我马上做」。
_FUTURE_ADVICE_RE = re.compile(
    r"(建议你|你可以|你应该|你需要|后续可以|以后可以|不妨|推荐你|可以考虑|"
    r"下一步可以|之后再|回头再|有空再)"
)

# 已经在描述完成结果（含完成态助词/结果词），不是承诺。
_COMPLETED_RE = re.compile(
    r"(已经|已|刚刚|刚才|完成了|搞定了|做好了|写好了|更新好了|查到了|找到了|"
    r"读完了|查完了|看完了|搜完了|写完了|改完了|更新完|处理完|核实完|确认完|"
    r"如下|结果是|答案是|总结|综上所述|总之)"
)

# 引用/解释性长文：纯知识问答通常较长且含解释结构；承诺句一般短。
_MAX_PROMISE_CHARS = 160

# 同一轮内最多补偿次数（任务硬性要求：最多一次定向续执行）。
MAX_PREMATURITY_NUDGES = 1

# 注入给模型的定向续执行指令。与既有 nudge 文案区分：明确要求**立即发出
# 工具调用**，且不许只复述承诺。
PREMATURE_NUDGE_MESSAGE = (
    "[系统提醒] 你上一条回复宣布了一个即时动作（例如“我这就去读/查/更新”），"
    "但没有发出对应的工具调用，任务实际上停在了承诺上。"
    "请立刻执行：如果动作需要工具，直接在本轮发出工具调用，不要只用文字重复计划；"
    "如果所需信息已足够、动作已无必要，就直接给出最终结论，不要再承诺新的动作；"
    "如果确实缺少必要信息或需要用户决定，明确向用户提出一个具体问题。"
)

# 第二次仍只承诺不执行时，随终态下发的去内容化原因码（不包含正文）。
INCOMPLETE_REASON_CODE = "premature_action_promise_without_tool_call"
INCOMPLETE_USER_MESSAGE = (
    "模型两次只说明将要执行的动作，却没有实际发出工具调用，本轮未完成。可点「继续执行」重试，或补充更明确的指令。"
)


def _strip_markdown_noise(text: str) -> str:
    return (text or "").strip().strip("*`_#> ").strip()


def _sentence_is_promise(sentence: str) -> bool:
    """单个句子是否构成即时动作承诺（调用方已做长度控制）。"""
    s = sentence.strip()
    if not s or len(s) > _MAX_PROMISE_CHARS:
        return False
    if _QUESTION_RE.search(s) or _CLARIFY_RE.search(s):
        return False
    if _REFUSAL_RE.search(s) or _FUTURE_ADVICE_RE.search(s) or _COMPLETED_RE.search(s):
        return False
    # 「我先说明/解释一下…」是在直接作答，不是要调工具；但同句若还含明确
    # 动作动词（「我先核实口径再回复」「我先解释，然后读档案」），仍算承诺。
    if _SPEECH_ACT_RE.search(s) and not _STRONG_ACTION_RE.search(s):
        return False
    if any(marker in s for marker in _IMMEDIATE_MARKERS):
        return True
    # 动作句式要求第一人称或显式接续词，避免把「文档需要更新」这类客观描述命中。
    if _ACTION_PATTERN.search(s):
        if any(person in s for person in ("我", "咱")) or any(
            lead in s for lead in ("先", "马上", "立刻", "这就", "接下来", "然后")
        ):
            return True
    return False


def looks_like_action_promise(content: str) -> bool:
    """判定一段**无工具调用**的 assistant 文本是否是「即时动作承诺」。

    保守规则：
    1. 非空、整体不长（``_MAX_PROMISE_CHARS``×2，长答案默认是正常回复）；
    2. 逐句扫描，任一句通过 :func:`_sentence_is_promise` 即命中——真实
       badcase 的承诺常落在第二句（如「已有档案。我读一下现状…」）；
    3. 但只要文本主体是疑问/澄清/拒绝/建议/完成陈述，就不命中。
    """
    text = _strip_markdown_noise(content)
    if not text:
        return False
    if len(text) > _MAX_PROMISE_CHARS * 2:
        return False
    # 逐句判定：疑问/澄清/拒绝/建议句在 _sentence_is_promise 内被排除，
    # 因此「我读一下档案。你希望我顺便评论吗？」不会被疑问尾句误伤，
    # 而纯澄清句也不会命中。
    sentences = [part.strip() for part in re.split(r"(?<=[。！？\n；;])", text) if part.strip()]
    if not sentences:
        return False
    return any(_sentence_is_promise(s) for s in sentences)


def should_nudge_premature_finish(
    *,
    content: str | None,
    tool_calls: list | None,
    already_nudged: bool,
    finalize: bool,
) -> bool:
    """loop 调用入口：当前响应是否值得给一次定向续执行机会。

    显式排除：已有工具调用、已用过补偿、收尾轮（finalize，工具已禁用）、
    空响应/退化响应（由既有 nudge 分支处理，避免双重注入）。
    """
    if already_nudged or finalize:
        return False
    if tool_calls:
        return False
    if not (content or "").strip():
        return False
    return looks_like_action_promise(content)
