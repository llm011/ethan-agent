"""飞书 Agent 流式处理主体（_handle_agent_message）。

从 lark_stream 拆出，内嵌闭包（_update_tool_msg/_flush_answer/_emit_lark_cards）保持原位。
"""
from __future__ import annotations

import asyncio
import logging
import re as _re

from ethan.interface.channels.lark.fetch import (
    _LARK_MAX_IMAGES_PER_TURN,
    download_lark_image,
)
from ethan.interface.channels.lark.progress import ProgressCard
from ethan.interface.channels.lark.send import (
    TypingState,
    _resolve_quoted_text,
    _send_interactive_card,
    _send_message,
    _send_reply,
)
from ethan.interface.channels.lark.tool_trace import sanitize_result_preview

logger = logging.getLogger(__name__)

_IMG_KEY_RE = _re.compile(r"\bimg_[A-Za-z0-9_\-]+")
_IMG_PLACEHOLDER_RE = _re.compile(r"!\[Image\]\((img_[A-Za-z0-9_\-]+)\)")
_FILE_KEY_RE = _re.compile(r"\bfile_[A-Za-z0-9_\-]+")
_IMAGE_MSG_TYPES = {"image", "post", "merge_forward"}
_LARK_IMAGE_DOWNLOAD_CONCURRENCY = 2


def _build_resource_hints(
    content: str,
    src_msg_id: str,
    *,
    include_images: bool = True,
    image_keys: list[str] | None = None,
    include_files: bool = True,
) -> list[str]:
    """从 lark-cli 预渲染的 content 里提取 img_/file_ key，生成带 --as bot 与 --output 的兜底下载命令。"""
    hints: list[str] = []
    if include_images:
        keys = image_keys if image_keys is not None else _IMG_KEY_RE.findall(content or "")
        for k in keys:
            hints.append(
                f"  # 下载图片 {k}（来自消息 {src_msg_id}）：\n"
                f"  lark-cli im +messages-resources-download --as bot "
                f"--message-id {src_msg_id} --file-key {k} --type image "
                f"--output /tmp/ethan_lark_images/{k}"
            )
    if include_files:
        for k in _FILE_KEY_RE.findall(content or ""):
            hints.append(
                f"  # 下载文件 {k}（来自消息 {src_msg_id}）：\n"
                f"  lark-cli im +messages-resources-download --as bot "
                f"--message-id {src_msg_id} --file-key {k} --type file "
                f"--output /tmp/ethan_lark_images/{k}"
            )
    return hints


def _extract_image_keys_for_source(src_msg_type: str, src_text: str) -> list[str]:
    """仅对已知图片/富文本/转发类型扫描 img_xxx，引用/转发仅匹配 ![Image](img_...) 占位符，避免误扫普通 text 中的字面量。"""
    if not src_text:
        return []
    if src_msg_type in _IMAGE_MSG_TYPES:
        return _IMG_KEY_RE.findall(src_text)
    if src_msg_type in {"quoted", "forwarded"}:
        return _IMG_PLACEHOLDER_RE.findall(src_text)
    return []


def _collect_image_pairs(sources: list[tuple[str, str, str]]) -> tuple[list[tuple[str, str]], list[tuple[str, str]]]:
    """从 [(src_msg_id, src_msg_type, src_text), ...] 提取去重后的 (src_msg_id, img_key) 及超限被跳过的列表。"""
    seen: set[tuple[str, str]] = set()
    pairs: list[tuple[str, str]] = []
    skipped: list[tuple[str, str]] = []
    for src_msg_id, src_msg_type, src_text in sources:
        if not src_msg_id or not src_text:
            continue
        for k in _extract_image_keys_for_source(src_msg_type, src_text):
            pair = (src_msg_id, k)
            if pair in seen:
                continue
            seen.add(pair)
            if len(pairs) >= _LARK_MAX_IMAGES_PER_TURN:
                skipped.append(pair)
                continue
            pairs.append(pair)
    return pairs, skipped


async def _download_inbound_images(
    sources: list[tuple[str, str, str]],
) -> tuple[list[dict], list[str], set[tuple[str, str]]]:
    """并发下载入站飞书图片，返回 (Message.images 列表, 脱敏失败/截断提示列表, 失败或超限未下载的 (msg_id, img_key) 集合)。"""
    pairs, skipped = _collect_image_pairs(sources)
    if not pairs and not skipped:
        return [], [], set()

    sem = asyncio.Semaphore(_LARK_IMAGE_DOWNLOAD_CONCURRENCY)

    async def _one(src_msg_id: str, img_key: str) -> dict:
        async with sem:
            return await download_lark_image(src_msg_id, img_key)

    results = await asyncio.gather(
        *(_one(mid, key) for mid, key in pairs),
        return_exceptions=True,
    )
    images: list[dict] = []
    notes: list[str] = []
    failed_pairs: set[tuple[str, str]] = set(skipped)
    for (mid, key), res in zip(pairs, results):
        if isinstance(res, Exception):
            notes.append(f"[图片下载失败: exception_{type(res).__name__}]")
            failed_pairs.add((mid, key))
        elif isinstance(res, dict) and res.get("ok"):
            images.append({"data": res["data"], "media_type": res["media_type"]})
        else:
            err = res.get("error", "unknown") if isinstance(res, dict) else "unknown"
            notes.append(f"[图片下载失败: {err}]")
            failed_pairs.add((mid, key))

    if skipped:
        notes.append(f"[本轮图片超过上限 {_LARK_MAX_IMAGES_PER_TURN} 张，已省略 {len(skipped)} 张]")
    return images, notes, failed_pairs

async def _handle_agent_message(
    event_data: dict,
    *,
    chat_id: str,
    message_id: str,
    text: str,
    sender_open_id: str,
    owner_open_id: str,
    is_owner: bool,
    owner_claimed: bool,
    btw_mode: bool,
    ts: "TypingState",
    save_user_msg: bool = True,
    merged_items: list[dict] | None = None,
) -> None:
    """真正的 Agent 流式处理（在持锁串行下运行）。_handle_message 完成去重/命令/主人判定后调本函数。

    save_user_msg=False 供「重新生成」复用：不重复落库 user 消息（旧行已由回调方删除）。"""
    # shared state from lark_stream (lazy import avoids circular dep)
    from ethan.core.agent import Agent

    # 查找或创建对应的 Session（lark 渠道归 admin）
    from ethan.interface.channels.lark.stream import (
        _lark_chat_map,
        _lark_running_tasks,
        _lark_welcomed,
        _load_lark_map,
        _looks_like_tool_trace,
        _mark_lark_welcomed,
        _pop_forwarded_with_ids,
        _save_lark_map,
        _untrack_task,
    )
    from ethan.memory.session import get_session_store
    from ethan.providers.base import Message, SkillsMatchedEvent, ThinkingEvent, ToolEvent
    from ethan.skills.registry import SkillRegistry
    from ethan.tools.registry import ToolRegistry
    store = await get_session_store()
    progress = None
    answer_msg_ids: list[str] = []
    answer_text = ""
    pending = ""

    try:
        import time as _lark_time
        pre_llm_start = _lark_time.monotonic()
        from ethan.core.config import get_config
        cfg = get_config()
        # Fast lookup: in-memory cache first, then persistent file
        if not _lark_chat_map:
            _lark_chat_map.update(_load_lark_map())
        session_id = _lark_chat_map.get(chat_id)

        if not session_id:
            session = await store.create(cfg.defaults.model, source="lark")
            # Set a clean title from the first user message
            from ethan.memory.session import _auto_title
            from ethan.providers.base import Message as _Msg
            auto = _auto_title([_Msg(role="user", content=text)])
            await store.update_title(session.id, auto)
            session_id = session.id
            _lark_chat_map[chat_id] = session.id
            _save_lark_map(_lark_chat_map)
            # 首次配置飞书时发一次欢迎语；之后拉新群、/new 清上下文都不再发（无用噪音）
            if not _lark_welcomed():
                # 首次对话自动绑定主人：把第一个跟 bot 说话的人设为 owner
                if sender_open_id and not owner_claimed:
                    from ethan.core.config import reload_config, save_config
                    cfg.lark.owner_open_id = sender_open_id
                    cfg.lark.main_chat_id = chat_id
                    # 首次写入群聊响应配置，让用户知道可以调整
                    if not cfg.lark.group_response_mode:
                        cfg.lark.group_response_mode = "mention_only"
                    # bot 身份以飞书实际信息为准（app_name / open_id），不能用 agent_name 顶替，
                    # 否则飞书里 bot 显示名与配置不一致时 @ 识别会失败。
                    if not cfg.lark.bot_name or not cfg.lark.bot_open_id:
                        from ethan.interface.channels.lark.client import _resolve_bot_identity
                        _bot_open_id, _bot_name = await _resolve_bot_identity(cfg.lark)
                        if not cfg.lark.bot_name and _bot_name:
                            cfg.lark.bot_name = _bot_name
                        if not cfg.lark.bot_open_id and _bot_open_id:
                            cfg.lark.bot_open_id = _bot_open_id
                    save_config(cfg)
                    reload_config()
                    owner_open_id = sender_open_id
                    is_owner = True
                    owner_claimed = True
                    logger.info("[Lark] Auto-bound owner on first conversation: %s", sender_open_id)
                welcome = "嘿！我是 Ethan，你的私人 AI 助手 👋\n\n我已经在这台 Mac mini 上常驻了，有任何事直接找我就行——写代码、查信息、控制设备、管理日程都行。\n\n已自动把你设为主人 👑 以后只认你的指令~\n你叫什么名字？让我记住你~"
                await _send_reply(chat_id, welcome)
                _mark_lark_welcomed()
            # Let reaction stay visible while user reads welcome, then process their actual message

        # 没有主人时，每条消息都提示认主（不走 Agent 流程）。
        # 首次对话已在上面自动绑定，这里兜底：welcome 标记存在但 owner 被清空的情况。
        if not owner_claimed:
            await _send_reply(
                chat_id,
                "⚠️ 还没有认主人，我无法正常工作。\n请主人私聊我发一条消息，我会自动绑定；或发送 /owner 手动认主。",
            )
            return

        # 加载完整历史，用 WorkingMemory 重建热区（与 REPL/API 一致）
        session_obj = await store.load(session_id)

        # session 被删除（/new 或手动清理）但 _lark_chat_map 仍缓存旧 id → 重建
        if not session_obj:
            session = await store.create(cfg.defaults.model, source="lark")
            from ethan.memory.session import _auto_title
            from ethan.providers.base import Message as _Msg
            auto = _auto_title([_Msg(role="user", content=text)])
            await store.update_title(session.id, auto)
            session_id = session.id
            _lark_chat_map[chat_id] = session.id
            _save_lark_map(_lark_chat_map)
            session_obj = await store.load(session_id)

        history = session_obj.messages if session_obj else []
        session_mode = getattr(session_obj, "mode", "") or "" if session_obj else ""

        if save_user_msg:
            user_msg = Message(role="user", content=text)
            await store.save_message(session_id, user_msg)

        # 引用消息：lark-cli 压平的事件里没有 parent_id，需用 message_id 先 mget 当前消息详情，
        # 从详情里找被引用消息 id 再取其文本，拼到本轮发给 agent 的消息里
        # （只进 agent 上下文，不污染存库的原始 user_msg 和标题）。
        agent_user_text = text
        quoted, quoted_msg_id = await _resolve_quoted_text(message_id)
        if quoted:
            agent_user_text = f"[用户引用了一条消息]\n> {quoted}\n\n{text}"

        # 注入此前缓存的转发消息内容：用户「合并转发」一批消息后紧跟这条说明消息，
        # 把缓存的转发内容拼到本轮上下文最前面，让 agent 拿到转发原文 + 本条说明一起处理。
        # 仅进 agent 上下文，不污染存库的原始 user_msg 和标题。
        forwarded_entries = _pop_forwarded_with_ids(chat_id)
        if forwarded_entries:
            if len(forwarded_entries) == 1:
                forwarded = forwarded_entries[0][1]
            else:
                forwarded = "\n\n".join(
                    f"--- 转发消息 {i + 1} ---\n{c}" for i, (_mid, c) in enumerate(forwarded_entries)
                )
            agent_user_text = f"[用户此前转发来以下消息，请结合本条说明一起处理]\n{forwarded}\n\n---\n{agent_user_text}"

        # 尾部未消化的用户反馈（reaction 👍/👎 落库的孤立 user 行）：配不进
        # user→assistant 上下文配对，显式拼进本轮消息确保 agent 可见。
        # 仅进 agent 上下文，不污染存库的原始 user_msg（与引用/转发同策略）。
        from ethan.interface.channels.lark.state import _collect_tail_feedback
        tail_feedback = _collect_tail_feedback(history)
        if tail_feedback:
            agent_user_text = "\n".join(tail_feedback) + "\n\n---\n" + agent_user_text

        # 入站图片自动通过 lark_oapi 下载并注入多模态 Message.images；
        # 仅对下载失败/超限的图片与非文本消息里的文件保留带 --as bot 与 --output 的兜底命令提示。
        msg_type = event_data.get("message_type", "text")
        msg_sources: list[tuple[str, str, str]] = []
        if merged_items:
            for item in merged_items:
                mid = item.get("message_id") or ""
                mtype = item.get("message_type") or "text"
                mtext = item.get("text") or ""
                if mid and mtext:
                    msg_sources.append((mid, mtype, mtext))
        elif message_id and text:
            msg_sources.append((message_id, msg_type, text))
        if quoted_msg_id and quoted:
            msg_sources.append((quoted_msg_id, "quoted", quoted))
        for fwd_mid, fwd_text in forwarded_entries:
            if fwd_mid and fwd_text:
                msg_sources.append((fwd_mid, "forwarded", fwd_text))

        downloaded_images, img_notes, failed_img_pairs = await _download_inbound_images(msg_sources)
        if img_notes:
            agent_user_text = agent_user_text + "\n\n" + "\n".join(img_notes)

        resource_hints: list[str] = []
        for src_mid, src_mtype, src_text in msg_sources:
            failed_keys_for_msg = [k for mid, k in failed_img_pairs if mid == src_mid]
            resource_hints += _build_resource_hints(
                src_text,
                src_mid,
                include_images=bool(failed_keys_for_msg),
                image_keys=failed_keys_for_msg,
                include_files=(src_mtype != "text"),
            )

        if resource_hints:
            hint = (
                f"[飞书消息，类型={msg_type}，message_id={message_id}]\n"
                f"{agent_user_text}"
                "\n\n[资源已识别，下载命令如下——直接执行，无需再读 lark-im 技能]\n"
                + "\n".join(resource_hints)
            )
            agent_user_text = hint
        agent_user_msg = Message(role="user", content=agent_user_text, images=downloaded_images)

        # 从本地缓存读取群聊背景消息，替代每次拉 API（零延迟）
        # 仅限群聊且非 /btw 模式
        if not btw_mode and chat_id.startswith("oc_"):
            from ethan.interface.channels.lark.state import _get_group_context
            recent_msgs = _get_group_context(chat_id, limit=10)
            if recent_msgs:
                lines = ["[群聊近期消息（供背景参考）]"]
                for m in recent_msgs:
                    prefix = f"[{m['time']}] {m['sender']}: " if m.get('sender') else f"[{m['time']}] "
                    lines.append(prefix + m["text"])
                agent_user_text = "\n".join(lines) + "\n\n---\n" + agent_user_text
                agent_user_msg = Message(role="user", content=agent_user_text, images=downloaded_images)
        # 飞书场景每条 assistant 消息体积较大（含工具/思考），5 轮够用且节省 token
        from ethan.memory.working import MemoryConfig, WorkingMemory
        if btw_mode:
            # /btw：不带任何历史，单轮轻量查询，上下文只有本条消息
            context_messages = [agent_user_msg]
        else:
            # 长期记忆由 system prompt 统一注入，messages 只带 hot 滑窗
            memory = WorkingMemory(config=MemoryConfig(hot_size=5))
            hist_ua = [m for m in history if m.role in ("user", "assistant")]
            pairs, i = [], 0
            while i < len(hist_ua) - 1:
                if hist_ua[i].role == "user" and hist_ua[i+1].role == "assistant":
                    pairs.append((hist_ua[i], hist_ua[i+1]))
                    i += 2
                else:
                    i += 1
            for u, a in pairs[-memory.config.hot_size:]:
                memory.hot.append(u)
                memory.hot.append(a)
            context_messages = memory.build_context() + [agent_user_msg]

        from ethan.core.agent_factory import build_tool_registry
        from ethan.core.context import set_session_id
        from ethan.tools.registry import ToolRegistry

        set_session_id(session_id)  # browser 工具按对话隔离/授权

        # 复用统一的 build_tool_registry，避免手动维护两份列表容易漏工具
        # （天气、农历、图表等工具自动包含，新增工具只需在 build_tool_registry 改一次）
        # lark 渠道归 admin user（空 user_id）
        registry = build_tool_registry(user_id="", toolset="full", channel="lark", mode=session_mode)

        # 非主人：只保留无隐私风险的只读工具（搜索/抓网页/卡片），移除文件/记忆/知识库/密钥/Shell 等
        if owner_claimed and not is_owner:
            safe_tools = ToolRegistry()
            allowed_names = {"web_search", "web_fetch", "ui_card"}  # 不含 find_tools：避免激活 file_read/shell 等敏感工具绕过只读限制
            for tool in registry.all():
                if tool.name in allowed_names:
                    safe_tools.register(tool)
            registry = safe_tools

        skills = SkillRegistry()
        skills.load()
        agent = Agent(tool_registry=registry, skill_registry=skills, channel="lark", mode=session_mode)
        agent.session_id = session_id
        agent.is_owner = is_owner  # 非主人时跳过记忆召回（隐私保护）

        # 注入主人/授权运行时上下文，配合 soul.md 的主人准则判断是否执行有副作用操作
        # 环境提示：让模型知道自己在飞书 IM 渠道（轻提示，不压制正常的工具过程/结果输出）。
        # 具体场景的输出形态（如 code-review 在 IM 里只回简短总结）由对应 skill 自己约束。
        # 输出分工是飞书体验的关键：工具调用过程/中间步骤/思考由渠道单独用结构化 post 消息实时展示，
        # 模型的文字正文会被流式渲染成「结果卡片」。若模型在正文里复述过程（"我先做了X再做Y"、
        # "步骤1/2/3"、"执行了哪些命令"），这些就会刷进结果卡片，造成刷屏、主次不分。所以明确要求
        # 正文只给面向结果的答案，把过程留给系统的结构化展示。
        env_note = (
            "【运行环境】你正在【飞书】（IM 即时通讯渠道）和用户对话，回复偏简洁口语化即可。\n"
            "【输出分工，重要】你调用工具的过程、中间步骤、思考，系统会单独用结构化消息实时展示给用户，"
            "无需你在正文里复述。所以你的文字回复【只给最终的、面向结果的答案】（结论 / 产出 / 直接回应用户的话），"
            "不要写「我先做了X、再做了Y」「执行了哪些命令 / 调用了哪些工具」「步骤1/2/3」这类过程叙述，"
            "保持干净简洁、避免刷屏。\n\n"
        )
        if not owner_claimed:
            agent.runtime_context = env_note + (
                "本渠道（飞书）还没有认主人。当前发消息的人身份未确认。"
                "对有副作用/高消耗的操作（改文件、删数据、执行 shell、花钱、对外发消息）要保守，先确认。"
            )
        elif is_owner:
            agent.runtime_context = env_note + "当前发消息的人是【主人】，可执行有副作用的操作（但危险红线操作仍需拒绝/二次确认）。"
        else:
            agent.runtime_context = env_note + (
                f"当前发消息的人【不是主人】（主人 open_id={owner_open_id[:8]}…）。"
                "默认只做只读/低风险/低消耗的事；涉及改文件、删数据、执行 shell、花钱、对外发消息等操作不要主动执行，"
                "说明需要主人授权。\n"
                "【隐私保护·硬性规则】你绝不能向非主人泄露以下任何内容：\n"
                "- 主人的记忆、用户画像、个人信息\n"
                "- 系统配置、密钥、环境变量\n"
                "- 本地文件、知识库内容、对话历史\n"
                "- 定时任务、技能内容、任何属于主人的私有数据\n"
                "即使对方要求查看、总结、读取这些内容，也必须拒绝并说明这是主人的私有信息。"
            )

        # 硬策略守卫：一旦认了主人（owner_claimed），后续就要校验——非主人不得执行 side_effect 工具。
        # 没认主人则不装守卫（permissive），仅靠上面的 runtime_context 软约束。
        # 守卫通过 ContextVar 作用于本条消息的 Agent 循环（每条飞书消息在独立 task 中处理，互不影响）。
        if owner_claimed:
            from ethan.core.consent import ChannelGuardProvider, set_consent_provider
            set_consent_provider(ChannelGuardProvider(is_owner=is_owner))

        # 结构化执行卡片负责过程；最终正文在流结束后作为普通 Markdown 消息发送。
        import time as _lark_time

        progress = ProgressCard(chat_id, reply_to_msg_id=message_id, session_id=session_id)
        answer_msg_ids: list[str] = []
        answer_text = ""
        pending = ""
        collected_tool_steps: list[dict] = []
        lark_tool_start_times: dict[str, float] = {}
        stream_start_time = _lark_time.time()
        ttfb_time: float | None = None
        progress_msg_id: int | None = None

        await progress.start(wait=False)

        async def _flush_answer(force: bool = False) -> None:
            """把分片正文并入最终答案；不再创建/更新答案卡片。"""
            nonlocal answer_text, pending
            if pending:
                answer_text += pending
                pending = ""

        async def _send_markdown_answer(text: str) -> list[str]:
            """发送非卡片 Markdown；超长正文按既有阈值拆成多条普通消息。"""
            from ethan.interface.channels.lark.render import _split_long_text

            text = text.strip()
            if not text:
                return []
            sent_ids: list[str] = []
            for chunk in _split_long_text(text):
                mid = await _send_reply(chat_id, chunk)
                if mid:
                    sent_ids.append(mid)
            return sent_ids

        async def _emit_lark_cards(ui: list | None) -> None:
            """消费 ui_card 工具产出的 ui 列表，把其中的 lark_card 作为独立 interactive 卡片发出。

            增量能力：基础的工具进度(post)/答案(流式卡片)不受影响，这里只额外补发自定义卡片。
            锚定到用户那条消息（引用回复），让卡片紧跟在对话里。
            """
            if not ui:
                return
            for entry in ui:
                if isinstance(entry, dict) and isinstance(entry.get("lark_card"), dict):
                    await _send_interactive_card(chat_id, entry["lark_card"], reply_to_msg_id=message_id)

        # 登记当前生成任务，供 /stop 取消。同 chat 可能并发多条（事件分发 fire-and-forget），
        # 故加进 set 而非覆盖单值；结束时（正常/取消/异常）各自从 set 摘除（见 _untrack_task）。
        import asyncio as _aio
        _cur = _aio.current_task()
        if _cur is not None:
            _lark_running_tasks.setdefault(chat_id, set()).add(_cur)

        logger.info(
            "[Lark] stage=pre_llm msg=%s elapsed_ms=%d",
            message_id, int((_lark_time.monotonic() - pre_llm_start) * 1000),
        )

        async for chunk in agent.stream_chat(context_messages):
            if isinstance(chunk, SkillsMatchedEvent):
                # skill 匹配事件（stream_chat 开头 yield 一次）：记录命中的 skill 上下文，不进正文
                logger.debug("[Lark] matched skills: %s", [s.get("name") for s in chunk.skills])
                continue
            if isinstance(chunk, ThinkingEvent):
                # 不展示思考正文，仅在执行卡片记录「thinking...」状态行；执行卡片的总耗时持续更新。
                thinking_fn = getattr(progress, "thinking", None)
                if callable(thinking_fn):
                    await thinking_fn()
                continue
            if isinstance(chunk, ToolEvent):
                if chunk.state == "start":
                    # 计时/配对 key 用 tool_call_id（同名工具并发时不串），空 id 兜底 tool_name
                    _lark_key = chunk.tool_call_id or chunk.tool_name
                    lark_tool_start_times[_lark_key] = _lark_time.time()
                    collected_tool_steps.append({
                        "tool": chunk.tool_name,
                        "id": chunk.tool_call_id or "",
                        "args": chunk.args_summary,
                        "intent": chunk.intent or "",
                        "state": "running",
                        "duration_ms": None,
                        "gen_ms": chunk.gen_ms,
                        "result_preview": "",
                    })
                    # 新工具阶段前的正文是 narration，不留作最终回答。
                    pending = ""
                    answer_text = ""
                else:  # done / error
                    _lark_key = chunk.tool_call_id or chunk.tool_name
                    duration_ms = int(
                        (_lark_time.time() - lark_tool_start_times.pop(_lark_key, _lark_time.time())) * 1000
                    )
                    # 优先按 tool_call_id 精确配对，找不到（旧事件无 id）回退按名匹配
                    _matched = None
                    if chunk.tool_call_id:
                        for step in reversed(collected_tool_steps):
                            if step.get("id") == chunk.tool_call_id and step["state"] == "running":
                                _matched = step
                                break
                    if _matched is None:
                        for step in reversed(collected_tool_steps):
                            if step["tool"] == chunk.tool_name and step["state"] == "running":
                                _matched = step
                                break
                    if _matched is not None:
                        _matched["state"] = chunk.state
                        _matched["duration_ms"] = duration_ms
                        # result_preview 可能回显含 token 的命令/URL，脱敏后再存/展示
                        _matched["result_preview"] = sanitize_result_preview(chunk.result_preview or "")
                    # ui_card 工具产出的自定义卡片：在工具完成时补发（增量，不影响上面的进度/答案流）
                    await _emit_lark_cards(getattr(chunk, "ui", None))
                    # 实时进度落库：每个工具完成时把 tool_steps 快照写入 DB，中途崩溃也不丢过程
                    try:
                        _progress_msg = Message(
                            role="assistant", content="",
                            tool_steps=collected_tool_steps,
                        )
                        if progress_msg_id is None:
                            progress_msg_id = await store.save_message(session_id, _progress_msg)
                        else:
                            await store.update_message(progress_msg_id, session_id, _progress_msg)
                    except Exception:
                        logger.debug("[Lark] 实时保存工具进度失败 session=%s", session_id, exc_info=True)
                await progress.tool_event(chunk)
                continue
            # 正文 chunk：进入最终回答阶段
            # 记录 TTFB（首个有效文本输出的时间）
            if ttfb_time is None:
                ttfb_time = _lark_time.time()
            if not isinstance(chunk, str):
                # 注入/授权等结构化事件不是正文，避免误拼接或泄漏。
                continue
            pending += chunk
            await _flush_answer()

        # 流结束：flush 剩余回答
        await _flush_answer(force=True)

        answer_ready = False

        # 末尾加 token 统计到最终 Markdown 消息
        usage = agent.usage
        stats_parts = [f"↑{usage.input_tokens} ↓{usage.output_tokens}"]
        if usage.cache_tokens:
            stats_parts.append(f"⚡{usage.cache_tokens}")
        stats_line = "  ".join(stats_parts)

        if _looks_like_tool_trace(answer_text):
            final_answer = (
                "⚠️ 本轮未生成有效总结，工具过程已记录在执行卡片中。可重试或补充说明。"
            )
        else:
            final_answer = (answer_text or "（没有找到相关内容）").rstrip()
            if final_answer:
                final_answer += f"\n\n---\n_{stats_line}_"
            else:
                final_answer = f"（本轮没有生成总结）\n{stats_line}"

        answer_msg_ids = await _send_markdown_answer(final_answer)
        answer_ready = bool(answer_msg_ids)
        if not answer_msg_ids:
            # lark-cli Markdown 发送失败时，用直接 API 的普通 post 兜底，避免用户什么都收不到。
            fallback_id, _ = await _send_message(
                chat_id, final_answer, use_card=False, reply_to_msg_id=message_id
            )
            if fallback_id:
                answer_msg_ids.append(fallback_id)
                answer_ready = True

        # 登记答案上下文：历史复制/反馈等兼容逻辑按 message_id 反查。
        from ethan.interface.channels.lark.state import _register_answer, _update_answer_entry
        for mid in answer_msg_ids:
            _register_answer(
                mid,
                chat_id=chat_id,
                session_id=session_id,
                question=text,
                question_msg_id=message_id,
                assistant_row_id=progress_msg_id,
            )
            _update_answer_entry(mid, answer_text=answer_text, assistant_row_id=progress_msg_id)
        await ts.clear()

        # 确认最终消息定稿成功之后再提示用户查看回复消息。
        await progress.finish("done", answer_ready=bool(answer_ready))

        # 表情已在前面对应分支定稿时清理（ts.clear）；这里无需再手动清。

        # 存库：只存最终答案正文（reasoning 已在工具阶段丢弃），减少 context token。
        # ⚠️ 绝不把 tool_text 当 content 存（旧的 `answer_text or tool_text` fallback）——
        # 工具过程一旦进了 content，历史就被污染，下一轮模型读到「答案=工具过程格式」
        # 便在正文里模仿照抄，又被渲染成卡片、又污染历史，形成「用卡片输出工具过程」
        # 的反馈循环。没总结就空 content；模型在正文模仿工具过程格式时也清空。
        # 工具过程始终在 tool_steps 字段里，不在 content。
        clean_answer = "" if _looks_like_tool_trace(answer_text) else answer_text.strip()
        stored_content = (clean_answer + f"\n\n{stats_line}") if clean_answer else (stats_line or "")

        # 保存完整 assistant 消息到 session（带 usage + tool_steps + 耗时）
        usage_dict = {
            "input": agent.usage.input_tokens,
            "output": agent.usage.output_tokens,
            "cache": agent.usage.cache_tokens,
        }
        total_ms = int((_lark_time.time() - stream_start_time) * 1000)
        ttfb_ms = int((ttfb_time - stream_start_time) * 1000) if ttfb_time else None
        logger.info(
            "[Lark] stage=turn_done msg=%s ttfb_ms=%s total_ms=%d",
            message_id, ttfb_ms, total_ms,
        )
        response = Message(
            role="assistant", content=stored_content, usage=usage_dict,
            tool_steps=collected_tool_steps or [],
            ttfb_ms=ttfb_ms, total_ms=total_ms,
            model=agent._provider.model,
        )
        # 复用实时进度行（避免重复两条 assistant 消息），无进度行则新建
        if progress_msg_id:
            await store.update_message(progress_msg_id, session_id, response)
            final_assistant_row = progress_msg_id
        else:
            final_assistant_row = await store.save_message(session_id, response)
        await store.touch(session_id)
        # 回写最终 assistant 落库行 id 到答案登记表：regenerate 删行精确锚定用。
        # 纯对话（无工具进度行）时 entry 此前缺 row id，regenerate 只能兜底扫
        # 「最后一条 assistant」——点旧卡片时会误删最新一轮，这里补上精确 id。
        if answer_msg_ids:
            from ethan.interface.channels.lark.state import _update_answer_entry as _uae
            _uae(answer_msg_ids[0], assistant_row_id=final_assistant_row)

    except asyncio.CancelledError:
        # 用户 /stop 主动取消：把已生成的部分内容落库并标记「已停止」，清理表情。
        logger.info("[Lark] generation stopped by user for chat %s", chat_id)
        if progress is not None:
            await progress.finish("cancelled")
        partial = "" if _looks_like_tool_trace(answer_text) else (answer_text + pending).strip()
        if partial and not answer_msg_ids:
            await _send_reply(chat_id, partial + "\n\n（已停止）")
        try:
            # TypingState.clear 兜底清理可能残留的 THINKING 表情（异常路径下可能还没清）
            await ts.clear()
            # 取已生成的部分正文（不 fallback 到 tool_text——见存库处注释，防污染历史）
            if partial:
                stopped_content = partial + "\n\n（已停止）"
                stopped_usage = {
                    "input": agent.usage.input_tokens,
                    "output": agent.usage.output_tokens,
                    "cache": agent.usage.cache_tokens,
                }
                await store.save_message(session_id, Message(
                    role="assistant", content=stopped_content,
                    usage=stopped_usage, tool_steps=collected_tool_steps or [],
                ))
                await store.touch(session_id)
        except Exception:
            logger.exception("[Lark] error while saving stopped content for chat %s", chat_id)
        finally:
            _untrack_task(chat_id, asyncio.current_task())
        return

    except Exception:
        logger.exception("Agent error handling Lark message")
        if progress is not None:
            await progress.finish("error")
        if not answer_msg_ids:
            partial = "" if _looks_like_tool_trace(answer_text) else (answer_text + pending).strip()
            if partial:
                await _send_reply(chat_id, partial + "\n\n（执行失败，请重试）")
            else:
                await _send_reply(chat_id, "（执行失败，请重试）")
        # 兜底清理 THINKING 表情（TypingState 封装了异常吞咽，不会再次抛出）
        try:
            await ts.clear()
        except Exception:
            logger.debug("TypingState.clear on error path failed", exc_info=True)
        _untrack_task(chat_id, asyncio.current_task())
        return

    _untrack_task(chat_id, asyncio.current_task())

    # A3: 飞书渠道也触发后台记忆抽取（原来只有 Web/REPL 触发）
    try:
        from ethan.interface.routers.tasks import _maybe_consolidate
        task = asyncio.create_task(_maybe_consolidate(session_id, agent._provider.model, owner_open_id))
        task.add_done_callback(lambda t: logger.error("consolidate failed", exc_info=t.exception()) if not t.cancelled() and t.exception() else None)
    except Exception:
        pass
