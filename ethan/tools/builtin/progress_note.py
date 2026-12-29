"""progress_note — 长任务中途用一句话向用户汇报进展。

工具结果就是那句话本身。原生 Web / Desktop 仅使用经调用配对的公开预览；
飞书、微信及定时/后台任务的既有通知仍用 done 事件的 result_preview。
"""
from ethan.tools.base import BaseTool


class ProgressNoteTool(BaseTool):
    fast_path = True
    cacheable = False
    no_compress = True  # The public preview must quote the report, not summarize it again.
    side_effect = False
    name = "progress_note"
    description = (
        "用一句话向用户汇报当前进展（中途反馈）。每完成一个阶段——拿到关键结果、"
        "打完一个电话、确认一家店——就调一次，再继续下一步。"
        "只说已经发生的事和当前状态，不预告、不写计划；一句话，不超过 40 字。"
    )
    parameters = {
        "type": "object",
        "properties": {
            "text": {
                "type": "string",
                "description": "一句话进展，如「已完成 2 个步骤，两家店都已受理但没订上」",
            },
        },
        "required": ["text"],
    }

    async def run(self, text: str = "") -> str:
        note = " ".join((text or "").split())
        return note or "（进展内容为空，未汇报）"
