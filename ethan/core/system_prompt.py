"""System prompt builder — extracted from agent.py for maintainability.

Contains the logic for constructing the system prompt sent to the LLM,
including identity, persona, skills injection, memory signals, and mode hints.
"""

from __future__ import annotations

from datetime import datetime
from functools import lru_cache
from pathlib import Path

from ethan.core.config import get_config
from ethan.core.tool_format import _INTENT_SYSTEM_INSTRUCTION
from ethan.memory.procedures import ProcedureStore
from ethan.providers.base import Message
from ethan.skills.registry import SkillRegistry

TOOLS_REFERENCE_MAX_CHARS = 4_000

_TOOL_NOTES_POLICY = (
    "<tool_notes_policy>\n"
    "除非用户明确要求，不要写入或追加 system/tools.md；这是短小的全局工具使用指南，不是经验日志。"
    "这条规则取代旧 agent.md 中要求追加 tools.md 的指引。"
    "工具专属的可复用用法和排坑记入 experience/<工具名>.md（标题含工具名，供按需召回），"
    "已有技能优先参考其用法；任务结果放回复或知识库，心跳结果不写回 system 文件。\n"
    "</tool_notes_policy>"
)


@lru_cache(maxsize=1)
def _default_tools_reference() -> str:
    template = Path(__file__).resolve().parents[1] / "defaults" / "system" / "tools.md"
    try:
        text = template.read_text(encoding="utf-8").strip()
    except OSError:
        return ""
    return text if len(text) <= TOOLS_REFERENCE_MAX_CHARS else ""


def bounded_tools_reference(text: str) -> str:
    """Don't let the beginning of an overgrown notes file become permanent instructions."""
    return text if len(text) <= TOOLS_REFERENCE_MAX_CHARS else _default_tools_reference()


# 文档库协议：fast 与 full 两条分支都要注入。历史教训——它曾只写在 fast 分支里，
# 走完整提示词的对话完全不知道 doc_save 存在，「别往 /tmp 写」的目标直接落空。
def _documents_protocol() -> str:
    """产出文档的落盘约定（两条 prompt 分支共用）。"""
    return (
        "<documents_protocol>\n"
        "需要产出**给用户留存**的文档（报告、整理、记录、笔记、汇总等 md/txt/html/csv）时，"
        "用 `doc_save` 工具，路径写成相对分类路径（如 "
        "'work/coze/每日MR/2026-09-30-mr动态.md'）。它会把文档存进用户文档库（"
        "~/.ethan/documents/），用户能在「文档」页找到并收藏。\n"
        "**不要**把这类文档写到 /tmp 或临时目录——那些文件会被系统清理，用户回头找不到。\n"
        "用 `doc_list` 查看已有文档，避免重复创建、并能在原文档上续写。\n"
        "分类目录自行按主题决定（work/、life/、routine/ 等一级分类，可继续嵌套），"
        "同一主题的文档放进同一目录，保持整洁。\n"
        "</documents_protocol>"
    )


def _markdown_format_protocol() -> str:
    """Markdown 输出硬约束（两条 prompt 分支共用）。

    为什么必须写进 prompt：前端（web/desktop 都用 remark-gfm）只认合法 GFM。
    模型经常把表格写成「多行粘成一行、表头单元格不用 | 隔开、没有分隔行」，
    这类文本会被 remark 整段当普通段落——界面上就是「表格渲染不出来」，
    看起来像前端 bug。用真实样本验证过：缺分隔行 / 缺 | 的表格，
    remark-parse + remark-gfm 的解析结果里根本没有 table 节点。

    第二条（URL 逐字复制）来自实测：工具结果里的链接是完整的
    `https://jobs.bytedance.com/experienced/position/<id>/detail`，但模型在
    正文里「凭记忆重打」时把 `/experienced/position/` 前后的斜杠打丢了，
    变成 `/experiencedposition.../detail`，点开就是 404。用户指出后模型重发，
    仍然错——因为每次都是重新手打，而不是复制。弱模型（flash 级）尤其明显。
    """
    return (
        "<markdown_format>\n"
        "输出 Markdown 时必须是**合法 GFM**，前端才能正确渲染：\n"
        "- 表格：表头一行、分隔行一行、每个数据行一行，单元格之间用 `|` 分隔，"
        "行与行之间必须换行。最小形态：\n"
        "  `| 列1 | 列2 |`\n"
        "  `| --- | --- |`\n"
        "  `| 值1 | 值2 |`\n"
        "  缺分隔行、把多行表格压成一行、或表头单元格不写 `|`，都会整段退化成普通段落。\n"
        "- 列表、引用、粗体同理：每条一行，不要把多条挤进同一行。\n"
        "</markdown_format>\n"
        "<url_fidelity>\n"
        "引用 URL 时必须**逐字复制**出现在工具结果里的原串，不要凭记忆重打。\n"
        "常见事故：把 `https://a.com/experienced/position/123/detail` 写成 "
        "`https://a.com/experiencedposition123/detail`（丢了路径里的 `/`），用户点开就是 404。\n"
        "输出链接前自查：协议 `://` 保留、路径里每个 `/` 都在、没有把相邻两段拼成一个词。\n"
        "如果记不清完整 URL，重新读一遍工具结果再写，不要猜。\n"
        "</url_fidelity>"
    )



def _ocr_available() -> bool:
    """OCR 工具是否注册（与 agent_factory 的判断保持一致）。

    只在工具真的存在时才注入优先级规则——否则会教模型去用一个不存在的工具。
    """
    try:
        from ethan.core.config import get_config

        return bool((get_config().tools.web_fetch.api_key or "").strip())
    except Exception:
        return False


# 写操作是低频长尾：fast 档只广播只读的 4 个，写工具要靠 find_tools 激活。
_MUBU_WRITE_TOOLS = ("mubu_create_doc", "mubu_append_node", "mubu_append_children",
                    "mubu_append_tree")


def _mubu_tools(registry, broadcast_tools=None) -> list[str]:
    """本次**真正会广播给模型**的 mubu 工具名。

    判据用实际广播的工具表，而不是完整 registry：registry 里躺着 14 个 mubu，
    fast 档却只广播 fast_base_tools 里的 4 个只读工具。若按 registry 判断，提示词
    会教模型去用 `mubu_create_doc` 这类本轮根本没广播的工具。

    也不现读 config/凭据：工具表按 (toolset, channel, mode) 缓存，凭据可能在服务
    运行期间变化，两边各自实时算会不同步。以广播表为准，提示词与工具永远一致。

    broadcast_tools 为 None 时（设置页预览等老调用方）退回 registry 全量。
    """
    try:
        source = registry.all() if broadcast_tools is None else broadcast_tools
        return sorted(t.name for t in source if t.name.startswith("mubu_"))
    except Exception:
        return []


def _mindmap_protocol(tools: list[str]) -> str:
    """「思维导图 / 大纲」默认落到幕布（只在幕布工具真的广播时注入）。

    为什么写进 system prompt：模型不知道用户的「思维导图」指的是哪个产品——
    没有这条规则时它会去 grep 本地文件、找 markdown、甚至现画一张图。
    用户要的是「一说到思维导图就默认用幕布」，所以把默认指向写死。

    读写和导出三段都按本轮实际广播的工具写：fast 档没有写工具也没有导出工具，就明说先用
    find_tools 激活，而不是让模型去调一个不在上下文里的工具（#579 踩过这个坑）。
    """
    if not tools:
        return ""
    writable = [t for t in tools if t in _MUBU_WRITE_TOOLS]
    if writable:
        how_write = (
            "写用 " + " / ".join(f"`{t}`" for t in writable) + "；"
            "幕布文档天然就是大纲结构：写「思维导图」= 用父子节点组织内容。"
            + ("有层级时**一次**用 `mubu_append_tree` 写整棵树；`mubu_append_children` "
               "建的子节点只会平级。\n"
               if "mubu_append_tree" in writable else "\n")
        )
    else:
        how_write = (
            "写操作（新建文档、往某个节点下挂子节点）本轮不在上下文里，"
            "先调 `find_tools` 激活 `mubu_create_doc` / `mubu_append_tree` 再写；"
            "幕布文档天然就是大纲结构：写「思维导图」= 用父子节点组织内容。\n"
        )
    # 导出工具同理：fast 档不广播 mubu_export，就别点名让模型去调一个不在上下文里的工具。
    if "mubu_export" in tools:
        how_file = "能导出的只有 `mubu_export` 的文件（markdown/pdf/docx/doc/html）"
    else:
        how_file = (
            "文件导出（markdown/pdf/docx/doc/html）本轮不在上下文里，要的话先调 `find_tools` 激活 `mubu_export`"
        )
    # 「今日速记」同理：fast 档只广播只读的 mubu_read_daily_note，别让它去调没广播的写工具。
    if "mubu_daily_note" in tools:
        how_daily = (
            "用户说「记一下今天」「今天的速记」这类话时，指的是幕布的**今日速记**（按年一篇大笔记，"
            "每天一个日期节点）：要写就**直接**调 `mubu_daily_note`（幂等，当天节点已存在时不会动它，"
            "不用先读一遍探路），再用 `mubu_append_tree` 往里写内容（有层级也一次写完）；"
            "**不要**自己新建一篇文档来代替。\n"
        )
    elif "mubu_read_daily_note" in tools:
        how_daily = (
            "用户说「今天的速记」「今天记了啥」时指幕布的**今日速记**，用 `mubu_read_daily_note` 读；"
            "本轮没有建节点的写工具，需要写时先调 `find_tools` 激活 `mubu_daily_note`。\n"
        )
    else:
        how_daily = (
            "幕布的「今日速记」工具本轮不在上下文里，用户提到速记时先调 `find_tools` 激活 "
            "`mubu_daily_notes` / `mubu_read_daily_note` / `mubu_daily_note`。\n"
        )
    return (
        "<mindmap_protocol>\n"
        "**思维导图 / 大纲 / 幕布的默认归属（必须遵守）**：\n"
        "1. 用户提到「思维导图」「导图」「大纲」「幕布」时，**默认指他的幕布账号**——"
        "直接用 `mubu_*` 工具（`mubu_search_docs` 找、`mubu_get_doc` 读）。\n"
        f"2. {how_write}"
        "3. **不要**去 grep 本地文件、翻知识库或用 shell 满盘找同名内容来代替幕布。\n"
        "4. 只有用户明确说了别的工具（如 XMind、本地 md 文件）才不用幕布。\n"
        "5. 幕布**没有图片导出能力**（服务端不提供图片导出）："
        "用户要脑图/导图图片时如实说明导不了，**不要**用 `browser_*` 去开幕布网页再截图，"
        f"也**不要**自己画图交差；{how_file}。\n"
        f"6. {how_daily}"
        "</mindmap_protocol>"
    )


def _image_priority_protocol() -> str:
    """图片处理的优先级约定（只在 OCR 工具可用时注入）。

    为什么写进 system prompt 而不是只靠工具描述：模型选工具主要看描述，但**默认
    倾向**是「有专门工具就用专门工具」。如果不显式规定顺序，它会对每张图都调 OCR——
    又慢又费钱，而模型自己读图是免费的、还能结合上下文理解。

    这条规则的收益是可量化的：图片 → OCR 按请求计费（5 元/千次）+ 多一次网络往返；
    图片 → 模型直读 0 成本。
    """
    return (
        "<image_protocol>\n"
        "**处理图片的优先级（必须遵守）**：\n"
        "1. **单张/少量图片，且你需要看懂内容** → **直接把图片交给模型**"
        "（你自己就能读图，免费、能结合上下文）。不要调 OCR。\n"
        "2. 只有以下情况才用 `ocr_extract_text`：\n"
        "   · PDF / Word / PPT 等**文档**（你无法把文档当图片读）\n"
        "   · 扫描件、密集排版文字（OCR 比逐字辨认更稳）\n"
        "   · 需要按页保留版面结构\n"
        "3. OCR **按请求计费**且会把用户文件上传到云端（会请求授权）。"
        "能不用就不用。\n"
        "</image_protocol>"
    )

def build_schedule_context(workspace: str) -> str:
    """读取 APScheduler SQLite 数据库，返回当前活跃定时任务摘要（不需要启动 scheduler）。"""
    import datetime as dt
    import sqlite3

    db_path = Path(workspace) / "scheduler.db"
    if not db_path.exists():
        return ""
    try:
        con = sqlite3.connect(str(db_path))
        rows = con.execute("SELECT id, next_run_time, job_state FROM apscheduler_jobs").fetchall()
        con.close()
        if not rows:
            return ""
        lines = []
        for job_id, next_run_ts, job_state_blob in rows:
            next_run = "paused"
            if next_run_ts:
                try:
                    from ethan.core.timezone import get_local_timezone

                    next_run = dt.datetime.fromtimestamp(next_run_ts, get_local_timezone()).strftime(
                        "%Y-%m-%d %H:%M"
                    )
                except Exception:
                    pass
            prompt = ""
            try:
                state = __import__("pickle").loads(job_state_blob)
                prompt = state.get("kwargs", {}).get("prompt", "")[:60]
            except Exception:
                pass
            line = f"- {job_id}: next={next_run}"
            if prompt:
                line += f', task="{prompt}"'
            lines.append(line)
        return "\n".join(lines)
    except Exception:
        return ""


def get_last_user_text(messages: list[Message]) -> str:
    for m in reversed(messages):
        if m.role == "user" and m.content:
            return m.content
    return ""


def get_persona_text(skill_names: tuple[str, ...], skills: SkillRegistry | None) -> str:
    """读取某个 persona 正文（去掉 YAML frontmatter）。"""
    if not skills:
        return ""
    candidates: list[Path] = []
    try:
        from ethan.core.paths import user_skills_dir

        base = user_skills_dir()
        for name in skill_names:
            candidates.append(base / name / "SKILL.md")
            candidates.append(base / f"{name}.md")
    except Exception:
        pass
    pkg = Path(__file__).resolve().parent.parent / "defaults" / "skills"
    for name in skill_names:
        candidates.append(pkg / name / "SKILL.md")
    for p in candidates:
        if p.exists():
            text = p.read_text(encoding="utf-8")
            if text.startswith("---"):
                seg = text.split("---", 2)
                if len(seg) >= 3:
                    text = seg[2]
            return text.strip()
    return ""


def build_persona_block(mode_key: str, skills: SkillRegistry | None) -> str | None:
    """当前 mode 若绑定了 persona，返回注入用的人格覆盖块；否则返回 None。"""
    from ethan.core.modes import resolve_mode

    mode = resolve_mode(mode_key)
    if not mode.persona_skills:
        return None
    persona = get_persona_text(mode.persona_skills, skills)
    if not persona:
        return None
    return (
        "<persona_override>\n"
        f"[CRITICAL — 当前处于「{mode.label}」模式。以下人格覆盖你的默认身份，"
        "请完全化身该人格，用其语气、温度和方式回应，严格遵守其中的说话方式要求。]\n\n"
        f"{persona}\n"
        "</persona_override>"
    )


def build_mode_identity_block(mode_key: str) -> str | None:
    """当前 mode 声明了 identity 时，返回身份覆盖块。"""
    from ethan.core.modes import resolve_mode

    mode = resolve_mode(mode_key)
    if not mode.identity:
        return None
    return (
        "<mode_identity>\n"
        f"[CRITICAL — 当前处于「{mode.label}」模式，以下身份覆盖默认身份与记忆里的日常人设]\n\n"
        f"{mode.identity}\n"
        "</mode_identity>"
    )


def build_mode_install_hint(mode_key: str, skills: SkillRegistry | None, messages: list[Message] | None = None) -> str | None:
    """当前 mode 依赖某 skill 但尚未安装时，返回「自动安装」指令；否则 None。"""
    from ethan.core.modes import resolve_mode

    mode = resolve_mode(mode_key)
    if not mode.requires_skill or not skills:
        return None
    if skills.get(mode.requires_skill) is not None:
        return None
    if messages is not None:
        user_turns = sum(1 for m in messages if m.role == "user")
        if user_turns > 2:
            return None
    src = mode.install_source or mode.requires_skill
    alias = mode.install_alias or mode.requires_skill
    return (
        "<mode_setup>\n"
        f"[CRITICAL] 用户已切换到「{mode.label}」模式，但依赖技能 `{mode.requires_skill}` 尚未安装。"
        "用户主动切到本模式即视为同意安装，请按以下步骤自动完成，不要再反问要不要装：\n"
        f"1. 先用一句话告知：正在为「{mode.label}」模式安装依赖技能，请稍候。\n"
        f'2. 立即调用 install_skill(source="{src}") 安装（无需重启，安装后下次对话即生效）。\n'
        f"3. 安装成功：简短告知已就绪，并继续回答用户当前的问题。\n"
        f"4. 安装失败（如网络/代理不通）：明确说明原因，并提示用户可在命令行手动运行 "
        f"`ethan skill add {alias}` 后重试。\n"
        "在技能装好前，不要假装已具备该模式的完整专业能力。\n"
        "</mode_setup>"
    )


def build_previous_run_summary(messages: list[Message]) -> str | None:
    """从历史消息中找到「上一轮 assistant 回复」，若有 tool_steps 则生成精简摘要。"""
    last_assistant: Message | None = None
    for m in reversed(messages):
        if m.role == "assistant":
            last_assistant = m
            break
    if last_assistant is None:
        return None
    steps = getattr(last_assistant, "tool_steps", None) or []
    if not steps:
        return None
    lines: list[str] = []
    for idx, step in enumerate(steps, start=1):
        tool = step.get("tool") or "unknown_tool"
        state = step.get("state") or "done"
        state_tag = "✓" if state == "done" else ("✗" if state == "error" else "…")
        parts = [f"{idx}. {state_tag} {tool}"]
        intent = (step.get("intent") or "").strip()
        if intent:
            parts.append(f"— {intent[:40]}")
        preview = (step.get("result_preview") or "").strip()
        if preview:
            preview = preview.replace("\n", " ")
            limit = 250 if (state == "error" or idx >= len(steps) - 1) else 100
            if len(preview) > limit:
                preview = preview[: limit - 1] + "…"
            parts.append(f" → {preview}")
        lines.append(" ".join(parts))
    if not lines:
        return None
    summary = "\n".join(lines)
    return (
        "<previous_run_summary>\n"
        f"[System note: 以下是同一会话中上一轮 AI 执行的 {len(steps)} 个工具步骤摘要，"
        "仅用于衔接上下文（不是本轮要做的事）。如果用户要求「继续」「修复刚才的问题」等，"
        "请结合这些信息理解上一轮做了什么、卡在哪里；正常提问则忽略即可。]\n\n"
        f"{summary}\n"
        "</previous_run_summary>"
    )


def build_system_prompt(
    *,
    messages: list[Message],
    fast: bool = False,
    fast_rule=None,
    system_files: dict[str, str],
    provider_model: str,
    skills: SkillRegistry | None,
    procedures: ProcedureStore,
    registry,
    channel: str,
    mode: str,
    is_owner: bool,
    runtime_context: str,
    last_matched_skills_out: list[str],
    broadcast_tools: list | None = None,
) -> str:
    """Build the system prompt. Returns the full prompt string.

    last_matched_skills_out is mutated in place (list cleared then populated).
    """
    config = get_config()
    workspace = config.defaults.workspace

    identity_content = system_files.get("identity", "You are a helpful assistant.")
    from ethan.core.timezone import get_local_timezone

    now = datetime.now(get_local_timezone()).strftime("%Y-%m-%d %H:%M:%S %A")

    last_matched_skills_out.clear()

    last_user_text_for_recall = get_last_user_text(messages)
    _memory_signal = None
    if last_user_text_for_recall:
        from ethan.memory.signals import detect_memory_signal

        _memory_signal = detect_memory_signal(last_user_text_for_recall)

    soul_content = system_files.get("soul", "")
    agent_content = system_files.get("agent", "")

    # ── 精简模式：system prompt 只保留基础原则（soul）+ 身份，不注入记忆/人格/技能/历史摘要 ──
    from ethan.core.modes import resolve_mode

    if resolve_mode(mode).minimal:
        parts = []
        if soul_content:
            parts.append(
                f"<soul>\n[CRITICAL — 以下基础原则必须严格遵守]\n\n{soul_content}\n</soul>"
            )
        parts.append(f"<identity>\n{identity_content}\n</identity>")
        parts.append(
            "<mode_note>\n"
            "当前处于「精简模式」：只挂载少量基础工具（文件读写/检索/shell/网页搜索与抓取/技能读取），"
            "不注入长期记忆，也不携带历史对话上下文。请基于当前这条消息（及引用的消息，如有）独立作答。"
            "</mode_note>"
        )
        parts.append(f"Current time: {now}")
        parts.append(
            f"Current model: {provider_model}（用户问起你用的什么模型/是谁驱动时，如实回答这个 model id）"
        )
        parts.append(f"Your workspace directory is {workspace}.")
        # 精简模式不产出 previous_run_summary —— 上一轮上下文不自动带上。
        return "\n\n".join(parts)

    if fast:
        parts = []
        if soul_content:
            parts.append(f"<soul>\n[CRITICAL — 以下准则必须严格遵守]\n\n{soul_content}\n</soul>")
        parts.append(f"<identity>\n{identity_content}\n</identity>")
        persona_block = build_persona_block(mode, skills)
        if persona_block:
            parts.append(persona_block)
        mode_identity = build_mode_identity_block(mode)
        if mode_identity:
            parts.append(mode_identity)
        if agent_content:
            parts.append(f"<agent_protocols>\n{agent_content}\n</agent_protocols>")
        parts.append(_TOOL_NOTES_POLICY)
        # ── 稳定层（分割点 Current time: 之前）：跨请求不变，可命中 prompt cache ──
        # documents_protocol / intent 说明 / memory_recall_hint / user_profile /
        # behavioral_guidelines 都是准静态（仅在用户或模型更新配置时才变），
        # 移入稳定层扩大缓存命中区；原在分割点之后导致每轮重新计费（P2）。
        parts.append(_documents_protocol())
        parts.append(_markdown_format_protocol())
        if _ocr_available():
            parts.append(_image_priority_protocol())
        _mindmap = _mindmap_protocol(_mubu_tools(registry, broadcast_tools))
        if _mindmap:
            parts.append(_mindmap)
        parts.append(_INTENT_SYSTEM_INSTRUCTION)
        if is_owner:
            parts.append(
                "<memory_recall_hint>\n"
                "你有 recall_memory(query) 工具可召回用户长期记忆。当用户消息涉及个人上下文/"
                "历史偏好/过往交互且你缺少相关信息时，在回答前调用它，传入改写后的自包含 query"
                "（用对话上下文消解代词/省略，如用户说「继续」时传入正在讨论的主题）。"
                "自包含问题（如天气、数学、通用知识）无需调用。每轮最多调一次。\n"
                "</memory_recall_hint>"
            )
        profile_content = system_files.get("user_profile", "")
        if profile_content:
            parts.append(f"<user_profile>\n{profile_content}\n</user_profile>")
        proc_ctx = procedures.build_context()
        if proc_ctx:
            parts.append(
                "<behavioral_guidelines>\n"
                "[System note: Rules learned from past corrections. Apply consistently.]\n\n"
                f"{proc_ctx}\n"
                "</behavioral_guidelines>"
            )
        # ── 动态层（分割点之后）：每轮/每次变化，不缓存 ──
        parts.append(f"Current time: {now}")
        parts.append(f"Your workspace directory is {workspace}.")
        parts.append(
            f"Current model: {provider_model}（用户问起你用的什么模型/是谁驱动时，如实回答这个 model id）"
        )
        parts.append(
            "[工具] 你当前只挂载了少量常用工具。如果要做的事现有工具做不到"
            "（写文件除外——file_write 已可用），先调 `find_tools` 激活进阶工具"
            "（知识库/定时任务/密钥/记忆写入/代码委派等），激活后直接调用。"
            "绝不要用 shell/terminal 跑 python 去硬凑这些能力。"
        )
        last_user = last_user_text_for_recall
        if skills and last_user:
            from ethan.core.modes import resolve_mode

            mode_key = resolve_mode(mode).key
            matched = skills.match(last_user, channel=channel, mode=mode_key)
            if fast_rule and fast_rule.skills:
                have = {s.name for s in matched}
                for sname in fast_rule.skills:
                    if sname not in have:
                        sk = skills.get(sname)
                        if sk:
                            matched.append(sk)
                            have.add(sname)
            from ethan.core.routing import evaluate_route

            decision = evaluate_route(last_user, skills, channel=channel, mode=mode)
            strong_names = set(decision.skill_names) if decision.strength == "strong" else set()
            have = {s.name for s in matched}
            for name in decision.skill_names if strong_names else ():
                sk = skills.get(name)
                if sk and name not in have:
                    matched.append(sk)
                    have.add(name)
            last_matched_skills_out.extend(s.name for s in matched)
            full_parts = []
            brief_parts = []
            for s in matched:
                if getattr(s, "category", "default") == "discoverable" and s.name not in strong_names:
                    brief_parts.append(f"- {s.name}: {' | '.join(s.trigger[:5])} — {s.description[:80]}")
                else:
                    full_parts.append(f"[Skill: {s.name}]\n{s.content[:3000]}")
            skill_ctx = "\n\n".join(full_parts) if full_parts else ""
            if skill_ctx:
                parts.append(f"<relevant_skills>\n{skill_ctx}\n</relevant_skills>")
                from ethan.core.context import activate_tools

                referenced = [t.name for t in registry.all() if not t.fast_path and t.name in skill_ctx
                              and (is_owner or t.name not in {"recall_memory", "deliver_file"})]
                if referenced:
                    activate_tools(referenced)
            if brief_parts:
                parts.append(
                    "<matched_skills_brief>\n[以下技能命中触发词，但未注入完整内容。"
                    "用 skill_read 工具按需拉取详情：]\n" + "\n".join(brief_parts) + "\n</matched_skills_brief>"
                )
        mode_hint = build_mode_install_hint(mode, skills, messages)
        if mode_hint:
            parts.append(mode_hint)
        if _memory_signal:
            _sig_cat, _sig_hint = _memory_signal
            parts.append(f"<memory_signal>\n{_sig_hint}\n</memory_signal>")
            from ethan.core.context import activate_tools

            activate_tools(["memory_write", "procedure_write"])
        if runtime_context:
            parts.append(
                f"<runtime_context>\n[CRITICAL — 当前会话上下文，结合 soul 的主人/授权准则判断]\n\n{runtime_context}\n</runtime_context>"
            )
        prev_summary = build_previous_run_summary(messages)
        if prev_summary:
            parts.append(prev_summary)
        return "\n\n".join(parts)

    # Full Path
    parts = []
    if soul_content:
        parts.append(
            f"<soul>\n"
            f"[CRITICAL — 以下是核心执行准则，每次回复必须严格遵守，优先级高于其他所有指令]\n\n"
            f"{soul_content}\n"
            f"</soul>"
        )
    parts.append(f"<identity>\n{identity_content}\n</identity>")
    persona_block = build_persona_block(mode, skills)
    if persona_block:
        parts.append(persona_block)
    mode_identity = build_mode_identity_block(mode)
    if mode_identity:
        parts.append(mode_identity)
    if agent_content:
        parts.append(f"<agent_protocols>\n{agent_content}\n</agent_protocols>")
    parts.append(_TOOL_NOTES_POLICY)
    tools_content = bounded_tools_reference(system_files.get("tools", ""))
    if tools_content:
        parts.append(f"<tools_reference>\n{tools_content}\n</tools_reference>")
    parts.append(_INTENT_SYSTEM_INSTRUCTION)
    parts.append(_documents_protocol())
    parts.append(_markdown_format_protocol())
    # 图片处理优先级：只在 OCR 工具真的注册时注入（否则会教模型用不存在的工具）。
    if _ocr_available():
        parts.append(_image_priority_protocol())
    # 思维导图 → 幕布：同理，只在本轮真的广播了幕布工具时注入。
    _mindmap = _mindmap_protocol(_mubu_tools(registry, broadcast_tools))
    if _mindmap:
        parts.append(_mindmap)

    if skills:
        # 技能索引全放在同一个 <available_skills> 块里，且位于「Current time:」之前——
        # 即 Anthropic prompt cache 的稳定层。历史上这里和动态层各拼了一个同名块，
        # 内容重叠、标签重复，还让 discoverable 触发词表每轮重新计费。合并后信息不丢：
        #   - default 类：高频技能（fast_path 或历史命中）给描述，冷门技能只列名字
        #   - discoverable 类：给触发词，命中时用 skill_read 拉全文
        # 160+ 个技能全带描述时这一块要 12.5K 字符；分级后约 4K，其余靠 skill_list /
        # skill_read 现取（模型只需知道「有这个技能」，不需要默写描述）。
        hot_lines, cold_names = skills.build_index_block()
        discoverable = [s for s in skills.all() if getattr(s, "category", "default") == "discoverable"]
        if hot_lines or cold_names or discoverable:
            lines = [
                "[技能简表 — 完整清单、分类和描述请调 skill_list 工具，"
                "读某个技能全文用 skill_read(name=...)。不要直接念本块回答用户「你有哪些技能」]"
            ]
            lines.extend(hot_lines)
            if cold_names:
                lines.append(
                    f"[以下 {len(cold_names)} 个技能本轮未列描述，按需用 skill_list 查全貌或直接 skill_read：]"
                )
                lines.append("- " + " | ".join(cold_names))
            if discoverable:
                lines.append("[按需技能 — 命中触发词时用 skill_read 拉全文：]")
                with_trig = [s for s in discoverable if s.trigger]
                no_trig = [s for s in discoverable if not s.trigger]
                lines.extend(f"- {s.name}: {' | '.join(s.trigger[:5])}" for s in with_trig)
                if no_trig:
                    lines.append(
                        f"- （另有 {len(no_trig)} 个工具型技能无触发词，如 bytedance-*/lark-*，调 skill_list 查看完整清单）"
                    )
            parts.append("<available_skills>\n" + "\n".join(lines) + "\n</available_skills>")

    # ── 稳定层（分割点 Current time: 之前）：跨请求不变，可命中 prompt cache ──
    # memory_recall_hint / user_profile / behavioral_guidelines 都是准静态
    # （仅在用户或模型更新配置时才变），移入稳定层扩大缓存命中区；
    # 原在分割点之后导致每轮重新计费（P2）。
    if is_owner:
        parts.append(
            "<memory_recall_hint>\n"
            "你有 recall_memory(query) 工具可召回用户长期记忆。当用户消息涉及个人上下文/"
            "历史偏好/过往交互且你缺少相关信息时，在回答前调用它，传入改写后的自包含 query"
            "（用对话上下文消解代词/省略，如用户说「继续」时传入正在讨论的主题）。"
            "自包含问题（如天气、数学、通用知识）无需调用。可与其它工具并行调用。每轮最多调一次。\n"
            "</memory_recall_hint>"
        )

    profile_content = system_files.get("user_profile", "")
    _profile_text = "\n".join(
        line for line in profile_content.splitlines() if line.strip() and not line.strip().startswith("#")
    )
    if _profile_text:
        parts.append(
            f"<user_profile>\n[User profile — personalize responses]\n\n{profile_content}\n</user_profile>"
        )

    proc_ctx = procedures.build_context()
    if proc_ctx:
        parts.append(
            "<behavioral_guidelines>\n"
            "[System note: Rules learned from past corrections. Apply consistently.]\n\n"
            f"{proc_ctx}\n"
            "</behavioral_guidelines>"
        )

    # ── 动态层（分割点之后）：每轮/每次变化，不缓存 ──
    parts.append(f"Current time: {now}")
    parts.append(
        f"Current model: {provider_model}（用户问起你用的什么模型/是谁驱动时，如实回答这个 model id）"
    )
    parts.append(f"Your workspace directory is {workspace}. System configurations and memories reside here.")

    # 工具经验按需注入：query 命中经验条目关键词才带对应踩坑记录（见 ethan.core.experience）。
    # 放动态层不破坏 prompt cache 稳定层；纯聊天不命中，零注入。
    if last_user_text_for_recall:
        from ethan.core.experience import recall_experience

        exp_block = recall_experience(last_user_text_for_recall)
        if exp_block:
            parts.append(
                "<experience_recall>\n"
                "[历史踩坑经验，与当前任务可能相关。其中记录的坑/正确用法优先于你的默认假设]\n\n"
                f"{exp_block}\n"
                "</experience_recall>"
            )

    last_user = last_user_text_for_recall
    if skills and last_user:
        from ethan.core.modes import resolve_mode

        mode_key = resolve_mode(mode).key
        matched = skills.match(last_user, channel=channel, mode=mode_key)
        from ethan.core.routing import evaluate_route

        decision = evaluate_route(last_user, skills, channel=channel, mode=mode)
        skill_ctx = skills.build_context(last_user, channel=channel, mode=mode_key)
        if decision.strength == "strong":
            have = {s.name for s in matched}
            for name in decision.skill_names:
                sk = skills.get(name)
                if not sk:
                    continue
                if name not in have:
                    matched.append(sk)
                    have.add(name)
                if f"[Skill: {name}]" not in skill_ctx:
                    skill_ctx += f"\n\n[Skill: {name}]\n{sk.content[:3000]}"
        last_matched_skills_out.extend(s.name for s in matched)
        if skill_ctx:
            parts.append(f"<relevant_skills>\n{skill_ctx}\n</relevant_skills>")

    # 注意：discoverable 触发词表已并入上方稳定层的 <available_skills>，
    # 此处不再重复拼第二个同名块（曾导致标签重复 + 动态层每轮重新计费）。

    mode_hint = build_mode_install_hint(mode, skills, messages)
    if mode_hint:
        parts.append(mode_hint)

    if _memory_signal:
        _sig_cat, _sig_hint = _memory_signal
        parts.append(f"<memory_signal>\n{_sig_hint}\n</memory_signal>")

    if runtime_context:
        parts.append(
            f"<runtime_context>\n[CRITICAL — 当前会话上下文，结合 soul 的主人/授权准则判断]\n\n{runtime_context}\n</runtime_context>"
        )

    prev_summary = build_previous_run_summary(messages)
    if prev_summary:
        parts.append(prev_summary)

    return "\n\n".join(parts)
