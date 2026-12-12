"""note_gap — 记下一条「信息缺口」，让它跨轮保留、下一轮接着补。

工具本身不写库：检查点（RunCheckpointRecorder）从这次调用的参数里把缺口记进
open_questions，随检查点一起落库。没有检查点的运行（临时会话）只给模型一个确认。
"""
from ethan.tools.base import BaseTool


class NoteGapTool(BaseTool):
    fast_path = True
    cacheable = False
    side_effect = False
    name = "note_gap"
    description = (
        "记下一条「信息缺口」：这件事需要的某个信息现在拿不到（没问出价、对方没回、"
        "权限不够），又不能凭空编。记下后继续做能做的部分；缺口会保留到下一轮 / "
        "下一次执行，由你接着去补。信息已经拿到时，用 resolved 填缺口原文把它消掉。"
        "回复结尾如果还有没解决的缺口，用一行「还缺：…」列出来，用户可以一次答完。"
    )
    parameters = {
        "type": "object",
        "properties": {
            "question": {
                "type": "string",
                "description": "缺的是什么，具体到能回答，如「写真馆精修多少钱」",
            },
            "why": {"type": "string", "description": "为什么需要它（≤40 字）"},
            "blocking": {"type": "boolean", "description": "没有它这件事能不能继续？不能就 true"},
            "tried": {"type": "string", "description": "已经试过什么（≤60 字），免得下一轮重复"},
            "resolved": {"type": "string", "description": "可选：填一条已解决的缺口原文，把它消掉"},
        },
        "required": [],
    }

    async def run(self, question: str = "", why: str = "", blocking: bool = False,
                  tried: str = "", resolved: str = "") -> str:
        if (resolved or "").strip():
            return f"已标记解决：{resolved.strip()}"
        if not (question or "").strip():
            return "question 和 resolved 至少给一个。"
        return f"已记下待解问题：{question.strip()}"
