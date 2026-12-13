"""幕布（mubu.com）内建工具 —— 走内部 API，普通会员即可用。

与「幕布官方 MCP」（需领航员会员，走 OAuth）是两条并存的路：
- 官方 MCP：`ethan/tools/mcp_client.py` 的 mubu server，工具名同样带 `mubu_` 前缀，
  但需要 Max 会员；
- 本模块：内部 API + 手机号密码登录，普通会员可用，工具名用 `mubu_` 前缀但走内建注册。

两者不同时注册（配置里二选一），避免工具名撞车。

工具输出里含 doc_id / folder_id 等需要模型回填的标识符，故一律 no_compress=True；
文档内容可能很长，由调用方决定是否进一步摘要。
"""
from __future__ import annotations

import asyncio
import json
from datetime import date as _date
from datetime import datetime
from typing import Any

from ethan.tools.base import BaseTool
from ethan.tools.builtin import mubu_api as api
from ethan.tools.builtin.mubu_tree import MUBU_TREE_TOOLS


def _err(e: Exception) -> str:
    return f"✗ {e}"


async def _call(fn, *args, **kwargs):
    """接口层是同步 urllib（会阻塞），包一层 to_thread 避免堵住事件循环。

    一次 read-modify-write（append_node / append_children）会连发两次请求，
    慢网络下不放到线程里会让整个服务跟着卡。
    """
    return await asyncio.to_thread(fn, *args, **kwargs)


def _fmt_ts(value: Any) -> str:
    """毫秒时间戳 → YYYY-MM-DD；不是数字就原样返回。"""
    try:
        return datetime.fromtimestamp(int(value) / 1000).strftime("%Y-%m-%d")
    except (TypeError, ValueError, OSError):
        return str(value) if value else ""


def _parse_date(value: str) -> tuple[_date | None, str]:
    """'YYYY-MM-DD' → date；留空 → 今天。解析不了就返回 (None, 报错文案)。"""
    s = (value or "").strip()
    if not s:
        return datetime.now().date(), ""
    try:
        return datetime.strptime(s, "%Y-%m-%d").date(), ""
    except ValueError:
        return None, f"✗ 日期格式不对：{s!r}，要 YYYY-MM-DD。"


def _no_year_doc(year: int) -> str:
    """按年份找不到速记大笔记时的提示。

    别只说「去幕布里点一次」：笔记被改名（比如「2026」而不是「2026年」）时点多少次都不会
    新建，用户会卡住。先让它把现有的列出来传 id 才是稳的。
    """
    return (f"✗ 没找到名字正好是「{year}年」的速记笔记（按名字精确匹配）。\n"
            "  先用 mubu_daily_notes 列一下现有的速记笔记，把 doc_id 传进来；\n"
            f"  如果是 {year} 年还没建过，才需要先在幕布「今日速记」里点一次。")


def _fmt_items(items: list[dict[str, Any]], empty: str = "（空）") -> str:
    if not items:
        return empty
    lines = []
    for it in items:
        kind = "📁" if it.get("type") == "folder" else "📄"
        ts = _fmt_ts(it.get("updated_at"))
        extra = f"  ({ts})" if ts else ""
        lock = " 🔒" if it.get("encrypted") else ""
        lines.append(f"{kind} {it.get('name', '')}{lock}  id={it.get('id', '')}{extra}")
    return "\n".join(lines)


def _mask_phone(phone: str | None) -> str:
    """手机号脱敏：只留前 3 后 4，中间打星。

    模型和对话记录都不需要拿到明文手机号——用户认得出是哪个号就够了。
    非 11 位**纯 ASCII 数字**的号码（座机/海外号/异常值）一律整串打星，避免按固定位置
    切出明文。`isdigit()` 对全角数字也返回 True，而全角手机号正好也是 11 位，所以必须
    先 `isascii()`，否则 `１３８１２３４５６７８` 会漏出前 3 后 4。
    """
    s = (phone or "").strip()
    if not s:
        return "(未返回)"
    if len(s) != 11 or not (s.isascii() and s.isdigit()):
        return "*" * len(s)
    return f"{s[:3]}****{s[-4:]}"


class MubuWhoamiTool(BaseTool):
    """查看当前登录的幕布账号（顺带验证 token 有效性）。"""

    cacheable = False
    no_compress = True

    name = "mubu_whoami"
    description = "Show the currently logged-in Mubu account. Also verifies the stored token is still valid."
    parameters = {"type": "object", "properties": {}}

    async def run(self) -> str:
        try:
            info = await _call(api.whoami)
        except Exception as e:  # noqa: BLE001
            return _err(e)
        return (
            f"✓ 幕布账号\n"
            f"  用户: {info.get('name') or '(未知)'}\n"
            f"  id: {info.get('id') or '(未知)'}\n"
            f"  手机号: {_mask_phone(info.get('phone'))}"
        )


class MubuListDocsTool(BaseTool):
    """列目录 / 根目录。"""

    cacheable = False
    no_compress = True

    name = "mubu_list_docs"
    description = (
        "List documents and folders in a Mubu folder. "
        "Omit folder_id for the root folder. Returns ids for use with other mubu_* tools."
    )
    parameters = {
        "type": "object",
        "properties": {
            "folder_id": {"type": "string", "description": "Folder id; omit for root."},
        },
    }

    async def run(self, folder_id: str = "") -> str:
        try:
            items = await _call(api.list_docs, folder_id.strip())
        except Exception as e:  # noqa: BLE001
            return _err(e)
        return _fmt_items(items, "（这个目录是空的）")


class MubuSearchDocsTool(BaseTool):
    """按关键词搜索。"""

    cacheable = False
    no_compress = True

    name = "mubu_search_docs"
    description = "Search Mubu documents by keyword. Returns doc ids and names."
    parameters = {
        "type": "object",
        "properties": {"keyword": {"type": "string", "description": "Search keyword."}},
        "required": ["keyword"],
    }

    async def run(self, keyword: str) -> str:
        if not keyword.strip():
            return "✗ 关键词不能为空。"
        try:
            items = await _call(api.search_docs, keyword.strip())
        except Exception as e:  # noqa: BLE001
            return _err(e)
        return _fmt_items(items, f"（没搜到含「{keyword}」的文档）")


class MubuRecentDocsTool(BaseTool):
    """最近编辑的文档。"""

    cacheable = False
    no_compress = True

    name = "mubu_recent_docs"
    description = "List recently edited Mubu documents (most recently updated first)."
    parameters = {
        "type": "object",
        "properties": {
            "limit": {"type": "integer", "description": "How many documents to return, default 20."},
        },
    }

    async def run(self, limit: int = 20) -> str:
        try:
            items = await _call(api.recent_docs, max(1, min(limit, 200)))
        except Exception as e:  # noqa: BLE001
            return _err(e)
        return _fmt_items(items, "（没有最近编辑的文档）")


class MubuGetDocTool(BaseTool):
    """读一篇文档，默认返回 Markdown；raw=true 返回带节点 id 的原始节点树。"""

    cacheable = False
    no_compress = True

    name = "mubu_get_doc"
    description = (
        "Read a Mubu document by id. Default returns Markdown (headings + nested bullet lists). "
        "Set raw=true to get the original node tree JSON instead — it keeps every node id, "
        "done/task flags and the HTML text/note, which Markdown loses. "
        "Encrypted documents cannot be read."
    )
    parameters = {
        "type": "object",
        "properties": {
            "doc_id": {"type": "string", "description": "Document id."},
            "raw": {
                "type": "boolean",
                "description": (
                    "false (default) → Markdown for reading; "
                    "true → original node tree JSON (with node ids) for further editing."
                ),
            },
        },
        "required": ["doc_id"],
    }

    async def run(self, doc_id: str, raw: bool = False) -> str:
        try:
            doc = await _call(api.get_document, doc_id.strip())
        except Exception as e:  # noqa: BLE001
            return _err(e)
        if not raw:
            return doc["markdown"]
        return json.dumps(
            {
                "id": doc["id"],
                "name": doc["name"],
                "base_version": doc["base_version"],
                "nodes": doc["nodes"],
            },
            ensure_ascii=False,
        )


class MubuCreateDocTool(BaseTool):
    """新建文档。"""

    cacheable = False
    side_effect = True
    no_compress = True

    name = "mubu_create_doc"
    description = "Create a new Mubu document (optionally inside a folder)."
    parameters = {
        "type": "object",
        "properties": {
            "name": {"type": "string", "description": "Document title."},
            "folder_id": {"type": "string", "description": "Parent folder id; omit for root."},
            "content": {"type": "string", "description": "Initial body text (plain text)."},
        },
        "required": ["name"],
    }

    async def run(self, name: str, folder_id: str = "", content: str = "") -> str:
        try:
            data = await _call(api.api_post, "/v3/api/list/create_doc", {
                "folderId": folder_id.strip(), "name": name, "content": content,
            }) or {}
        except Exception as e:  # noqa: BLE001
            return _err(e)
        doc_id = data.get("id") or data.get("documentId") or ""
        return f"✓ 文档已创建\n  标题: {name}\n  doc_id: {doc_id or '(未返回)'}"


class MubuCreateFolderTool(BaseTool):
    """新建文件夹。"""

    cacheable = False
    side_effect = True
    no_compress = True

    name = "mubu_create_folder"
    description = "Create a new folder in Mubu."
    parameters = {
        "type": "object",
        "properties": {
            "name": {"type": "string", "description": "Folder name."},
            "folder_id": {"type": "string", "description": "Parent folder id; omit for root."},
        },
        "required": ["name"],
    }

    async def run(self, name: str, folder_id: str = "") -> str:
        try:
            data = await _call(api.api_post, "/v3/api/list/create_folder", {
                "folderId": folder_id.strip(), "name": name,
            }) or {}
        except Exception as e:  # noqa: BLE001
            return _err(e)
        return f"✓ 文件夹已创建\n  名称: {name}\n  folder_id: {data.get('id') or '(未返回)'}"


class MubuRenameTool(BaseTool):
    """重命名文档或文件夹。"""

    cacheable = False
    side_effect = True
    no_compress = True

    name = "mubu_rename"
    description = "Rename a Mubu document or folder."
    parameters = {
        "type": "object",
        "properties": {
            "id": {"type": "string", "description": "Document or folder id."},
            "name": {"type": "string", "description": "New name."},
            "kind": {
                "type": "string",
                "enum": ["doc", "folder"],
                "description": "Whether id refers to a document or a folder.",
            },
        },
        "required": ["id", "name", "kind"],
    }

    async def run(self, id: str, name: str, kind: str = "doc") -> str:
        try:
            if kind == "folder":
                await _call(api.api_post, "/v3/api/list/rename_folder",
                            {"id": id, "folderId": "", "name": name})
            else:
                await _call(api.api_post, "/v3/api/list/rename_doc",
                            {"documentId": id, "name": name})
        except Exception as e:  # noqa: BLE001
            return _err(e)
        return f"✓ 已重命名为「{name}」"


class MubuDeleteTool(BaseTool):
    """删除文档或文件夹（不可恢复）。"""

    cacheable = False
    side_effect = True
    no_compress = True

    name = "mubu_delete"
    description = (
        "Delete a Mubu document or folder. This cannot be undone — "
        "confirm with the user before calling."
    )
    parameters = {
        "type": "object",
        "properties": {
            "id": {"type": "string", "description": "Document or folder id."},
            "kind": {
                "type": "string",
                "enum": ["doc", "folder"],
                "description": "Whether id refers to a document or a folder.",
            },
        },
        "required": ["id", "kind"],
    }

    def consent_always(self, **kwargs) -> bool:
        return True

    async def run(self, id: str, kind: str = "doc") -> str:
        try:
            if kind == "folder":
                await _call(api.api_post, "/v3/api/list/delete_folder", {"id": id})
            else:
                await _call(api.api_post, "/v3/api/list/delete_doc", {"id": id})
        except Exception as e:  # noqa: BLE001
            return _err(e)
        return "✓ 已删除"


class MubuDeleteNodesTool(BaseTool):
    """删文档里的节点（连同子树），不可恢复。"""

    cacheable = False
    side_effect = True
    no_compress = True

    name = "mubu_delete_nodes"
    description = (
        "Delete outline nodes inside a Mubu document by node id (children of the "
        "deleted node are removed too). Node ids come from mubu_get_doc / "
        "mubu_read_daily_note / mubu_append_children output. This cannot be undone — "
        "confirm with the user before calling. Use mubu_delete for a whole document."
    )
    parameters = {
        "type": "object",
        "properties": {
            "doc_id": {"type": "string", "description": "Document id."},
            "node_ids": {
                "type": "array",
                "items": {"type": "string"},
                "description": "Node ids to delete, in one atomic change.",
            },
        },
        "required": ["doc_id", "node_ids"],
    }

    def consent_always(self, **kwargs) -> bool:
        return True

    async def run(self, doc_id: str, node_ids: list[str]) -> str:
        try:
            info = await _call(api.delete_nodes, doc_id.strip(), node_ids)
        except api.MubuApiError as e:
            if e.code == 5009 or "DUPLICATE_REQUEST" in str(e):
                # 版本被别处改了：重读再删一次即可，不需要人工介入
                return (f"✗ {e}\n  文档在别处被改过（版本冲突），重读并再试一次即可。")
            return _err(e)
        except Exception as e:  # noqa: BLE001
            return _err(e)
        head = f"✓ 已删除 {info['deleted']} 个节点（连同其子节点）"
        tail = ""
        if info["missing"]:
            tail += (f"\n  ⚠️ 这 {len(info['missing'])} 个 id 在文档里没找到，没删："
                     f"{', '.join(info['missing'])}")
        if info["duplicates"]:
            tail += f"\n  ⚠️ 有 {info['duplicates']} 个重复传入的 id，只删了一次。"
        return head + tail


class MubuIndentNodesTool(BaseTool):
    """把已有的节点缩进成某个父节点的子节点（只能放在末尾，不能挪到中间）。"""

    cacheable = False
    side_effect = True
    no_compress = True

    name = "mubu_indent_nodes"
    description = (
        "Move EXISTING outline nodes under a parent node so they become children of it "
        "(this is what Tab-indenting in the Mubu app does). Use this whenever the user "
        "wants existing lines nested, e.g. several flat lines that belong under one "
        "'上午'/'下午' heading. Mubu has no move API, so this recreates the nodes under the "
        "parent and deletes the originals: node ids change and they land at the END of the "
        "parent's children. Text and any existing children are preserved. This is only for "
        "nodes that ALREADY exist; when creating new nested content use mubu_append_tree."
    )
    parameters = {
        "type": "object",
        "properties": {
            "doc_id": {"type": "string", "description": "Document id."},
            "node_ids": {
                "type": "array",
                "items": {"type": "string"},
                "description": "Ids of the existing nodes to indent, in visual order.",
            },
            "parent_id": {
                "type": "string",
                "description": "Node id of the parent they should go under.",
            },
        },
        "required": ["doc_id", "node_ids", "parent_id"],
    }

    def consent_always(self, **kwargs) -> bool:
        return True

    async def run(self, doc_id: str, node_ids: list[str], parent_id: str) -> str:
        try:
            info = await _call(api.indent_nodes, doc_id.strip(), node_ids, parent_id.strip())
        except api.MubuApiError as e:
            if api._is_version_conflict(e):
                return (f"✗ {e}\n  文档在别处被改过（版本冲突），重读并再试一次即可。")
            return _err(e)
        except Exception as e:  # noqa: BLE001
            return _err(e)
        head = (f"✓ 已把 {info['moved']} 个节点缩进到父节点的子节点里"
                f"（节点 id 已变，位置在该父节点子列表末尾）")
        if info["missing"]:
            head += (f"\n  ⚠️ 这 {len(info['missing'])} 个 id 在文档里没找到："
                     f"{', '.join(info['missing'])}")
        if info["duplicates"]:
            head += f"\n  ⚠️ 有 {info['duplicates']} 个重复传入的 id，只处理了一次。"
        return head


class MubuAppendNodeTool(BaseTool):
    """往文档末尾追加一个顶层节点。"""

    cacheable = False
    side_effect = True
    no_compress = True

    name = "mubu_append_node"
    description = (
        "Append one top-level node to a Mubu document. "
        "Use this for adding notes/paragraphs; the node text is plain text."
    )
    parameters = {
        "type": "object",
        "properties": {
            "doc_id": {"type": "string", "description": "Document id."},
            "text": {"type": "string", "description": "Node text."},
            "note": {"type": "string", "description": "Optional note attached to the node."},
        },
        "required": ["doc_id", "text"],
    }

    async def run(self, doc_id: str, text: str, note: str = "") -> str:
        if not text.strip():
            return "✗ 节点内容不能为空。"
        try:
            version = await _call(api.append_node, doc_id.strip(), text, note)
        except Exception as e:  # noqa: BLE001
            return _err(e)
        return f"✓ 已追加节点（版本 {version}）"


class MubuAppendChildrenTool(BaseTool):
    """在某个节点下追加子节点。"""

    cacheable = False
    side_effect = True
    no_compress = True

    name = "mubu_append_children"
    description = (
        "Create NEW child nodes under a parent node. "
        "Give parent_id (preferred — searched at any depth, required for nested nodes such as "
        "a Daily Notes day node) or parent_text (exact text of a TOP-LEVEL node). "
        "If neither matches, a new top-level node with that title is created instead. "
        "Only use this for a FLAT list of children (one level, e.g. a handful of bullet "
        "points) or to append more items to an existing parent. If the content has any "
        "sub-levels (a heading with items under it, sections with lines, ...) use "
        "`mubu_append_tree` instead: many children created together are always siblings, "
        "so nesting them later needs mubu_indent_nodes (ids change). To re-nest nodes that "
        "already exist, use mubu_indent_nodes."
    )
    parameters = {
        "type": "object",
        "properties": {
            "doc_id": {"type": "string", "description": "Document id."},
            "parent_id": {
                "type": "string",
                "description": (
                    "Node id of the parent (preferred). Works at any depth. "
                    "Use this for Daily Notes day nodes, which are nested under a month node."
                ),
            },
            "parent_text": {
                "type": "string",
                "description": "Exact text of a top-level parent node; ignored when parent_id is given.",
            },
            "items": {
                "type": "array",
                "items": {"type": "string"},
                "description": "Child node texts to append.",
            },
        },
        "required": ["doc_id", "items"],
    }

    async def run(self, doc_id: str, items: list[str],
                  parent_text: str = "", parent_id: str = "") -> str:
        items = [i for i in items if i.strip()]
        if not items:
            return "✗ 子节点内容不能为空。"
        if not parent_id.strip() and not parent_text.strip():
            return "✗ parent_id 和 parent_text 至少给一个。"
        try:
            version = await _call(api.append_children, doc_id.strip(),
                                  parent_text, items, parent_id)
        except Exception as e:  # noqa: BLE001
            return _err(e)
        return f"✓ 已追加 {len(items)} 个子节点（版本 {version}）"


class MubuShareTool(BaseTool):
    """生成文档的对外分享链接。"""

    cacheable = False
    side_effect = True
    no_compress = True

    name = "mubu_share"
    description = (
        "Create a public share link for a Mubu document and return the URL. "
        "WARNING: anyone with the link can read the whole document — treat it as publishing. "
        "Mubu defaults to a 7-day expiry with saving disabled. "
        "Sharing is document-level only; to share just one node (and its subtree), "
        "use mubu_export with node_text instead."
    )
    parameters = {
        "type": "object",
        "properties": {
            "doc_id": {"type": "string", "description": "Document id."},
        },
        "required": ["doc_id"],
    }

    async def run(self, doc_id: str) -> str:
        try:
            info = await _call(api.create_share_link, doc_id.strip())
        except Exception as e:  # noqa: BLE001
            return _err(e)
        return (
            f"✓ 分享链接已生成（拿到链接的人都能看全文）\n"
            f"  url: {info['url']}\n"
            f"  有效期: {info['valid_days']} 天"
            f"  | 允许另存: {'是' if info['allow_save'] else '否'}"
        )


class MubuUnshareTool(BaseTool):
    """关闭分享链接。"""

    cacheable = False
    side_effect = True
    no_compress = True

    name = "mubu_unshare"
    description = "Revoke a Mubu document's public share link (idempotent if already closed)."
    parameters = {
        "type": "object",
        "properties": {
            "doc_id": {"type": "string", "description": "Document id."},
        },
        "required": ["doc_id"],
    }

    async def run(self, doc_id: str) -> str:
        try:
            await _call(api.close_share_link, doc_id.strip())
        except Exception as e:  # noqa: BLE001
            return _err(e)
        return f"✓ 分享链接已关闭（doc_id={doc_id.strip()}）"


async def _node_scope(doc_id: str, node_text: str) -> tuple[dict[str, Any], str, str, str]:
    """节点级导出共用的解析：拉一次文档 → 找节点 → 换 node_id。

    返回 (definition, title, node_id, 错误信息)。出错时 node_id 为空、错误信息非空。
    definition 直接往下传给 export_file，整条链路只拉一次文档。
    """
    try:
        definition, title = await _call(api.load_definition, doc_id)
    except Exception as e:  # noqa: BLE001
        return {}, "", "", _err(e)
    if not node_text.strip():
        return definition, title, "", ""
    node = api.find_node(definition.get("nodes") or [], node_text)
    if not node:
        return definition, title, "", (
            f"✗ 文档里没找到文本为「{node_text}」的节点。用 mubu_get_doc 看一下节点原文。"
        )
    node_id = node.get("id") or ""
    if not node_id:
        # 不能悄悄退化成「整篇」——用户要的是这个节点，拿到全文还以为成功了。
        return definition, title, "", (
            f"✗ 节点「{node_text}」没有 id，没法只导出它和子树；可以不带 node_text 导出整篇。"
        )
    return definition, title, node_id, ""


class MubuExportTool(BaseTool):
    """把文档（或某个节点及子树）导出成文件，返回下载地址。"""

    cacheable = False
    # 会在幕布服务端建一个导出任务（文件落到 document-image.imubu.com），算副作用。
    side_effect = True
    no_compress = True

    name = "mubu_export"
    description = (
        "Export a Mubu document to a file and return its download URL. "
        "Supported types: markdown, pdf, docx, doc, html (images are not supported "
        "server-side). "
        "Pass node_text to export only that node and its subtree; omit for the whole document."
    )
    parameters = {
        "type": "object",
        "properties": {
            "doc_id": {"type": "string", "description": "Document id."},
            "file_type": {
                "type": "string",
                "description": "One of: markdown, pdf (default), docx, doc, html.",
            },
            "node_text": {
                "type": "string",
                "description": (
                    "Exact text of a node. When given, only that node and its subtree "
                    "are exported. Omit to export the whole document."
                ),
            },
        },
        "required": ["doc_id"],
    }

    async def run(self, doc_id: str, file_type: str = "pdf", node_text: str = "") -> str:
        doc_id = doc_id.strip()
        definition, title, node_id, err = await _node_scope(doc_id, node_text)
        if err:
            return err
        try:
            info = await _call(api.export_file, doc_id, file_type, node_id, definition, title)
        except Exception as e:  # noqa: BLE001
            return _err(e)
        scope = f"节点「{node_text}」及子树" if node_id else "整篇文档"
        return f"✓ 已导出{scope}（{info['file_type']}）\n  下载: {info['url']}"


class MubuDailyNotesTool(BaseTool):
    """列「今日速记」文件夹下的大笔记（幕布按年开一篇）。"""

    cacheable = False
    no_compress = True

    name = "mubu_daily_notes"
    description = (
        "List the documents in Mubu's Daily Notes (今日速记) folder — one big note per year. "
        "Read-only: it never creates today's entry. Returns doc ids for mubu_daily_note / "
        "mubu_read_daily_note."
    )
    parameters = {"type": "object", "properties": {}}

    async def run(self) -> str:
        try:
            info = await _call(api.list_daily_notes)
        except Exception as e:  # noqa: BLE001
            return _err(e)
        if not info["docs"]:
            return "（今日速记文件夹里还没有笔记）"
        lines = [f"📁 今日速记  folder_id={info['folder_id']}"]
        for doc in info["docs"]:
            ts = _fmt_ts(doc.get("updated_at"))
            extra = f"  ({ts})" if ts else ""
            lines.append(f"📄 {doc['name']}  id={doc['id']}{extra}")
        return "\n".join(lines)


class MubuReadDailyNoteTool(BaseTool):
    """读某天的速记内容（Markdown）。"""

    cacheable = False
    no_compress = True

    name = "mubu_read_daily_note"
    description = (
        "Read one day's entry in Mubu Daily Notes (今日速记) as Markdown. "
        "date defaults to today (YYYY-MM-DD). doc_id defaults to that year's daily note. "
        "Read-only; says so when that day has no entry yet."
    )
    parameters = {
        "type": "object",
        "properties": {
            "date": {"type": "string", "description": "YYYY-MM-DD; omit for today."},
            "doc_id": {
                "type": "string",
                "description": "Daily note doc id; omit to pick that year's note automatically.",
            },
        },
    }

    async def run(self, date: str = "", doc_id: str = "") -> str:
        day, err = _parse_date(date)
        if err:
            return err
        try:
            target = doc_id.strip()
            if not target:
                doc = await _call(api.find_daily_doc, day.year)
                if not doc:
                    return _no_year_doc(day.year)
                target = doc["id"]
            info = await _call(api.read_daily_note, target, day)
        except Exception as e:  # noqa: BLE001
            return _err(e)
        if not info["exists"]:
            return f"（{info['date']} 还没有速记节点，doc_id={target}）"
        head = f"# {info['date']} 速记  node_id={info['node_id']}"
        if info.get("duplicates"):
            head += (f"\n⚠️ 同一天还有 {info['duplicates']} 个重复的日节点，"
                     "这里只读到了第一个，另一个的内容没显示。")
        return f"{head}\n\n{info['markdown']}"


class MubuDailyNoteTool(BaseTool):
    """确保某天的速记日节点存在（幂等，不会动已有内容）。"""

    cacheable = False
    side_effect = True
    no_compress = True

    name = "mubu_daily_note"
    description = (
        "Create a day's entry in Mubu Daily Notes (今日速记) if it does not exist yet, "
        "using the same structure Mubu itself creates (month node → day node). "
        "date defaults to today (YYYY-MM-DD); doc_id defaults to that year's daily note. "
        "Idempotent: an existing day node is left untouched, so it is safe to call before "
        "writing content afterwards with mubu_append_tree (or mubu_append_children "
        "for a flat list). "
        "children are optional template lines to put under the new day node."
    )
    parameters = {
        "type": "object",
        "properties": {
            "date": {"type": "string", "description": "YYYY-MM-DD; omit for today."},
            "doc_id": {
                "type": "string",
                "description": "Daily note doc id; omit to pick that year's note automatically.",
            },
            "children": {
                "type": "array",
                "items": {"type": "string"},
                "description": "Optional lines to create under the new day node (e.g. template items).",
            },
        },
    }

    async def run(self, date: str = "", doc_id: str = "", children: list[str] | None = None) -> str:
        day, err = _parse_date(date)
        if err:
            return err
        try:
            target = doc_id.strip()
            if not target:
                doc = await _call(api.find_daily_doc, day.year)
                if not doc:
                    return _no_year_doc(day.year)
                target = doc["id"]
            info = await _call(api.ensure_daily_note, target, day, children or [])
        except Exception as e:  # noqa: BLE001
            return _err(e)
        if not info["created"]:
            # 幂等：已存在就一行都不动。children 也就跟着丢了，必须明说，
            # 否则模型会以为模板行已经写进去、不再补写。
            dropped = [t for t in (children or []) if t.strip()]
            tail = ""
            if dropped:
                tail = (f"\n  ⚠️ 传入的 {len(dropped)} 行 children **没有写入**——"
                        "节点已存在就不动它，要写内容用 mubu_append_tree(parent_id=...)")
            return f"· {info['date']} 的速记节点已存在，没动它  node_id={info['node_id']}{tail}"
        return (f"✓ 已创建 {info['date']} 的速记节点\n"
                f"  doc_id: {target}\n"
                f"  node_id: {info['node_id']}")


MUBU_TOOLS: list[type[BaseTool]] = [
    MubuWhoamiTool,
    MubuListDocsTool,
    MubuSearchDocsTool,
    MubuRecentDocsTool,
    MubuGetDocTool,
    MubuCreateDocTool,
    MubuCreateFolderTool,
    MubuRenameTool,
    MubuDeleteTool,
    MubuDeleteNodesTool,
    MubuAppendNodeTool,
    MubuAppendChildrenTool,
    MubuIndentNodesTool,
    MubuShareTool,
    MubuUnshareTool,
    MubuExportTool,
    MubuDailyNotesTool,
    MubuReadDailyNoteTool,
    MubuDailyNoteTool,
    *MUBU_TREE_TOOLS,
]
