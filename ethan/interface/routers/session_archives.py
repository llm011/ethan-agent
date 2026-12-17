"""归档会话浏览与跨库搜索路由（只读，不恢复归档会话到主库）。

这些路由**必须**注册在 `/sessions/{session_id}` 之前（在 api.py 里先于 sessions
router 引入），否则 `/sessions/search` 会被当成 session_id。
"""
from __future__ import annotations

import json
from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import PlainTextResponse

from ethan.memory.session import get_session_store
from ethan.memory.session_classification import is_scheduled_session

from .deps import verify_token

router = APIRouter()


def _resolve(file: str) -> Path:
    from ethan.memory.session_archive_query import resolve_archive_file

    path = resolve_archive_file(file)
    if path is None:
        raise HTTPException(status_code=404, detail="Archive not found")
    return path


def _serialize_session(s) -> dict:
    return {
        "id": s.id,
        "title": s.title,
        "model": s.model,
        "created_at": s.created_at,
        "updated_at": s.updated_at,
        "snippet": getattr(s, "snippet", None),
        "source": getattr(s, "source", "web"),
        "is_scheduled": is_scheduled_session(s),
        "mode": getattr(s, "mode", "") or "",
        "pinned_at": getattr(s, "pinned_at", 0) or 0,
        "last_read_at": getattr(s, "last_read_at", 0) or 0,
    }


def _serialize_archive_message(row: dict) -> dict:
    """API Message 序列化：与主库 get_session 的响应字段保持一致。"""
    def _load(value, default=None):
        if not value:
            return default
        if isinstance(value, (list, dict)):
            return value
        try:
            return json.loads(value)
        except (TypeError, ValueError):
            return default

    images = _load(row.get("images"), []) or []
    return {
        "id": row.get("id"),
        "role": row.get("role"),
        "content": row.get("content") or "",
        "created_at": row.get("created_at"),
        "usage": _load(row.get("usage")),
        "tool_steps": _load(row.get("tool_steps"), []) or [],
        "intermediate_blob_id": int(row.get("intermediate_blob_id") or 0),
        "quote": _load(row.get("quote")),
        "a2ui": _load(row.get("a2ui")),
        "mcp_apps": _load(row.get("mcp_apps")),
        "cards": _load(row.get("cards")),
        "images": [
            {"url": f"assets/images/{img['path']}", "media_type": img.get("media_type", "image/png")}
            if isinstance(img, dict) and "path" in img
            else img
            for img in images
        ],
        "files": _load(row.get("files"), []) or [],
        "matched_skills": _load(row.get("matched_skills")),
        "ttfb_ms": row.get("ttfb_ms"),
        "total_ms": row.get("total_ms"),
        "model": row.get("model"),
        "status": row.get("status") or "completed",
        "error": row.get("error") or "",
    }


def _archive_list_params(
    limit: int, offset: int, q: str | None, source: str | None, mode: str | None,
    hide_heartbeat: bool, hide_scheduled: bool, hide_background: bool,
    title_prefixes: str | None, category: str | None, has_images: bool,
):
    exclude_prefixes: list[str] = []
    if hide_heartbeat:
        exclude_prefixes.append("[心跳]")
    if category not in (None, "", "scheduled"):
        raise HTTPException(400, "Invalid session category")
    scheduled = False if hide_scheduled else (True if category == "scheduled" else None)
    if hide_background:
        exclude_prefixes.extend(["[后台]", "✅ [后台]"])
    include_prefixes = [p for p in (title_prefixes or "").split(",") if p] or None
    return {
        "limit": limit, "offset": offset, "q": q, "source": source or "",
        "mode": mode, "exclude_title_prefixes": exclude_prefixes or None,
        "title_prefixes": include_prefixes, "has_images": has_images,
        "scheduled": scheduled,
    }


@router.get("/sessions/search")
async def search_sessions(
    q: str,
    limit: int = 50,
    offset: int = 0,
    source: str | None = None,
    mode: str | None = None,
    hide_heartbeat: bool = False,
    hide_scheduled: bool = False,
    hide_background: bool = False,
    title_prefixes: str | None = None,
    category: str | None = None,
    has_images: bool = False,
    user_id: str = Depends(verify_token),
):
    """跨库搜索：主库 + 所有归档库合并，按 updated_at DESC 去重（主库优先）。

    归档会话带 `is_archived: true` 与 `archive_file`，前端点击时走归档详情接口。
    """
    query = q.strip()
    if not query:
        return {"sessions": [], "total": 0}
    params = _archive_list_params(
        limit, offset, query, source, mode, hide_heartbeat, hide_scheduled,
        hide_background, title_prefixes, category, has_images,
    )
    store = await get_session_store()

    from ethan.memory.session import list_archived_dbs
    from ethan.memory.session_archive_query import (
        merge_search_hits,
        search_archive_sessions,
    )

    cap = 5000
    main_sessions = await store.search(
        query, cap, offset=0, source=params["source"], mode=params["mode"],
        exclude_title_prefixes=params["exclude_title_prefixes"],
        include_title_prefixes=params["title_prefixes"],
        has_images=params["has_images"], scheduled=params["scheduled"],
    )
    main_hits = []
    for s in main_sessions:
        item = _serialize_session(s)
        item["snippet"] = getattr(s, "snippet", None)
        main_hits.append(item)

    # 同参数的过滤 SQL 生成器交给归档查询复用，保证筛选语义一致
    def filter_fn(**kwargs):
        return store._session_filter_clauses(**kwargs)

    archives: list[tuple[str, list[dict]]] = []
    for path, _start, _end in list_archived_dbs():
        try:
            hits, _total = await search_archive_sessions(
                path, query=query, filter_fn=filter_fn,
                source=params["source"], mode=params["mode"],
                exclude_title_prefixes=params["exclude_title_prefixes"],
                title_prefixes=params["title_prefixes"],
                has_images=params["has_images"], scheduled=params["scheduled"],
                cap=cap,
            )
            archives.append((path.name, hits))
        except Exception:
            continue  # 损坏/不可读的归档库不拖垮搜索

    merged = merge_search_hits(main_hits, archives)
    total = len(merged)
    page = merged[offset:offset + limit]
    # 结果统一按 list 接口字段返回，避免前端两份数据结构
    return {"sessions": page, "total": total}


@router.get("/sessions/archives/{file}/sessions")
async def list_archive_sessions_route(
    file: str,
    limit: int = 50, offset: int = 0, q: str | None = None,
    source: str | None = None, mode: str | None = None,
    hide_heartbeat: bool = False, hide_scheduled: bool = False,
    hide_background: bool = False,
    title_prefixes: str | None = None, category: str | None = None,
    has_images: bool = False,
    user_id: str = Depends(verify_token),
):
    """浏览指定归档库里的会话（只读，最新归档由前端按列表顺序选）。"""
    from ethan.memory.session_archive_query import list_archive_sessions

    path = _resolve(file)
    params = _archive_list_params(
        limit, offset, q.strip() if q else None, source, mode, hide_heartbeat,
        hide_scheduled, hide_background, title_prefixes, category, has_images,
    )
    store = await get_session_store()
    try:
        sessions, total = await list_archive_sessions(
            path, filter_fn=store._session_filter_clauses, **params
        )
    except Exception:
        raise HTTPException(status_code=404, detail="Archive unreadable")
    return {
        "sessions": [_serialize_session(s) for s in sessions],
        "total": total,
        "file": file,
    }


@router.get("/sessions/archives/{file}/sessions/{session_id}")
async def get_archive_session_route(
    file: str,
    session_id: str,
    user_id: str = Depends(verify_token),
):
    """归档会话详情（只读；不会在主库里创建会话）。"""
    from ethan.memory.session_archive_query import get_archive_session

    path = _resolve(file)
    data = await get_archive_session(path, session_id)
    if data is None:
        raise HTTPException(status_code=404, detail="Session not found")
    session = data["session"]
    try:
        pending = json.loads(session.get("pending_injected") or "[]")
    except (TypeError, ValueError):
        pending = []
    return {
        "id": session["id"],
        "title": session["title"],
        "model": session["model"],
        "created_at": session["created_at"],
        "updated_at": session["updated_at"],
        "source": session.get("source") or "web",
        "is_scheduled": is_scheduled_session(session),
        "mode": session.get("mode") or "",
        "pinned_at": session.get("pinned_at") or 0,
        "has_more": False,
        "oldest_id": next(
            (m.get("id") for m in data["messages"] if m.get("id") is not None), None
        ),
        "active_run": False,
        "pending_injected": [
            i for i in pending if isinstance(i, dict) and i.get("id") and i.get("content")
        ],
        "kernel_session_id": session.get("kernel_session_id") or "",
        "kernel_kind": session.get("kernel_kind") or "",
        "is_archived": True,
        "archive_file": file,
        "messages": [_serialize_archive_message(m) for m in data["messages"]],
    }


@router.get("/sessions/archives/{file}/sessions/{session_id}/messages/{message_id}/intermediate")
async def get_archive_message_intermediate(
    file: str, session_id: str, message_id: int,
    user_id: str = Depends(verify_token),
):
    """归档消息的过程记录；中间文件仍在原磁盘路径，只读返回。"""
    from ethan.memory.session_archive_query import get_archive_intermediate

    path = _resolve(file)
    blob = await get_archive_intermediate(path, session_id, message_id)
    if not blob:
        raise HTTPException(status_code=404, detail="Intermediate blob not found")
    blob_path = Path(blob["file_path"])
    if not blob_path.exists():
        raise HTTPException(status_code=410, detail="Intermediate blob file missing")
    return PlainTextResponse(
        blob_path.read_text(encoding="utf-8"),
        media_type="text/markdown; charset=utf-8",
    )


@router.get("/sessions/archives/{file}/sessions/{session_id}/messages/{message_id}/tool-raw")
async def get_archive_tool_raw(
    file: str, session_id: str, message_id: int,
    index: int = 0, tool_call_id: str | None = None, field: str = "args",
    user_id: str = Depends(verify_token),
):
    """归档消息的工具调用原始参数/结果（只读）。"""
    from ethan.memory.session_archive_query import get_archive_tool_raw

    path = _resolve(file)
    result, error = await get_archive_tool_raw(
        path, session_id, message_id, index, tool_call_id, field
    )
    if error == "message" or error == "no_tool_calls":
        raise HTTPException(status_code=404, detail="Tool call not found")
    if error == "index":
        raise HTTPException(status_code=404, detail="tool_calls index out of range")
    if error == "result":
        raise HTTPException(status_code=404, detail="Tool result message not found")
    if error == "field":
        raise HTTPException(
            status_code=400, detail=f"Invalid field: {field}. Use args, result, or both."
        )
    return result
