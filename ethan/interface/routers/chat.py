"""chat 路由：/health, /poll, /chat, /reconnect, /stop。"""
from __future__ import annotations

import asyncio
import ipaddress
import logging
import types as _types

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import StreamingResponse

from ethan import __version__
from ethan.core.run_manager import RunManager
from ethan.memory.session import get_session_store, retry_on_db_locked
from ethan.providers.base import Message

from . import resume as _resume
from .deps import create_agent, verify_token
from .helpers import (
    _friendly_error,
    _persist_images_to_disk,
    _resolve_images_for_llm,
    _setup_error_stream,
    _status_for_setup_error,
    _with_quote,
)
from .producers import _run_delegate_generation, _run_generation

# 底部会把 _build_resume_summary / resume_from_message 用 chat.py 的 globals 重新绑定，
# 它们引用的名字（调用 prepare_resume、注解 ResumeConfirmation）必须在本模块可见，
# 否则 HTTP 路由会在 NameError / PydanticUserError 上 500。
# 静态检查看不到重绑定后的引用，F401 是误报，必须 noqa，否则 pre-commit 的
# ruff --fix 会把这行删掉、把 resume 端点改坏。
from .resume import ResumeConfirmation, prepare_resume  # noqa: F401
from .schemas import ChatRequest, ChatResponse, InjectRequest
from .sse import _sse_from_run
from .supplement_images import router as supplement_images_router

router = APIRouter()
router.include_router(supplement_images_router)

logger = logging.getLogger(__name__)


def _emit_resume_summary(run, summary: str) -> None:
    """按字符分片把「中断前进度反思总结」推给前端（模拟流式输出），结束后加一个空行分隔。

    不进模型上下文，只是用户端看到的 assistant 消息首段文本；模型自己也会在
    working 滑窗里看到这条已出现在对话历史中的 assistant 行，相当于零成本把反思
    摘要并入模型下一轮的可参考上下文。
    """
    # 12 字左右一块，既能让用户看到流式打字感，又不会 SSE 事件太多。
    chunk_size = 12
    for i in range(0, len(summary), chunk_size):
        run.emit({"content": summary[i : i + chunk_size]})
    # 用两个换行把总结段和后续模型生成的正文断开
    run.emit({"content": "\n\n"})

# 本地/私有网络来源：auto_consent 仅允许来自这些地址的请求生效。
# 回环：直连宿主机（127.0.0.1）；私有网段：docker 网桥（172.16/12）、局域网（192.168/16、10/8）。
_LOOPBACK_HOSTS = {"127.0.0.1", "::1", "localhost"}

# 仅放行 RFC1918 三段，不用 ip.is_private（后者还含 CGNAT 100.64/10、链路本地 169.254/16 等）
_PRIVATE_NETWORKS = [
    ipaddress.ip_network("10.0.0.0/8"),
    ipaddress.ip_network("172.16.0.0/12"),
    ipaddress.ip_network("192.168.0.0/16"),
]


def _is_local(request: Request) -> bool:
    """请求是否来自本地回环或 RFC1918 私有网段。

    docker 部署下容器看到的 client.host 是网桥 IP（如 172.17.0.1），不是 127.0.0.1，
    单纯检查回环会误伤合法的本地访问。加入三段私有网段后，公网来源仍被挡住。
    用 TCP 直连地址（request.client.host），不信任 X-Forwarded-For —— 后者可被
    客户端伪造。client 为 None（异常情况）时按非本地处理（更安全）。
    """
    client = request.client
    if client is None:
        return False
    host = client.host
    if host in _LOOPBACK_HOSTS:
        return True
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        return False
    return ip.is_loopback or any(ip in net for net in _PRIVATE_NETWORKS)


async def _direct_stream(agent, messages: list, *, save_assistant=None):
    """Direct LLM streaming: skip agent loop, no tools, no skills. Fastest path.

    save_assistant 可选：传入 coroutine 工厂，形如 `(text, err=None)`，成功时
    err 为 None、出错时带错误原因。给 direct=true + session_id 场景提供与正常
    chat 一致的落库行为（会话列表能看到摘要/翻译的内容）。

    用户消息不在这里落库：调用方（chat 路由）已把它提前统一落库——早于本函数，
    因此回复失败时用户那句也不会丢。故本函数只负责助手消息。

    出错时也要落库：过去只在 `not saw_error and full` 才存助手消息，于是
    provider 失败时这条 direct 会话在库里只剩用户那句，刷新后整轮对话消失。
    现在只要有部分产出、或发生过错误就存，并带上 interrupted 状态 + 错误原因，
    与 producers.py 的异常路径行为对齐。

    TODO(绕过抽象层): 这里直接访问 agent._provider 私有属性，跳过了 agent.stream_chat 包装的
    图片剥离、工具注入、指数退避错误重试等兜底。翻译/摘要场景不涉及多模态/重试故暂可接受；
    如后续 direct 也需要多模态或稳定重试，应改调用 agent 层公开方法。
    """
    import json

    full = ""
    saw_error = False
    err_text = ""
    try:
        async for chunk in agent._provider.stream_chat(messages, tools=None, system=None):
            if chunk.content:
                full += chunk.content
                yield f"data: {json.dumps({'content': chunk.content})}\n\n"
        yield f"data: {json.dumps({'done': True})}\n\n"
    except Exception as e:
        saw_error = True
        err_text = str(e)
        yield f"data: {json.dumps({'error': err_text})}\n\n"

    # 出错也要落库：有部分产出存部分产出 + interrupted 状态和错误原因；
    # 即便一个字都没产出，也存一条带 error 的 assistant 行，保证这轮对话
    # 在会话列表里留下一段可回看的过程（用户消息已由调用方提前落库）。
    if save_assistant and (full or saw_error):
        try:
            await save_assistant(full, err_text if saw_error else None)
        except Exception as e:  # noqa: BLE001
            import logging as _log
            _log.getLogger(__name__).warning("direct save_assistant failed: %s", e)


# ── Health / Poll ────────────────────────────────────────────────


@router.get("/health")
async def health():
    # 前端用于存活检测 + 获取版本号 + agent_name（左上角标题）。
    # 无需 auth：前端在登录前也要能检测服务是否存活。
    from ethan.core.config import get_config
    cfg = get_config()
    return {
        "status": "ok",
        "version": __version__,
        "agent_name": cfg.defaults.agent_name or "Ethan",
    }


@router.get("/poll")
async def poll(hide_heartbeat: bool = False, hide_scheduled: bool = False,
               user_id: str = Depends(verify_token)):
    store = await get_session_store()
    exclude_prefixes = []
    if hide_heartbeat:
        exclude_prefixes.append("[心跳]")
    sessions = await store.list_recent(
        50, exclude_title_prefixes=exclude_prefixes or None,
        scheduled=False if hide_scheduled else None,
    )
    from ethan.memory.session_classification import is_scheduled_session
    rm = RunManager.instance()
    return {
        "sessions": [
            {
                "id": s.id,
                "title": s.title,
                "model": s.model,
                "updated_at": s.updated_at,
                "source": getattr(s, "source", "web"),
                "is_scheduled": is_scheduled_session(s),
                "mode": getattr(s, "mode", "") or "",
                "pinned_at": getattr(s, "pinned_at", 0) or 0,
                "last_read_at": getattr(s, "last_read_at", 0) or 0,
            }
            for s in sessions
        ],
        # active_sessions 保持「与本次会话切片同口径」的既有契约：侧边栏用
        # hide_scheduled/hide_heartbeat 轮询，活跃点也要按同样过滤口径展示。
        "active_sessions": [s.id for s in sessions if rm.has_active(s.id, user_id)],
        # 权威全集（不经过 recent-50 切片、不做标题前缀过滤）：供聊天页的
        # 僵尸 streaming 对账使用——会话滑出切片后切片口径会漏报，可能把
        # 仍在跑的会话误判为已结束。
        "active_sessions_all": rm.active_session_ids(user_id),
    }


# ── Chat ─────────────────────────────────────────────────────────


@router.post("/chat")
async def chat(req: ChatRequest, request: Request, user_id: str = Depends(verify_token)):
    from ethan.core.context import set_session_id

    # 未传 session_id 时自动生成，确保所有对话都持久化到会话列表
    if not req.session_id:
        from ethan.core.config import get_config as _get_config
        from ethan.memory.session import _generate_id
        req.session_id = _generate_id()
        # 立即在 DB 创建 session 记录，避免后续 save_message 外键约束失败
        store = await get_session_store()
        await store.create_with_id(req.session_id, req.model or _get_config().defaults.model,
                                   source=req.channel or "web", mode=req.mode or "")

    set_session_id(req.session_id)  # browser 工具按对话隔离/授权

    # 多用户数据库可能撞出相同 session_id。全局 RunManager 只按 id 索引，
    # 必须在写用户消息/建 agent 之前拒绝接管他人正在生成的会话。
    if req.session_id:
        active_run = RunManager.instance().get(req.session_id)
        if (
            active_run is not None
            and not active_run.done
            and active_run.user_id
            and active_run.user_id != user_id
        ):
            raise HTTPException(status_code=403, detail="该会话正在由其他用户生成，不能接管")

    # 定时任务运行中收到新消息时，复用既有会话串行语义排队等待当前任务完成，
    # 不取消正在执行的定时任务（显式 /stop 仍可随时中止）。
    if req.session_id and not req.direct and not req.btw:
        manager = RunManager.instance()
        active_same_user = manager.get(req.session_id, user_id=user_id)
        if (
            active_same_user is not None
            and not active_same_user.done
            and active_same_user.run_kind == "schedule"
        ) or manager.is_session_locked(req.session_id):
            lock = manager.session_lock(req.session_id)
            if req.stream:
                async def _queued_stream():
                    async with lock:
                        while True:
                            cur = manager.get(req.session_id, user_id=user_id)
                            if cur is None or cur.done:
                                break
                            if await request.is_disconnected():
                                return
                            try:
                                await asyncio.wait_for(cur.wait_done(), timeout=5.0)
                            except asyncio.TimeoutError:
                                yield ": keepalive\n\n"
                        if await request.is_disconnected():
                            return
                        resp = await _execute_chat_request(req, request, user_id)
                    async for chunk in resp.body_iterator:
                        yield chunk

                return StreamingResponse(
                    _queued_stream(),
                    media_type="text/event-stream",
                    headers={
                        "Cache-Control": "no-cache",
                        "X-Accel-Buffering": "no",
                        "X-Session-Id": req.session_id,
                    },
                )
            async with lock:
                while True:
                    cur = manager.get(req.session_id, user_id=user_id)
                    if cur is None or cur.done:
                        break
                    if await request.is_disconnected():
                        from fastapi import Response
                        return Response(status_code=499)
                    try:
                        await asyncio.wait_for(cur.wait_done(), timeout=5.0)
                    except asyncio.TimeoutError:
                        continue
                if await request.is_disconnected():
                    from fastapi import Response
                    return Response(status_code=499)
                return await _execute_chat_request(req, request, user_id)

    return await _execute_chat_request(req, request, user_id)


async def _execute_chat_request(req: ChatRequest, request: Request, user_id: str):

    # 用户消息「先落库，再建 agent」：落库必须早于任何可能失败的步骤。
    # 过去这件事放在下面 try 块里、且在 create_agent 之后，于是 provider 未配置
    # api_key / model 非法等「建 agent 失败」的场景下，用户消息根本没进库 ——
    # 前端刷新后从后端拉消息列表，那条 query 就凭空消失了（用户反馈：
    # 「回复失败，连我发的 query 都找不回」）。这里把它前移并单独兜底：
    # 落库失败（如 DB 初始化异常）不阻断生成，只记日志。
    if req.session_id and req.messages:
        try:
            store = await get_session_store()
            # 确保 session 记录存在（前端竞态或外部入口直接带 id 进来时可能没有）。
            existing = await store.load(req.session_id)
            if not existing:
                from ethan.core.config import get_config as _gc
                await store.create_with_id(req.session_id, req.model or _gc().defaults.model,
                                           source=req.channel or "web", mode=req.mode or "")
            _raw_user = next(
                (m for m in reversed(req.messages) if m.get("role") == "user"), None
            )
            if _raw_user is not None:
                # 非图片附件：从上一步的上传暂存区（uploads/_pending/）归属到本会话，
                # 返回的是规范化后的元数据（含改写过的 path/rel_path）。
                # 传的是前端给的原始项（dict 或裸文件名），不是 _raw_user 本身。
                from ethan.core.uploads import adopt_uploads

                _files = adopt_uploads(req.session_id, _raw_user.get("files") or [])
                _um = Message(
                    role="user",
                    content=_raw_user.get("content", ""),
                    images=_raw_user.get("images") or [],
                    cards=_raw_user.get("cards"),
                    quote=_raw_user.get("quote"),
                    files=_files or None,
                )
                # 图片持久化到本地文件，DB 只存路径
                if _um.images:
                    _persist_images_to_disk(_um, req.session_id)
                # 把引用信息附到消息上一起持久化，刷新后仍能渲染引用气泡
                if req.quote and req.quote.get("content"):
                    _um.quote = req.quote
                # save_message 持久化 path 格式图片（含切分分段）；
                # 不再恢复原始 base64 —— 切分后的分段需原样流入 _resolve_images_for_llm
                await store.save_message(req.session_id, _um)
        except Exception as e:  # noqa: BLE001
            logger.exception("持久化用户消息失败（不阻断生成）session=%s: %s", req.session_id, e)

    # 请求建立阶段（建 agent / 开会话库 / 拼历史上下文）整体兜底。
    # 这段过去裸奔，任一步抛错都会冒泡成 FastAPI 默认 500，前端只显示生硬的
    # "Chat failed: 500"。首次使用时最容易在这里踩坑（如 ~/.ethan 目录/DB 初始化、
    # provider 未配置导致 create_agent 失败等）。这里统一转成友好错误：
    #   stream 模式 → 返回一个只含 error 事件的 SSE 流，前端按普通错误气泡渲染；
    #   非 stream 模式 → 返回带 friendly detail 的 500。
    try:
        agent = create_agent(req.model, channel=req.channel, user_id=user_id, mode=req.mode)
        if req.session_id:
            agent.session_id = req.session_id
        if req.runtime_context:
            if agent.runtime_context:
                agent.runtime_context = agent.runtime_context + "\n\n" + req.runtime_context
            else:
                agent.runtime_context = req.runtime_context
        messages = [
            Message(
                role=m["role"],
                content=m.get("content", ""),
                images=m.get("images") or [],
                cards=m.get("cards"),
                quote=m.get("quote"),
                files=m.get("files") or None,
            )
            for m in req.messages
        ]

        store = await get_session_store()

        if req.session_id:
            # 注意：用户消息已在上面「先落库」阶段持久化，这里不再重复 save。
            # 只需取回 session_obj 供下面标题逻辑判断当前标题。
            session_obj = await store.load(req.session_id)
            # 首轮对话立即写标题：避免"新对话"残留很久，也避免前端本地 placeholderTitle
            # 被 3s 会话列表轮询覆盖回"新对话"。与 completions.py / repl_stream.py 初始化思路对齐。
            # 策略（仅首轮生效）：
            #   - /review 命令：按命名规则解析出 "#xx owner/repo code review"，立即写库。
            #     规则标题是确定性的、零 LLM 成本，只要当前标题不是受保护前缀就写——
            #     即便前一条消息已写了占位标题也升级为规则标题。
            #   - 普通首条 query：内容量足够（≥10 中文等价字、或英文单词≥6）→ 立即用
            #     _auto_title（清洗 + 40 字截断）写 DB 标题，不等模型智能标题；
            #     若太短（你好/hi/测试）则保留"新对话"，等第二轮智能标题，避免把毫无
            #     信息的"你好"作为永久标题。
            #   - 只有纯图片等零文本场景才不写（保持"新对话"，等后续消息或模型标题）。
            user_text = (req.messages[-1].get("content", "") if req.messages else "").strip()
            early_title = None
            if user_text:
                from ethan.memory.session import _rule_title
                early_title = _rule_title(user_text)
            from ethan.memory.session import _PROTECTED_PREFIXES
            from ethan.memory.session_classification import is_scheduled_session
            _protected = is_scheduled_session(session_obj) or any(
                getattr(session_obj, "title", "").startswith(p) for p in _PROTECTED_PREFIXES
            )
            # 规则标题优先：命中即写（未受保护、且尚未是同一条规则标题）
            if early_title and not _protected and getattr(session_obj, "title", "") != early_title:
                await store.update_title(req.session_id, early_title)
            elif (not _protected) and (
                (not getattr(session_obj, "title", "")) or getattr(session_obj, "title", "") == "新对话"
            ):
                if user_text:
                    from ethan.memory.session import _auto_title, _count_content
                    # 阈值：中文等价字≥10 或 英文单词≥6 视为有信息量。
                    # 阈值为什么不是 3/4？因为用户明确反馈"先发了 query 很久标题还是新对话"，
                    # 说明用户不想等模型智能标题；但太短的问候语直接当标题又很丑（"你好"/"hi"），
                    # 所以只提前写"看起来能当标题"的长度。
                    cjk = len(__import__("re").findall(r'[\u4e00-\u9fff\u3040-\u309f\u30a0-\u30ff\uac00-\ud7af]', user_text))
                    non_cjk = __import__("re").sub(r'[\u4e00-\u9fff\u3040-\u309f\u30a0-\u30ff\uac00-\ud7af]', ' ', user_text)
                    en_words = len([w for w in non_cjk.split() if w and any(c.isalnum() for c in w)])
                    if cjk >= 10 or en_words >= 6 or _count_content(user_text) >= 10:
                        init = _auto_title([Message(role="user", content=user_text)])
                        if init and init != "新对话":
                            await store.update_title(req.session_id, init)
            # 持久化对话模式：退出再进入保持当前模式
            if req.mode:
                await store.update_mode(req.session_id, req.mode)

        if req.session_id and not req.btw:
            from ethan.core.modes import resolve_mode
            from ethan.memory.working import WorkingMemory

            session = await store.load(req.session_id)
            history = session.messages if session else []

            if resolve_mode(req.mode or "").minimal:
                # 精简模式：不带历史上下文，只带当前消息 + 引用的那条消息。
                # 若引用了某条消息，则把那条的 tool 调用列表与产出文件路径也附上。
                from ethan.interface.routers.helpers import _enrich_quote_for_minimal

                current_user = messages[-1]
                if req.quote and req.quote.get("content"):
                    messages = [_enrich_quote_for_minimal(history, req.quote, current_user)]
                else:
                    messages = [_with_quote(current_user, req.quote)]
            else:
                # 长期记忆由 agent system prompt 的 <memory_context> 统一注入，
                # 这里只保留会话内 hot 滑窗，不再重复注入 cold facts 伪消息对
                memory = WorkingMemory.from_history(history, hot_size=10)

                current_user = _with_quote(messages[-1], req.quote)
                messages = memory.build_context() + [current_user]
            # 历史消息中的图片从 {path} 格式解析为 {data} base64（LLM 需要）
            _resolve_images_for_llm(messages)
        elif req.btw and messages:
            # /btw：只带本条消息，不带任何历史
            messages = [_with_quote(messages[-1], req.quote)]
        elif req.quote and messages and messages[-1].role == "user":
            messages[-1] = _with_quote(messages[-1], req.quote)
    except Exception as e:
        friendly = _friendly_error(e, None)
        logger.exception("chat 请求建立失败 session=%s: %s", req.session_id, e)
        if req.resume_summary:
            raise  # Resume caller releases its CAS claim on setup failure.
        if req.stream:
            return StreamingResponse(
                _setup_error_stream(friendly, req.session_id or ""),
                media_type="text/event-stream",
                headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
            )
        # 客户端类错误（配置缺失 / 参数非法）映射为 4xx，让 client 能精准区分，
        # 其余按 500 处理。
        raise HTTPException(status_code=_status_for_setup_error(e), detail=friendly)

    if req.stream:
        # (0) Direct 模式：跳过 agent loop，直调 LLM 流式输出。
        #     适用于浏览器扩展的翻译、摘要等无需工具/技能的轻量请求。
        #     用户消息已由上面「先落库」阶段统一下盘（不能再在 _direct_stream 里
        #     存一次，否则同一条 query 会重复入库），这里只挂存助手消息的回调。
        if req.direct:
            save_assistant_cb = None
            if req.session_id:
                _local_store = await get_session_store()
                async def _save_assistant(full_text: str, err: str | None = None):
                    s = _local_store
                    m = Message(
                        role="assistant",
                        content=full_text,
                        model=agent._provider.model,
                        status="interrupted" if err else "completed",
                        error=err or None,
                    )
                    await s.save_message(req.session_id, m)
                    await s.touch(req.session_id)
                save_assistant_cb = _save_assistant
            return StreamingResponse(
                _direct_stream(agent, messages,
                               save_assistant=save_assistant_cb),
                media_type="text/event-stream",
                headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
            )

        # (2) 镜像会话续接：source=codex/claude/opencode 的临时委派会话，用户直接发消息
        #     时把消息当新 prompt 续接对应 coding agent（resume），过程实时推回该会话。
        from ethan.acp import get_mirror_info
        minfo = get_mirror_info(req.session_id or "", user_id=user_id)
        if minfo and req.session_id:
            prompt = (req.messages[-1].get("content", "") if req.messages else "").strip()
            run = RunManager.instance().create(req.session_id, user_id=user_id)
            run.attach_task(asyncio.create_task(
                _run_delegate_generation(run, prompt, minfo["agent"], minfo["cwd"],
                                         store, req.session_id, user_id)
            ))
            return StreamingResponse(
                _sse_from_run(run),
                media_type="text/event-stream",
                headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
            )

        # (3) 普通 chat：生成与连接解耦——把 agent.stream_chat 放进后台 producer 任务，
        # 事件写入 ChatRun 缓冲并扇出给订阅者。SSE 响应只是一个订阅者，断开（刷新）只退订，
        # 不影响 producer——生成照常跑完并入库。刷新后可经 GET /chat/{id}/stream 重连回放。
        from ethan.core.consent import SuperConsentProvider, WebConsentProvider

        # 安全约束：auto_consent 会自动批准普通工具授权（含 shell 执行），相当于在
        # 用户主机上放开任意命令执行。绝不能单方面信任请求体里的 auto_consent 字段——
        # 否则 token 一旦泄露（XSS / 日志 / 配置文件），远程攻击者即可构造请求静默
        # 执行任意脚本（RCE）。因此强制限定：仅当请求来自本地回环或 RFC1918 私有网段
        # 时才允许生效，公网来源一律降级为 WebConsentProvider（逐项弹窗确认）。
        # 注：私有网段放行是为了支持 docker 部署（容器内看到的 client 是网桥 IP）。
        # 破坏性命令（consent_destructive=True，如 rm -rf）即使用户开启超级权限也仍
        # 弹窗确认——用户就在屏幕前，交还用户拍板，而非静默拒绝；其余高危（sudo 等）
        # 在超级权限下自动放行。
        from ethan.core.run_recovery import RECOVERY_CONSENT
        consent = RECOVERY_CONSENT.get()
        if consent is not None:
            pass  # Internal recovery context, never sourced from the request body.
        elif req.auto_consent and _is_local(request):
            consent = SuperConsentProvider(session_id=req.session_id or "")
        else:
            consent = WebConsentProvider(session_id=req.session_id or "")
        manager = RunManager.instance()
        run = manager.create(req.session_id or "", consent=consent, user_id=user_id)
        # 客户端请求了 auto_consent 但来源非本地：上方安全约束已强制降级为逐项弹窗，
        # 显式下发信号让客户端提示，避免「开关亮着却仍弹窗」被当成功能坏了
        if req.auto_consent and not _is_local(request):
            run.emit({"auto_consent_degraded": True})
        # 继续执行：先把进度反思总结按字符分片 emit，呈现为 assistant 消息首段输出，
        # 视觉上就是「系统先总结已做的事，再继续往下做」——给用户确认续跑确实基于旧进度，
        # 也是给模型自己一个可回看的反思锚点（模型首条 assistant 消息就已包含进度摘要，
        # 进入 working 后能读到，不额外占上下文窗口）。
        if req.resume_summary:
            _emit_resume_summary(run, req.resume_summary)
        run.attach_task(asyncio.create_task(
            _run_generation(
                run,
                agent,
                messages,
                store,
                req.session_id,
                user_id,
                consent,
                mode=req.mode,
                requested_model=req.model or "",
            )
        ))
        return StreamingResponse(
            _sse_from_run(run),
            media_type="text/event-stream",
            headers={
                "Cache-Control": "no-cache",
                "X-Accel-Buffering": "no",
                "X-Session-Id": req.session_id or "",
            },
        )

    checkpoint = None
    checkpoint_row = None
    previous_checkpoint = getattr(agent, "_checkpoint_callback", None)
    if req.session_id and hasattr(store, "persist_run_checkpoint"):
        from ethan.core.run_checkpoint import RunCheckpointRecorder
        checkpoint_row = await store.save_message(req.session_id, Message("assistant", "", status="running"))
        checkpoint = RunCheckpointRecorder(store, req.session_id, checkpoint_row, messages)
        await checkpoint({"kind": "created"})
        agent._checkpoint_callback = checkpoint
    # 非流式路径：用户消息已落库，标题也在提交后第一时间后台生成，不等整轮结束。
    if req.session_id:
        from .tasks import _maybe_regen_title as _early_regen_title
        asyncio.create_task(_early_regen_title(req.session_id))

    # 非流式路径也必须安装 consent provider：agent.chat 的工具授权阶段会读取它。
    # auto_consent 沿用与流式分支一致的来源限制（仅本地/私有网段生效）；
    # WebConsentProvider 在非流式下没有 SSE 弹窗通道，需授权的操作会被快速拒绝。
    from ethan.core.consent import (
        SuperConsentProvider,
        WebConsentProvider,
        get_consent_provider,
        set_consent_provider,
    )

    consent = (
        SuperConsentProvider(session_id=req.session_id or "")
        if req.auto_consent and _is_local(request)
        else WebConsentProvider(session_id=req.session_id or "")
    )
    previous_consent = get_consent_provider()
    set_consent_provider(consent)
    try:
        response = await agent.chat(messages)
    except BaseException:
        if checkpoint is not None:
            await asyncio.shield(checkpoint.finish("interrupted"))
            await asyncio.shield(store.update_message_status(checkpoint_row, "interrupted"))
        raise
    finally:
        agent._checkpoint_callback = previous_checkpoint
        set_consent_provider(previous_consent)

    if req.session_id:
        response.model = agent._provider.model
        if checkpoint_row is not None:
            await store.update_message(checkpoint_row, req.session_id, response)
            # 提前收尾（承诺动作却未执行、补偿一次仍如此）：response.status 已由
            # agent.chat 置为 incomplete，检查点 phase 必须一致，不能硬写 completed。
            await checkpoint.finish(getattr(response, "status", "completed") or "completed")
        else:
            await store.save_message(req.session_id, response)
        await store.touch(req.session_id)

    # 浏览器 session 清理：关闭本次对话创建的所有 browser tab group
    from .producers import _close_browser_sessions
    await _close_browser_sessions(req.session_id)

    # 非流式路径也要触发记忆沉淀/技能生成，与 stream 分支(producers)行为对齐——
    # 否则走非流式 API 的客户端永远不会产生记忆和 episode。
    if req.session_id:
        from .tasks import _maybe_consolidate, _maybe_generate_skill
        asyncio.create_task(_maybe_consolidate(req.session_id, agent._provider.model, user_id, mode=req.mode))
        asyncio.create_task(_maybe_generate_skill(req.session_id, agent._provider.model, user_id))

    return ChatResponse(
        content=response.content,
        model=agent._provider.model,
        usage={
            "input": agent.usage.input_tokens,
            "output": agent.usage.output_tokens,
            "cache": agent.usage.cache_tokens,
        },
        session_id=req.session_id,
    )


@router.get("/chat/{session_id}/stream")
async def reconnect_stream(
    session_id: str,
    request: Request,
    run_id: str | None = None,
    user_id: str = Depends(verify_token),
):
    """重连一个仍在进行的生成：按 Last-Event-ID 回放增量 + 继续实时推送。

    无活跃 run（已结束或从未开始）返回 204，前端据此走普通 fetchSession 拿落库结果。
    传 user_id 校验会话归属——不属于当前用户的 session_id 一律当作不存在（204），
    防止任意已登录用户凭 session_id attach 到他人正在生成的实时流（IDOR）。
    """
    from fastapi import Response

    from ethan.core.run_manager import RunManager
    try:
        after_event_id = int(request.headers.get("Last-Event-ID", "0"))
    except ValueError:
        after_event_id = 0
    after_event_id = max(0, after_event_id)
    # 数字游标必须绑定具体 run；否则同会话新 run 会把它当自己的游标，
    # 直接把新一轮开头的事件吞掉。前端始终先取到 run_id 再带游标重连。
    if after_event_id > 0 and not run_id:
        raise HTTPException(status_code=400, detail="Last-Event-ID 必须与 run_id 一起使用")
    run = RunManager.instance().get(session_id, user_id=user_id)
    if run is None or (run_id is not None and run.run_id != run_id):
        # 游标属于某一次具体运行。旧 run 已结束且同会话已开新 run 时，返回冲突，
        # 防止前端把旧游标套到新任务、静默吞掉新一轮的事件。
        return Response(status_code=409 if run is not None else 204)
    return StreamingResponse(
        _sse_from_run(run, after_event_id=after_event_id),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@router.post("/chat/{session_id}/stop")
async def stop_generation(session_id: str, user_id: str = Depends(verify_token)):
    """停止某 session 进行中的生成。已生成的部分内容会被保存并标记 [已停止]。

    返回 {ok, stopped}：stopped=True 表示确实停了一个进行中的 run；
    False 表示没有进行中的 run（可能刚好结束）。user_id 校验归属，防跨用户停别人的任务。
    """
    from ethan.core.run_manager import RunManager
    stopped = RunManager.instance().stop(session_id, user_id=user_id)
    return {"ok": True, "stopped": stopped}


@router.post("/chat/{session_id}/retry-now")
async def retry_now(session_id: str, user_id: str = Depends(verify_token)):
    """用户在「Ns 后第 x/y 次重试」倒计时上点「立即重试」。

    只提前结束当前退避等待，不取消生成、不丢已产出内容；下一次上游尝试仍由
    provider 重试循环发起。返回 {ok, skipped}：skipped=False 表示没有可接收信号
    的活跃 run（可能倒计时刚好结束），前端可据此静默或提示。user_id 校验归属。
    """
    from ethan.core.run_manager import RunManager
    skipped = RunManager.instance().retry_now(session_id, user_id=user_id)
    return {"ok": True, "skipped": skipped}


@router.post("/chat/{session_id}/tool/{tool_call_id}/cancel")
async def cancel_tool(session_id: str, tool_call_id: str, user_id: str = Depends(verify_token)):
    """取消单个工具调用（不影响整轮生成）。

    被取消的工具结果回灌为「用户已取消」，由 LLM 决定下一步（重试/换工具/直接回答）。
    返回 {ok, cancelled}：cancelled=True 表示找到了正在执行的工具 task 并已取消。
    user_id 校验归属，防跨用户取消别人的工具。
    """
    from ethan.core.run_manager import RunManager
    cancelled = RunManager.instance().cancel_tool(session_id, tool_call_id, user_id=user_id)
    return {"ok": True, "cancelled": cancelled}


@router.post("/chat/{session_id}/inject")
async def inject_message(session_id: str, req: InjectRequest, user_id: str = Depends(verify_token)):
    """运行中向当前 session 的 Agent 上下文「补充信息」。

    信息会塞入 ChatRun 的 inbox，agent loop 下一轮调模型前会 append 到 working 末尾
    （即 prompt 结尾处），以 `[用户运行中补充]：...` 形式呈现给模型。
    仅当该 session 有活跃 run（未 done）时生效；run 已结束返回 409。
    user_id 校验归属，防跨用户注入。
    """
    from ethan.core.run_manager import RunManager
    run = RunManager.instance().get(session_id, user_id=user_id)
    if run is None or run.done:
        raise HTTPException(status_code=409, detail="当前没有进行中的任务，无法补充信息")
    content = (req.content or "").strip()
    if not content:
        raise HTTPException(status_code=400, detail="补充信息不能为空")
    import uuid

    inj_id = f"inj_{uuid.uuid4().hex[:8]}"
    run.inject({"id": inj_id, "content": content})
    # 广播给所有订阅端（含事件缓冲，断线重连回放也能补齐）：
    # 前端在「调用可视化」区域上方展示这条待处理的补充信息，处理前可删除。
    run.emit({"injected_added": {"id": inj_id, "content": content}})
    # DB 持久化镜像：页面刷新 / 进程重启后仍能看到未消费的补充信息
    try:
        store = await get_session_store()
        await retry_on_db_locked(store.save_pending_injected, session_id, run.durable_pending_injected())
    except Exception:
        logger.exception("持久化补充信息失败 session=%s inj=%s", session_id, inj_id)
    return {"ok": True, "queued": True, "id": inj_id}


@router.delete("/chat/{session_id}/inject/{inj_id}")
async def delete_injected_message(session_id: str, inj_id: str, user_id: str = Depends(verify_token)):
    """删除一条尚未被消费的「补充信息」（前端待处理区点 ×）。

    仅从待消费队列移除，模型下一轮不会再读到；已消费的不受影响
    （仍保留在工具时间线的 injected 信息里）。user_id 校验归属。
    """
    from ethan.core.run_manager import RunManager
    run = RunManager.instance().get(session_id, user_id=user_id)
    if run is None or run.done:
        raise HTTPException(status_code=409, detail="当前没有进行中的任务")
    if inj_id in run.supplement_image_assets or not run.remove_injected(inj_id):
        raise HTTPException(status_code=404, detail="该补充信息不存在或已被处理")
    run.emit({"injected_removed": inj_id})
    try:
        store = await get_session_store()
        await retry_on_db_locked(store.save_pending_injected, session_id, run.durable_pending_injected())
    except Exception:
        logger.exception("同步补充信息删除失败 session=%s inj=%s", session_id, inj_id)
    return {"ok": True}



for _name in ("_build_resume_summary", "resume_from_message"):
    _fn = getattr(_resume, _name)
    _bound = _types.FunctionType(_fn.__code__, globals(), _fn.__name__, _fn.__defaults__, _fn.__closure__)
    _bound.__kwdefaults__ = _fn.__kwdefaults__
    _bound.__annotations__ = _fn.__annotations__
    globals()[_name] = _bound
router.post("/chat/{session_id}/resume/{message_id}")(globals()["resume_from_message"])
