"""Knowledge CRUD and bounded evidence retrieval; local index is separate from memory."""
import asyncio
from dataclasses import asdict

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel

from ethan.knowledge.local import LocalIndexMixin

from .deps import verify_token

router = APIRouter(prefix="/knowledge")


def get_knowledge_manager(user_id: str, scene: str = ""):
    from ethan.knowledge.registry import get_knowledge_backend
    return get_knowledge_backend(user_id, scene=scene)


def _error(exc: ValueError):
    message = str(exc)
    status = 409 if "ambiguous" in message.lower() or "歧义" in message else 400
    return HTTPException(status, message)


@router.get("")
async def get_knowledge(q: str | None = None, mode: str = "keyword", scene: str = "",
                        user_id: str = Depends(verify_token)):
    manager = get_knowledge_manager(user_id, scene)
    try:
        if q:
            if mode == "semantic":
                items = await manager.semantic_search(q)
            elif mode == "hybrid":
                items = await manager.hybrid_search(q)
            else:
                items = await asyncio.to_thread(manager.search, q)
        else:
            items = await asyncio.to_thread(manager.list_all)
        return {"items": [asdict(i) for i in items]}
    except ValueError as exc:
        raise _error(exc) from exc


@router.get("/search")
async def search_knowledge(q: str, limit: int = Query(10, ge=1, le=10),
                           mode: str = "hybrid", semantic: bool | None = None,
                           scene: str = "", before: str = "", after: str = "",
                           source_type: str = "", user_id: str = Depends(verify_token)):
    manager = get_knowledge_manager(user_id, scene)
    if semantic is not None:
        mode = "semantic" if semantic else "keyword"
    if mode not in {"keyword", "hybrid", "semantic"}:
        raise HTTPException(400, "mode must be keyword, hybrid or semantic")
    try:
        if isinstance(manager, LocalIndexMixin):
            results, index_status = await asyncio.to_thread(
                manager.search_with_status, q, limit=limit, mode="hybrid" if mode == "semantic" else mode,
                before=before, after=after, source_type=source_type)
            return {"results": [asdict(r) for r in results], "index_status": index_status}
        if mode == "semantic" and (not isinstance(manager, LocalIndexMixin)
                                   or not any((before, after, source_type))):
            # Preserve remote backends' existing semantic search protocol.
            # Local backends already implement semantic_search via hybrid.
            results = await manager.semantic_search(q, limit=limit)
        elif mode == "keyword" and not any((before, after, source_type)):
            results = await asyncio.to_thread(manager.search, q, limit)
        else:
            results = await manager.hybrid_search(q, limit=limit, before=before,
                                                   after=after, source_type=source_type)
        return {"results": [asdict(r) for r in results]}
    except ValueError as exc:
        raise _error(exc) from exc


@router.get("/read")
async def read_knowledge(source: str, query: str = "", max_chars: int = Query(6000, ge=100, le=20000),
                         full: bool = False, offset: int = Query(0, ge=0), scene: str = "",
                         user_id: str = Depends(verify_token)):
    manager = get_knowledge_manager(user_id, scene)
    try:
        item = await asyncio.to_thread(manager.read, source, query=query, max_chars=max_chars,
                                       full=full, offset=offset)
    except ValueError as exc:
        raise _error(exc) from exc
    if item is None:
        raise HTTPException(404, "Knowledge item not found")
    return {"item": asdict(item)}


class KnowledgeAddRequest(BaseModel):
    title: str
    content: str
    tags: list[str] | None = None


class HistoryImportRequest(BaseModel):
    session_ids: list[str] | None = None
    start: str = ""
    end: str = ""
    source: str = ""
    mode: str = ""
    limit: int = 20
    scene: str = ""
    overwrite: bool = False


async def _history_store():
    from ethan.memory.session import get_session_store
    return await get_session_store()


@router.post("/import/preview")
async def preview_history_import(req: HistoryImportRequest, user_id: str = Depends(verify_token)):
    from ethan.knowledge.history_import import clamp_limit, preview_sessions

    store = await _history_store()
    manager = get_knowledge_manager(user_id, req.scene)
    try:
        return await preview_sessions(
            store, manager,
            session_ids=req.session_ids, start=req.start, end=req.end,
            source=req.source, mode=req.mode or None, limit=clamp_limit(req.limit),
        )
    except ValueError as exc:
        raise _error(exc) from exc


@router.post("/import")
async def import_history(req: HistoryImportRequest, user_id: str = Depends(verify_token)):
    from ethan.knowledge.history_import import clamp_limit, import_sessions

    store = await _history_store()
    manager = get_knowledge_manager(user_id, req.scene)
    try:
        return await import_sessions(
            store, manager,
            session_ids=req.session_ids, start=req.start, end=req.end,
            source=req.source, mode=req.mode or None,
            limit=clamp_limit(req.limit), overwrite=req.overwrite,
        )
    except ValueError as exc:
        raise _error(exc) from exc


@router.post("")
async def add_knowledge(req: KnowledgeAddRequest, user_id: str = Depends(verify_token)):
    manager = get_knowledge_manager(user_id)
    source = await asyncio.to_thread(manager.add, title=req.title, content=req.content, tags=req.tags)
    return {"ok": True, "source": source}


class KnowledgeUpdateRequest(BaseModel):
    title: str
    content: str
    tags: list[str] | None = None


@router.put("/{source:path}")
async def update_knowledge(source: str, req: KnowledgeUpdateRequest, user_id: str = Depends(verify_token)):
    manager = get_knowledge_manager(user_id)
    try:
        if not await asyncio.to_thread(manager.get, source):
            raise HTTPException(404, "Knowledge item not found")
        await asyncio.to_thread(manager.update, source, title=req.title, content=req.content, tags=req.tags)
    except ValueError as exc:
        raise _error(exc) from exc
    return {"ok": True}


@router.delete("/{source:path}")
async def delete_knowledge(source: str, user_id: str = Depends(verify_token)):
    manager = get_knowledge_manager(user_id)
    try:
        item = await asyncio.to_thread(manager.get, source)
        if item is None:
            raise HTTPException(404, "Knowledge item not found")
        await asyncio.to_thread(manager.delete, item.source)
    except ValueError as exc:
        raise _error(exc) from exc
    return {"ok": True}
