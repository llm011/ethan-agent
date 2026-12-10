"""Agenda Tools — 同进程管理日程、项目标签和提醒渠道。

仅在 config tools.agenda.enabled=true 时注册；不运行定时 Agent 任务。
"""
from __future__ import annotations

from typing import Any

from ethan.tools.base import BaseTool

_WHEN_DESC = (
    "Trigger time in local timezone, format 'YYYY-MM-DD HH:MM'. "
    "Resolve relative expressions (e.g. '明天下午3点' / 'tomorrow 9am') to this format yourself."
)
_REPEAT_DESC = (
    "'none' (one-time, default), 'daily' (every day at the given HH:MM), "
    "'weekly' (on selected weekdays, requires weekdays param)."
)
_WEEKDAYS_DESC = "ISO weekdays 1=Monday … 7=Sunday. Required when repeat='weekly'."
_TAGS_DESC = (
    "Ordered project tags, trimmed and deduplicated. The first tag determines the color. "
    "No tags means unclassified (do not create an unclassified tag). Update replaces tags."
)
_CHANNELS_DESC = (
    "Reminder channels: desktop and/or lark. Omit to use desktop (legacy default). "
    "Check agenda_list availability first: offline desktop is allowed with a status warning; "
    "unavailable lark is rejected."
)
_EVENT_PROPERTIES: dict[str, Any] = {
    "title": {"type": "string", "description": "Short event title, e.g. '和 PM 对齐排期'."},
    "when": {"type": "string", "description": _WHEN_DESC},
    "repeat": {"type": "string", "description": _REPEAT_DESC},
    "weekdays": {"type": "array", "items": {"type": "integer"}, "description": _WEEKDAYS_DESC},
    "note": {"type": "string", "description": "Optional note shown in the agenda UI."},
    "short_title": {"type": "string", "description": "Short countdown label (max 10 chars)."},
    "tags": {"type": "array", "items": {"type": "string"}, "description": _TAGS_DESC},
    "notification_channels": {
        "type": "array", "items": {"type": "string", "enum": ["desktop", "lark"]},
        "description": _CHANNELS_DESC,
    },
}


def _fmt(ev: dict) -> str:
    line = f"- {ev['id']}: {ev['title']} · {ev['when']}"
    if ev["repeat"] == "daily":
        line += " (每天)"
    elif ev["repeat"] == "weekly":
        names = ["一", "二", "三", "四", "五", "六", "日"]
        days = ",".join(names[d - 1] for d in ev.get("weekdays", []))
        line += f" (每周{days})"
    line += f" [{ev['status']}]"
    line += f" 标签：{', '.join(ev.get('tags') or []) or '无'}"
    line += f" 提醒渠道：{', '.join(ev.get('notification_channels', ['desktop'])) or '无'}"
    if ev.get("short_title"):
        line += f" 〔{ev['short_title']}〕"
    if ev.get("note"):
        line += f" — {ev['note']}"
    return line


def _channel_status() -> str:
    from ethan.scheduler.agenda import get_default_notification_channels, get_notification_channels
    statuses = get_notification_channels()
    lines = [f"默认提醒渠道：{', '.join(get_default_notification_channels()) or '无'}"]
    for name, status in statuses.items():
        availability = "可用" if status["available"] else "不可用"
        reason = status.get("reason", "")
        lines.append(f"- {name}: {availability}" + (f"（{reason}）" if reason else ""))
    return "\n".join(lines)


class AgendaAddTool(BaseTool):
    fast_path = False
    side_effect = True
    no_compress = True  # 批量输出 event_id，后续操作需原样引用。
    name = "agenda_add"
    description = (
        "Add one agenda reminder with title/when OR atomically add 1..100 reminders with events. "
        "For a screenshot/checklist/project with multiple reminder nodes, call agenda_list first, "
        "resolve unclear dates with the user, then make ONE call with events=[{title,when,note,tags,"
        "notification_channels}, ...] (not one call per reminder). Explicitly pass the user's "
        "chosen channels or agenda_list defaults per event. Verify IDs/count with agenda_list. "
        "Never combine events with single-event fields. Supports ordered project tags and "
        "desktop/lark notification channels (desktop when omitted). "
        "NOT a scheduled agent task — no LLM runs. For scheduled agent work use schedule_create."
    )
    parameters: dict[str, Any] = {
        "type": "object",
        "properties": {
            **_EVENT_PROPERTIES,
            "events": {
                "type": "array", "minItems": 1, "maxItems": 100,
                "description": "Atomic batch; each event has the same fields as a single reminder.",
                "items": {
                    "type": "object", "properties": _EVENT_PROPERTIES,
                    "required": ["title", "when"],
                },
            },
        },
        "required": [],
        "oneOf": [
            {"required": ["title", "when"], "not": {"required": ["events"]}},
            {"required": ["events"], "not": {"anyOf": [
                {"required": [field]} for field in _EVENT_PROPERTIES
            ]}},
        ],
    }

    async def run(self, **kwargs) -> str:
        from ethan.scheduler.agenda import AgendaError, create_event, create_events
        try:
            if "events" in kwargs:
                if any(field in kwargs for field in _EVENT_PROPERTIES):
                    return "Error: events 与单条日程字段不能同时提供"
                events = kwargs["events"]
                if not isinstance(events, list) or not 1 <= len(events) <= 100:
                    return "Error: events 必须包含 1..100 条日程"
                if any(not isinstance(ev, dict) for ev in events):
                    return "Error: events 中每条日程必须是对象"
                created = create_events(events)
                return "日程已批量添加：\n" + "\n".join(_fmt(ev) for ev in created)
            if "title" not in kwargs or "when" not in kwargs:
                return "Error: 请提供 title/when 或 events"
            ev = create_event(
                title=kwargs["title"], when=kwargs["when"],
                repeat=kwargs.get("repeat", "none") or "none",
                weekdays=kwargs.get("weekdays") or [], note=kwargs.get("note", ""),
                short_title=kwargs.get("short_title", ""), tags=kwargs.get("tags"),
                notification_channels=kwargs.get("notification_channels"),
            )
        except AgendaError as e:
            return f"Error: {e}"
        return f"日程已添加：{_fmt(ev)}"


class AgendaUpdateTool(BaseTool):
    fast_path = False
    side_effect = True
    no_compress = True
    name = "agenda_update"
    description = (
        "Update an existing agenda event (title/time/repeat/note/short_title/completion, "
        "ordered project tags, desktop/lark notification channels). Tags replace the old list. "
        "Changing time or repeat re-arms the reminder; a finished/missed event becomes pending "
        "again when its time changes."
    )
    parameters: dict[str, Any] = {
        "type": "object",
        "properties": {
            **_EVENT_PROPERTIES,
            "event_id": {"type": "string", "description": "Event id from agenda_list."},
            "completion": {"type": "string", "description": "Optional completion summary."},
        },
        "required": ["event_id"],
    }

    async def run(self, **kwargs) -> str:
        from ethan.scheduler.agenda import AgendaError, update_event
        try:
            changes = {field: kwargs[field] for field in (*_EVENT_PROPERTIES, "completion")
                       if field in kwargs}
            ev = update_event(kwargs.get("event_id", ""), **changes)
        except AgendaError as e:
            return f"Error: {e}"
        return f"日程已更新：{_fmt(ev)}"


class AgendaRemoveTool(BaseTool):
    fast_path = False
    side_effect = True
    name = "agenda_remove"
    description = "Remove an agenda event by id (deletes it and cancels future reminders)."
    parameters: dict[str, Any] = {
        "type": "object",
        "properties": {
            "event_id": {"type": "string", "description": "Event id from agenda_list."},
        },
        "required": ["event_id"],
    }

    async def run(self, **kwargs) -> str:
        from ethan.scheduler.agenda import remove_event
        if not remove_event(kwargs.get("event_id", "")):
            return "Error: agenda event not found"
        return "日程已删除"


class AgendaListTool(BaseTool):
    fast_path = False
    no_compress = True  # 输出含 event_id，模型需原样回传给 update/delete。
    name = "agenda_list"
    description = (
        "List agenda reminders with ordered project tags and notification channels, plus channel "
        "availability/reasons and defaults even when no events exist. Default: pending reminders "
        "and today's finished ones. Set include_completed=true to show all finished events."
    )
    parameters: dict[str, Any] = {
        "type": "object",
        "properties": {
            "include_completed": {"type": "boolean", "description": "Also include fired/missed/done events."},
        },
        "required": [],
    }

    async def run(self, **kwargs) -> str:
        from datetime import date

        from ethan.scheduler.agenda import get_agenda_store
        events = get_agenda_store().list_events()
        include_completed = bool(kwargs.get("include_completed"))
        today = date.today().isoformat()
        visible = []
        for ev in sorted(events, key=lambda e: e["when"]):
            if ev["status"] == "pending" or include_completed:
                visible.append(ev)
            elif ev["status"] in ("fired", "missed", "done") and ev["when"] >= today:
                visible.append(ev)
        summary = "\n".join(_fmt(ev) for ev in visible) if visible else "当前没有日程。"
        return summary + "\n" + _channel_status()
