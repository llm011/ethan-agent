"""定时 / 后台任务的中途进展推送：原来只有结束时才通知用户。"""
import json
import sys
import threading
import time
from types import SimpleNamespace

from ethan.providers.base import ToolEvent
from ethan.tools.builtin import background_task as bt
from ethan.tools.builtin import schedule as sched_mod


class _ScriptedAgent:
    """按脚本产出 ToolEvent / 文本的假 agent。"""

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


def _run_schedule(tmp_path, monkeypatch, events):
    """同步跑 thread fallback 路径，捕获推给飞书的消息。"""
    monkeypatch.setenv("ETHAN_HOME", str(tmp_path))
    monkeypatch.setattr(sched_mod, "_server_loop", None)
    monkeypatch.setattr(sched_mod, "_next_run_ts", lambda job_id: None)
    monkeypatch.setattr("ethan.core.agent_factory.create_agent", lambda *a, **kw: _ScriptedAgent(events))
    monkeypatch.setattr("ethan.interface.routers.tasks._maybe_consolidate", lambda *a, **kw: _sleep())
    db = tmp_path / "s.db"
    monkeypatch.setattr("ethan.core.paths.user_sessions_db_path", lambda: db)

    pushed = []

    async def _capture(chat_id, text):
        pushed.append((chat_id, text))

    monkeypatch.setattr("ethan.interface.channels.lark.send.send_lark_notification", _capture)

    class _SyncThread:
        def __init__(self, target, daemon=None):
            self._t = target

        def start(self):
            self._t()

    monkeypatch.setattr(threading, "Thread", _SyncThread)
    sched_mod.fire_schedule_job("s_progress", "跑个任务", channel="lark",
                                channel_context='{"chat_id": "oc_x"}', title="测试任务")
    return pushed


async def _sleep():
    return None


def _note(text, call_id):
    return ToolEvent("progress_note", f"text={text}", "done", tool_call_id=call_id, result_preview=text)


def test_schedule_pushes_progress_note_before_the_final_result(tmp_path, monkeypatch):
    pushed = _run_schedule(tmp_path, monkeypatch, [_note("已完成 2 个步骤", "n1"), "任务完成"])
    assert len(pushed) == 2
    assert "进展" in pushed[0][1] and "已完成 2 个步骤" in pushed[0][1] and pushed[0][0] == "oc_x"
    assert "任务完成" in pushed[1][1] and "进展" not in pushed[1][1]


def test_schedule_progress_push_is_throttled(tmp_path, monkeypatch):
    monkeypatch.setattr(sched_mod, "_PROGRESS_PUSH_GAP", 0.0)
    pushed = _run_schedule(tmp_path, monkeypatch, [_note(f"进展 {i}", f"n{i}") for i in range(5)])
    notes = [text for _, text in pushed if "进展" in text]
    assert len(notes) == sched_mod._PROGRESS_PUSH_LIMIT  # 最多三条，其余静默


def test_schedule_auto_note_every_five_tools(tmp_path, monkeypatch):
    events = [ToolEvent("shell", "ls", "done", tool_call_id=f"c{i}", intent=f"步骤{i}", result_preview="ok")
              for i in range(5)]
    pushed = _run_schedule(tmp_path, monkeypatch, events)
    assert any("已完成 5 步" in text and "步骤4" in text for _, text in pushed)


def _run_background(tmp_path, monkeypatch, events):
    monkeypatch.setattr("ethan.core.paths.user_sessions_db_path", lambda: tmp_path / "missing.db")
    lines = ["data: " + json.dumps(event, ensure_ascii=False) for event in events]

    class _Res:
        def raise_for_status(self):
            pass

        def iter_lines(self, decode_unicode=False):
            return iter(lines)

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    monkeypatch.setitem(sys.modules, "requests", SimpleNamespace(post=lambda *a, **kw: _Res()))
    task = bt._BgTask(session_id="s_bg_note", title="调研", started_at=time.time(), channel="web")
    bt._REGISTRY["s_bg_note"] = task  # 工具的 run() 会登记；这里直接跑线程主体就补上
    bt._run_background(task, "prompt", "web", "{}", "")
    return task


def test_background_task_records_latest_progress_note(tmp_path, monkeypatch):
    task = _run_background(tmp_path, monkeypatch, [
        {"tool": "progress_note", "state": "done", "result_preview": "已完成 2 个步骤"},
        {"tool": "shell", "state": "done", "result_preview": "ok"},
        {"content": "最终结果"},
        {"done": True},
    ])
    try:
        assert task.last_note == "已完成 2 个步骤"
        assert task.status == "done"
        listed = [item for item in bt.list_tasks() if item["id"] == "s_bg_note"]
        assert listed and listed[0]["last_note"] == "已完成 2 个步骤"
    finally:
        bt._REGISTRY.pop("s_bg_note", None)


def test_background_task_auto_note_every_five_tools(tmp_path, monkeypatch):
    events = []
    for i in range(5):
        events.append({"tool": "shell", "state": "start", "id": f"c{i}", "intent": f"步骤{i}"})
        events.append({"tool": "shell", "state": "done", "id": f"c{i}", "result_preview": "ok"})
    task = _run_background(tmp_path, monkeypatch, events + [{"done": True}])
    try:
        assert task.last_note == "已完成 5 步，最近：步骤4"
    finally:
        bt._REGISTRY.pop("s_bg_note", None)
