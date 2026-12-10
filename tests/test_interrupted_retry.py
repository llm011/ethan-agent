"""终态落库失败时，占位行不能永远停在 running。

sessions.db 的写锁被大事务占住时，producer 的最后兜底（标 interrupted）也会
撞锁失败；此前这里只记一条日志就放弃，前端于是永远转圈、新消息只能排队。
现在失败后交给后台重试，锁一释放就把行移出 running。
"""
import asyncio
import sqlite3

from ethan.memory.session import schedule_interrupted_retry
from ethan.providers.base import Message


class LockedStore:
    """前 `unlock_after` 次写状态都像撞上写锁；之后按 CAS 结果返回。"""

    def __init__(self, unlock_after: int, changed: bool = True):
        self.attempts = 0
        self.unlock_after = unlock_after
        self.changed = changed

    async def update_message_status(self, row_id, status, expected=None):
        self.attempts += 1
        if self.attempts <= self.unlock_after:
            raise sqlite3.OperationalError("database is locked")
        assert (row_id, status, expected) == (7, "interrupted", "running")
        return self.changed


def test_retry_marks_interrupted_once_the_lock_clears():
    async def run():
        store = LockedStore(unlock_after=2)
        task = schedule_interrupted_retry(store, 7, delays=(0.01, 0.01, 0.01))
        await asyncio.wait_for(task, 2)
        assert store.attempts == 3

    asyncio.run(run())


def test_retry_stops_when_row_is_no_longer_running():
    async def run():
        store = LockedStore(unlock_after=0, changed=False)  # CAS 未命中：别处已定稿
        task = schedule_interrupted_retry(store, 7, delays=(0.01, 0.01, 0.01))
        await asyncio.wait_for(task, 2)
        assert store.attempts == 1

    asyncio.run(run())


def test_retry_gives_up_after_budget_and_ignores_missing_row():
    async def run():
        store = LockedStore(unlock_after=99)
        task = schedule_interrupted_retry(store, 7, delays=(0.01, 0.01))
        await asyncio.wait_for(task, 2)
        assert store.attempts == 2
        assert schedule_interrupted_retry(store, 0) is None

    asyncio.run(run())


def test_producer_schedules_retry_when_last_resort_mark_fails(monkeypatch):
    from ethan.interface.routers import producer_native

    class Store:
        async def update_message_status(self, row_id, status, expected=None):
            raise sqlite3.OperationalError("database is locked")

    scheduled = []
    monkeypatch.setattr(
        producer_native, "schedule_interrupted_retry",
        lambda store, row_id: scheduled.append((store, row_id)),
    )
    asyncio.run(producer_native._mark_row_interrupted(Store(), 42))
    assert [row_id for _, row_id in scheduled] == [42]
    asyncio.run(producer_native._mark_row_interrupted(Store(), None))
    assert len(scheduled) == 1


def test_real_producer_never_strands_running_row_when_final_save_fails(tmp_path, monkeypatch):
    import ethan.core.paths as paths
    from ethan.core.agent import Agent
    from ethan.core.run_manager import ChatRun
    from ethan.interface.routers import producers
    from ethan.memory.session import SessionStore
    from ethan.providers.base import StreamChunk
    from ethan.tools.registry import ToolRegistry

    monkeypatch.setenv("ETHAN_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setattr(paths, "user_procedures_path", lambda: tmp_path / "procedures.json")

    async def noop(*args, **kwargs):
        return None

    for name in ("_maybe_consolidate", "_maybe_generate_skill", "_maybe_regen_title", "_close_browser_sessions"):
        monkeypatch.setattr(producers, name, noop)

    class Provider:
        model = "fake"

        async def stream_chat(self, messages, tools=None, system=None, **kwargs):
            yield StreamChunk("fixture done", is_final=True)

        async def chat(self, *args, **kwargs):
            return Message("assistant", "fixture done")

    class FlakyStore:
        """终态保存硬失败；最后的 interrupted 标记先被写锁挡住两次。"""

        def __init__(self, store):
            self._store = store
            self.status_attempts = 0

        def __getattr__(self, name):
            return getattr(self._store, name)

        async def update_message(self, *args, **kwargs):
            raise RuntimeError("final save failed")

        async def update_message_status(self, row_id, status, expected=None):
            self.status_attempts += 1
            if self.status_attempts <= 2:
                raise sqlite3.OperationalError("database is locked")
            return await self._store.update_message_status(row_id, status, expected=expected)

    async def run():
        store = SessionStore(tmp_path / "s.db")
        await store.init()
        try:
            session = await store.create("fake")
            agent = Agent(tool_registry=ToolRegistry())
            provider = Provider()
            agent._provider = provider
            agent._select_route = lambda messages: ("full", "fixture system", [], 5)
            agent._provider_for_route = lambda route: provider
            agent._prepare_session_memory = noop
            agent._skills = None
            flaky = FlakyStore(store)
            retries = []
            monkeypatch.setattr(
                producers, "schedule_interrupted_retry",
                lambda store, row_id: retries.append(
                    schedule_interrupted_retry(store, row_id, delays=(0.01, 0.01, 0.01, 0.01))
                ),
            )
            chat_run = ChatRun(session.id)
            await producers._run_generation(chat_run, agent, [Message("user", "fixture goal")], flaky, session.id)

            assert len(retries) == 1, "终态落库失败后必须安排后台重试"
            await asyncio.wait_for(retries[0], 2)
            loaded = await store.load(session.id)
            assert len(loaded.messages) == 1
            assert loaded.messages[0].status == "interrupted"
            assert flaky.status_attempts == 3
        finally:
            await store.close()

    asyncio.run(run())
