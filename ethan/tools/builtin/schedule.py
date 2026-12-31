"""Schedule Tool — 让 agent 通过 tool call 创建和管理定时任务。"""
import asyncio
import json
import logging
import os
import threading
import time
from contextvars import ContextVar

import httpx

from ethan.tools.base import BaseTool

logger = logging.getLogger(__name__)

# 中途进展推送（飞书/微信）：一次执行最多几条、两条之间至少隔多久，
# 以及模型没主动调 progress_note 时每完成多少步自动推一条兜底。
_PROGRESS_PUSH_LIMIT = 3
_PROGRESS_PUSH_GAP = 60.0
_PROGRESS_AUTO_EVERY = 5

# 存储当前请求的飞书 chat_id，在 lark webhook 里设置，ScheduleCreateTool 里读取
lark_chat_id_var: ContextVar[str] = ContextVar("lark_chat_id", default="")
wechat_chat_id_var: ContextVar[str] = ContextVar("wechat_chat_id", default="")

# 主 server event loop 引用，在 lifespan startup 时设置
_server_loop: asyncio.AbstractEventLoop | None = None


def set_server_loop(loop: asyncio.AbstractEventLoop) -> None:
    """在 server startup 时调用，保存主 event loop 引用供定时任务回调使用。"""
    global _server_loop
    _server_loop = loop


def get_server_loop() -> asyncio.AbstractEventLoop | None:
    """供 agenda 等其他调度回调模块读取主 event loop。"""
    return _server_loop


def _try_strptime(s: str, fmt: str) -> bool:
    from datetime import datetime
    try:
        datetime.strptime(s, fmt)
        return True
    except ValueError:
        return False


def _base_url() -> str:
    """返回本地 serve 的 base URL（读取 ETHAN_SERVER_PORT，默认 8900）。"""
    port = os.environ.get("ETHAN_SERVER_PORT", "8900")
    return f"http://127.0.0.1:{port}"


def _http_client(**kwargs) -> httpx.AsyncClient:
    """创建 httpx 客户端，强制不读代理环境变量（避免容器内 HTTP_PROXY 导致本机回环 502）。"""
    kwargs.setdefault("trust_env", False)
    return httpx.AsyncClient(**kwargs)


async def _related_jobs_note(job_id: str, title: str, prompt: str, cron: str,
                             interval_minutes: int, scene: str, tags: list[str] | None) -> str:
    """创建前看邻居：命中相关任务时返回一段先后 / 合并建议，不阻止创建。

    只看得到当前用户的任务（/api/schedule 按 user_id 过滤），timeline 生成的
    user_id="" 任务在具名用户下不可见；查失败由调用方吞掉，不影响创建。
    """
    from ethan.core.config import get_config
    from ethan.scheduler.related import find_related, format_hint

    token = get_config().network.auth_token
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    async with _http_client() as client:
        res = await client.get(f"{_base_url()}/api/schedule", headers=headers)
        res.raise_for_status()
        jobs = res.json().get("jobs", [])
    new = {
        "job_id": job_id, "title": title, "prompt": prompt, "cron": cron,
        "interval_minutes": interval_minutes, "scene": scene, "tags": tags or [],
    }
    return format_hint(new, find_related(new, jobs if isinstance(jobs, list) else []))


def _make_fallback_title(prompt: str) -> str:
    """无 title 时从 prompt 生成短标题：中文取前 15 字，英文取前 5 个单词。"""
    text = prompt.replace("\n", " ").strip()
    if not text:
        return "未命名任务"
    words = text.split()
    # 含中文字符 → 按字数截取
    if any('\u4e00' <= c <= '\u9fff' for c in text[:20]):
        return text[:15] + ("…" if len(text) > 15 else "")
    # 纯英文 → 按单词截取
    if len(words) <= 5:
        return text
    return " ".join(words[:5]) + "…"


def _is_pure_send_confirmation(data: dict) -> bool:
    """判断 JSON 对象是否仅是消息发送的确认结果。

    仅当 JSON 结构满足以下任一"纯发送确认"形态时返回 True：
    - {"message_id": "om_xxx"}（顶层只有 message_id 字符串）
    - {"ok": true, "code": 0, "msg": "...", "data": {"message_id": "om_xxx"}}
      （顶层 keys 限定为 ok/code/msg/data，且 data 子对象只有 message_id 字符串）

    任何包含其他业务字段的 JSON 都会返回 False，不会误杀合法结果。
    """
    top_keys = set(data.keys())

    # 形态1: 仅含 message_id
    if top_keys == {"message_id"} and isinstance(data.get("message_id"), str):
        return True

    # 形态2: API 风格包装——顶层 keys 必须是 {ok, code, msg, data} 的子集，
    # 且 data 必须是仅含 message_id 的 dict，不能携带其他业务数据
    if not top_keys <= {"ok", "code", "msg", "data"}:
        return False
    nested = data.get("data")
    if not isinstance(nested, dict):
        return False
    if set(nested.keys()) != {"message_id"}:
        return False
    if not isinstance(nested.get("message_id"), str):
        return False
    # ok 字段若存在须为 true（成功发送）；失败响应不应被静默吞掉
    if "ok" in data and data["ok"] is not True:
        return False
    return True


def _is_tool_result_noise(text: str) -> bool:
    """检测 agent 的回复是否仅为消息发送工具的返回噪音。

    判断标准极其保守：**整个回复**必须只是一个发送确认 JSON（裸 JSON 或被单个
    markdown 代码块包裹），不能包含任何其他文字说明。只要回复中夹杂了任何人类可读
    的文本（如代码块外的"已发送"、结果摘要等），就返回 False，保证不会误杀合法结果。

    这是一层防御性兜底——主要修复依赖 runtime_context 从源头阻止 agent 自行发消息。
    """
    import re
    stripped = text.strip()
    if not stripped:
        return False

    inner = None  # 用于尝试 JSON 解析的内容

    # 用 fullmatch 严格检测：整个字符串是否只是一个 markdown 代码块
    fence_match = re.fullmatch(r"```(?:\w*\n)?(.+?)\n?```\s*", stripped, re.DOTALL)
    if fence_match:
        inner = fence_match.group(1).strip()
    elif stripped.startswith("{") and stripped.endswith("}"):
        # 整个字符串是裸 JSON 对象
        inner = stripped
    else:
        # 代码块外有额外文字，或不是 JSON → 不是纯噪音
        return False

    try:
        data = json.loads(inner)
    except (json.JSONDecodeError, ValueError):
        return False

    return isinstance(data, dict) and _is_pure_send_confirmation(data)


# 定时任务遇到网络类故障（且未产出任何内容）时的延迟重跑间隔（秒）。provider/agent
# 层的重试都在 ~25s 内打完，挡不住分钟级的断网 / VPN 切换（线上 badcase：
# 23:37~23:44 本机 TLS 握手全挂，同时触发的 4 个定时任务全部失败）；这里按
# 1 → 3 → 7 分钟拉开，累计覆盖 ~11 分钟。
_NET_RETRY_DELAYS: tuple[int, ...] = (60, 180, 420)
# 判定「重跑会不会撞上下一次触发」时给重跑本身预留的耗时（秒）
_NET_RETRY_RUN_MARGIN = 120


def _is_network_error(e: Exception) -> bool:
    """网络/上游瞬态故障判定，复用 FallbackProvider 的分类避免两份列表漂移。

    TimeoutError 单列：openai_compat 流式 120s 无 chunk 抛的是中文文案的
    TimeoutError，_is_retriable 的 "timeout" 关键词匹配不上。"""
    from ethan.providers.fallback import _is_retriable

    return isinstance(e, TimeoutError) or _is_retriable(e)


def _next_run_ts(job_id: str) -> float | None:
    """job 下一次触发的时间戳；无 job_id / 已无后续触发 / 查询失败返回 None。"""
    if not job_id:
        return None
    try:
        from ethan.scheduler.cron import get_scheduler

        job = get_scheduler()._scheduler.get_job(job_id)
        if job and job.next_run_time:
            return job.next_run_time.timestamp()
    except Exception:
        pass
    return None


def fire_schedule_job(session_id: str, prompt: str, channel: str = "web", channel_context: str = "{}", user_id: str = "", title: str = "", **_extra):
    """定时任务触发时的回调。

    **_extra 接收并忽略 timeline / scene / source_timeline 等元数据字段，
    它们用于 UI 分类展示，不参与 fire 行为。

    执行流程与普通对话完全对齐：使用 stream_chat() + StreamCollector 实时
    持久化工具调用过程（tool_steps），便于事后排查问题。
    """
    import logging as _entry_log
    _entry_logger = _entry_log.getLogger("ethan.schedule")
    # job_id 由 cron.py 的 add_cron/add_interval/add_date 写入 kwargs，
    # 用于 session 轮转时回写新的 session_id 到 job
    job_id = _extra.get("job_id", "")
    firing_kwargs = dict(_extra, prompt=prompt, user_id=user_id, channel=channel,
                         channel_context=channel_context)
    _entry_logger.info("[Schedule] fire_schedule_job called: session=%s title=%r", session_id, title)

    async def _run_schedule_task(*, dedicated_store: bool = False):
        """在 server event loop 中跑完整 agent 流式循环，实时落库工具步骤。

        dedicated_store=True 时创建独立 SessionStore 连接（绑当前 loop），
        用于 fallback 线程路径——单例连接绑主 loop，跨 loop await 必崩
        （aiosqlite _tx 队列和 _session_store_lock 都绑主 loop）。
        """
        nonlocal session_id
        import logging as _log

        from ethan.core.agent_factory import create_agent
        from ethan.core.consent import AutoConsentProvider, set_consent_provider
        from ethan.core.context import set_session_id
        from ethan.core.run_manager import RunManager
        from ethan.core.stream_collector import StreamCollector
        from ethan.interface.routers.producers import _save_progress
        from ethan.memory.session import get_session_store
        from ethan.providers.base import Message, SkillsMatchedEvent, ThinkingEvent, ToolEvent

        _logger = _log.getLogger("ethan.schedule")
        _logger.info("[Schedule] _run_schedule_task started: session=%s title=%r dedicated=%s",
                     session_id, title, dedicated_store)
        result_text = ""
        collector = None
        agent = None
        consent = None
        run = None
        progress_msg_id: int | None = None
        store = None
        execution_ready = False

        def _emit(evt: dict) -> None:
            if run is not None:
                run.emit(evt)

        async def _open_store():
            """获取 store：dedicated 模式创建独立连接（绑当前 loop），否则用单例。"""
            if dedicated_store:
                from ethan.core.paths import user_sessions_db_path
                from ethan.memory.session import SessionStore
                s = SessionStore(db_path=user_sessions_db_path())
                await s.init()
                return s
            return await get_session_store()

        display_title = title or _make_fallback_title(prompt)

        async def _push(text: str) -> None:
            """把一条消息推到创建任务时的来源渠道；web 渠道不推（结果只在会话里）。"""
            if channel == "lark":
                chat_id = json.loads(channel_context).get("chat_id", "")
                if chat_id:
                    from ethan.interface.channels.lark.send import send_lark_notification
                    await send_lark_notification(chat_id, text)
            elif channel == "wechat":
                to_user_id = json.loads(channel_context).get("to_user_id", "")
                if not to_user_id:
                    return
                from ethan.interface.channels.wechat.ilink import load_credentials, send_text
                creds = load_credentials()
                if creds:
                    async with _http_client() as client:
                        await send_text(client, creds, to_user_id, "", text)

        progress_pushes = 0
        last_push_at = 0.0
        finished_tools = 0

        async def _push_progress(text: str) -> None:
            """中途进展：节流后推一条，避免长任务在结束前完全静默。"""
            nonlocal progress_pushes, last_push_at
            if not text or channel not in ("lark", "wechat"):
                return
            if progress_pushes >= _PROGRESS_PUSH_LIMIT:
                return
            now = time.time()
            if now - last_push_at < _PROGRESS_PUSH_GAP:
                return
            progress_pushes += 1
            last_push_at = now
            try:
                await _push(f"【定时任务】{display_title} · 进展\n{text}")
            except Exception:
                _logger.warning("定时任务进展推送失败 session=%s", session_id, exc_info=True)

        # 构造 runtime_context
        if channel in ("lark", "wechat"):
            channel_hint = "飞书对话" if channel == "lark" else "微信"
            schedule_ctx = (
                f"【定时任务执行环境】你正在执行一个定时任务（cron job）。\n"
                f"任务完成后，你的回复将被自动发送到创建该任务时的{channel_hint}中，用户会收到。\n"
                f"【重要】\n"
                f"1. 不要自己调用 shell/lark-cli 等工具来发消息——系统会自动把你的回复发给用户。\n"
                f"2. 直接输出任务结果文本即可，简洁明了。不要输出工具调用的返回值（如 JSON、message_id）。\n"
                f"3. 如果任务要求发送消息到某个聊天/群（而非本对话），仍需你输出内容（系统会发到目标），不要自己执行发送命令。"
            )
        else:
            schedule_ctx = (
                "【定时任务执行环境】你正在执行一个定时任务（cron job）。\n"
                "任务完成后，你的回复将保存到会话记录中，用户可在 Web 界面的定时任务详情里查看。\n"
                "直接输出任务结果文本即可，简洁明了。"
            )

        try:
            from ethan.core.config import get_config as _gc
            from ethan.core.context import set_user_id
            set_user_id(user_id)

            store = await _open_store()
            from .schedule_sessions import ensure_schedule_session
            execution = await ensure_schedule_session(
                store, session_id, _gc().defaults.model, title, job_id, firing_kwargs,
            )
            session_id = execution.id
            execution_ready = True
            set_session_id(session_id)

            # session 轮转：当天执行次数超阈值则新建对话，避免高频任务会话无限膨胀
            # count_today_runs 统计的是本次 user message 落库【之前】的当天条数
            # （save_message 在下面），+1 把本次算上——否则每小时任务一天恰好
            # 24 次触发、threshold=24 时最后一次判定值是 23，轮转永远差一步
            # 不触发（线上 badcase：会话从 9/25 用到 10/14 从未轮转）。
            _rotate_threshold = _gc().defaults.schedule_session_rotate_threshold
            if _rotate_threshold > 0:
                _today_runs = await store.count_today_runs(session_id) + 1
                if _today_runs >= _rotate_threshold:
                    _new_title = f"[定时] {title}" if title else "[定时] 未命名任务"
                    _new_session = await store.create(
                        _gc().defaults.model, source="schedule", mode="", title=_new_title,
                    )
                    # 更新 job 关联的 session_id，后续触发走新 session
                    if job_id:
                        from ethan.scheduler.cron import get_scheduler as _get_sched
                        try:
                            from .schedule_sessions import matching_schedule_job
                            scheduler = _get_sched()
                            if matching_schedule_job(scheduler, job_id, firing_kwargs):
                                scheduler.modify_kwargs(job_id, session_id=_new_session.id)
                        except Exception:
                            _logger.warning("[Schedule] failed to update job session_id: job=%s", job_id, exc_info=True)
                    session_id = _new_session.id
                    set_session_id(session_id)
                    _logger.info("[Schedule] session rotated to %s (today_runs=%d >= threshold %d)",
                                 session_id, _today_runs, _rotate_threshold)

            # 仅在 server loop 上注册到 RunManager：fallback 线程有独立临时 loop，
            # 绝不能把绑定临时 loop 的 done_event/watchdog 放进全局 RunManager 单例。
            if not dedicated_store:
                run = RunManager.instance().create(session_id, user_id=user_id, run_kind="schedule")
                current_task = asyncio.current_task()
                if current_task is not None:
                    run.attach_task(current_task)

            # 保存 user message
            user_msg = Message(role="user", content=prompt)
            await store.save_message(session_id, user_msg)

            def _build_agent():
                """创建 agent（与普通对话路径一致）。延迟重试时重建：上一轮的 agent
                可能已把 lite provider 降级、FallbackProvider 记下了失败的 _last_used。"""
                schedule_model = _gc().defaults.schedule_model or None
                a = create_agent(schedule_model, channel="schedule", user_id=user_id)
                a.session_id = session_id
                if getattr(a, "_executor", None) is not None:
                    a._executor.current_run = run
                if a.runtime_context:
                    a.runtime_context = a.runtime_context + "\n\n" + schedule_ctx
                else:
                    a.runtime_context = schedule_ctx
                return a

            # 加载历史上下文（让重复执行的任务能看到之前的结果）
            from ethan.memory.working import WorkingMemory
            session_obj = await store.load(session_id)
            history = session_obj.messages if session_obj else []
            memory = WorkingMemory.from_history(history, hot_size=10)
            messages = memory.build_context() + [Message(role="user", content=prompt)]

            # 上一轮留下的信息缺口：带进本轮 runtime_context，让多轮执行接着补，
            # 而不是每轮都从同一条 prompt 重新开始。
            # 只看最近一个带检查点的 assistant 消息：如果它的缺口已经清空，说明上一轮已经把
            # 问题解决完了，此时不该回头去翻更早的检查点，否则旧轮的 stale gaps 会被反复重灌。
            try:
                last_ckpt = None
                for msg in [m for m in history if m.role == "assistant"][-3:]:
                    ckpt = await store.load_run_checkpoint(msg.id)
                    if ckpt:
                        last_ckpt = ckpt
                gaps = [g for g in ((last_ckpt or {}).get("open_questions") or []) if not g.get("resolved")]
                if gaps:
                    lines = [
                        f"- {g['question']}" + ("（阻塞）" if g.get("blocking") else "")
                        + (f"；已试过：{g['tried']}" if g.get("tried") else "")
                        for g in gaps
                    ]
                    schedule_ctx += (
                        "\n\n【上一轮留下的待解问题】\n" + "\n".join(lines)
                        + "\n本轮优先尝试解决它们；解决不了就说明为什么，不要假装已经解决。"
                    )
            except Exception:
                _logger.debug("读取上一轮待解问题失败 session=%s", session_id, exc_info=True)

            # agent 在缺口拼进 schedule_ctx 之后再建，否则 runtime_context 拿不到。
            agent = _build_agent()

            # 定时任务无人值守，自动批准所有工具
            consent = AutoConsentProvider(session_id=session_id)
            if run is not None:
                run.consent = consent
            set_consent_provider(consent)

            _emit({"model": agent.model})

            # 流式执行 + 实时落库。网络类故障且零产出时延迟重跑（见 _NET_RETRY_DELAYS）
            net_retries = 0
            while True:
                collector = StreamCollector().bind(agent)
                try:
                    async for item in agent.stream_chat(messages):
                        if isinstance(item, SkillsMatchedEvent):
                            collector.feed(item)
                            _emit({"skills_matched": item.skills})
                        elif isinstance(item, ThinkingEvent):
                            collector.feed(item)
                            _emit({"thinking": True})
                        elif isinstance(item, ToolEvent):
                            recorded = collector.record_tool_event(item)
                            if item.state == "start":
                                step = recorded or {}
                                _emit({
                                    "tool": item.tool_name,
                                    "args": item.args_summary,
                                    "state": "start",
                                    "id": item.tool_call_id,
                                    "intent": item.intent or "",
                                    "entity_type": item.entity_type or "",
                                    "entity_id": item.entity_id or "",
                                    "injected": step.get("injected", []),
                                    "gen_ms": item.gen_ms,
                                })
                            else:
                                step = recorded or next(
                                    (s for s in reversed(collector.tool_steps) if s.get("id") == item.tool_call_id),
                                    collector.tool_steps[-1] if collector.tool_steps else {},
                                )
                                _emit({
                                    "tool": item.tool_name,
                                    "args": item.args_summary,
                                    "state": item.state,
                                    "id": item.tool_call_id,
                                    "duration_ms": step.get("duration_ms"),
                                    "gen_ms": step.get("gen_ms"),
                                    "ended_at": step.get("ended_at")
                                    or (time.time() - (step.get("duration_ms") or 0) / 1000),
                                    "result_preview": item.result_preview or "",
                                    "result_detail": item.result_detail or "",
                                    "sub_steps": item.sub_steps or [],
                                    "entity_type": item.entity_type or "",
                                    "entity_id": item.entity_id or "",
                                })
                                try:
                                    progress_msg_id = await _save_progress(
                                        store, session_id, progress_msg_id,
                                        collector.tool_steps or [], collector.a2ui or None,
                                        collector.mcp_apps or None,
                                        collector.cards or None,
                                    )
                                    if run is not None:
                                        run.progress_msg_id = progress_msg_id
                                except Exception:
                                    _logger.exception("定时任务实时保存工具进度失败 session=%s", session_id)
                                finished_tools += 1
                                if item.tool_name == "progress_note":
                                    await _push_progress(item.result_preview)
                                elif finished_tools % _PROGRESS_AUTO_EVERY == 0:
                                    last = (collector.tool_steps or [{}])[-1]
                                    await _push_progress(
                                        f"已完成 {finished_tools} 步，最近：{item.intent or last.get('intent') or item.tool_name}"
                                    )
                        else:
                            text = collector.feed(item)
                            if text:
                                _emit({"content": text})
                    break
                except Exception as e:
                    # 已产出正文或跑过工具（可能有副作用）→ 不重跑，交给外层记失败
                    produced = bool(collector.full or collector.tool_steps or progress_msg_id)
                    if (produced or net_retries >= len(_NET_RETRY_DELAYS)
                            or not _is_network_error(e)):
                        raise
                    delay = _NET_RETRY_DELAYS[net_retries]
                    # 等完会撞上本 job 的下一次触发 → 放弃，交给下一次：fire 立即返回、
                    # max_instances 拦不住，两轮会在同一 session 上并发跑、重复推送。
                    # 预留 _NET_RETRY_RUN_MARGIN 给本轮重跑自身的耗时。
                    _next = _next_run_ts(job_id)
                    if _next is not None and time.time() + delay + _NET_RETRY_RUN_MARGIN >= _next:
                        _logger.warning(
                            "[Schedule] network error, skip deferred retry (next run in %ds): session=%s",
                            int(_next - time.time()), session_id,
                        )
                        raise
                    net_retries += 1
                    _logger.warning(
                        "[Schedule] network error with no output, deferred retry %d/%d in %ds: session=%s: %s",
                        net_retries, len(_NET_RETRY_DELAYS), delay, session_id, e,
                    )
                    await asyncio.sleep(delay)
                    agent = _build_agent()

            # 流结束：保存最终 assistant 消息（含完整 tool_steps）
            collector.flush_pending_injected()
            result_text = collector.full or ""

            if result_text or collector.tool_steps:
                asst_msg = Message(
                    role="assistant",
                    content=result_text,
                    thought=collector.thought,
                    usage=collector.usage_dict,
                    tool_steps=collector.tool_steps or [],
                    a2ui=collector.a2ui or None,
                    mcp_apps=collector.mcp_apps or None,
                    cards=collector.cards or None,
                    matched_skills=collector.matched_skills or None,
                    ttfb_ms=collector.ttfb_ms,
                    total_ms=collector.total_ms,
                    model=agent._provider.model,
                )
                from ethan.scheduler.cost import save_attributed_message
                await save_attributed_message(store, session_id, asst_msg, progress_msg_id, job_id, user_id)

            _emit({
                "done": True,
                "usage": collector.usage_dict,
                "ttfb_ms": collector.ttfb_ms,
                "total_ms": collector.total_ms,
                "message_id": progress_msg_id,
                "model": agent._provider.model,
            })

            # 触发记忆沉淀：仅在 server loop 上 fire（_maybe_consolidate 内部用单例
            # store，fallback 临时 loop 上单例连接绑主 loop 会崩；且 asyncio.run()
            # 退出即关 loop → create_task 被取消，记忆沉淀静默丢失）。
            if not dedicated_store:
                from ethan.interface.routers.tasks import _maybe_consolidate
                asyncio.create_task(_maybe_consolidate(session_id, agent.model, user_id))
            else:
                _logger.warning("[Schedule] fallback thread: skip memory consolidation (cross-loop)")

        except asyncio.CancelledError:
            _logger.info("[Schedule] _run_schedule_task cancelled: session=%s reason=%s",
                         session_id, getattr(run, "cancel_reason", None))
            if run is not None and (run.cancel_reason == "user" or run.stop_requested):
                for step in (collector.tool_steps if collector else []) or []:
                    if step.get("state") == "running":
                        step["state"] = "cancelled"
                stopped_content = ((collector.full if collector else "") or "") + "\n\n_（已停止）_"
                if execution_ready and (
                    progress_msg_id
                    or (collector and (collector.full or collector.thought or collector.tool_steps))
                ):
                    try:
                        stop_store = store if (store and dedicated_store) else await get_session_store()
                        stopped_msg = Message(
                            role="assistant",
                            content=stopped_content,
                            thought=collector.thought if collector else "",
                            usage=collector.usage_dict if collector else None,
                            tool_steps=collector.tool_steps if collector else [],
                            status="stopped",
                            model=agent._provider.model if agent else None,
                        )
                        from ethan.scheduler.cost import save_attributed_message
                        await asyncio.shield(
                            save_attributed_message(
                                stop_store, session_id, stopped_msg, progress_msg_id, job_id, user_id
                            )
                        )
                    except Exception:
                        _logger.exception("保存已停止定时任务的部分内容失败 session=%s", session_id)
                run.emit({
                    "stopped": True,
                    "usage": collector.usage_dict if collector else None,
                    "message_id": progress_msg_id,
                })
            raise
        except Exception as e:
            import traceback
            _logger.error("Schedule fire error: %s\n%s", e, traceback.format_exc())
            result_text = f"⚠️ 定时任务执行失败: {e}"
            try:
                if not execution_ready:
                    raise RuntimeError("Execution isolation failed; do not write into the creation chat")
                # dedicated 模式复用已开连接（若已建立）；server 模式取单例
                err_store = store if (store and dedicated_store) else await get_session_store()
                err_content = ""
                if collector and collector.full:
                    err_content = collector.full + "\n\n"
                err_content += f"⚠️ 定时任务后台执行失败:\n```text\n{e}\n```"
                err_msg = Message(
                    role="assistant",
                    content=err_content,
                    usage=collector.usage_dict if collector else None,
                    tool_steps=collector.tool_steps if collector else [],
                    model=agent._provider.model if agent else None,
                )
                from ethan.scheduler.cost import save_attributed_message
                await save_attributed_message(err_store, session_id, err_msg, progress_msg_id, job_id, user_id)
            except Exception as e2:
                _logger.error("Failed to log schedule error to session: %s", e2)
            if run is not None:
                run.emit({"error": str(e), "usage": collector.usage_dict if collector else None})
                run.emit({"done": True, "usage": collector.usage_dict if collector else None})
        finally:
            if consent:
                consent.cancel_all()
            if run is not None:
                run.finish()
                RunManager.instance().schedule_removal(session_id, expected_run=run)
            if store and dedicated_store:
                try:
                    await store.close()
                except Exception:
                    pass

        # 把结果发回来源渠道（飞书/微信）
        if result_text and _is_tool_result_noise(result_text):
            _logger.info("Schedule job '%s' result looks like tool noise, skipping send.", title)
            result_text = ""

        if result_text:
            formatted = f"【定时任务】{display_title}\n{result_text}"
            try:
                await _push(formatted)
            except Exception as e3:
                _logger.error("Schedule %s reply error: %s", channel, e3)

    loop = _server_loop
    if loop and loop.is_running():
        _entry_logger.info("[Schedule] dispatching to server loop (loop=%s)", loop)
        fut = asyncio.run_coroutine_threadsafe(_run_schedule_task(), loop)
        def _on_done(f):
            if f.cancelled():
                _entry_logger.info("[Schedule] _run_schedule_task cancelled for session=%s", session_id)
                return
            exc = f.exception()
            if exc:
                _entry_logger.error("[Schedule] _run_schedule_task failed: %s", exc, exc_info=exc)
            else:
                _entry_logger.info("[Schedule] _run_schedule_task completed for session=%s", session_id)
        fut.add_done_callback(_on_done)
    else:
        _entry_logger.warning("[Schedule] no server loop (loop=%s), using thread fallback", loop)
        def _thread_run():
            asyncio.run(_run_schedule_task(dedicated_store=True))
        threading.Thread(target=_thread_run, daemon=True).start()

class ScheduleCreateTool(BaseTool):
    fast_path = False
    side_effect = True
    name = "schedule_create"
    description = (
        "Create a scheduled task. Use for reminders, recurring checks, or timed automations. "
        "Cron expressions are interpreted in the user's local timezone. "
        "Before creating, call schedule_list to check existing tasks: merge related ones, and when order "
        "matters put the later task after the earlier one with some margin. If the result lists related "
        "tasks, adjust the timing or tell the user about the ordering. When the user gives a hard "
        "constraint (must be done before X, someone arrives at X), split it into ordered tasks and state "
        "each deadline instead of piling everything on one time."
    )
    parameters = {
        "type": "object",
        "properties": {
            "job_id": {"type": "string", "description": "Unique job ID (e.g. 'morning-reminder')"},
            "title": {"type": "string", "description": "Short human-readable title for this task (e.g. '每日早报', 'Weekly report'). Shown in task list and notifications."},
            "prompt": {"type": "string", "description": "What to do when the task fires (a prompt or description)"},
            "cron": {"type": "string", "description": "Cron expression (5-part: min hour day month weekday). E.g. '0 9 * * *' for 9am daily. IMPORTANT: for weekday, always use names (mon-fri, sat, sun) not numbers — APScheduler's numeric weekday convention differs from standard cron (1-5 means Tue-Sat, not Mon-Fri)."},
            "crons": {"type": "array", "items": {"type": "string"}, "description": "Alternative: multiple cron expressions whose union fires the task (e.g. ['*/5 9-18 * * *', '0 19-23 * * *'] for every 5 minutes by day and hourly at night). Use instead of 'cron' when time slots differ. Same 5-part syntax. Time slots must not overlap: segments sharing any firing time are rejected."},
            "interval_minutes": {"type": "integer", "description": "Alternative: run every N minutes."},
            "end_date": {"type": "string", "description": "Optional: date (YYYY-MM-DD) or datetime (YYYY-MM-DD HH:MM) when the job should stop firing. After this date the job is automatically removed."},
            "category": {"type": "string", "description": "Task category for UI grouping: 'one_off' (one-time reminder), 'recurring' (regular repeat), or 'timeline' (generated by task-and-schedule-manager timeline engine). Default 'one_off' for one-time tasks, 'recurring' for cron/interval."},
            "tags": {"type": "array", "items": {"type": "string", "maxLength": 32}, "maxItems": 10, "description": "Optional task labels; default []. Multiple labels supported."},
            "scene": {"type": "string", "description": "Scene/scope this task belongs to (e.g. 'work', 'life'). Tasks are isolated per scene for display and lifecycle. Default 'work'."},
        },
        "required": ["job_id", "prompt"],
    }

    def __init__(self, user_id: str = ""):
        self._user_id = user_id

    async def run(self, job_id: str, prompt: str, title: str = "", cron: str = "", crons: list[str] | None = None, interval_minutes: int = 0, end_date: str = "", category: str = "", scene: str = "", tags: list[str] | None = None) -> str:

        from ethan.core.config import get_config
        from ethan.memory.session import get_session_store

        cron_list = [str(item).strip() for item in (crons or []) if str(item).strip()]
        if not cron and not cron_list and interval_minutes <= 0:
            return "Error: provide 'cron', 'crons', or 'interval_minutes'"

        from ethan.scheduler.tags import normalize_tags
        try:
            tags = normalize_tags(tags)
        except ValueError as e:
            return f"Error: {e}"

        # title 兜底：模型没给 title 时自动从 prompt 生成
        if not title:
            title = _make_fallback_title(prompt)

        # category 兜底：未显式指定时按 trigger 推断
        if not category:
            category = "recurring" if (cron or cron_list or interval_minutes > 0) else "one_off"

        # scene 兜底：默认 work
        if not scene:
            scene = "work"

        # 验证 end_date 格式（早于实际创建 session 前拦截，避免 job 创建成功但日期无效）
        if end_date and not any(_try_strptime(end_date, fmt) for fmt in ("%Y-%m-%d %H:%M", "%Y-%m-%d")):
            return f"Error: invalid end_date '{end_date}'. Use YYYY-MM-DD or YYYY-MM-DD HH:MM format."

        # 创建前看邻居：命中相关任务时在返回值里附一段建议，让模型同一轮就能调整或告知用户。
        related_note = ""
        try:
            related_cron = "\n".join(cron_list) if cron_list else cron
            related_note = await _related_jobs_note(job_id, title, prompt, related_cron, interval_minutes, scene, tags)
        except Exception:
            logger.debug("检查相关定时任务失败 job=%s", job_id, exc_info=True)

        # 读取当前请求上下文中的渠道信息
        chat_id = lark_chat_id_var.get("")
        wechat_id = wechat_chat_id_var.get("")
        if chat_id:
            channel = "lark"
            channel_context = json.dumps({"chat_id": chat_id})
        elif wechat_id:
            channel = "wechat"
            channel_context = json.dumps({"to_user_id": wechat_id})
        else:
            channel = "web"
            channel_context = "{}"

        # Create a dedicated session for this task (per-user).
        #
        # source=schedule 是持久分类信号；标题与 source 随创建一起落库。
        # API 注册失败时清理这个空执行会话，创建任务的普通聊天不受影响。
        store = await get_session_store()
        session = await store.create(
            get_config().defaults.model, source="schedule", title=f"[定时] {title}"
        )

        # Send request to FastAPI backend
        token = get_config().network.auth_token
        headers = {"Authorization": f"Bearer {token}"} if token else {}
        try:
            async with _http_client() as client:
                res = await client.post(f"{_base_url()}/api/schedule", json={
                    "job_id": job_id,
                    "title": title,
                    "prompt": prompt,
                    "cron": cron,
                    "crons": cron_list or None,
                    "interval_minutes": interval_minutes,
                    "end_date": end_date,
                    "session_id": session.id,
                    "channel": channel,
                    "channel_context": channel_context,
                    "user_id": self._user_id,
                    "category": category,
                    "scene": scene,
                    "tags": tags,
                }, headers=headers)
                res.raise_for_status()
                msg = f"Scheduled '{job_id}' successfully."
                if end_date:
                    msg += f" Auto-expires on {end_date}."
                execution_id = res.json().get("session_id") or session.id
                return msg + f" (Session: {execution_id})" + related_note
        except Exception as e:
            # 失败时清理刚刚创建的孤儿会话（没写入任何消息），
            # 避免会话列表里出现空的 [定时] 项。
            try:
                existing = await store.load(session.id)
                if existing and len(getattr(existing, "messages", [])) == 0:
                    await store.delete(session.id)
            except Exception:
                pass
            detail = ""
            response = getattr(e, "response", None)
            if response is not None:
                try:
                    body = response.json()
                    if isinstance(body, dict) and body.get("detail"):
                        detail = f" ({body['detail']})"
                except Exception:
                    pass
            return f"Failed to create job '{job_id}' via API: {e}{detail}"


class ScheduleListTool(BaseTool):
    fast_path = False
    name = "schedule_list"
    description = "List scheduled tasks, optionally filtered by scene or category."
    parameters = {
        "type": "object",
        "properties": {
            "scene": {"type": "string", "description": "Filter by scene (e.g. 'work', 'life'). Empty = all scenes."},
            "category": {"type": "string", "description": "Filter by category: 'one_off', 'recurring', or 'timeline'. Empty = all categories."},
        },
        "required": [],
    }

    async def run(self, scene: str = "", category: str = "") -> str:

        from ethan.core.config import get_config
        token = get_config().network.auth_token
        headers = {"Authorization": f"Bearer {token}"} if token else {}
        try:
            async with _http_client() as client:
                res = await client.get(f"{_base_url()}/api/schedule", headers=headers)
                res.raise_for_status()
                jobs = res.json().get("jobs", [])

            # 客户端筛选
            if scene:
                jobs = [j for j in jobs if (j.get("scene") or "work") == scene]
            if category:
                jobs = [j for j in jobs if (j.get("category") or "recurring") == category]

            if not jobs:
                hint_parts = []
                if scene:
                    hint_parts.append(f"scene='{scene}'")
                if category:
                    hint_parts.append(f"category='{category}'")
                hint = f" matching {', '.join(hint_parts)}" if hint_parts else ""
                return f"No scheduled tasks{hint}."

            lines = []
            for j in jobs:
                title = j.get("title", "") or j["id"]
                prompt = j.get("prompt", "")
                prompt_preview = (prompt[:80] + "…") if len(prompt) > 80 else prompt
                job_scene = j.get("scene", "work")
                job_cat = j.get("category", "recurring")
                line = f"- {j['id']}: {j['trigger']} (next: {j.get('next_run_time', 'None')}, status: {j.get('status', 'active')}, scene: {job_scene}, cat: {job_cat})"
                if title and title != j["id"]:
                    line += f"\n  title: {title}"
                if j.get("tags"):
                    line += f"\n  tags: {', '.join(j['tags'])}"
                if prompt_preview:
                    line += f"\n  prompt: {prompt_preview}"
                lines.append(line)
            return "\n".join(lines)
        except Exception as e:
            return f"Failed to list schedules: {e}"


class SchedulePauseTool(BaseTool):
    fast_path = False
    side_effect = True
    name = "schedule_pause"
    description = "Pause a scheduled task (stop firing, kept for future resume) or resume a paused one. Paused state persists across restarts."
    parameters = {
        "type": "object",
        "properties": {
            "job_id": {"type": "string", "description": "The job ID to pause/resume"},
            "state": {"type": "string", "enum": ["paused", "active"], "description": "'paused' to stop firing (task is kept, not deleted), 'active' to resume a paused task. Default 'paused'."},
        },
        "required": ["job_id"],
    }

    async def run(self, job_id: str, state: str = "paused") -> str:
        from ethan.core.config import get_config
        token = get_config().network.auth_token
        headers = {"Authorization": f"Bearer {token}"} if token else {}
        try:
            async with _http_client() as client:
                res = await client.patch(f"{_base_url()}/api/schedule/{job_id}", json={"state": state}, headers=headers)
                res.raise_for_status()
                return f"Job '{job_id}' is now {state}"
        except Exception as e:
            return f"Failed to update job '{job_id}' state to {state}: {e}"


class ScheduleRemoveTool(BaseTool):
    fast_path = False
    side_effect = True
    name = "schedule_remove"
    description = "Remove a scheduled task by its ID."
    parameters = {
        "type": "object",
        "properties": {
            "job_id": {"type": "string", "description": "The job ID to remove"},
        },
        "required": ["job_id"],
    }

    async def run(self, job_id: str) -> str:

        from ethan.core.config import get_config
        token = get_config().network.auth_token
        headers = {"Authorization": f"Bearer {token}"} if token else {}
        try:
            async with _http_client() as client:
                res = await client.delete(f"{_base_url()}/api/schedule/{job_id}", headers=headers)
                res.raise_for_status()
                return f"Removed '{job_id}'"
        except Exception as e:
            return f"Failed to remove job '{job_id}': {e}"
