"""飞书渠道共享状态与工具函数。

纯数据 + 轻量工具，无 IO，供 lark_stream / lark_agent_loop 复用：
- 会话映射（chat_id → session_id）
- 聊天锁（同 chat 串行化 Agent 处理）
- 任务登记表（供 /stop 取消进行中生成）
- 幂等去重（message_id 去重）
- 转发消息缓存（merge_forward 等待说明消息）
- 持久化辅助（lark_sessions.json）
- 工具进度气泡污染检测
"""
from __future__ import annotations

import asyncio
import logging
import re
import time as _time
from collections import deque

logger = logging.getLogger(__name__)

# ── chat_id → session_id 内存映射 ─────────────────────────────────────────────
_lark_chat_map: dict[str, str] = {}

# ── chat 串行锁 ────────────────────────────────────────────────────────────────
_lark_chat_locks: dict[str, asyncio.Lock] = {}


def _get_chat_lock(chat_id: str) -> asyncio.Lock:
    """取（或创建）该 chat 的串行锁。锁对象复用，跨消息持久。"""
    lock = _lark_chat_locks.get(chat_id)
    if lock is None:
        lock = asyncio.Lock()
        _lark_chat_locks[chat_id] = lock
    return lock


# ── 任务登记表 ─────────────────────────────────────────────────────────────────
# chat_id -> 正在处理该 chat 消息的 Agent task 集合。供 /stop 取消进行中的生成。
# 事件分发是 fire-and-forget，同一 chat 连发多条会并发跑，故用 set 而非单值。
_lark_running_tasks: dict[str, set[asyncio.Task]] = {}


def _untrack_task(chat_id: str, task) -> None:
    """从登记表摘掉某个 task（每条消息结束时调）。空集合顺手清掉，避免泄漏。"""
    s = _lark_running_tasks.get(chat_id)
    if s is not None:
        s.discard(task)
        if not s:
            _lark_running_tasks.pop(chat_id, None)


async def _stop_lark_task(cid: str) -> bool:
    """取消该 chat 所有进行中的 Agent 生成任务。返回是否真的停了至少一个。"""
    tasks = _lark_running_tasks.get(cid)
    if not tasks:
        return False
    stopped = False
    for t in list(tasks):
        if not t.done():
            t.cancel()
            stopped = True
    return stopped


# ── 自然语言中止关键词 ─────────────────────────────────────────────────────────
_ABORT_KEYWORDS = {"停", "停下", "不用了", "取消", "stop", "中止", "停止"}

# ── 幂等去重 ──────────────────────────────────────────────────────────────────
_seen_message_ids: set[str] = set()
_seen_message_order: deque[str] = deque(maxlen=2000)


def _already_handled(message_id: str) -> bool:
    """命中返回 True（重复事件，应丢弃）；否则登记并返回 False。同步执行，天然原子。"""
    if not message_id:
        return False
    if message_id in _seen_message_ids:
        return True
    if len(_seen_message_order) == _seen_message_order.maxlen:
        _seen_message_ids.discard(_seen_message_order[0])
    _seen_message_order.append(message_id)
    _seen_message_ids.add(message_id)
    return False


# ── 重复消息熔断（防回环）────────────────────────────────────────────────────
# 场景：另一个本地 agent（如 LarkAgentX）以主人身份向主渠道反复发送同一文本，
# 与 bot 的回复互相触发形成死循环。同一 (chat, sender) 在窗口内重复同一文本
# 超过阈值即判定回环并丢弃，冷却期内继续丢弃；文本变化或冷却结束后自动恢复。
_REPEAT_WINDOW = 60.0      # 统计窗口（秒）
_REPEAT_LIMIT = 5          # 窗口内允许的最大重复次数
_REPEAT_COOLDOWN = 300.0   # 触发后静默冷却（秒）
_repeat_state: dict[tuple[str, str], dict] = {}


def _is_repeat_loop(chat_id: str, sender_open_id: str, text: str) -> bool:
    """命中返回 True（应丢弃并告警）；否则登记并返回 False。同步执行，天然原子。"""
    if not chat_id or not text:
        return False
    now = _time.time()
    key = (chat_id, sender_open_id)
    cur = _repeat_state.get(key)
    if cur is None or cur["text"] != text:
        _repeat_state[key] = {
            "text": text, "first": now, "count": 1, "suppressed_until": 0.0,
        }
        return False
    if now < cur["suppressed_until"]:
        return True
    if cur["suppressed_until"] and now >= cur["suppressed_until"]:
        # 冷却结束：放行一条做试探并重置计数；若同一文本继续出现会再次熔断
        cur["first"] = now
        cur["count"] = 1
        cur["suppressed_until"] = 0.0
        return False
    if now - cur["first"] > _REPEAT_WINDOW:
        cur["first"] = now
        cur["count"] = 1
        return False
    cur["count"] += 1
    if cur["count"] > _REPEAT_LIMIT:
        cur["suppressed_until"] = now + _REPEAT_COOLDOWN
        return True
    return False


# ── 转发消息缓存 ───────────────────────────────────────────────────────────────
_FORWARD_MSG_TYPES = {"merge_forward", "forward", "share_chat", "system_status", "complex"}
_FORWARD_CONTENT_RE = re.compile(
    r"^\s*(?:\[Merged forward|---------- Forwarded message|\[System message|\[Chat card)"
)
_forwarded_cache: dict[str, list[tuple[str, str, float]]] = {}
_FORWARDED_TTL = 120.0  # 秒


def _is_forwarded_message(msg_type: str, text: str) -> bool:
    if (msg_type or "") in _FORWARD_MSG_TYPES:
        return True
    return bool(_FORWARD_CONTENT_RE.match(text or ""))


def _cache_forwarded(chat_id: str, message_id: str, content: str) -> None:
    import time as _t
    _forwarded_cache.setdefault(chat_id, []).append((message_id, content, _t.time()))
    logger.debug("[Lark] cached forwarded msg chat=%s msg=%s len=%d", chat_id, message_id, len(content))


def _pop_forwarded_with_ids(chat_id: str) -> list[tuple[str, str]]:
    """取出并清空转发缓存，返回未过期的 [(message_id, content), ...] 列表。"""
    import time as _t
    entries = _forwarded_cache.pop(chat_id, None)
    if not entries:
        return []
    now = _t.time()
    return [(mid, c) for (mid, c, ts) in entries if now - ts <= _FORWARDED_TTL]


def _pop_forwarded(chat_id: str) -> str:
    entries = _pop_forwarded_with_ids(chat_id)
    if not entries:
        return ""
    if len(entries) == 1:
        return entries[0][1]
    return "\n\n".join(f"--- 转发消息 {i + 1} ---\n{c}" for i, (_mid, c) in enumerate(entries))


# ── 持久化辅助 ────────────────────────────────────────────────────────────────
def _lark_map_file():
    from ethan.core.paths import user_lark_sessions_path
    target = user_lark_sessions_path()
    # 迁移：旧路径 memory/lark_sessions.json → 新路径 lark_sessions.json
    if not target.exists():
        from ethan.core.paths import user_memory_dir
        old = user_memory_dir() / "lark_sessions.json"
        if old.exists():
            import shutil
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(str(old), str(target))
    return target


def _load_lark_map():
    import json
    f = _lark_map_file()
    if f.exists():
        try:
            return json.loads(f.read_text())
        except Exception:
            pass
    return {}


def _save_lark_map(mapping: dict):
    import json
    f = _lark_map_file()
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text(json.dumps(mapping, ensure_ascii=False))


def _lark_welcomed() -> bool:
    from ethan.core.paths import user_lark_welcomed_path
    target = user_lark_welcomed_path()
    if not target.exists():
        # 迁移：旧路径 memory/.lark_welcomed
        from ethan.core.paths import user_memory_dir
        old = user_memory_dir() / ".lark_welcomed"
        if old.exists():
            import shutil
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(str(old), str(target))
    return target.exists()


def _mark_lark_welcomed() -> None:
    from ethan.core.paths import user_lark_welcomed_path
    f = user_lark_welcomed_path()
    f.parent.mkdir(parents=True, exist_ok=True)
    f.touch()


# ── 群聊消息本地缓存 ───────────────────────────────────────────────────────────
# 仅群聊（oc_ 前缀），私聊不需要（session history 已有全量记录）。
_GROUP_CACHE_SIZE = 30
_group_chat_cache: dict[str, deque] = {}  # chat_id -> deque[{sender, text, time}]


def _cache_group_message(chat_id: str, sender_id: str, text: str, time_str: str) -> None:
    cache = _group_chat_cache.setdefault(chat_id, deque(maxlen=_GROUP_CACHE_SIZE))
    cache.append({"sender": sender_id, "text": text, "time": time_str})


def _get_group_context(chat_id: str, limit: int = 10) -> list[dict]:
    """从本地缓存读取群聊最近消息，不含最后一条（当前正在处理的消息本身），时间正序。"""
    cache = _group_chat_cache.get(chat_id)
    if not cache:
        return []
    items = list(cache)
    if items:
        items = items[:-1]
    return items[-limit:]


async def _should_respond_to_group_message(text: str, lark_cfg, event_data: dict | None = None) -> bool:
    """根据 group_response_mode 判断是否响应该群聊消息。P2P 消息不经此函数。"""
    import fnmatch
    mode = getattr(lark_cfg, "group_response_mode", "mention_only") or "mention_only"
    if mode == "always":
        return True
    if mode == "mention_only":
        # 群消息事件会带上所有被 @ 的对象（包括 @ 别的 bot / @ 普通人），必须精确判断
        # 是否 @ 了本 bot。判定优先级：
        #   1. mentions 中 id == bot_open_id（最可靠，重名/改名都不受影响）
        #   2. mentions 中 name == bot_name（兼容没拿到 open_id 的旧配置）
        #   3. 纯文本 @bot_name 兜底
        # 注意：不能因为「有 mentions 但没配 bot_name」就放行——那会把群里所有 @ 都当成
        # 叫本 bot，导致 @ 别人时机器人乱回复（线上已复现）。bot 身份会自动从
        # /open-apis/bot/v3/info 解析并缓存，见 client._resolve_bot_identity。
        from ethan.interface.channels.lark.client import _resolve_bot_identity

        bot_open_id, bot_name = await _resolve_bot_identity(lark_cfg)
        bot_open_id = getattr(lark_cfg, "bot_open_id", "") or bot_open_id or ""
        bot_name = getattr(lark_cfg, "bot_name", "") or bot_name or ""
        if event_data:
            mentions = event_data.get("mentions") or []
            if mentions:
                for m in mentions:
                    _m_id = (m.get("id", "") or "").strip()
                    _m_name = (m.get("name", "") or m.get("key", "") or "").lstrip("@")
                    if bot_open_id and _m_id and _m_id == bot_open_id:
                        return True
                    if bot_name and _m_name and _m_name == bot_name:
                        return True
                # 有 mentions 但都不是本 bot → 别人 @ 了其它对象，不响应
                return False
            # 没有结构化 mentions：lark-cli 的 is_mentioned/mentioned_bot 仅作为
            # 在确认是 @ 事件时的辅助信号（仍要求能对上本 bot，避免误信）。
            if event_data.get("is_mentioned") or event_data.get("mentioned_bot"):
                return bool(bot_open_id or bot_name) and bool(text)
        # 兜底文本匹配（结构化 mentions 缺失时）
        if bot_name and f"@{bot_name}" in text:
            return True
        return False
    if mode == "keywords":
        keywords = getattr(lark_cfg, "group_keywords", []) or []
        tl = text.lower()
        return any(fnmatch.fnmatch(tl, f"*{kw.lower()}*") or kw.lower() in tl for kw in keywords)
    if mode == "llm_filter":
        try:
            from ethan.core.config import get_config
            from ethan.memory.consolidator import get_lite_model
            from ethan.providers.base import Message as _Msg
            from ethan.providers.manager import create_provider
            cfg = get_config()
            provider = create_provider(get_lite_model(cfg.defaults.model), cfg)
            hint = getattr(lark_cfg, "group_llm_filter_hint", "") or \
                "这条群聊消息是否需要AI助手回复？只回答 yes 或 no，不要其他内容。"
            resp = await provider.chat(
                [_Msg(role="user", content=f"{hint}\n\n消息：{text}")],
                system="你是一个判断器，只输出 yes 或 no。",
            )
            return "yes" in (resp.content or "").lower()
        except Exception:
            logger.warning("[Lark] llm_group_filter failed, defaulting to NOT respond")
            return False
    # 未知模式，安全起见不响应
    return False


# ── 消息合并（debounce）──────────────────────────────────────────────────────
# 同一 (chat_id, sender) 连发多条普通消息时合并成一次 Agent 调用，避免连发 N 条触发 N 次 Agent。
# 策略：第 1 条等 1s 触发，每来一条重置为 1s（"延长 1s"语义），总等待不超过 5s。
# 命令路径不参与 debounce：/stop/中止关键词 cancel 队列，其他命令先 flush 再执行。
_DEBOUNCE_INITIAL = 1.0
_DEBOUNCE_MAX = 5.0
_debounce_queue: dict[tuple[str, str], dict] = {}


def _get_debounce_queue(chat_id: str, sender_open_id: str) -> dict | None:
    return _debounce_queue.get((chat_id, sender_open_id))


def _init_debounce_queue(
    chat_id: str,
    sender_open_id: str,
    *,
    event_data: dict,
    text: str,
    message_id: str,
    owner_open_id: str,
    is_owner: bool,
    owner_claimed: bool,
    btw_mode: bool,
    ts,
) -> dict:
    """第 1 条消息入队：记录完整上下文（后续 flush 时复用第 1 条的 event_data/identity）。"""
    q: dict = {
        "event_data": event_data,
        "texts": [text],
        "message_ids": [message_id],
        "items": [{
            "message_id": message_id,
            "message_type": event_data.get("message_type", "text"),
            "text": text,
        }],
        "first_ts": _time.time(),
        "timer": None,
        "ts": ts,
        "owner_open_id": owner_open_id,
        "is_owner": is_owner,
        "owner_claimed": owner_claimed,
        "btw_mode": btw_mode,
    }
    _debounce_queue[(chat_id, sender_open_id)] = q
    return q


def _append_debounce_queue(
    chat_id: str,
    sender_open_id: str,
    *,
    text: str,
    message_id: str,
    message_type: str = "text",
) -> dict:
    """后续消息追加到已有队列。保留每条消息的 (message_id, message_type, text) 供资源下载。"""
    q = _debounce_queue[(chat_id, sender_open_id)]
    q["texts"].append(text)
    q["message_ids"].append(message_id)
    q.setdefault("items", []).append({
        "message_id": message_id,
        "message_type": message_type,
        "text": text,
    })
    return q


def _pop_debounce_queue(chat_id: str, sender_open_id: str) -> dict | None:
    return _debounce_queue.pop((chat_id, sender_open_id), None)


def _schedule_debounce_flush(q: dict, chat_id: str, sender_open_id: str) -> None:
    """重置定时器：每次来一条重置为 1s，总等待不超过 5s（超过则立即触发）。"""
    if q["timer"] is not None and not q["timer"].done():
        q["timer"].cancel()
    elapsed = _time.time() - q["first_ts"]
    remaining = _DEBOUNCE_MAX - elapsed
    delay = min(_DEBOUNCE_INITIAL, max(0.1, remaining))
    # 延迟导入避免循环依赖（lark_stream 反向导入 state 的纯数据函数）
    from ethan.interface.channels.lark.stream import _delayed_debounce_flush
    q["timer"] = asyncio.create_task(_delayed_debounce_flush(chat_id, sender_open_id, delay))


async def _cancel_debounce_timer(q: dict) -> None:
    if q["timer"] is not None and not q["timer"].done():
        q["timer"].cancel()
        try:
            await q["timer"]
        except asyncio.CancelledError:
            pass
    q["timer"] = None


# ── 工具进度污染检测 ───────────────────────────────────────────────────────────
_TOOL_LINE_RE = re.compile(r'\*\*(?:📖|💻|🔍|🌐|📁|✏️|🧠|💾|⏰|📋|✨|👤|📝|🔧)')


def _looks_like_tool_trace(text: str) -> bool:
    """检测文本是否像工具调用过程格式（模型污染历史后在正文里模仿的格式）。"""
    if not text:
        return False
    lines = [ln for ln in text.split("\n") if ln.strip()]
    if len(lines) < 2:
        return False
    tool_lines = sum(1 for ln in lines if _TOOL_LINE_RE.search(ln))
    return tool_lines >= 2


# ── 答案卡片登记表 ─────────────────────────────────────────────────────────────
# answer_msg_id → {chat_id, session_id, question, question_msg_id, answer_text,
#                   assistant_row_id, _ts}。供卡片按钮回调（重新生成/复制原文）和
# reaction 反馈（👍/👎）定位上下文。仅内存：进程重启后旧卡片按钮回复"找不到上下文"。
_ANSWER_MAP_TTL = 86400.0  # 24h
_ANSWER_MAP_MAX = 100
_lark_answer_map: dict[str, dict] = {}


def _prune_answer_map() -> None:
    """清理过期条目并限制总量（插入时调用，代价低）。"""
    now = _time.time()
    expired = [k for k, v in _lark_answer_map.items() if now - v.get("_ts", 0) > _ANSWER_MAP_TTL]
    for k in expired:
        _lark_answer_map.pop(k, None)
    while len(_lark_answer_map) > _ANSWER_MAP_MAX:
        _lark_answer_map.pop(next(iter(_lark_answer_map)), None)


def _register_answer(
    answer_msg_id: str,
    *,
    chat_id: str,
    session_id: str,
    question: str,
    question_msg_id: str,
    assistant_row_id: int | None = None,
) -> None:
    """定稿答案卡片时登记上下文，供按钮回调 / reaction 反馈反查。"""
    if not answer_msg_id:
        return
    _prune_answer_map()
    _lark_answer_map[answer_msg_id] = {
        "chat_id": chat_id,
        "session_id": session_id,
        "question": question,
        "question_msg_id": question_msg_id,
        "answer_text": "",
        "assistant_row_id": assistant_row_id,
        "_ts": _time.time(),
    }
    while len(_lark_answer_map) > _ANSWER_MAP_MAX:
        _lark_answer_map.pop(next(iter(_lark_answer_map)), None)


def _update_answer_entry(
    answer_msg_id: str,
    *,
    answer_text: str | None = None,
    assistant_row_id: int | None = None,
) -> None:
    """定稿后补写最终答案文本/落库行 id（登记时答案可能还在流式更新）。

    两个字段都可选、各自独立：定稿时常只回写 assistant_row_id（此时没有新文本），
    若把 answer_text 设为必传，这类「只补行 id」的调用会抛 TypeError（见
    agent.py 定稿分支）。只有显式传入时才覆盖对应字段，None 表示本次不动它。
    """
    entry = _lark_answer_map.get(answer_msg_id)
    if not entry:
        return
    if answer_text is not None:
        entry["answer_text"] = answer_text
    if assistant_row_id is not None:
        entry["assistant_row_id"] = assistant_row_id


def _get_answer_entry(answer_msg_id: str) -> dict | None:
    if not answer_msg_id:
        return None
    entry = _lark_answer_map.get(answer_msg_id)
    if entry and _time.time() - entry.get("_ts", 0) > _ANSWER_MAP_TTL:
        _lark_answer_map.pop(answer_msg_id, None)
        return None
    return entry


def _collect_tail_feedback(history) -> list[str]:
    """收集最后一条 assistant 之后的 [用户反馈] 行（reaction 👍/👎 落库的孤立 user 行）。

    上下文构建按 user→assistant 严格配对，孤立的反馈行永远配不进热区——不显式
    收集就永远进不了 agent 上下文。拼进本轮 agent_user_text 前缀后，本轮回答
    落库，反馈行位于新的最后一条 assistant 之前，后续轮次自然不再重复收集。
    返回时间正序。
    """
    out: list[str] = []
    for m in reversed(history):
        role = getattr(m, "role", "")
        if role == "assistant":
            break
        if role == "user" and (getattr(m, "content", "") or "").startswith("[用户反馈]"):
            out.append(m.content.strip())
    out.reverse()
    return out
