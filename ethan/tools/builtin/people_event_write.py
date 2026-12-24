"""``people_event_write`` 工具 — 通用人物工作事件写入入口。

与具体采集来源/飞书任务无关：手工记录、会话导入、监控任务都走这一个入口。
默认 ``preview=true``：只做授权闸门、聚类、幂等比对并返回小范围预览，**不写盘**；
调用方（或用户）确认后以 ``preview=false`` 提交，服务层保证幂等与多来源合并。

工具本身不做自动批准：``preview=false`` 属于有副作用写入，走 BaseTool 的
consent 流程（非交互/无人值守渠道会被拒绝或要求授权），测试中不得绕过。
"""

from __future__ import annotations

import asyncio
import json

from ethan.tools.base import BaseTool
from ethan.tools.builtin.knowledge import _kb_for

_EVENTS_DESC = (
    "事件列表，每项一个对象："
    '{"person":"张三","text":"完成支付联调","event_date":"2026-12-10",'
    '"source":"需求群/消息id或文档链接","kind":"event|correction",'
    '"event_time":"14:30"(可选),"event_key":"msg-123"(可选稳定键),'
    '"tag":"亮点|问题|进展"(可选),"scope":"支付项目"(可选)}。'
    "event_date 必填且必须是事件实际发生日期，不能用今天顶替；"
    '更正条目 kind="correction" 或文本含『更正/修正/实际是』。'
)


class PeopleEventWriteTool(BaseTool):
    # 长尾写入工具：默认不在 fast 白名单，由 people-kb 技能触发后经 find_tools
    # 激活（技能正文点名了工具名，system prompt 也会自动激活引用到的长尾工具）。
    fast_path = False
    side_effect = True
    cacheable = False
    no_compress = True  # 预览含锚点/人名/计数，模型要据此向用户复述与确认，不能被压缩成散文
    name = "people_event_write"
    description = (
        "把工作人物事件按通用规则写入本地人物档案（people-kb），与飞书任务/任何采集器无关。"
        "默认 preview=true 只返回小范围预览（命中名单、聚类、多来源、更正、幂等跳过、季度归属），不写盘；"
        "用户确认后再用 preview=false 写入。无显式关注名单且未在 authorized_persons 当次点名时会拒绝建档；"
        "同人同事件多来源合并保留来源，更正单独留存不覆盖，稳定 event_key/内容指纹保证幂等。"
        "不要用它写薪资/评级/排名等敏感人事结论，除非用户明确要求且存储是本地隔离后端。"
    )
    parameters = {
        "type": "object",
        "properties": {
            "events": {
                "type": "array",
                "items": {"type": "object"},
                "description": _EVENTS_DESC,
            },
            "preview": {
                "type": "boolean",
                "default": True,
                "description": "true（默认）只生成预览不写盘；false 才真正写入知识库",
            },
            "scene": {
                "type": "string",
                "enum": ["work", "life"],
                "default": "work",
                "description": "档案场景：工作关系 work（默认），朋友/家人 life",
            },
            "authorized_persons": {
                "type": "array",
                "items": {"type": "string"},
                "description": "本次会话用户明确点名授权记录的人物；与 team.yaml 显式名单取并集。无名单时必须提供。",
            },
            "allow_sensitive": {
                "type": "boolean",
                "default": False,
                "description": "仅当用户明确要求记录绩效/薪酬等敏感事实、且确认本地存储隔离时才 true；默认拦截",
            },
        },
        "required": ["events"],
    }

    def __init__(self, user_id: str = ""):
        self._user_id = user_id

    @staticmethod
    def _is_commit(preview) -> bool:
        """与 registry 的 schema 布尔强转保持一致，堵住字符串 "false" 绕过授权。"""
        if isinstance(preview, bool):
            return preview is False
        if isinstance(preview, str):
            return preview.strip().lower() in ("false", "0")
        return preview is False

    def consent_check(self, **kwargs) -> str | None:
        # 预览只读，不需要授权；真正写入（preview=false）需要用户确认。
        # 注意：consent 在 schema 强转之前用原始参数调用，必须自行识别字符串。
        if not self._is_commit(kwargs.get("preview", True)):
            return None
        events = kwargs.get("events") or []
        n = len(events) if hasattr(events, "__len__") else 0
        persons = []
        for ev in events if isinstance(events, list) else []:
            if isinstance(ev, dict) and ev.get("person"):
                persons.append(str(ev["person"]))
        person_s = "、".join(dict.fromkeys(persons)) or "未指定"
        return (
            f"确认把 {n} 条人物工作事件写入本地知识库人物档案（涉及：{person_s}）？"
            "将按身份+事件去重、保留来源与更正；这是实际写盘操作，"
            "请确认这些人在本次授权/关注名单范围内。"
        )

    def consent_scope(self, **kwargs) -> str:
        # 按「人物事件写入」整工具做会话级授权即可：授权后同会话的批量写入不再打断。
        return "people_event_write"

    async def run(
        self,
        events: list[dict] | None = None,
        preview: bool = True,
        scene: str = "work",
        authorized_persons: list[str] | None = None,
        allow_sensitive: bool = False,
    ) -> str:
        from ethan.knowledge.people_event_writer import (
            PeopleEventError,
            build_people_event_plan,
            commit_people_event_plan,
        )

        if not events:
            return "错误：events 不能为空。请提供至少一条 {person,text,event_date} 事件。"
        if isinstance(preview, str):
            preview = preview.strip().lower() not in ("false", "0")
        if scene not in ("work", "life"):
            return f"错误：scene 只支持 work/life，收到 {scene!r}。"

        kb = _kb_for(self._user_id, scene)

        def build():
            return build_people_event_plan(
                events,
                kb=kb,
                scene=scene,
                authorized_persons=authorized_persons or [],
                allow_sensitive=bool(allow_sensitive),
            )

        try:
            plan = await asyncio.to_thread(build)
        except PeopleEventError as exc:
            return f"人物事件参数/边界错误：{exc}"
        except Exception as exc:  # noqa: BLE001 - 工具层兜底，错误回给模型而非炸循环
            return f"生成人物事件预览失败：{str(exc)[:300]}"

        if preview:
            return self._format_preview(plan.to_preview())

        if not plan.authorized:
            return f"拒绝写入：{plan.auth_reason}"

        def commit():
            return commit_people_event_plan(plan, kb=kb, scene=scene)

        try:
            report = await asyncio.to_thread(commit)
        except PeopleEventError as exc:
            return f"拒绝写入：{exc}"
        except Exception as exc:  # noqa: BLE001
            return f"人物事件写入失败：{str(exc)[:300]}"

        return self._format_commit(report)

    @staticmethod
    def _format_preview(data: dict) -> str:
        if not data["authorized"]:
            return (
                "⚠️ 未通过授权范围检查，未生成写入计划：\n"
                f"{data['auth_reason']}\n"
                "处理方式：请用户当次明确点名授权（authorized_persons），"
                "或把相关人加入 ~/.ethan/work/team.yaml 的 members 后重试。"
            )
        lines = [
            f"人物事件写入预览（{data['scene']} / 后端 {data['backend'] or '未知'}，"
            f"存储隔离={'是' if data['isolation_ok'] else '否'}）："
            f"拟写入 {data['write_count']} 条，幂等/拦截跳过 {data['skip_count']} 条，"
            f"涉及 {'、'.join(data['persons']) or '无'}。**当前为预览，未落盘**；"
            "确认无误后用 preview=false 提交。",
        ]
        for i, e in enumerate(data["entries"], 1):
            flags = []
            if e["correction"]:
                flags.append("更正")
            if e["linked_anchor"]:
                flags.append(f"指向 {e['linked_anchor']}")
            if e["tag"]:
                flags.append(e["tag"])
            flag_s = f"［{'/'.join(flags)}］" if flags else ""
            src = f"（来源：{e['source']}）" if e["source"] else ""
            scope = f"［{e['scope']}］" if e["scope"] else ""
            lines.append(f"{i}. {e['person']}｜{e['date']}（{e['quarter']}）{flag_s} {scope}{e['text']}{src}")
        for s in data["skipped"]:
            lines.append(f"· 跳过：{s['person']}「{s['text'][:40]}」— {s['reason']}")
        for c in data["quarter_conflicts"]:
            lines.append(f"· 跨季度待确认：{c['person']}「{c['text'][:40]}」季度 {','.join(c['quarters'])}")
        for w in data["warnings"]:
            lines.append(f"· 提示：{w}")
        # 结构化摘要附在末尾，便于程序/模型核对（不含档案全文）。
        lines.append("")
        lines.append("preview_json=" + json.dumps(data, ensure_ascii=False, sort_keys=True))
        return "\n".join(lines)

    @staticmethod
    def _format_commit(report: dict) -> str:
        written = report.get("written") or []
        errors = report.get("errors") or []
        skipped = report.get("skipped") or []
        if not written and not errors:
            return report.get("note") or "没有新事件需要写入（均已幂等存在）。"
        lines = [f"已写入 {len(written)} 条人物事件（幂等锚点已记录）。"]
        seen_sources: dict[str, int] = {}
        for w in written:
            seen_sources[w["source"]] = seen_sources.get(w["source"], 0) + 1
        for source, n in seen_sources.items():
            lines.append(f"- {source}（{n} 条）")
        if skipped:
            lines.append(f"另有 {len(skipped)} 条跳过（重复/敏感拦截），详见上次预览。")
        for err in errors:
            lines.append(f"- 写入失败：{err['person']}：{err['error']}")
        if errors:
            lines.append("部分人物写入失败，已成功的条目不受影响；可修正后重试（锚点保证不重复）。")
        return "\n".join(lines)
