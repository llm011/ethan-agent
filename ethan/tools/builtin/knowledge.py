"""知识库工具 — 让 agent 能查询和添加知识库内容。"""
import asyncio

from ethan.knowledge.base import KnowledgeBase
from ethan.tools.base import BaseTool


def _kb_for(user_id: str, scene: str = "") -> KnowledgeBase:
    from ethan.knowledge.registry import get_knowledge_backend
    return get_knowledge_backend(user_id, scene=scene)


_SCENE_DESC = (
    "Scene/scope for isolation. Free-form string — pick any name that matches your "
    "content taxonomy, e.g. 'work' (default, work/business queries), 'life' "
    "(personal/life content), 'docs', 'books', 'legal', 'projects', 'recipes', etc. "
    "Use empty string '' only when explicitly searching across ALL scenes. "
    "Different scenes are fully isolated by directory — wrong scene = no results. "
    "When unsure, use 'work' for professional tasks or 'life' for personal ones; "
    "for domain-specific content you are free to invent a new scene name on the fly."
)

_FRONTMATTER_DESC = (
    "Extra front matter fields to attach (Obsidian backend only). "
    "Pass as a JSON object, e.g. {\"source\": \"https://example.com/article\"}. "
    "Use to attach source URL / author / etc. when saving a note derived from a web page or external doc. "
    "Fixed fields (title/type/tags/created/updated) are auto-managed by the backend — do not include them here. "
    "Filesystem backend ignores this field."
)


class KnowledgeSearchTool(BaseTool):
    fast_path = True  # 常驻：本地个人知识库是高频核心能力，fast 档也要直接可见，
                      # 否则模型看不到它、会被 getnote 等「知识库」字样的 skill 抢走
    no_compress = True  # refs must survive verbatim
    name = "knowledge_search"
    description = "搜索本地个人知识库（knowledge base）。**优先级高于 web_search**：用户问任何业务/项目/团队/文档相关问题时，必须先调本工具搜知识库，只有知识库无结果或确认无相关条目时才 fallback 到 web_search。scene 必传：自由字符串，常用值 'work'（工作/业务）、'life'（生活/个人），也可以按分类自定义（如 'docs'/'books'/'legal'）；留空仅用于跨场景搜索；scene 选错会搜不到。注意：这是 ethan 内置的本地知识库，不是 Get笔记等外部笔记服务。"
    parameters = {
        "type": "object",
        "properties": {
            "query": {"type": "string", "description": "Concise project keywords or a focused question. Split cross-document questions into multiple searches."},
            "limit": {"type": "integer", "description": "Max results (default 3)", "default": 3},
            "before": {"type": "string", "description": "Optional latest date YYYY-MM-DD"},
            "after": {"type": "string", "description": "Optional earliest date YYYY-MM-DD"},
            "source_type": {"type": "string", "description": "Optional source category; leave empty unless known"},
            "scene": {"type": "string", "description": _SCENE_DESC, "default": ""},
        },
        "required": ["query"],
    }

    def __init__(self, user_id: str = ""):
        self._user_id = user_id

    async def run(self, query: str, limit: int = 3, scene: str = "", before: str = "",
                  after: str = "", source_type: str = "") -> str:
        kb = _kb_for(self._user_id, scene)
        index_status = None
        try:
            from ethan.knowledge.local import LocalIndexMixin

            if isinstance(kb, LocalIndexMixin):
                def search_local():
                    return kb.search_with_status(query, limit=max(1, min(limit, 10)),
                                                 mode="keyword", before=before, after=after,
                                                 source_type=source_type)

                results, index_status = await asyncio.to_thread(search_local)
            else:
                results = await kb.hybrid_search(query, limit=max(1, min(limit, 10)),
                                                 before=before, after=after, source_type=source_type)
        except ValueError as exc:
            return f"知识库检索参数错误：{exc}"
        notice = ""
        if index_status and index_status["state"] != "ready":
            notice = ("知识索引同步失败，结果可能不是最新，请稍后重试。" if index_status["state"] == "failed" else
                      "知识索引正在后台同步，以下为已提交快照；新资料可能尚未进入结果，请稍后重试。")
        if not results:
            return notice or f"No results found in knowledge base for: {query}"
        lines = [notice] if notice else []
        for item in results:
            lines.append(
                f"## {item.title}\n{item.content[:1800]}\n[source: {item.source}]\n[ref: {item.ref or item.source}]"
            )
        lines.append(
            f'\n---\n以上为命中证据，不是完整结论。证据不足时调用 knowledge_read(source=ref, '
            f'query=当前子问题, scene="{scene}") 读取相关段落；必要时 full=true 并用 offset 分页。'
            "跨文档问题分别查证；区分计划、开发完成、验证通过与实际上线。无证据不要猜测。"
        )
        return "\n\n".join(lines)


class KnowledgeAddTool(BaseTool):
    fast_path = True  # 常驻：与 knowledge_search 成对，「存到知识库」是高频意图
    side_effect = True
    name = "knowledge_add"
    description = "保存笔记/资料到本地个人知识库（knowledge base）。用户说「存到知识库/记到知识库」时用它。注意：这是 ethan 内置的本地知识库，不是 Get笔记等外部笔记服务；只有用户明确点名某个外部笔记服务时才走对应 skill。"
    parameters = {
        "type": "object",
        "properties": {
            "title": {"type": "string", "description": "Title of the note"},
            "content": {"type": "string", "description": "Markdown content to save"},
            "tags": {"type": "array", "items": {"type": "string"}, "description": "Optional tags"},
            "scene": {"type": "string", "description": _SCENE_DESC, "default": ""},
            "frontmatter": {"type": "object", "description": _FRONTMATTER_DESC},
        },
        "required": ["title", "content"],
    }

    def __init__(self, user_id: str = ""):
        self._user_id = user_id

    async def run(self, title: str, content: str, tags: list[str] | None = None,
                  scene: str = "", frontmatter: dict | None = None) -> str:
        def save():
            return _kb_for(self._user_id, scene).add(
                title, content, tags=tags, frontmatter=frontmatter
            )

        path = await asyncio.to_thread(save)
        return f"Saved to knowledge base: {path}"


class KnowledgeReadTool(BaseTool):
    fast_path = True  # 与 search 成对：search 找到条目后常要读全文，fast 档也得直接可见
    no_compress = True
    name = "knowledge_read"
    description = (
        "读取知识库文档证据。默认按 query 选相关段落，最多6000字符；"
        "source可用knowledge_search返回的稳定ref或路径。证据不足才full=true读取原文，"
        "仍受max_chars限制，长文用offset分页。不要把计划当成完成状态。"
    )
    parameters = {
        "type": "object",
        "properties": {
            "source": {"type": "string", "description": "条目的 source（knowledge_search 返回的文件路径）"},
            "query": {"type": "string", "description": "Focused question to select evidence"},
            "max_chars": {"type": "integer", "default": 6000, "minimum": 100, "maximum": 20000},
            "full": {"type": "boolean", "default": False, "description": "Read raw original text, bounded and paged"},
            "offset": {"type": "integer", "default": 0, "minimum": 0},
            "scene": {"type": "string", "description": _SCENE_DESC, "default": ""},
        },
        "required": ["source"],
    }

    def __init__(self, user_id: str = ""):
        self._user_id = user_id

    async def run(self, source: str, scene: str = "", query: str = "", max_chars: int = 6000,
                  full: bool = False, offset: int = 0) -> str:
        def read():
            return _kb_for(self._user_id, scene).read(
                source, query=query, max_chars=max(100, min(max_chars, 20000)),
                full=full, offset=max(0, offset)
            )

        try:
            item = await asyncio.to_thread(read)
        except ValueError as exc:
            return f"引用无效或有歧义，请重新搜索：{exc}"
        if item is None:
            return f"知识库中找不到该条目：{source}"
        tag_line = f"\ntags: {', '.join(item.tags)}" if item.tags else ""
        text = item.content
        budget = max(100, min(max_chars, 20000))
        if full:
            text = text[max(0, offset):max(0, offset) + budget]
        more = item.truncated or (full and max(0, offset) + budget < len(item.content))
        suffix = "\n[内容未完：可扩大读取范围或使用 full=true + offset 分页]" if more else ""
        return f"# {item.title}{tag_line}\n[source: {item.source}]\n[ref: {item.ref or item.source}]\n\n{text}{suffix}"


class KnowledgeEditTool(BaseTool):
    fast_path = True  # 与 add/search 成对：「补充/修改知识库某条」是高频意图
    side_effect = True
    name = "knowledge_edit"
    description = (
        "编辑本地个人知识库中已有的一条（追加或整篇替换），而不是新建。"
        "用户说「在那条笔记/知识里再加一点、补充、改一下」时用它，避免每次都新建文档。\n"
        "- mode=append（默认）：把 content 追加到原正文末尾，保留原标题/标签。适合「再记一条」。\n"
        "- mode=replace：整篇替换正文（title/tags 不传则沿用原值）。适合修订；可同时传 frontmatter 更新自定义 front matter。\n"
        "source 用 knowledge_search 的结果路径；不确定原文时先 knowledge_read 看全文再改。"
    )
    parameters = {
        "type": "object",
        "properties": {
            "source": {"type": "string", "description": "要编辑条目的 source（文件路径）"},
            "content": {"type": "string", "description": "追加或替换的 Markdown 内容"},
            "mode": {"type": "string", "enum": ["append", "replace"], "description": "append 追加（默认）/ replace 整篇替换", "default": "append"},
            "title": {"type": "string", "description": "仅 replace 时可选：新标题，不传沿用原标题"},
            "tags": {"type": "array", "items": {"type": "string"}, "description": "仅 replace 时可选：新标签，不传沿用原标签"},
            "scene": {"type": "string", "description": _SCENE_DESC, "default": ""},
            "frontmatter": {"type": "object", "description": _FRONTMATTER_DESC + " Only effective in replace mode."},
        },
        "required": ["source", "content"],
    }

    def __init__(self, user_id: str = ""):
        self._user_id = user_id

    async def run(self, source: str, content: str, mode: str = "append",
                  title: str | None = None, tags: list[str] | None = None,
                  scene: str = "", frontmatter: dict | None = None) -> str:
        def edit():
            kb = _kb_for(self._user_id, scene)
            item = kb.get(source)
            if item is None:
                return f"知识库中找不到该条目：{source}"
            if mode == "replace":
                kb.update(item.source, title or item.title, content,
                          tags=tags if tags is not None else item.tags,
                          frontmatter=frontmatter)
                return f"已替换知识库条目正文：{item.source}"
            kb.append(item.source, content)
            return f"已追加到知识库条目：{item.source}"

        return await asyncio.to_thread(edit)


class KnowledgeImportHistoryTool(BaseTool):
    fast_path = False  # low-frequency bulk write; available in full mode
    side_effect = True  # writes notes into the knowledge base
    cacheable = False
    no_compress = True  # returns session ids / note paths the model may reuse
    name = "knowledge_import_history"
    description = (
        "把历史对话（sessions.db）导入知识库，按 conversations/<来源>/ 存成 Markdown 笔记。"
        "先用 preview=true 查看候选会话（标题/消息数/是否已导入），再用 session_ids 多选或按"
        " start/end/source/mode 筛选导入。重复导入自动跳过未变化的会话；已导入但已更新的"
        "会话默认跳过，overwrite=true 时覆盖。单次最多 200 条，单条对话最多导入约 2 万字符。"
    )
    parameters = {
        "type": "object",
        "properties": {
            "preview": {"type": "boolean", "default": False, "description": "Only list candidates, do not write"},
            "session_ids": {"type": "array", "items": {"type": "string"}, "description": "Specific session ids to import"},
            "start": {"type": "string", "description": "Start date/time, e.g. 2026-01-01"},
            "end": {"type": "string", "description": "End date/time (inclusive for date-only), e.g. 2026-01-31"},
            "source": {"type": "string", "description": "Filter by session source (web/lark/cli/desktop/...)"},
            "mode": {"type": "string", "description": "Filter by conversation mode"},
            "limit": {"type": "integer", "default": 20, "description": "Max sessions per run (1-200)"},
            "overwrite": {"type": "boolean", "default": False, "description": "Overwrite already-imported sessions that changed"},
            "scene": {"type": "string", "description": _SCENE_DESC, "default": ""},
        },
    }

    def __init__(self, user_id: str = ""):
        self._user_id = user_id

    async def run(self, preview: bool = False, session_ids: list[str] | None = None,
                  start: str = "", end: str = "", source: str = "", mode: str = "",
                  limit: int = 20, overwrite: bool = False, scene: str = "") -> str:
        from ethan.knowledge.history_import import (
            clamp_limit,
            import_sessions,
            preview_sessions,
        )
        from ethan.memory.session import get_session_store

        try:
            store = await get_session_store()
            kb = _kb_for(self._user_id, scene)
            if preview:
                result = await preview_sessions(
                    store, kb, session_ids=session_ids, start=start, end=end,
                    source=source, mode=mode or None, limit=clamp_limit(limit),
                )
            else:
                result = await import_sessions(
                    store, kb, session_ids=session_ids, start=start, end=end,
                    source=source, mode=mode or None,
                    limit=clamp_limit(limit), overwrite=overwrite,
                )
        except ValueError as exc:
            return f"导入参数错误：{exc}"
        except Exception as exc:  # noqa: BLE001
            return f"历史对话导入失败：{str(exc)[:300]}"

        if preview:
            sessions = result.get("sessions") or []
            if not sessions:
                return "没有匹配的历史会话。"
            labels = {"new": "未导入", "changed": "有更新", "unchanged": "已导入", "empty": "空会话"}
            from ethan.knowledge.history_import import _format_time

            lines = [f"匹配 {len(sessions)} 条会话（单次上限 {result.get('limit')}）："]
            for row in sessions:
                when = _format_time(row["created_at"]) if row.get("created_at") else ""
                lines.append(
                    f"- [{labels.get(row['status'], row['status'])}] {row['session_id']} | "
                    f"{row['title']} | {row['source']} | 消息数 {row['message_count']} | {when}"
                )
            lines.append("用 session_ids 指定要导入的会话，或用上述筛选项直接导入。")
            return "\n".join(lines)

        imported = result.get("imported") or []
        updated = result.get("updated") or []
        skipped = result.get("skipped") or []
        errors = result.get("errors") or []
        lines = [f"已导入 {len(imported)} 条、更新 {len(updated)} 条、跳过 {len(skipped)} 条、失败 {len(errors)} 条。"]
        for row in imported + updated:
            lines.append(f"- {row.get('title')} → {row.get('source_path')}")
        for row in errors:
            lines.append(f"- 失败: {row.get('session_id')} {row.get('error')}")
        return "\n".join(lines)
