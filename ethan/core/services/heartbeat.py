"""系统级心跳 — 定期执行系统维护任务（画像压缩、heartbeat.md 任务）。

不暴露给用户管理，通过 config.defaults.heartbeat 配置。

注：facts.json 定期去重（_consolidate_facts）已随 flat-facts 系统退役删除——
长期事实由结构化 pipeline 的准入 merge + 午夜复评负责。
"""
import asyncio
import logging
import os
import re
from datetime import datetime
from pathlib import Path

from ethan.core.heartbeat_changes import LocalChangeGate

logger = logging.getLogger(__name__)
_local_change_gate = LocalChangeGate()


# ── 画像每日 consolidation（A 方案：平铺 bullet + 分区差异化压缩）──────
PROFILE_SECTION_MIN_BULLETS = 4           # section bullet < 4 跳过（没东西可去重，强模型重写反增幻觉风险）

# 三组各自的压缩策略（system role + 用户 prompt 取向），制造层次感
_PROFILE_STRATEGIES = {
    "identity": (
        "你是一个用户画像整理助手，负责对身份与背景类信息去重、归纳、层次化，同时保留所有独立有价值的事实。",
        "整理这些关于用户的画像条目，让它更有层次、更精炼：\n"
        "1. 把相关的事实聚到一起、归纳成更概括的一条（例如多条具体技能/经历 → 一条概括的能力或背景描述）；\n"
        "2. 合并重复或表达相同信息的条目、修正矛盾（保留更新的一条）、删除明显过时的；\n"
        "3. 保留所有独立有价值的事实，不要丢信息也不要编造。\n"
        "目标是从「零散罗列」升华为「有结构的概括」，但任何独特的事实都不能丢。",
    ),
    "emotion": (
        "你是一个用户心理画像整理助手，负责把零散重复的情绪记录聚类、高度压缩、归纳成稳定的情绪模式。",
        "把这些情绪与心理类条目整理成更有层次的心理画像：\n"
        "1. 把指向同一问题/同一触发源的具体情绪事件聚到一起，高度压缩、归纳成一条概括性的模式"
        "（例如多条「这次汇报很焦虑」「上次评审也紧张」→「在公开表达/被评审的场景下容易焦虑」）；\n"
        "2. 保留稳定的情绪模式、压力源、什么能安抚 ta、重要价值观；\n"
        "3. 偶发的、一次性的、已不再重复的具体情绪事件可以并入概括或删除。\n"
        "目标是从「流水账式的具体事件」升华为「概括性的稳定心理特征」。不要编造。",
    ),
    "agreement": (
        "你是一个用户偏好整理助手，负责整理用户与 AI 助手之间的约定，每条指令都要保留。",
        "整理这些用户与助手的约定/指令：仅合并表达完全相同的条目，每条独立的指令或偏好都必须保留，不要删减、不要编造。",
    ),
}


async def _compress_section(provider, section: str, bullets: list[str], strategy: str) -> list[str] | None:
    """用主力模型压缩单个 section 的 bullet 列表。失败/空结果返回 None（调用方保留原内容）。"""
    from ethan.providers.base import Message

    sys_role, instruction = _PROFILE_STRATEGIES[strategy]
    bullets_text = "\n".join(f"- {b}" for b in bullets)
    prompt = (
        f"以下是用户画像中「{section}」这一节的 {len(bullets)} 条记录：\n{bullets_text}\n\n"
        f"{instruction}\n\n"
        "每行一条，以 '- ' 开头。只输出整理后的列表，不要解释、不要加标题。"
    )
    try:
        resp = await provider.chat([Message(role="user", content=prompt)], system=sys_role)
        lines = [
            ln.strip().lstrip("-").strip()
            for ln in resp.content.strip().split("\n")
            if ln.strip() and not ln.strip().startswith("#")
        ]
        return lines or None
    except Exception:
        logger.exception("[Heartbeat] Profile section '%s' compression failed", section)
        return None


async def _consolidate_profiles() -> None:
    """对每个用户的 user_profile.md 做每日分区压缩。"""
    from ethan.core.users import get_user_store
    for uid in get_user_store().all_user_ids():
        try:
            await _consolidate_profile_for_user(uid)
        except Exception:
            logger.exception("[Heartbeat] Profile consolidation failed for user %s", uid)


async def _consolidate_profile_for_user(user_id: str) -> None:
    import time
    from datetime import datetime

    from ethan.core.config import get_config
    from ethan.core.context import ETHAN_USER_ID
    from ethan.core.paths import user_memory_dir, user_profile_path
    from ethan.core.services.profile import (
        PROFILE_GROUP_AGREEMENT,
        PROFILE_GROUP_EMOTION,
        PROFILE_GROUP_IDENTITY,
        section_bullets,
        set_section_bullets,
    )
    from ethan.providers.manager import create_provider

    token = ETHAN_USER_ID.set(user_id)
    try:
        profile_path = user_profile_path()
        if not profile_path.exists():
            return

        marker = user_memory_dir() / ".profile_consolidated_at"
        now = time.time()
        try:
            last = float(marker.read_text(encoding="utf-8").strip()) if marker.exists() else 0.0
        except Exception:
            last = 0.0

        # 触发钟点：按用户本地时区的配置小时之后、每天一次。
        cfg = get_config()
        from ethan.core.timezone import get_local_timezone
        local_tz = get_local_timezone()
        now_local = datetime.fromtimestamp(now, local_tz)
        target_hour = cfg.defaults.heartbeat.profile_consolidate_hour
        last_bj_date = datetime.fromtimestamp(last, local_tz).date() if last > 0 else None

        # 闸门①：还没到当天触发钟点 → 等。
        if now_local.hour < target_hour:
            return
        # 闸门②：今天已经压过 → 跳过（每天一次）。
        if last_bj_date is not None and last_bj_date >= now_local.date():
            return
        # 闸门③：画像自上次压缩后没改动 → 跳过，不空烧 token。
        if last > 0 and profile_path.stat().st_mtime <= last:
            # 仍记一次时间戳，避免今天反复进这里重判
            try:
                marker.write_text(str(profile_path.stat().st_mtime), encoding="utf-8")
            except Exception:
                pass
            return

        content = profile_path.read_text(encoding="utf-8")
        provider = create_provider(cfg.defaults.model)  # 用主力模型，一天一次成本可接受

        groups = [
            (PROFILE_GROUP_IDENTITY, "identity"),
            (PROFILE_GROUP_EMOTION, "emotion"),
            (PROFILE_GROUP_AGREEMENT, "agreement"),
        ]
        new_content = content
        changed = False
        for sections, strategy in groups:
            for section in sections:
                bullets = section_bullets(new_content, section)
                if len(bullets) < PROFILE_SECTION_MIN_BULLETS:
                    continue  # 逐 section 闸门：太少不压
                compressed = await _compress_section(provider, section, bullets, strategy)
                if compressed and compressed != bullets:
                    new_content = set_section_bullets(new_content, section, compressed)
                    changed = True

        if changed:
            # 覆盖前备份，lite/幻觉漏删可回溯
            try:
                profile_path.with_suffix(profile_path.suffix + ".bak").write_text(content, encoding="utf-8")
            except Exception:
                logger.exception("[Heartbeat] Profile backup failed for user %s", user_id)
            profile_path.write_text(new_content, encoding="utf-8")
            logger.info("[Heartbeat] Profile consolidated for user %s", user_id or "default")

        # 不论是否改动都记时间戳：标记今天已处理，避免当天反复触发。
        # 用文件实际 mtime（而非开头捕获的 now），避免 write_text 后 mtime 漂移导致
        # 第二天闸门③误判"画像又变了"白烧 token。
        try:
            actual_mtime = profile_path.stat().st_mtime
            marker.write_text(str(actual_mtime), encoding="utf-8")
        except Exception:
            logger.exception("[Heartbeat] Profile marker write failed for user %s", user_id)
    finally:
        ETHAN_USER_ID.reset(token)


# 心跳 prompt 的字符上限。任务定义行（[agent:xxx] + 指令）正常几十行封顶；
# 超过 20K 字符几乎必然是被运行日志污染（历史记录随每轮心跳追加、永不清理）。
HEARTBEAT_PROMPT_MAX_CHARS = 20_000

# 无任务行兜底时保留的头部样本大小：让模型对文件形态有感知即可，不搬运日志本体。
_HEAD_SAMPLE_CHARS = 2_000

# 任务定义行的识别：heartbeat.md 的任务以 [agent:xxx] 行注册，缩进行是它的指令。
_AGENT_TASK_RE = re.compile(r"^\s*\d+\s+\[agent:[^\]]+\]")


def _guard_hb_prompt(prompt: str) -> str:
    """超限的心跳 prompt 只保留任务定义行，丢弃日志化的历史记录。

    正常情况（未超限）原样返回，不做任何智能解析——历史记录段对心跳也有
    上下文价值，只有确认膨胀后才需要截。

    找不到任务定义行时（日志已把 [agent:xxx] 行彻底淹没，线上真实发生过），
    退化为只保留一小段头部样本——此时无论保留哪段都只是日志垃圾，没必要
    搬运本体，提示语明确告诉模型文件已需要人工重建。
    """
    if len(prompt) <= HEARTBEAT_PROMPT_MAX_CHARS:
        return prompt
    lines = prompt.splitlines()
    kept: list[str] = []
    in_task = False
    for ln in lines:
        if _AGENT_TASK_RE.match(ln):
            kept.append(ln)
            in_task = True
        elif in_task and ln.strip() and not ln.startswith("#"):
            kept.append(ln)  # 任务行下属的缩进指令
        else:
            in_task = False
    notice = (
        "[⚠️ heartbeat.md 已超 20K 字符上限"
        + ("，本轮只执行下列任务定义行" if kept else "，且文件里已找不到任何 [agent:xxx] 任务定义行")
        + "，历史记录段已不随 prompt 下发。文件已被运行日志污染，"
        "请在执行任务时顺手重建：只保留任务定义（[agent:xxx] 行及指令），"
        "归档/删除日志化内容，避免继续膨胀。]"
    )
    logger.warning(
        "[Heartbeat] heartbeat.md prompt 超限（%d 字符 > %d），保留 %d 行任务定义",
        len(prompt), HEARTBEAT_PROMPT_MAX_CHARS, len(kept),
    )
    if not kept:
        # 无任务行：只带头部样本 + 提示重建，日志本体不再随 prompt 下发。
        return prompt[:_HEAD_SAMPLE_CHARS] + "\n\n" + notice
    return "[Heartbeat] 正在执行系统心跳任务：heartbeat.md\n\n" + notice + "\n\n" + "\n".join(kept)


async def _run_heartbeat_md() -> None:
    """Run in the trusted heartbeat owner's isolated profile/session context."""
    from ethan.core.context import ETHAN_SESSION_ID, ETHAN_USER_ID
    from ethan.core.users import get_user_store

    user_token = ETHAN_USER_ID.set(get_user_store().get_admin_user_id())
    session_token = ETHAN_SESSION_ID.set("")
    try:
        await _run_heartbeat_md_for_user()
    finally:
        ETHAN_SESSION_ID.reset(session_token)
        ETHAN_USER_ID.reset(user_token)


async def _run_heartbeat_md_for_user() -> None:
    """读取 heartbeat.md，若有内容则作为 agent 任务执行，结果保存到专属 session。"""
    from ethan.core.config import get_config
    from ethan.memory.session import _is_placeholder_title, get_session_store
    from ethan.providers.base import Message

    cfg = get_config()
    workspace = cfg.defaults.workspace
    hb_path = Path(workspace) / "system" / "heartbeat.md"
    if not hb_path.exists():
        return

    content = hb_path.read_text(encoding="utf-8")
    # 过滤掉纯注释行（# 开头）和空行，没有实质任务就不执行
    effective_lines = [line for line in content.splitlines() if line.strip() and not line.strip().startswith("#")]
    if not effective_lines:
        return
    if not _local_change_gate.changed(Path(workspace), content):
        return

    # 心跳 MVP 归到 admin 用户
    from ethan.core.users import get_user_store
    hb_user_id = get_user_store().get_admin_user_id()
    from ethan.core.agent_factory import create_agent as _create_agent
    heartbeat_model = cfg.defaults.heartbeat.model or None
    agent = _create_agent(model=heartbeat_model, user_id=hb_user_id, toolset="heartbeat")

    logger.info("[Heartbeat] Running heartbeat.md tasks...")
    prompt = f"[Heartbeat] 正在执行系统心跳任务：heartbeat.md\n\n{content.strip()}"
    # 心跳 prompt 护栏：heartbeat.md 全文进 user message，agent 自写的运行日志
    # 会让它无界膨胀（线上 badcase：gws 检查日志自我增殖，单条 prompt 90KB+，
    # 且这些日志还会被 agent 追加进 tools.md 撑爆 system prompt）。超限时只
    # 保留任务定义行（[agent:xxx] 及其缩进子行），丢弃历史记录段并提示清理。
    prompt = _guard_hb_prompt(prompt)

    hb_session = None
    try:
        import time

        from ethan.providers.base import ThinkingEvent, ToolEvent

        # 按天聚合：一天只开一个 heartbeat session，所有心跳消息都往里面放
        store = await get_session_store()
        today_str = datetime.now().strftime("%Y-%m-%d")
        hb_title = f"[心跳] {today_str} · 系统维护"
        hb_session = await store.find_today_session("heartbeat")
        if hb_session is None:
            # 标题随创建一起落库（单次事务）。不要 create 后再 update_title：
            # 两次写之间进程若被打断（线上是 watchdog 每 ~10s 的重启风暴），
            # 会留下 source=heartbeat 但 title=「新对话」的孤儿会话——
            # 侧栏「心跳」分组按 title 前缀拉取，它永远落不进心跳 Tab，
            # 只能掉进「最新对话」，且后续心跳复用同一条、标题再也补不回来。
            hb_session = await store.create(cfg.defaults.model, source="heartbeat", title=hb_title)
        elif not hb_session.title.startswith("[心跳]") and _is_placeholder_title(hb_session.title, []):
            # 自愈：当天会话已存在（source 命中）却仍是占位标题——历史中断残留，
            # 或早于本修复创建的孤儿。补回前缀，让它回到心跳分组。
            # 这条正是 ETHA-13 线上那条 s_20260923_0028_5bc7 的成因。
            #
            # 只治「从未命名成功」的占位标题（「新对话」/空串）：用户是可以在侧栏
            # 重命名心跳会话的（走 PATCH /sessions/{id}，无前缀校验），若不加这层
            # 限制，用户改的名字会在下次心跳被静默覆盖回去——那是明确的用户意图，
            # 不该被自愈函数抹掉。缺前缀 ≠ 没命名过。
            logger.warning(
                "[Heartbeat] Heal untitled heartbeat session %s (title=%r) -> %r",
                hb_session.id, hb_session.title, hb_title,
            )
            await store.update_title(hb_session.id, hb_title)
            hb_session.title = hb_title

        user_msg = Message(role="user", content=prompt)
        await store.save_message(hb_session.id, user_msg)
        await store.touch(hb_session.id)

        from ethan.core.context import set_session_id
        agent.session_id = hb_session.id
        set_session_id(hb_session.id)

        # 用 stream_chat 执行，收集工具步骤 / 思考 / 正文
        tool_start_times: dict[str, float] = {}
        collected_tool_steps: list[dict] = []
        full = ""
        thought = ""

        async for item in agent.stream_chat([user_msg]):
            if isinstance(item, ThinkingEvent):
                continue  # 思考内容不计入 heartbeat 正文
            if isinstance(item, ToolEvent):
                # 计时/配对 key 用 tool_call_id（同名工具并发时不串），空 id 兜底 tool_name
                _hb_key = item.tool_call_id or item.tool_name
                if item.state == "start":
                    if full:
                        thought += ("\n\n" if thought else "") + full
                        full = ""
                    tool_start_times[_hb_key] = time.time()
                    collected_tool_steps.append({
                        "tool": item.tool_name,
                        "id": item.tool_call_id or "",
                        "args": item.args_summary,
                        "state": "running",
                        "duration_ms": None,
                        "gen_ms": item.gen_ms,
                        "result_preview": "",
                    })
                else:
                    duration_ms = int(
                        (time.time() - tool_start_times.pop(_hb_key, time.time())) * 1000
                    )
                    # 优先按 tool_call_id 精确配对，找不到（旧事件无 id）回退按名匹配
                    _matched = None
                    if item.tool_call_id:
                        for step in reversed(collected_tool_steps):
                            if step.get("id") == item.tool_call_id and step["state"] == "running":
                                _matched = step
                                break
                    if _matched is None:
                        for step in reversed(collected_tool_steps):
                            if step["tool"] == item.tool_name and step["state"] == "running":
                                _matched = step
                                break
                    if _matched is not None:
                        _matched["state"] = item.state
                        _matched["duration_ms"] = duration_ms
                        _matched["result_preview"] = item.result_preview or ""
            elif isinstance(item, str):
                full += item

        usage_dict = {
            "input": agent.usage.input_tokens,
            "output": agent.usage.output_tokens,
            "cache": agent.usage.cache_tokens,
        }
        asst_msg = Message(
            role="assistant",
            content=full,
            thought=thought,
            usage=usage_dict,
            tool_steps=collected_tool_steps,
        )
        await store.save_message(hb_session.id, asst_msg)
        await store.touch(hb_session.id)
        _local_change_gate.commit(Path(workspace))
        logger.info("[Heartbeat] heartbeat.md task done")
    except Exception:
        logger.exception("[Heartbeat] heartbeat.md execution failed")
        # 按天聚合后不删除 session：可能已有之前的消息，删除会丢失当天所有心跳记录


async def _tick() -> None:
    """执行一次心跳：watchdog 检查 + 画像压缩 + heartbeat.md 任务 + skill 进化 + memory.db 清理 + sessions.db 轮转与终态运行清理 + 夜间记忆整理补跑。

    watchdog 先串行（互相拉起逻辑需确保进程存活）；其余任务并行（无依赖、资源不冲突）。
    """
    logger.info("[Heartbeat] tick")
    # 确保 watchdog 进程存活（互相拉起的 server 侧逻辑）
    # 多 worktree 开发时跳过（ETHAN_NO_WATCHDOG=1）
    from ethan.watchdog import check_watchdog_health, watchdog_disabled

    if not watchdog_disabled() and os.environ.get("ETHAN_WATCHDOG_CHILD") != "1":
        try:
            # 用本进程实际监听端口（run_server 启动时写入），否则 watchdog 被
            # 拉起后会盯错端口。非 serve 场景（CLI）没这个变量，回退默认。
            _port = int(os.environ.get("ETHAN_SERVER_PORT", "8900") or "8900")
            check_watchdog_health(port=_port)
        except Exception:
            logger.exception("[Heartbeat] Watchdog health check failed")
    # watchdog 存活后，其余任务并行执行：
    # - 画像压缩、heartbeat.md、skill 进化、db 清理、db 轮转之间无依赖
    # - heartbeat.md 用主模型，skill 进化用 lite model，不抢同一 provider 配额
    # - 各任务内部已有 try/except，return_exceptions=True 再兜一层防止单个失败阻塞其他
    results = await asyncio.gather(
        _consolidate_profiles(),
        _run_heartbeat_md(),
        _update_skills(),
        _cleanup_memory_db(),
        _rotate_session_dbs(),
        _cleanup_session_runs(),
        _catchup_nightly_consolidation(),
        return_exceptions=True,
    )
    for name, result in zip(
        [
            "profiles", "heartbeat.md", "skills", "memory_db",
            "session_dbs", "session_runs", "nightly_catchup",
        ],
        results,
    ):
        if isinstance(result, Exception):
            logger.exception("[Heartbeat] %s failed (uncaught)", name, exc_info=result)


async def _catchup_nightly_consolidation() -> None:
    """补跑漏掉的夜间记忆整理（有界、幂等）。

    午夜任务靠进程内 ``asyncio.sleep`` 触发，没有持久化调度：机器睡眠、进程重启、
    或唤醒时刻漂到午夜前，都会让某个目标日整段漏掉。这里对照 job 表里已完成的
    日期，把窗口内缺失的目标日逐日交给**同一个** ``run_nightly_consolidation(date)``。

    - 每个用户独立对账；claim 幂等，已完成的日期不会被重做。
    - 窗口与单次上限见 ``nightly_schedule``；反复失败的日子有重试上限。
    - 任何异常只记日志，不影响同一 tick 的其他维护任务。

    查询缺口用的是同步 sqlite 连接，放到线程里跑：``MemoryStore`` 首次连接会初始化
    schema（写操作），库正被别处写入时要等锁（busy_timeout 30 秒）。直接在事件循环里
    调用，服务在这期间就无法响应任何请求。
    """
    try:
        from ethan.core.context import ETHAN_USER_ID
        from ethan.core.timezone import get_local_timezone
        from ethan.core.users import get_user_store
        from ethan.memory.nightly_consolidation import run_nightly_consolidation

        today = datetime.now(get_local_timezone()).date()
        for uid in get_user_store().all_user_ids():
            token = ETHAN_USER_ID.set(uid)
            try:
                missing = await asyncio.to_thread(_missing_dates_for_user, uid, today)
                if not missing:
                    continue
                logger.info("[Heartbeat] nightly catch-up for user=%s dates=%s",
                            uid or "default", [d.isoformat() for d in missing])
                for target in missing:
                    await run_nightly_consolidation(target)
            finally:
                ETHAN_USER_ID.reset(token)
    except Exception:
        logger.warning("[Heartbeat] nightly catch-up failed", exc_info=True)


def _missing_dates_for_user(uid: str, today) -> list:
    """在指定用户的上下文里查询需要补跑的目标日。同步函数，供线程调用。

    ``ETHAN_USER_ID`` 是 ContextVar，这里显式按 ``uid`` 设置，不依赖调用方的上下文
    是否被带进线程——``MemoryStore()`` 不带路径，靠它解析到正确的用户库。
    """
    from ethan.core.context import ETHAN_USER_ID
    from ethan.core.services.nightly_schedule import missing_target_dates
    from ethan.memory.store import MemoryStore

    token = ETHAN_USER_ID.set(uid)
    try:
        store = MemoryStore()
        try:
            return missing_target_dates(
                today=today,
                completed=store.completed_daily_dates(user_id=uid),
                attempts=store.daily_attempts(user_id=uid),
            )
        finally:
            store.close()
    finally:
        ETHAN_USER_ID.reset(token)


async def _rotate_session_dbs() -> None:
    """遍历所有用户，sessions.db 超过阈值时归档 keep_days 天前的未置顶会话。

    先按用户 stat sessions.db，未达阈值直接跳过，不为此 init() 写库。
    最近 7 天活跃会话与置顶会话保留在主库；归档文件写入 ~/.ethan/archive/。
    """
    try:
        from ethan.core.context import ETHAN_USER_ID
        from ethan.core.paths import user_sessions_db_path
        from ethan.core.users import get_user_store
        from ethan.memory.session import SessionStore

        for uid in get_user_store().all_user_ids():
            token = ETHAN_USER_ID.set(uid)
            try:
                db_path = user_sessions_db_path()
                threshold = SessionStore.SESSION_DB_SIZE_THRESHOLD
                # 未达阈值时不要 init()：init 会做 PRAGMA journal_mode=DELETE 等写库操作，
                # 每个心跳 tick 都开一次独立连接写库，会在主连接写入时制造锁竞争。
                try:
                    if not db_path.exists() or db_path.stat().st_size < threshold:
                        continue
                except OSError:
                    logger.warning(
                        "[Heartbeat] sessions.db rotation check failed: stat %s", db_path, exc_info=True
                    )
                    continue
                # VACUUM 需要排他锁，使用独立连接避免阻塞主单例
                store = SessionStore(db_path=db_path)
                await store.init()
                try:
                    rotated = await store.rotate_if_needed(threshold=threshold)
                finally:
                    await store.close()
                if rotated:
                    logger.info("[Heartbeat] sessions.db rotated: user=%s", uid or "default")
            finally:
                ETHAN_USER_ID.reset(token)
    except Exception:
        logger.warning("[Heartbeat] sessions.db rotation check failed", exc_info=True)


async def _cleanup_session_runs() -> None:
    """遍历所有用户，清理终态（completed/stopped）会话的检查点与图片载荷。

    不变量见 SessionStore.cleanup_terminal_runs：终态检查点只留 open_questions，
    未定稿会话完整保留结构与 transcript，只把 base64 图片换成引用。
    """
    try:
        from ethan.core.context import ETHAN_USER_ID
        from ethan.core.paths import user_sessions_db_path
        from ethan.core.users import get_user_store
        from ethan.memory.session import SessionStore

        for uid in get_user_store().all_user_ids():
            token = ETHAN_USER_ID.set(uid)
            try:
                store = SessionStore(db_path=user_sessions_db_path())
                await store.init()
                try:
                    stats = await store.cleanup_terminal_runs()
                finally:
                    await store.close()
                if stats.get("changed"):
                    logger.info(
                        "[Heartbeat] session run cleanup: user=%s wire_rows=%s "
                        "terminal_checkpoints=%s freed=%.1fMB",
                        uid or "default", stats.get("wire_rows"),
                        stats.get("terminal_checkpoints"),
                        int(stats.get("freed_bytes") or 0) / 1024 / 1024,
                    )
            finally:
                ETHAN_USER_ID.reset(token)
    except Exception:
        logger.warning("[Heartbeat] session run cleanup failed", exc_info=True)


async def _update_skills() -> None:
    try:
        from ethan.skills.updater import update_skills_from_corrections
        n = await update_skills_from_corrections()
        if n:
            logger.info("[Heartbeat] Updated %d skill(s)", n)
    except Exception:
        logger.exception("[Heartbeat] Skill update failed")


_heartbeat_task: asyncio.Task | None = None
_midnight_task: asyncio.Task | None = None


async def _cleanup_memory_db() -> None:
    """遍历所有用户，清理 memory.db 中的孤儿条目（安全阀）。

    第五层是"永久记忆"，insight_* 与 fact_sync 均豁免；这里只清理类型未知的孤儿条目。
    """
    try:
        from ethan.core.context import ETHAN_USER_ID
        from ethan.core.users import get_user_store
        from ethan.memory.vector_store import VectorStore

        for uid in get_user_store().all_user_ids():
            token = ETHAN_USER_ID.set(uid)
            try:
                vs = VectorStore()
                deleted = vs.cleanup_expired()
                if deleted:
                    logger.info("[Heartbeat] memory.db cleanup: user=%s deleted=%d", uid, deleted)
                vs.close()
            finally:
                ETHAN_USER_ID.reset(token)
    except Exception:
        logger.warning("[Heartbeat] memory.db cleanup failed", exc_info=True)


async def _loop() -> None:
    from ethan.core.config import get_config
    # 延迟 60 秒后才开始第一次，避免服务刚启动时立即触发
    await asyncio.sleep(60)
    while True:
        try:
            await _tick()
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("[Heartbeat] Unexpected error in tick")
        cfg = get_config()
        interval = cfg.defaults.heartbeat.interval_minutes * 60
        await asyncio.sleep(interval)


async def _midnight_loop() -> None:
    """每天 0 点执行夜间统一沉淀（做梦）—— 遍历所有用户，各自沉淀昨日数据。

    目标日在 **arm 时固定**（``arm_midnight``），唤醒后原样使用。以前是唤醒后才用
    ``date.today() - 1`` 现算，而睡眠/唤醒会让实际唤醒时刻偏离计划（实测漂移近
    24 小时），于是「处理哪一天」取决于机器何时醒来，无法从日志推断。

    固定目标日带来的是确定性：处理的日期只由 arm 时刻决定。它**不负责**补回已经
    漏掉的日子——那由 ``_catchup_nightly_consolidation`` 对照 job 表完成。
    """
    while True:
        try:
            from ethan.core.services.nightly_schedule import arm_midnight
            from ethan.core.timezone import get_local_timezone

            arm = arm_midnight(datetime.now(get_local_timezone()))
            logger.info(
                "[Heartbeat] Midnight consolidation scheduled in %.0f seconds (target %s)",
                arm.wait_seconds, arm.target_date,
            )
            await asyncio.sleep(max(0.0, arm.wait_seconds))

            # 遍历所有用户，各自执行夜间统一沉淀（与其它心跳任务一致的 per-user 模式）
            from ethan.core.context import ETHAN_USER_ID
            from ethan.core.users import get_user_store
            from ethan.memory.nightly_consolidation import run_nightly_consolidation
            total_added = 0
            for uid in get_user_store().all_user_ids():
                token = ETHAN_USER_ID.set(uid)
                try:
                    result = await run_nightly_consolidation(arm.target_date)
                    total_added += result.get("insights_added", 0)
                finally:
                    ETHAN_USER_ID.reset(token)
            logger.info("[Heartbeat] Midnight consolidation done for %s, stored %d new memories across all users",
                        arm.target_date, total_added)

            # 每周体检 system/*.md 体积（内部按 7 天节流，每天进来只做事一次）。
            # 只报告不动手 —— 自动归档会误伤「标题像日志、内容是活规则」的章节，
            # 详见 system_files_check 的模块 docstring。
            try:
                from ethan.core.services.system_files_check import check_system_files

                check_system_files()
            except Exception:
                logger.debug("[Heartbeat] system files check failed", exc_info=True)
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("[Heartbeat] Midnight consolidation failed")
            await asyncio.sleep(3600)  # 失败后等 1 小时重试


def start_heartbeat() -> None:
    global _heartbeat_task, _midnight_task
    from ethan.core.config import get_config
    if not get_config().defaults.heartbeat.enabled:
        logger.info("[Heartbeat] Disabled by config")
        return
    if _heartbeat_task and not _heartbeat_task.done():
        return
    _heartbeat_task = asyncio.create_task(_loop())
    _midnight_task = asyncio.create_task(_midnight_loop())
    logger.info("[Heartbeat] Started (interval=%dm)", get_config().defaults.heartbeat.interval_minutes)


def stop_heartbeat() -> None:
    global _heartbeat_task, _midnight_task
    if _heartbeat_task and not _heartbeat_task.done():
        _heartbeat_task.cancel()
    if _midnight_task and not _midnight_task.done():
        _midnight_task.cancel()
