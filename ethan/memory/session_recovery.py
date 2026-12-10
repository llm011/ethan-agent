"""Explicit crash recovery, invoked before server producers start."""
import logging
import time

logger = logging.getLogger(__name__)


class SessionRecoveryMixin:
    async def recover_interrupted_runs(self) -> None:
        """Startup only: recover both record types atomically, once on this store.

        Callers must ensure the previous process is gone and no producers have
        started. Calls must be serialized by startup; concurrent recovery calls
        (or writes on this connection) are unsupported, so no runtime lock is used.
        Ordinary connections, maintenance and CLI reads must not call it.
        Failures propagate so the server cannot start with half-recovered state.
        """
        if getattr(self, "_startup_recovered", False):
            return
        if self._db is None:
            raise RuntimeError("SessionStore.init() must precede startup recovery")
        try:
            messages = await self._db.execute(
                "UPDATE messages SET status='interrupted', "
                "error=CASE WHEN COALESCE(error, '')='' THEN ? ELSE error END "
                "WHERE status='running'",
                ('服务进程重新启动，上轮执行未完成；不是网络重试失败。'
                 '请检查已完成步骤后继续，避免重复执行有副作用的操作。',),
            )
            tasks = await self._db.execute(
                "UPDATE background_tasks SET status='interrupted', ended_at=? WHERE status='running'",
                (time.time(),),
            )
            await self._db.commit()
        except BaseException:
            await self._db.rollback()
            raise
        self._startup_recovered = True
        if messages.rowcount or tasks.rowcount:
            logger.info(
                "[SessionStore] Marked %d interrupted messages and %d background tasks on startup",
                messages.rowcount, tasks.rowcount,
            )


async def recover_sessions_on_startup() -> None:
    """One pass per real server lifespan, including the legacy default profile."""
    from ethan.core.context import ETHAN_USER_ID
    from ethan.core.paths import user_sessions_db_path
    from ethan.core.users import get_user_store
    from ethan.memory.session import SessionStore

    for uid in dict.fromkeys(get_user_store().all_user_ids()):
        token = ETHAN_USER_ID.set(uid)
        try:
            store = SessionStore(user_sessions_db_path())
            try:
                await store.init()
                # Recovery owns a dedicated write transaction; release all schema
                # initialization cursors/transactions before opening it.
                await store._db.commit()
                await store.close()
                from ethan.core.run_recovery import RunRecoveryQueue
                # Atomically captures ONLY this startup's stale running messages.
                await RunRecoveryQueue(store._db_path, uid).startup()
            finally:
                await store.close()
        finally:
            ETHAN_USER_ID.reset(token)
