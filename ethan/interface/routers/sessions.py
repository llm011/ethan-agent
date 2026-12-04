"""sessions 路由：Session CRUD + /auth + /models。"""
import json

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import PlainTextResponse
from pydantic import BaseModel

from ethan.core.config import get_config
from ethan.memory.session import get_session_store
from ethan.memory.session_classification import is_scheduled_session

from .deps import verify_token

router = APIRouter()


class AuthRequest(BaseModel):
    token: str


class ArchiveRunRequest(BaseModel):
    days: int


@router.post("/auth")
async def auth(req: AuthRequest):
    from ethan.core.users import get_user_store
    user_store = get_user_store()
    user_id = user_store.resolve_web_token(req.token)

    if user_id is None:
        # 兼容旧 auth_token → admin
        config = get_config()
        if not config.network.auth_token:
            return {"ok": True, "user_id": user_store.get_admin_user_id(), "user_name": "", "is_admin": True}
        if req.token == config.network.auth_token:
            user_id = user_store.get_admin_user_id()
        else:
            raise HTTPException(status_code=401, detail="Invalid token")

    user = user_store.get_user(user_id)
    return {
        "ok": True,
        "user_id": user_id,
        "user_name": user.name if user else "",
        "is_admin": user.is_admin if user else False,
    }


@router.get("/modes")
async def list_modes(user_id: str = Depends(verify_token)):
    """返回可用对话模式表，供前端渲染切换 UI（数据驱动，不在前端硬编码人格）。"""
    from ethan.core.modes import DEFAULT_MODE, MODES
    return {"modes": [
        {"key": m.key, "label": m.label, "icon": m.icon, "accent": m.accent, "blurb": m.blurb}
        for m in (DEFAULT_MODE, *MODES)
    ]}


@router.get("/sessions")
async def list_sessions(limit: int = 50, offset: int = 0, q: str | None = None,
                        source: str | None = None, mode: str | None = None,
                        hide_heartbeat: bool = False, hide_scheduled: bool = False,
                        hide_background: bool = False,
                        title_prefixes: str | None = None,
                        category: str | None = None,
                        has_images: bool = False,
                        user_id: str = Depends(verify_token)):
    store = await get_session_store()
    exclude_prefixes = []
    if hide_heartbeat:
        exclude_prefixes.append("[心跳]")
    if category not in (None, "", "scheduled"):
        raise HTTPException(400, "Invalid session category")
    scheduled = False if hide_scheduled else (True if category == "scheduled" else None)
    # 后台任务会话（background_task 工具建的独立会话）不参与常规会话列表：
    # 一次 deep-review 之类的任务会扇出多条，全部堆进侧边栏/全部会话会把正常对话挤没。
    # 其入口是 /background-tasks 任务中心 + 主会话顶部的任务条。
    if hide_background:
        exclude_prefixes.append("[后台]")
        exclude_prefixes.append("✅ [后台]")  # 已完成后被标记的前缀（见 background_task 完成回灌）
    include_prefixes = [p for p in (title_prefixes or "").split(",") if p] or None
    if q:
        # 搜索与过滤条件 AND 合成：分类/渠道/含图在搜索时同样生效，且支持分页
        sessions = await store.search(q, limit, offset=offset, source=source or "", mode=mode,
                                      exclude_title_prefixes=exclude_prefixes or None,
                                      include_title_prefixes=include_prefixes,
                                      has_images=has_images, scheduled=scheduled)
        total = await store.count_search(q, source=source or "", mode=mode,
                                         exclude_title_prefixes=exclude_prefixes or None,
                                         include_title_prefixes=include_prefixes,
                                         has_images=has_images, scheduled=scheduled)
    else:
        sessions = await store.list_recent(limit, offset, source=source or "", mode=mode,
                                           exclude_title_prefixes=exclude_prefixes or None,
                                           include_title_prefixes=include_prefixes,
                                           has_images=has_images, scheduled=scheduled)
        total = getattr(sessions, "total", len(sessions))
    return {"sessions": [
        {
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
        for s in sessions
    ], "total": total}


@router.post("/sessions")
async def create_session(model: str | None = None, mode: str | None = None, source: str | None = None, user_id: str = Depends(verify_token)):
    config = get_config()
    store = await get_session_store()
    session = await store.create(model or config.defaults.model, source=source or "web", mode=mode or "")
    return {"id": session.id, "title": session.title, "model": session.model, "mode": session.mode, "source": session.source, "is_scheduled": is_scheduled_session(session)}


@router.get("/sessions/pinned")
async def list_pinned(user_id: str = Depends(verify_token)):
    store = await get_session_store()
    sessions = await store.list_pinned()
    return {"sessions": [
        {
            "id": s.id,
            "title": s.title,
            "model": s.model,
            "created_at": s.created_at,
            "updated_at": s.updated_at,
            "source": getattr(s, "source", "web"),
            "is_scheduled": is_scheduled_session(s),
            "mode": getattr(s, "mode", "") or "",
            "pinned_at": s.pinned_at,
            "last_read_at": getattr(s, "last_read_at", 0) or 0,
        }
        for s in sessions
    ]}


# ── 会话归档（设置 → 数据管理）──────────────────────────────────────────────
# 注意：GET 归档路由必须注册在 /sessions/{session_id} 之前，否则 "archive"
# "archives" 会被当成 session id 吞掉（FastAPI 按注册顺序匹配，不做特异性排序）。


@router.get("/sessions/archive/preview")
async def archive_preview(days: int, user_id: str = Depends(verify_token)):
    """预览归档 N 天前的会话会命中多少，供前端确认弹窗展示。"""
    from ethan.memory.session_archive import preview_archive

    store = await get_session_store()
    try:
        return await preview_archive(store, days)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))


@router.post("/sessions/archive/run")
async def archive_run(req: ArchiveRunRequest, user_id: str = Depends(verify_token)):
    """执行归档：把 N 天前的未置顶会话备份到 archive/ 并从主库移除。

    置顶会话永不归档；快照与删除之间重新活跃的会话保留在主库（宁重勿丢）。
    """
    from ethan.memory.session_archive import archive_old_sessions

    store = await get_session_store()
    try:
        return await archive_old_sessions(store, req.days)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))


@router.get("/sessions/archives")
async def list_archives(user_id: str = Depends(verify_token)):
    """列出 archive/ 下的归档库（文件名含时间范围），恢复功能据此选文件。"""
    from ethan.memory.session_archive import list_archives as _list

    return {"archives": _list()}


@router.post("/sessions/{session_id}/read")
async def mark_session_read(session_id: str, user_id: str = Depends(verify_token)):
    """标记会话已读：未读水位（last_read_at）推进到 updated_at，消除侧边栏红点。

    幂等；返回 advanced 表示本次是否有实际推进（False = 本来就已读）。
    """
    store = await get_session_store()
    advanced = await store.mark_read(session_id)
    return {"ok": True, "advanced": advanced}


@router.get("/sessions/{session_id}")
async def get_session(
    session_id: str,
    limit: int | None = None,
    before: int | None = None,
    user_id: str = Depends(verify_token),
):
    """会话详情。

    limit/before 为分页参数（都省略 = 全量返回，兼容旧前端）：
    - limit：最多返回多少条消息（取最近 limit 条）
    - before：只取 id 小于它的消息（上滚加载更早一页时传上一页最旧那条的 id）

    响应额外带 `has_more` 与 `oldest_id`：前者表示还有更早的消息可加载，
    后者是本次返回的最旧一条的 id，前端下次上滚时把它当 before 传回来。
    """
    store = await get_session_store()
    paged = limit is not None or before is not None
    session = await store.load(session_id, limit=limit, before=before)
    if not session:
        raise HTTPException(status_code=404, detail="Session not found")
    from ethan.core.run_manager import RunManager

    _msgs = [m for m in session.messages if m.role in ("user", "assistant")]
    oldest_id = next((getattr(m, "id", None) for m in _msgs if getattr(m, "id", None)), None)
    has_more = False
    if paged and oldest_id is not None:
        # 「还有更早的」只可能在有 before 下界或取了整页时成立；实际按 id 再查一次最准，
        # 避免用 len(msgs)==limit 猜测（恰好整除时会多请求一次空页）。
        has_more = await store.has_more_messages(session_id, oldest_id)

    return {
        "id": session.id,
        "title": session.title,
        "model": session.model,
        "source": getattr(session, "source", "web"),
        "is_scheduled": is_scheduled_session(session),
        "mode": getattr(session, "mode", "") or "",
        "pinned_at": getattr(session, "pinned_at", 0) or 0,
        # 分页元信息：has_more=False 时前端不再继续上滚请求
        "has_more": has_more,
        "oldest_id": oldest_id,
        # 该会话是否有正在进行的生成（producer 未结束）。前端据此决定刷新后重连流。
        # 此处 session 已从当前用户的 store 取到（归属已确认），仍传 user_id 做纵深防御。
        "active_run": RunManager.instance().has_active(session_id, user_id=user_id),
        # 运行中「补充信息」待消费队列（DB 镜像，run 结束时清空）：
        # 前端刷新后在「调用可视化」区域上方重新展示，可删除。
        "pending_injected": getattr(session, "pending_injected", None) or [],
        # 外部内核自己的会话 id（DSH 的 session-xxx / Claude 的 UUID）。
        # 前端在标题下展示 + 提供复制，让用户能去命令行定位这条对话。
        # 原生内核下为空。
        "kernel_session_id": getattr(session, "kernel_session_id", "") or "",
        "kernel_kind": getattr(session, "kernel_kind", "") or "",
        "messages": [
            {
                "id": getattr(m, "id", None),
                "role": m.role,
                "content": m.content,
                "created_at": getattr(m, "created_at", None),
                "usage": getattr(m, "usage", None),
                "tool_steps": getattr(m, "tool_steps", None) or [],
                "intermediate_blob_id": getattr(m, "intermediate_blob_id", 0) or 0,
                "quote": getattr(m, "quote", None),
                "a2ui": getattr(m, "a2ui", None),
                "mcp_apps": getattr(m, "mcp_apps", None),
                "cards": getattr(m, "cards", None),
                "images": [
                    {"url": f"assets/images/{img['path']}", "media_type": img.get("media_type", "image/png")}
                    if "path" in img
                    else img
                    for img in (getattr(m, "images", None) or [])
                ],
                # 非图片附件元数据：只存路径不存正文，前端用 assetUrl() 拼
                # /api/assets/uploads/<rel_path> 访问（见 ethan/core/uploads.py）
                "files": getattr(m, "files", None) or [],
                "matched_skills": getattr(m, "matched_skills", None),
                "ttfb_ms": getattr(m, "ttfb_ms", None),
                "total_ms": getattr(m, "total_ms", None),
                "model": getattr(m, "model", None),
                "status": getattr(m, "status", "completed"),
                "error": getattr(m, "error", None) or "",
            }
            for m in _msgs
        ],
    }


@router.get("/sessions/{session_id}/messages/{message_id}/intermediate")
async def get_message_intermediate(session_id: str, message_id: int, user_id: str = Depends(verify_token)):
    store = await get_session_store()
    session = await store.load(session_id)
    if not session:
        raise HTTPException(status_code=404, detail="Session not found")
    belongs = any(getattr(m, "id", None) == message_id for m in session.messages)
    if not belongs:
        raise HTTPException(status_code=404, detail="Message not found in this session")
    blob = await store.load_intermediate_blob(message_id)
    if not blob:
        raise HTTPException(status_code=404, detail="Intermediate blob not found")
    if blob.get("missing"):
        raise HTTPException(status_code=410, detail="Intermediate blob file missing")
    return PlainTextResponse(blob["content"], media_type="text/markdown; charset=utf-8")


@router.delete("/sessions/{session_id}")
async def delete_session(session_id: str, user_id: str = Depends(verify_token)):
    store = await get_session_store()
    ok = await store.delete(session_id)
    if not ok:
        raise HTTPException(status_code=404, detail="Session not found")
    # 会话删除时清除其授权记忆，避免内存泄漏 + 同 id 复用时残留旧授权
    from ethan.core.consent import clear_session_grants
    clear_session_grants(session_id)
    return {"ok": True}


@router.delete("/sessions/{session_id}/messages/{message_id}")
async def delete_message(session_id: str, message_id: int, user_id: str = Depends(verify_token)):
    """删除会话中的单条消息（从存储中物理删除，后续对话不再带上其上下文）。"""
    store = await get_session_store()
    session = await store.load(session_id)
    if not session:
        raise HTTPException(status_code=404, detail="Session not found")
    # 确认消息归属该会话
    belongs = any(getattr(m, "id", None) == message_id for m in session.messages)
    if not belongs:
        raise HTTPException(status_code=404, detail="Message not found in this session")
    await store.delete_message_by_id(message_id)
    await store.touch(session_id)
    return {"ok": True}


class UpdateMessageRequest(BaseModel):
    content: str


@router.patch("/sessions/{session_id}/messages/{message_id}")
async def update_message(session_id: str, message_id: int, req: UpdateMessageRequest, user_id: str = Depends(verify_token)):
    """编辑消息正文（阅读模式编辑）。后续对话上下文使用编辑后的版本。"""
    store = await get_session_store()
    session = await store.load(session_id)
    if not session:
        raise HTTPException(status_code=404, detail="Session not found")
    belongs = any(getattr(m, "id", None) == message_id for m in session.messages)
    if not belongs:
        raise HTTPException(status_code=404, detail="Message not found in this session")
    ok = await store.update_message_content(message_id, req.content)
    if not ok:
        raise HTTPException(status_code=404, detail="Message not found")
    await store.touch(session_id)
    return {"ok": True}


class RenameSessionRequest(BaseModel):
    title: str | None = None
    mode: str | None = None
    model: str | None = None


@router.patch("/sessions/{session_id}")
async def rename_session(session_id: str, req: RenameSessionRequest, user_id: str = Depends(verify_token)):
    store = await get_session_store()
    if req.title is not None:
        title = req.title.strip()
        if not title:
            raise HTTPException(status_code=400, detail="Title cannot be empty")
        await store.update_title(session_id, title)
    # mode 可为空字符串（切回默认模式），故用 is not None 判断
    if req.mode is not None:
        await store.update_mode(session_id, req.mode)
    # model：用于「重名模型点击候选后写回」场景；前端通常传复合格式 `provider/id`
    if req.model is not None:
        await store.update_model(session_id, req.model)
    return {"ok": True}


@router.post("/sessions/{session_id}/pin")
async def pin_session(session_id: str, user_id: str = Depends(verify_token)):
    store = await get_session_store()
    await store.pin_session(session_id)
    return {"ok": True}


@router.delete("/sessions/{session_id}/pin")
async def unpin_session(session_id: str, user_id: str = Depends(verify_token)):
    store = await get_session_store()
    await store.unpin_session(session_id)
    return {"ok": True}



class BatchIdsRequest(BaseModel):
    ids: list[str]


class BatchDoneRequest(BaseModel):
    ids: list[str]
    done: bool = True  # True=标记完成（加 ✅），False=取消完成（去 ✅）


@router.post("/sessions/delete-batch")
async def delete_sessions_batch(req: BatchIdsRequest, user_id: str = Depends(verify_token)):
    """批量删除会话。返回真实删除数 deleted 与「列表已过期」的 missing 数。

    两者分开返回，前端才能提示"另有 N 个已不存在"，而不是把没删掉的静默吞掉
    （同 /models/delete-batch 的处理方式）。
    """
    if not req.ids:
        return {"ok": False, "error": "ids is empty", "deleted": 0, "missing": 0}
    store = await get_session_store()
    deleted_ids = await store.delete_many(req.ids)
    # 与单条删除一致：清掉会话授权记忆，避免内存泄漏 + 同 id 复用时残留旧授权
    from ethan.core.consent import clear_session_grants

    for sid in deleted_ids:
        clear_session_grants(sid)
    return {
        "ok": True,
        "deleted": len(deleted_ids),
        "missing": len(set(req.ids)) - len(deleted_ids),
    }


@router.post("/sessions/toggle-done-batch")
async def toggle_done_sessions_batch(req: BatchDoneRequest, user_id: str = Depends(verify_token)):
    """批量标记/取消「完成」。

    「完成」在数据层没有独立字段，是标题加 ✅ 前缀的约定（与单条按钮一致）。
    受保护前缀（[定时]/[后台]/[心跳]）不参与，避免破坏系统会话的识别。
    """
    from ethan.memory.session import _PROTECTED_PREFIXES

    if not req.ids:
        return {"ok": False, "error": "ids is empty", "updated": 0, "missing": 0, "skipped": 0}

    store = await get_session_store()
    uniq = list(dict.fromkeys(req.ids))
    updated = 0
    skipped = 0
    missing = 0
    for sid in uniq:
        session = await store.load(sid)
        if not session:
            missing += 1
            continue
        title = (session.title or "").strip()
        if title.startswith(_PROTECTED_PREFIXES):
            skipped += 1
            continue
        has_done = title.startswith("✅")
        if req.done == has_done:
            updated += 1  # 已是目标状态，幂等算成功
            continue
        if req.done:
            new_title = f"✅ {title}" if title else "✅ 新对话"
        else:
            # 只有 "✅" 时去掉前缀会变空串（后端 400），回退默认标题
            new_title = title.replace("✅", "", 1).strip() or "新对话"
        await store.update_title(sid, new_title)
        updated += 1

    return {
        "ok": True,
        "updated": updated,
        "missing": missing,
        "skipped": skipped,
    }


@router.post("/sessions/cleanup-trivial")
async def cleanup_trivial_sessions(user_id: str = Depends(verify_token)):
    """批量删除只含试探性消息的会话（hi/hello/测试/你是谁等）。"""
    store = await get_session_store()
    deleted, deleted_ids = await store.cleanup_trivial()
    return {"deleted": deleted, "deleted_ids": deleted_ids}


@router.post("/sessions/{session_id}/regen-title")
async def regen_title(session_id: str, user_id: str = Depends(verify_token)):
    """用廉价模型重新生成标题（用户手动触发，force 跳过已有标题保护）。"""
    from ethan.memory.session import _PROTECTED_PREFIXES, _generate_smart_title, _rule_title
    store = await get_session_store()
    session = await store.load(session_id)
    if not session:
        raise HTTPException(status_code=404, detail="Session not found")
    # 受保护标题（定时/后台/心跳）前缀承载结构含义，不可被覆盖
    if is_scheduled_session(session) or any(session.title.startswith(p) for p in _PROTECTED_PREFIXES):
        return {"ok": False, "title": session.title,
                "error": "受保护标题（定时/后台/心跳）不可重新生成"}
    # 先按确定性规则取名（/review 链接等），命中零成本
    first_user = next((m.content for m in session.messages if m.role == "user" and m.content), "")
    title = _rule_title(first_user) if first_user else None
    if not title:
        title = await _generate_smart_title(session.messages)
    if title:
        await store.update_title(session_id, title)
        return {"ok": True, "title": title}
    return {"ok": False, "title": session.title, "error": "标题生成失败"}

@router.post("/sessions/{session_id}/compact")
async def compact_session(session_id: str, user_id: str = Depends(verify_token)):
    """压缩会话历史：用廉价模型把旧对话压成摘要替换存储，保留最近一轮，释放上下文。

    供 Web 的 /compact 命令调用。返回 {ok, summary}，前端拿 summary 回显并刷新会话。
    """
    from ethan.core.services.session_ops import compact_session as _compact
    store = await get_session_store()
    summary = await _compact(store, session_id, get_config().defaults.model)
    return {"ok": True, "summary": summary}


@router.post("/sessions/{session_id}/summary")
async def summary_session(session_id: str, user_id: str = Depends(verify_token)):
    """对当前对话生成结构化总结（只读，不修改会话历史）。

    供 Web 的 /summary 命令调用。返回 {ok, summary}。
    """
    from ethan.core.services.session_ops import summary_session as _summary
    store = await get_session_store()
    result = await _summary(store, session_id, get_config().defaults.model)
    return {"ok": True, "summary": result}

@router.get("/sessions/{session_id}/messages/{message_id}/tool-raw")
async def get_tool_raw(session_id: str, message_id: int,
                       index: int = 0, tool_call_id: str | None = None,
                       field: str = "args",
                       user_id: str = Depends(verify_token)):
    """返回工具调用的原始参数或结果（未压缩、未截断）。"""
    store = await get_session_store()
    session = await store.load(session_id)
    if not session:
        raise HTTPException(status_code=404, detail="Session not found")

    # 找到目标消息
    msg = None
    for m in session.messages:
        if getattr(m, "id", None) == message_id:
            msg = m
            break
    if msg is None:
        raise HTTPException(status_code=404, detail="Message not found in this session")

    tool_calls = getattr(msg, "tool_calls", None) or []
    if not tool_calls:
        raise HTTPException(status_code=404, detail="Message has no tool_calls")

    # 优先按 tool_call_id 匹配，回退到 index
    tc = None
    if tool_call_id:
        for t in tool_calls:
            if getattr(t, "id", None) == tool_call_id:
                tc = t
                break
    if tc is None:
        if index < 0 or index >= len(tool_calls):
            raise HTTPException(status_code=404, detail="tool_calls index out of range")
        tc = tool_calls[index]

    result = {}
    tc_id = getattr(tc, "id", None)

    if field in ("args", "both"):
        args = getattr(tc, "arguments", None)
        if args is None:
            result["args"] = "{}"
        elif isinstance(args, str):
            # 尝试格式化 JSON 字符串
            try:
                result["args"] = json.dumps(json.loads(args), ensure_ascii=False, indent=2)
            except (json.JSONDecodeError, TypeError):
                result["args"] = args
        else:
            result["args"] = json.dumps(args, ensure_ascii=False, indent=2)

    if field in ("result", "both"):
        # 在后续消息中找到 tool role 且 tool_call_id 匹配的消息
        tool_msg = None
        if tc_id:
            for m in session.messages:
                if getattr(m, "role", None) == "tool" and getattr(m, "tool_call_id", None) == tc_id:
                    tool_msg = m
                    break
        if tool_msg is None:
            if field == "result":
                raise HTTPException(status_code=404, detail="Tool result message not found")
            result["result"] = None
        else:
            result["result"] = tool_msg.content

    if not result:
        raise HTTPException(status_code=400, detail=f"Invalid field: {field}. Use args, result, or both.")

    return result
