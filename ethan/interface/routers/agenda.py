"""agenda 路由：日程 CRUD、项目标签、通知偏好及 Agent 工具开关。"""
import logging

from fastapi import APIRouter, Depends, HTTPException
from pydantic import AliasChoices, BaseModel, Field

from .deps import verify_token

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/agenda")


def _agenda_enabled() -> bool:
    from ethan.core.config import get_config
    return get_config().tools.agenda.enabled


class AgendaCreateRequest(BaseModel):
    title: str
    when: str  # YYYY-MM-DD HH:MM（本地时区）
    repeat: str = "none"
    weekdays: list[int] = Field(default_factory=list)  # ISO：1=周一 … 7=周日
    note: str = ""
    short_title: str = ""
    tags: list[str] | None = None
    notification_channels: list[str] | None = None


class AgendaPatchRequest(BaseModel):
    title: str | None = None
    when: str | None = None
    repeat: str | None = None
    weekdays: list[int] | None = None
    note: str | None = None
    short_title: str | None = None
    completion: str | None = None
    tags: list[str] | None = None
    notification_channels: list[str] | None = None


class AgendaBatchCreateRequest(BaseModel):
    events: list[AgendaCreateRequest] = Field(min_length=1, max_length=100)


class AgendaBatchTagRequest(BaseModel):
    event_ids: list[str] = Field(min_length=1)
    tags: list[str]


class AgendaRenameTagRequest(BaseModel):
    # tag 为当前接口字段，兼容旧调用中的 old_tag。
    tag: str = Field(validation_alias=AliasChoices("tag", "old_tag"))
    new_tag: str


class AgendaPreferencesRequest(BaseModel):
    notification_channels: list[str]


class AgendaEnabledRequest(BaseModel):
    enabled: bool


@router.get("", dependencies=[Depends(verify_token)])
async def list_agenda():
    from ethan.scheduler.agenda import (
        get_agenda_store,
        get_default_notification_channels,
        get_notification_channels,
        next_run_of,
    )
    events = get_agenda_store().list_events()
    for ev in events:
        ev["next_run_time"] = next_run_of(ev["id"]) if ev["status"] == "pending" else None
    return {
        "enabled": _agenda_enabled(), "events": events,
        "notification_availability": get_notification_channels(),
        "default_notification_channels": get_default_notification_channels(),
    }


@router.post("", dependencies=[Depends(verify_token)])
async def create_agenda(req: AgendaCreateRequest):
    from ethan.scheduler.agenda import AgendaError, create_event
    try:
        ev = create_event(**req.model_dump())
    except AgendaError as e:
        raise HTTPException(400, str(e)) from e
    return {"ok": True, "event": ev}


# 所有静态路由先于 /{event_id}，避免 batch/tags 被当作事件 ID。
@router.post("/batch", dependencies=[Depends(verify_token)])
async def create_agenda_batch(req: AgendaBatchCreateRequest):
    from ethan.scheduler.agenda import AgendaError, create_events
    try:
        events = create_events([event.model_dump() for event in req.events])
    except AgendaError as e:
        raise HTTPException(400, str(e)) from e
    return {"ok": True, "events": events}


@router.patch("/batch", dependencies=[Depends(verify_token)])
async def add_agenda_tags(req: AgendaBatchTagRequest):
    from ethan.scheduler.agenda import AgendaError, add_tags
    try:
        events = add_tags(req.event_ids, req.tags)
    except AgendaError as e:
        raise HTTPException(400, str(e)) from e
    return {"ok": True, "events": events}


@router.get("/notification-channels", dependencies=[Depends(verify_token)])
async def list_notification_channels():
    from ethan.scheduler.agenda import get_notification_channels
    return {"channels": get_notification_channels()}


@router.put("/preferences", dependencies=[Depends(verify_token)])
async def set_agenda_preferences(req: AgendaPreferencesRequest):
    from ethan.scheduler.agenda import AgendaError, set_default_notification_channels
    try:
        channels = set_default_notification_channels(req.notification_channels)
    except AgendaError as e:
        raise HTTPException(400, str(e)) from e
    return {"ok": True, "default_notification_channels": channels}


@router.get("/tags", dependencies=[Depends(verify_token)])
async def list_agenda_tags():
    from ethan.scheduler.agenda import list_tags
    return {"tags": list_tags()}


@router.patch("/tags", dependencies=[Depends(verify_token)])
async def rename_agenda_tag(req: AgendaRenameTagRequest):
    from ethan.scheduler.agenda import AgendaError, rename_tag
    try:
        events = rename_tag(req.tag, req.new_tag)
    except AgendaError as e:
        raise HTTPException(400, str(e)) from e
    return {"ok": True, "events": events}


@router.delete("/tags/{tag:path}", dependencies=[Depends(verify_token)])
async def delete_agenda_tag(tag: str):
    from ethan.scheduler.agenda import AgendaError, delete_tag
    try:
        events = delete_tag(tag)
    except AgendaError as e:
        raise HTTPException(400, str(e)) from e
    return {"ok": True, "events": events}


@router.put("/enabled", dependencies=[Depends(verify_token)])
async def set_agenda_enabled(req: AgendaEnabledRequest):
    """Agent 日程工具开关（开启后 agenda_* 工具注册进提示词）。"""
    from ethan.core.config import get_config, reload_config, save_config
    config = get_config()
    config.tools.agenda.enabled = req.enabled
    save_config(config)
    reload_config()
    return {"ok": True, "enabled": req.enabled}


@router.patch("/{event_id}", dependencies=[Depends(verify_token)])
async def patch_agenda(event_id: str, req: AgendaPatchRequest):
    from ethan.scheduler.agenda import AgendaError, update_event
    try:
        ev = update_event(event_id, **req.model_dump(exclude_unset=True))
    except AgendaError as e:
        raise HTTPException(400, str(e)) from e
    return {"ok": True, "event": ev}


@router.post("/{event_id}/complete", dependencies=[Depends(verify_token)])
async def complete_agenda(event_id: str):
    from ethan.scheduler.agenda import complete_event
    ev = complete_event(event_id)
    if not ev:
        raise HTTPException(404, "Agenda event not found")
    return {"ok": True, "event": ev}


@router.delete("/{event_id}", dependencies=[Depends(verify_token)])
async def delete_agenda(event_id: str):
    from ethan.scheduler.agenda import remove_event
    if not remove_event(event_id):
        raise HTTPException(404, "Agenda event not found")
    return {"ok": True}
