"""信息缺口（open_questions）：随检查点跨轮保留，下一轮接着补。"""
import asyncio
import threading
from types import SimpleNamespace

from ethan.core.agent_factory import build_tool_registry
from ethan.core.config_parts.models import RoutingConfig
from ethan.core.run_checkpoint import RunCheckpointRecorder, resume_context
from ethan.memory.session import SessionStore
from ethan.providers.base import Message, ToolCall
from ethan.tools.builtin import schedule as sched_mod
from ethan.tools.builtin.note_gap import NoteGapTool


async def _recorder(path):
    store = SessionStore(path)
    await store.init()
    session = await store.create("fake")
    row = await store.save_message(session.id, Message("assistant", "", status="running"))
    return store, session, RunCheckpointRecorder(store, session.id, row, [Message("user", "目标")])


def _gap(call_id, **arguments):
    return {"kind": "finished", "tool_call": ToolCall(call_id, "note_gap", arguments),
            "result": Message("tool", "已记下", tool_call_id=call_id)}


def test_note_gap_call_is_recorded_and_reaches_resume_context(tmp_path):
    async def run():
        store, _session, recorder = await _recorder(tmp_path / "s.db")
        try:
            await recorder(_gap("g1", question="写真馆精修多少钱", why="要报价", blocking=True, tried="打电话没人接"))
            checkpoint = await store.load_run_checkpoint(recorder.message_id)
            gaps = checkpoint["open_questions"]
            assert [g["question"] for g in gaps] == ["写真馆精修多少钱"]
            assert gaps[0]["blocking"] is True and gaps[0]["tried"] == "打电话没人接"
            assert "写真馆精修多少钱" in resume_context(checkpoint)
            assert "禁止自动重放" in resume_context(checkpoint)  # 原有约束不丢
        finally:
            await store.close()
    asyncio.run(run())


def test_gaps_keep_blocking_and_recent_within_cap(tmp_path):
    async def run():
        store, _session, recorder = await _recorder(tmp_path / "s.db")
        try:
            for index in range(3):
                await recorder(_gap(f"b{index}", question=f"阻塞 {index}", blocking=True))
            for index in range(4):
                await recorder(_gap(f"n{index}", question=f"非阻塞 {index}"))
            gaps = recorder.state["open_questions"]
            assert len(gaps) == RunCheckpointRecorder._MAX_OPEN_QUESTIONS
            assert [g["question"] for g in gaps if g["blocking"]] == ["阻塞 0", "阻塞 1", "阻塞 2"]
            assert [g["question"] for g in gaps if not g["blocking"]] == ["非阻塞 2", "非阻塞 3"]  # 留最新的
        finally:
            await store.close()
    asyncio.run(run())


def test_resolved_gap_is_dropped_and_duplicate_updates_in_place(tmp_path):
    async def run():
        store, _session, recorder = await _recorder(tmp_path / "s.db")
        try:
            await recorder(_gap("g1", question="精修多少钱", tried="打电话"))
            await recorder(_gap("g2", question="精修多少钱", tried="发了微信", blocking=True))
            assert len(recorder.state["open_questions"]) == 1
            assert recorder.state["open_questions"][0]["tried"] == "发了微信"
            await recorder(_gap("g3", resolved="精修多少钱"))
            assert recorder.state["open_questions"] == []
        finally:
            await store.close()
    asyncio.run(run())


def test_gap_payload_kind_records_without_touching_iteration(tmp_path):
    """ask_user 超时走这条：只记缺口，不改轮次/阶段。"""
    async def run():
        store, _session, recorder = await _recorder(tmp_path / "s.db")
        try:
            await recorder({"kind": "gap", "question": "选哪家", "blocking": True})
            assert recorder.state["iteration"] == 0 and recorder.state["phase"] == "created"
            assert [g["question"] for g in (await store.load_run_checkpoint(recorder.message_id))["open_questions"]] == ["选哪家"]
        finally:
            await store.close()
    asyncio.run(run())


def test_tool_confirms_and_is_registered_in_both_tiers():
    async def run():
        tool = NoteGapTool()
        assert "已记下待解问题：精修多少钱" == await tool.run(question=" 精修多少钱 ")
        assert "已标记解决" in await tool.run(resolved="精修多少钱")
        assert "至少给一个" in await tool.run()
        assert tool.side_effect is False
    asyncio.run(run())
    assert build_tool_registry(toolset="full", channel="web").get("note_gap") is not None
    routing = RoutingConfig()
    assert "note_gap" in routing.fast_base_tools and "note_gap" in routing.base_tools


class _ScriptedAgent:
    def __init__(self, events):
        self._events = events
        self.runtime_context = ""
        self.session_id = ""
        self.model = "fake"
        self.usage = SimpleNamespace(input_tokens=0, output_tokens=0, cache_tokens=0)
        self._provider = SimpleNamespace(model="fake")

    async def stream_chat(self, messages):
        for item in self._events:
            yield item


async def _noop():
    return None


def test_schedule_next_run_carries_open_questions(tmp_path, monkeypatch):
    db = tmp_path / "s.db"

    async def seed():
        store = SessionStore(db_path=db)
        await store.init()
        await store.create_with_id("s_gap", "fake", source="schedule", title="[定时] 测试任务")
        row = await store.save_message("s_gap", Message("assistant", "上一轮结果", status="interrupted"))
        await store.save_run_checkpoint(row, {"version": 2, "open_questions": [
            {"question": "写真馆精修多少钱", "blocking": True, "tried": "打电话没人接", "resolved": False},
            {"question": "已经解决的", "resolved": True},
        ]})
        await store.close()
    asyncio.run(seed())

    monkeypatch.setenv("ETHAN_HOME", str(tmp_path))
    monkeypatch.setattr(sched_mod, "_server_loop", None)
    monkeypatch.setattr(sched_mod, "_next_run_ts", lambda job_id: None)
    monkeypatch.setattr("ethan.core.paths.user_sessions_db_path", lambda: db)
    monkeypatch.setattr("ethan.interface.routers.tasks._maybe_consolidate", lambda *a, **kw: _noop())
    agents = []

    def _create(*args, **kwargs):
        agent = _ScriptedAgent(["任务完成"])
        agents.append(agent)
        return agent

    monkeypatch.setattr("ethan.core.agent_factory.create_agent", _create)

    class _SyncThread:
        def __init__(self, target, daemon=None):
            self._t = target

        def start(self):
            self._t()

    monkeypatch.setattr(threading, "Thread", _SyncThread)
    sched_mod.fire_schedule_job("s_gap", "跑个任务", title="测试任务")

    context = agents[0].runtime_context
    assert "【上一轮留下的待解问题】" in context
    assert "写真馆精修多少钱（阻塞）；已试过：打电话没人接" in context
    assert "已经解决的" not in context


def test_schedule_does_not_reinject_gaps_from_older_run(tmp_path, monkeypatch):
    """上一轮已经清空缺口时，不该回头把更早那轮的旧缺口再灌进来。"""
    db = tmp_path / "s.db"

    async def seed():
        store = SessionStore(db_path=db)
        await store.init()
        await store.create_with_id("s_gap2", "fake", source="schedule", title="[定时] 测试任务")
        old = await store.save_message("s_gap2", Message("assistant", "更早一轮", status="interrupted"))
        await store.save_run_checkpoint(old, {"version": 2, "open_questions": [
            {"question": "早就问过的问题", "blocking": True, "tried": "试过了", "resolved": False},
        ]})
        new = await store.save_message("s_gap2", Message("assistant", "上一轮结果", status="interrupted"))
        await store.save_run_checkpoint(new, {"version": 2, "open_questions": []})
        await store.close()
    asyncio.run(seed())

    monkeypatch.setenv("ETHAN_HOME", str(tmp_path))
    monkeypatch.setattr(sched_mod, "_server_loop", None)
    monkeypatch.setattr(sched_mod, "_next_run_ts", lambda job_id: None)
    monkeypatch.setattr("ethan.core.paths.user_sessions_db_path", lambda: db)
    monkeypatch.setattr("ethan.interface.routers.tasks._maybe_consolidate", lambda *a, **kw: _noop())
    agents = []

    def _create(*args, **kwargs):
        agent = _ScriptedAgent(["任务完成"])
        agents.append(agent)
        return agent

    monkeypatch.setattr("ethan.core.agent_factory.create_agent", _create)

    class _SyncThread:
        def __init__(self, target, daemon=None):
            self._t = target

        def start(self):
            self._t()

    monkeypatch.setattr(threading, "Thread", _SyncThread)
    sched_mod.fire_schedule_job("s_gap2", "跑个任务", title="测试任务")

    assert "【上一轮留下的待解问题】" not in agents[0].runtime_context
    assert "早就问过的问题" not in agents[0].runtime_context


def test_non_action_tools_stay_out_of_checkpoint_steps(tmp_path):
    """progress_note / note_gap 没有副作用，不该占 completed_steps 与 inflight。"""
    async def run():
        store, _session, recorder = await _recorder(tmp_path / "s.db")
        try:
            await recorder({"kind": "prepared", "tool_calls": [
                {"id": "p1", "name": "progress_note", "arguments": {"note": "开始查价"}},
                {"id": "w1", "name": "web_search", "arguments": {"query": "写真馆"}},
            ]})
            assert [c["id"] for c in recorder.state["inflight"]] == ["w1"]

            await recorder({"kind": "finished", "tool_call": ToolCall("p1", "progress_note", {"note": "开始查价"}),
                            "result": Message("tool", "开始查价", tool_call_id="p1")})
            checkpoint = await store.load_run_checkpoint(recorder.message_id)
            assert checkpoint["completed_steps"] == []
        finally:
            await store.close()
    asyncio.run(run())

