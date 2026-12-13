"""一次性写入整棵子树（`mubu_append_tree`）。

拆成单独模块而不是塞进 `mubu.py`：那边已经 850 行，再加描述更要超 1000 行。
本模块只依赖 `mubu_api` 与 `BaseTool`，不 import `mubu`，避免循环引用。
"""
from __future__ import annotations

import asyncio

from ethan.tools.base import BaseTool
from ethan.tools.builtin import mubu_api as api


def _err(e: Exception) -> str:
    return f"✗ {e}"


async def _call(fn, *args, **kwargs):
    # 和 mubu.py 里同样：接口层是阻塞 urllib，别堵事件循环
    return await asyncio.to_thread(fn, *args, **kwargs)


class MubuAppendTreeTool(BaseTool):
    """把带层级的整棵子树一次写进某个节点下面。"""

    cacheable = False
    side_effect = True
    no_compress = True

    name = "mubu_append_tree"
    description = (
        "Write a whole nested subtree under an existing node in ONE request. "
        "PREFER THIS over mubu_append_children when content has more than one level: "
        "one call writes every depth, so children stay nested instead of becoming siblings. "
        "`tree` accepts three shapes: "
        "(1) nested: [{\"text\":\"上午\",\"children\":[{\"text\":\"9:00 起床\"}]}] "
        "(a node is {text, children?, note?, done?}); "
        "(2) flat pointers: [{\"id\":\"a\",\"text\":\"上午\"},"
        "{\"id\":\"b\",\"text\":\"9:00\",\"parent\":\"a\"}] (parent null = root; ids are "
        "yours, request-local, not Mubu node ids); "
        "(3) indented markdown: \"- 上午\\n  - 9:00 起床\\n- 下午\". "
        "The parent must already exist: pass its node id (parent_id) or a TOP-LEVEL node's "
        "exact text (parent_text). Neither matches → error, nothing is created; put the "
        "parent into `tree` instead. Bare strings = {\"text\": ...}. "
        "For re-nesting existing nodes use mubu_indent_nodes."
    )
    parameters = {
        "type": "object",
        "properties": {
            "doc_id": {"type": "string", "description": "Document id."},
            "tree": {
                "anyOf": [
                    {"type": "array", "items": {"type": ["object", "string"]}},
                    {"type": "string"},
                ],
                "description": (
                    "Nested node list, flat pointer list, or an indented markdown list. "
                    "Each node: {text, children?, note?, done?}. See the tool description."
                ),
            },
            "parent_id": {
                "type": "string",
                "description": "Node id of the parent to write into (works at any depth).",
            },
            "parent_text": {
                "type": "string",
                "description": (
                    "Exact text of a TOP-LEVEL parent node; ignored when parent_id is given."
                ),
            },
        },
        "required": ["doc_id", "tree"],
    }

    def consent_always(self, **kwargs) -> bool:
        return True

    async def run(self, doc_id: str, tree, parent_id: str = "", parent_text: str = "") -> str:
        if not parent_id.strip() and not parent_text.strip():
            return "✗ parent_id 和 parent_text 至少给一个：tree 要写进哪个节点下面？"
        try:
            info = await _call(api.append_tree, doc_id.strip(), tree,
                               parent_id.strip(), parent_text.strip())
        except api.MubuApiError as e:
            if api._is_version_conflict(e):
                return f"✗ {e}\n  文档在别处被改过（版本冲突），重读并再试一次即可。"
            return _err(e)
        except Exception as e:  # noqa: BLE001
            return _err(e)
        return (f"✓ 已写入 {info['count']} 个节点（一次请求，层级已按 tree 嵌套；"
                f"版本 {info['version']}）")


MUBU_TREE_TOOLS: list[type[BaseTool]] = [MubuAppendTreeTool]
