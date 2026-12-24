"""实时输出不得落库：经过真实 producer 路径后，tool_steps / 检查点 / 导出里都没有它。"""
import asyncio
import json
from types import SimpleNamespace

import pytest

from ethan.core import live_output as lo
from ethan.core.live_output import LiveOutputRegistry
from ethan.core.run_manager import ChatRun
from ethan.interface.routers import producers
from ethan.memory.session import SessionStore
from ethan.providers.base import Message, ToolCall, ToolEvent
from ethan.tools.builtin.shell import ShellTool
from ethan.tools.registry import ToolExecutor, ToolRegistry


@pytest.fixture(autouse=True)
def _fresh_registry(monkeypatch, tmp_path):
    lo._REGISTRY = LiveOutputRegistry()
    monkeypatch.setenv("ETHAN_DATA_DIR", str(tmp_path / "data"))
    async def noop(*args, **kwargs):
        return None
    for name in ("_maybe_consolidate", "_maybe_generate_skill", "_maybe_regen_title", "_close_browser_sessions"):
        monkeypatch.setattr(producers, name, noop)
    monkeypatch.setattr("ethan.interface.routers.tasks._maybe_regen_title", noop)
    monkeypatch.setattr(producers, "_RunManager_schedule_removal", lambda *a, **k: None)
    yield
    lo._REGISTRY = None


class Runner:
    """最小 agent 替身：发一个 shell 工具事件，真正执行 shell，再产出终态。"""
    model = "fake-model"
    kernel_kind = "ethan"
    kernel_name = "fake"
    kernel_session_id = ""
    usage = SimpleNamespace(input_tokens=1, output_tokens=1, cache_tokens=0)

    def __init__(self):
        self._executor = ToolExecutor(ToolRegistry())
        self._wire_transcript = []
        self._executor._registry.register(ShellTool())
        self._skills = None
        self.last_matched_skills = []
        self.session_id = ""

    async def stream_chat(self, messages):
        call = ToolCall("call-1", "shell", {"command": "echo LIVE_MARKER_LINE; sleep 0.5; echo done"})
        yield ToolEvent(tool_name="shell", tool_call_id="call-1", args_summary="command=…", state="start")
        results = await self._executor.execute([call])
        yield ToolEvent(tool_name="shell", tool_call_id="call-1", args_summary="", state="done",
                        result_preview=results[0].content[:50], result_detail=results[0].content[:200])
        yield "finished"


def test_live_output_never_reaches_storage(monkeypatch, tmp_path):
    async def scenario(tmp_path):
        from ethan.kernel import dispatch
        monkeypatch.setattr(dispatch, "build_runner", lambda *a, **k: runner)
        store = SessionStore(tmp_path / "sessions.db")
        await store.init()
        try:
            session = await store.store.create("fake") if hasattr(store, "store") else await store.create("fake")
            run = ChatRun(session.id)
            runner = Runner()
            runner._executor.current_run = run
            q, _ = run.subscribe()
            task = asyncio.create_task(producers._run_generation(
                run, runner, [Message("user", "go")], store, session.id, "u"))
            await asyncio.wait_for(task, 20)

            # 1) 客户端确实收到了实时输出（否则下面的「没落库」没有意义）
            live = []
            from ethan.core.run_manager import SENTINEL
            while not q.empty():
                e = q.get_nowait()
                if e is not SENTINEL and e.get("tool_output"):
                    live.append(e["output"])
            assert "LIVE_MARKER_LINE" in "".join(live)

            # 2) 落库的消息里没有实时输出字段，也没有被清洗过的痕迹以外的内容
            rows = (await store.load(session.id)).messages
            blob = json.dumps([r.__dict__ for r in rows], default=str, ensure_ascii=False)
            assert "LIVE_MARKER_LINE" in blob, "模型结果（result_detail）应照常落库"
            assert "liveOutput" not in blob and "tool_output" not in blob
            for row in rows:
                for step in row.tool_steps or []:
                    assert not {"live_output", "liveOutput", "tool_output"} & set(step), step.keys()

            # 3) 回放缓冲里没有实时输出
            assert not any(e.get("tool_output") for e in run.events)
            assert [e["event_id"] for e in run.events] == list(range(1, len(run.events) + 1)), "游标必须连续"
        finally:
            await store.close()

    asyncio.run(scenario(tmp_path))
