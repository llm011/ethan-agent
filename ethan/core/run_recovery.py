"""Durable, owner-scoped recovery claims in the same database as their targets."""
from __future__ import annotations

import asyncio
import json
import sqlite3
import time
import uuid
from contextlib import contextmanager
from contextvars import ContextVar
from pathlib import Path

from ethan.core.consent import ConsentProvider

RECOVERY_CONSENT: ContextVar[ConsentProvider | None] = ContextVar("recovery_consent", default=None)


class RecoveryConsentProvider(ConsentProvider):
    """Fail closed without unattended approval futures or cached session grants."""
    streamed = False

    def __init__(self, session_id):
        self.session_id = session_id
        self.blocked = False

    def policy_check(self, tool, side_effect):
        if side_effect or tool not in READ_ONLY_TOOLS:
            self.blocked = True
            return "恢复过程仅允许明确只读工具；此操作需要用户确认，不会自动执行"
        return None

    async def request(self, description, tool="", detail="", always=False):
        self.blocked = True
        return False

    def cancel_all(self):
        pass

# Deliberately narrow: polymorphic shell/browser/file tools are NOT read-only.
# progress_note / note_gap 无副作用；新检查点已不让它们进 inflight，这里兜住旧数据。
READ_ONLY_TOOLS = frozenset({"read", "file_read", "list_directory", "glob", "grep", "web_search", "web_fetch",
                             "progress_note", "note_gap"})
TERMINAL = frozenset({"completed", "cancelled"})
SUPPORTED_CHANNELS = frozenset({"web", "desktop"})
MAX_ATTEMPTS = 3
CONFIRMABLE_PREFIX = "在途工具"


def is_confirmable_reason(reason) -> bool:
    """Only unknown inflight side effects may be cleared by explicit confirmation.

    New goals, stops, unsupported channels and missing checkpoints are not
    overridable by a confirmation click; they must be reconciled or cancelled.
    """
    return str(reason or "").startswith(CONFIRMABLE_PREFIX)


class RunRecoveryQueue:
    def __init__(self, db_path: Path, user_id: str = "", lease_seconds: float = 300):
        self.db_path = Path(db_path)
        self.user_id = user_id
        self.lease_seconds = lease_seconds

    @contextmanager
    def _db(self):
        db = sqlite3.connect(str(self.db_path), timeout=5)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys=ON")
        try:
            db.execute("BEGIN IMMEDIATE")
            db.execute("""CREATE TABLE IF NOT EXISTS run_recovery (
                message_id INTEGER PRIMARY KEY REFERENCES messages(id) ON DELETE CASCADE,
                user_id TEXT NOT NULL, session_id TEXT NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
                model TEXT NOT NULL, mode TEXT NOT NULL, channel TEXT NOT NULL,
                status TEXT NOT NULL, attempts INTEGER NOT NULL DEFAULT 0,
                next_retry_at REAL NOT NULL DEFAULT 0, lease_until REAL NOT NULL DEFAULT 0,
                lease_token TEXT NOT NULL DEFAULT '', last_error TEXT NOT NULL DEFAULT '',
                dismissed_at REAL NOT NULL DEFAULT 0,
                created_at REAL NOT NULL, updated_at REAL NOT NULL)""")
            # 老库升级：补上持久「用户已关闭提示」标记列。
            cols = {r[1] for r in db.execute("PRAGMA table_info(run_recovery)")}
            if "dismissed_at" not in cols:
                db.execute("ALTER TABLE run_recovery ADD COLUMN dismissed_at REAL NOT NULL DEFAULT 0")
            yield db
            db.commit()
        except BaseException:
            db.rollback()
            raise
        finally:
            db.close()

    def _target(self, db, message_id):
        return db.execute("""SELECT m.*, s.source AS channel, s.mode, s.title AS session_title,
            COALESCE(NULLIF(m.model,''),s.model) AS original_model
            FROM messages m JOIN sessions s ON s.id=m.session_id WHERE m.id=?""", (message_id,)).fetchone()

    def _is_scheduled(self, db, target):
        """定时任务由调度器按计划触发，不参与持久恢复队列（避免误续跑高频任务）。"""
        if target["channel"] == "schedule" or (target["session_title"] or "").startswith("[定时]"):
            return True
        schedule = db.execute("SELECT 1 FROM sqlite_master WHERE name='schedule_message_attribution'").fetchone()
        return bool(schedule and db.execute(
            "SELECT 1 FROM schedule_message_attribution WHERE message_id=?", (target["id"],)).fetchone())

    def _safety(self, db, target):
        if target is None:
            return "cancelled", "恢复目标已删除"
        if target["status"] == "stopped":
            return "cancelled", "用户已停止本轮任务"
        if target["status"] == "completed":
            return "completed", "目标已经完成"
        if self._is_scheduled(db, target):
            return "cancelled", "定时任务不参与自动恢复；请等待下次调度或手动触发任务"
        if target["role"] != "assistant" or target["status"] not in ("interrupted", "incomplete"):
            return "needs_confirmation", "目标不是可恢复的中断/未完成 assistant"
        # incomplete（提前收尾）与 interrupted 走同一套检查点/在途工具安全判定：
        # 最后一轮无 tool_call 时 inflight 已清空，得到 waiting，用户点气泡
        # 「继续执行」走正常交互授权续跑；若检查点仍有在途工具则照旧要求确认。
        # incomplete 不会被启动恢复扫描（只扫 running），无人值守不会自动重放。
        # Check EVERY later message, not merely the last assistant: user input supersedes a goal.
        later = db.execute("SELECT id,status FROM messages WHERE session_id=? AND id>? LIMIT 1",
                           (target["session_id"], target["id"])).fetchone()
        if later:
            # A later message supersedes this goal permanently; automatic recovery is
            # impossible and confirmation cannot override it. Treat it as cancelled so
            # the row is terminal and does not linger as a forever "needs confirmation".
            return "cancelled", "会话已有后续消息，旧目标不能自动续跑"
        try:
            checkpoint = json.loads(target["run_checkpoint"] or "{}")
        except (ValueError, TypeError):
            checkpoint = None
        if not isinstance(checkpoint, dict) or not checkpoint:
            return "needs_confirmation", "缺少有效运行检查点"
        if checkpoint.get("phase") in {"stopped", "cancelled"}:
            return "cancelled", "用户已停止本轮任务"
        if target["channel"] not in SUPPORTED_CHANNELS:
            return "needs_confirmation", f"{target['channel']} 来源尚不支持安全派发恢复，请在原渠道确认执行结果；不会转为普通聊天"
        inflight = checkpoint.get("inflight", [])
        if not isinstance(inflight, list) or any(not isinstance(c, dict) or c.get("name") not in READ_ONLY_TOOLS for c in inflight):
            return "needs_confirmation", "在途工具执行结果未知，可能已有副作用；请先核实，禁止自动重放"
        return "waiting", ""

    def _enqueue(self, db, message_id, startup=False):
        target = self._target(db, message_id)
        if target is None:
            return None
        status, reason = self._safety(db, target)
        # Startup never sweeps historical interrupted rows, and only queues checkpointed latest runs.
        if startup and (not target["run_checkpoint"] or db.execute(
                "SELECT 1 FROM messages WHERE session_id=? AND id>? LIMIT 1",
                (target["session_id"], message_id)).fetchone() or status in TERMINAL):
            return None
        now = time.time()
        db.execute("""INSERT OR IGNORE INTO run_recovery
            (message_id,user_id,session_id,model,mode,channel,status,last_error,created_at,updated_at)
            VALUES(?,?,?,?,?,?,?,?,?,?)""", (message_id, self.user_id, target["session_id"],
            target["original_model"] or "", target["mode"], target["channel"], status, reason, now, now))
        return self._get(db, message_id)

    def _get(self, db, message_id):
        row = db.execute("SELECT * FROM run_recovery WHERE message_id=? AND user_id=?",
                         (message_id, self.user_id)).fetchone()
        return dict(row) if row else None

    async def enqueue(self, message_id, startup=False):
        def run():
            with self._db() as db:
                return self._enqueue(db, message_id, startup)
        return await asyncio.to_thread(run)

    async def startup(self):
        """Capture this boot's running IDs and convert+enqueue in ONE transaction."""
        def run():
            with self._db() as db:
                ids = [r[0] for r in db.execute("SELECT id FROM messages WHERE status='running'")]
                db.execute("UPDATE messages SET status='interrupted',error=CASE WHEN COALESCE(error,'')='' THEN ? ELSE error END WHERE status='running'",
                           ("服务进程重新启动，上轮执行未完成；请检查已完成步骤，避免重复副作用。",))
                db.execute("UPDATE background_tasks SET status='interrupted',ended_at=? WHERE status='running'", (time.time(),))
                return [row for mid in ids if (row := self._enqueue(db, mid, startup=True))]
        return await asyncio.to_thread(run)

    async def get(self, message_id):
        def run():
            with self._db() as db:
                return self._get(db, message_id)
        return await asyncio.to_thread(run)

    def _recheck(self, db, row):
        status, reason = self._safety(db, self._target(db, row["message_id"]))
        if status == "completed" and row["attempts"] > 0:
            # Old resume implementations marked the target completed as a CLAIM.
            # Without our token-fenced completion receipt this is not success.
            status, reason = "needs_confirmation", "旧恢复目标标记完成但缺少实际续跑完成凭据，请核查"
        if status != "waiting":
            changed = (row["status"] != status or row["last_error"] != reason
                       or row["lease_token"] or row["lease_until"])
            if changed:
                db.execute("UPDATE run_recovery SET status=?,last_error=?,lease_token='',lease_until=0,updated_at=? WHERE message_id=? AND user_id=?",
                           (status, reason, time.time(), row["message_id"], self.user_id))
            return False
        if row["status"] == "recovering" and row["lease_until"] <= time.time():
            # No durable receipt tells whether the previous dispatcher reached chat.
            db.execute("UPDATE run_recovery SET status='needs_confirmation',last_error=?,lease_token='',lease_until=0,updated_at=? WHERE message_id=? AND user_id=?",
                       ("恢复租约已过期，上一恢复是否已执行未知；请核实后手动发送消息", time.time(), row["message_id"], self.user_id))
            return False
        return True

    # 终态行在界面上只保留很短的反馈窗口；更早的历史终态行不再下发给 UI
    # （服务端永久保存，恢复器也不依赖它们）。避免老 cancelled 行在每个会话里
    # 反复出现、前端内存隐藏又被轮询/重挂载推翻。
    UI_TERMINAL_TTL_SECONDS = 30 * 60

    async def list(self, session_id=None, ui_only=False):
        def run():
            now = time.time()
            with self._db() as db:
                rows = [dict(r) for r in db.execute("SELECT * FROM run_recovery WHERE user_id=? ORDER BY created_at DESC", (self.user_id,))]
                for row in rows:
                    if row["status"] not in TERMINAL and (row["status"] != "recovering" or row["lease_until"] <= time.time()):
                        self._recheck(db, row)
                rows = [dict(r) for r in db.execute("SELECT * FROM run_recovery WHERE user_id=? ORDER BY created_at DESC", (self.user_id,))]
                out = []
                for r in rows:
                    if session_id is not None and r["session_id"] != session_id:
                        continue
                    if ui_only:
                        if r.get("dismissed_at", 0):
                            # 用户明确关掉过：除非之后又产生了「新的」安全确认，否则不再下发。
                            if not (r["status"] == "needs_confirmation" and r["updated_at"] > r["dismissed_at"]):
                                continue
                        elif r["status"] in TERMINAL and now - r["updated_at"] > self.UI_TERMINAL_TTL_SECONDS:
                            continue
                    out.append(r)
                return out
        return await asyncio.to_thread(run)

    async def dismiss(self, message_id):
        """持久记录「用户已关闭这条提示」。只隐藏横幅，不取消后台恢复。"""
        def run():
            with self._db() as db:
                db.execute(
                    "UPDATE run_recovery SET dismissed_at=? WHERE message_id=? AND user_id=?",
                    (time.time(), message_id, self.user_id),
                )
                return self._get(db, message_id)
        return await asyncio.to_thread(run)

    async def claim(self, message_id, confirmed=False):
        def run():
            with self._db() as db:
                row = self._get(db, message_id)
                if not row or row["status"] in TERMINAL or (row["status"] == "recovering" and row["lease_until"] > time.time()):
                    return None
                if row["status"] == "recovering":
                    self._recheck(db, row)
                    return None
                if row["attempts"] >= MAX_ATTEMPTS:
                    db.execute("UPDATE run_recovery SET status='needs_confirmation',last_error=?,lease_token='',lease_until=0,updated_at=? WHERE message_id=? AND user_id=?",
                               ("已达到恢复重试上限，请核查任务后人工处理", time.time(), message_id, self.user_id))
                    return None
                safe = self._recheck(db, row)
                if not safe:
                    # Confirmation is NOT permission to override a new goal, stop, or unknown source.
                    target = self._target(db, message_id)
                    status, reason = self._safety(db, target)
                    if not confirmed or status != "needs_confirmation" or not is_confirmable_reason(reason):
                        return None
                elif row["status"] == "needs_confirmation":
                    # `_recheck` returned "safe", but the row is still waiting on a
                    # confirmation with its recorded reason. Only the unknown-inflight
                    # reason may be cleared; lease expiry, retry exhaustion and other
                    # recorded reasons must stay non-confirmable even with confirmed=true.
                    if not confirmed or not is_confirmable_reason(row["last_error"]):
                        return None
                if not confirmed and row["next_retry_at"] > time.time():
                    return None
                now, token = time.time(), uuid.uuid4().hex
                db.execute("UPDATE run_recovery SET status='recovering',attempts=attempts+1,lease_token=?,lease_until=?,updated_at=? WHERE message_id=? AND user_id=?",
                           (token, now + self.lease_seconds, now, message_id, self.user_id))
                return self._get(db, message_id)
        return await asyncio.to_thread(run)

    async def finish(self, message_id, token, state="completed", error=""):
        if state not in {"completed", "failed", "needs_confirmation", "cancelled"}:
            raise ValueError("Invalid recovery state")
        def run():
            with self._db() as db:
                return bool(db.execute("UPDATE run_recovery SET status=?,last_error=?,lease_token='',lease_until=0,updated_at=? WHERE message_id=? AND user_id=? AND lease_token=? AND status='recovering'",
                    (state, error, time.time(), message_id, self.user_id, token)).rowcount)
        return await asyncio.to_thread(run)

    async def retry(self, message_id, token, error):
        def run():
            with self._db() as db:
                row = self._get(db, message_id)
                if not row:
                    return False
                delay = min(300, 2 ** min(row["attempts"], 8))
                exhausted = row["attempts"] >= MAX_ATTEMPTS
                return bool(db.execute("UPDATE run_recovery SET status=?,last_error=?,next_retry_at=?,lease_token='',lease_until=0,updated_at=? WHERE message_id=? AND user_id=? AND lease_token=? AND status='recovering'",
                    ("needs_confirmation" if exhausted else "failed",
                     "已达到恢复重试上限：" + str(error)[:1000] if exhausted else str(error)[:1000],
                     time.time() + delay, time.time(), message_id, self.user_id, token)).rowcount)
        return await asyncio.to_thread(run)

    async def cancel(self, message_id):
        def run():
            with self._db() as db:
                row = self._get(db, message_id)
                if row and row["status"] not in TERMINAL:
                    db.execute("UPDATE run_recovery SET status='cancelled',lease_token='',lease_until=0,last_error='用户取消恢复',updated_at=? WHERE message_id=? AND user_id=?", (time.time(), message_id, self.user_id))
                    # incomplete（提前收尾）与 interrupted 同属可续跑源状态：取消
                    # 恢复时都应落 stopped，避免 incomplete 行残留「可继续执行」语义。
                    db.execute(
                        "UPDATE messages SET status='stopped' WHERE id=? AND status IN ('interrupted','incomplete')",
                        (message_id,),
                    )
                return self._get(db, message_id)
        return await asyncio.to_thread(run)


async def get_recovery_queue(user_id=None):
    from ethan.core.context import get_user_id
    from ethan.memory.session import get_session_store
    store = await get_session_store()
    return RunRecoveryQueue(store._db_path, get_user_id() if user_id is None else user_id)
