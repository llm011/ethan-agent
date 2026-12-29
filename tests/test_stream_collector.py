"""StreamCollector 工具计时与配对测试。

feed() 是纯同步方法，不需要 pytest-asyncio。用假时钟（monkeypatch 模块级 time）
精确控制 start→done 间隔，验证 duration_ms 计算与 tool_call_id 配对逻辑。
"""
import pytest

import ethan.core.stream_collector as sc
from ethan.core.stream_collector import StreamCollector
from ethan.providers.base import ToolEvent


class FakeClock:
    """可控时钟：monkeypatch 掉 stream_collector.time。"""

    def __init__(self):
        self.now = 1000.0

    def time(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


@pytest.fixture
def clock(monkeypatch):
    c = FakeClock()
    # feed/_handle_tool_event 里所有 time.time() 都走 FakeClock.time
    monkeypatch.setattr(sc.time, "time", c.time)
    return c


def _start(name: str, call_id: str = "", gen_ms: int | None = None, **kw) -> ToolEvent:
    return ToolEvent(tool_name=name, args_summary="", state="start",
                     tool_call_id=call_id, gen_ms=gen_ms, **kw)


def _done(name: str, call_id: str = "", result_preview: str = "ok", **kw) -> ToolEvent:
    return ToolEvent(tool_name=name, args_summary="", state="done",
                     tool_call_id=call_id, result_preview=result_preview, **kw)


def test_basic_start_done_timing_and_gen_ms(clock):
    """基础计时：start→done 的墙钟差落到 duration_ms；gen_ms 保留在 step 上。"""
    c = StreamCollector()
    c.feed(_start("web_search", call_id="c1", gen_ms=850))
    clock.advance(1.5)
    c.feed(_done("web_search", call_id="c1"))

    assert len(c.tool_steps) == 1
    step = c.tool_steps[0]
    assert step["duration_ms"] == 1500
    assert step["gen_ms"] == 850          # done 不覆盖 start 带来的 gen_ms
    assert step["state"] == "done"
    assert step["result_preview"] == "ok"


def test_same_name_concurrent_tools_paired_by_call_id(clock):
    """同名工具并发：按 tool_call_id 精确配对，A/B 各自的 duration 不串。"""
    c = StreamCollector()
    # A start(t0) → B start(t0.25) → A done(t0.75) → B done(t1.25) 乱序完成
    c.feed(_start("shell", call_id="A", gen_ms=100))
    clock.advance(0.25)
    c.feed(_start("shell", call_id="B", gen_ms=100))
    clock.advance(0.5)
    c.feed(_done("shell", call_id="A", result_preview="A-result"))
    clock.advance(0.5)
    c.feed(_done("shell", call_id="B", result_preview="B-result"))

    a, b = c.tool_steps[0], c.tool_steps[1]
    assert a["id"] == "A" and b["id"] == "B"
    assert a["duration_ms"] == 750
    assert b["duration_ms"] == 1000       # 旧逻辑按 tool_name 计时会算成 1250
    assert a["result_preview"] == "A-result"   # 旧逻辑会把 B 的结果错挂在 A 上
    assert b["result_preview"] == "B-result"
    assert all(s["state"] == "done" for s in c.tool_steps)


def test_done_without_start_does_not_crash(clock):
    """done 带未知 tool_call_id（无对应 start）：不崩，兜底 0ms；
    id 匹配不上时回退按名匹配，会关闭最近的同名 running step（兜底语义，与旧逻辑一致）。"""
    c = StreamCollector()
    c.feed(_start("shell", call_id="X"))
    clock.advance(0.125)
    # GHOST 没有对应 start：_times 无记录按当前时间兜底 → duration≈0，
    # 且回退按名匹配到 X 的 running step 并关闭（不崩）
    c.feed(_done("shell", call_id="GHOST"))

    step = c.tool_steps[0]
    assert step["state"] == "done"
    assert step["duration_ms"] == 0       # GHOST key 无计时记录，兜底 0ms

    # 已关闭的 step 不会被重复匹配（X 的 done 再来时无 running 同名 step，静默忽略）
    c.feed(_done("shell", call_id="X"))
    assert len(c.tool_steps) == 1


def test_empty_call_id_falls_back_to_tool_name(clock):
    """空 tool_call_id（旧事件）回退按 tool_name 配对。"""
    c = StreamCollector()
    c.feed(_start("shell"))
    clock.advance(0.2)
    c.feed(_done("shell"))  # 无 call_id

    step = c.tool_steps[0]
    assert step["id"] == ""
    assert step["duration_ms"] == 200
    assert step["state"] == "done"


def test_step_dict_persistence_fields(clock):
    """持久化字段完整：step dict 含 id/gen_ms/duration_ms 等全量键。"""
    c = StreamCollector()
    c.feed(_start("browser_click", call_id="c9", gen_ms=1234,
                  entity_type="browser", entity_id="sess-1"))
    step = c.tool_steps[0]

    for k in ("tool", "id", "args", "intent", "state", "duration_ms", "gen_ms",
              "result_preview", "result_detail", "thought", "sub_steps", "cards",
              "entity_type", "entity_id", "injected"):
        assert k in step, f"missing key: {k}"
    assert step["id"] == "c9"
    assert step["gen_ms"] == 1234
    assert step["duration_ms"] is None    # running 态尚未计时
    assert step["entity_type"] == "browser"

    clock.advance(0.25)
    c.feed(_done("browser_click", call_id="c9"))
    assert c.tool_steps[0]["duration_ms"] == 250


def test_ended_at_records_completion_time(clock):
    """done/error 时记录完成时刻（epoch 秒），start 态不带该字段。

    这个时刻随 tool_steps 一起落库，重开会话后前端仍能显示「完成于 hh:mm」；
    它同时是 duration_ms 计算所用的同一个时间点，两者不会漂移。
    """
    c = StreamCollector()
    c.feed(_start("web_search", call_id="c1"))
    assert "ended_at" not in c.tool_steps[0]       # running 态没有完成时刻

    clock.advance(1.5)
    c.feed(_done("web_search", call_id="c1"))
    step = c.tool_steps[0]
    assert step["ended_at"] == clock.now           # 1001.5，与 duration 的终点一致
    assert step["duration_ms"] == 1500


def test_ended_at_prefers_event_value(clock):
    """事件自带 ended_at（如外部内核回传）时优先用它，不用本地时钟覆盖。"""
    c = StreamCollector()
    c.feed(_start("shell", call_id="c2"))
    clock.advance(0.5)
    c.feed(_done("shell", call_id="c2", ended_at=2000.0))
    assert c.tool_steps[0]["ended_at"] == 2000.0


def test_ended_at_on_error(clock):
    """error 与 done 一样记录完成时刻。"""
    c = StreamCollector()
    c.feed(_start("shell", call_id="c3"))
    clock.advance(0.75)
    c.feed(ToolEvent(tool_name="shell", args_summary="", state="error",
                     tool_call_id="c3", result_preview="boom"))
    step = c.tool_steps[0]
    assert step["state"] == "error"
    assert step["ended_at"] == clock.now
    assert step["duration_ms"] == 750


def test_public_progress_requires_matching_server_call_identity(clock):
    c = StreamCollector()
    c.feed(_start("progress_note", call_id="model", progress_call_id="round-1"))
    c.feed(_start("progress_note", call_id="other", progress_call_id="parallel"))
    c.feed(_done("shell", call_id="model", result_preview="ordinary output"))
    c.feed(_done("progress_note", call_id="model", result_preview="unmarked completion"))
    assert [s["state"] for s in c.tool_steps] == ["running", "running"]
    clock.advance(0.25)
    c.feed(_done("progress_note", call_id="model", progress_call_id="round-1", public_progress="阶段一"))
    c.feed(_done("progress_note", call_id="model", progress_call_id="round-1", public_progress="重复终态"))
    c.feed(_start("progress_note", call_id="model", progress_call_id="round-1"))
    c.feed(_start("progress_note", call_id="model", progress_call_id="round-2"))
    c.feed(_done("progress_note", call_id="model", progress_call_id="round-1", public_progress="迟到终态"))
    c.feed(_done("progress_note", call_id="model", progress_call_id="parallel", public_progress="错误归属"))
    assert [s["state"] for s in c.tool_steps] == ["done", "running", "running"]
    c.feed(_done("progress_note", call_id="model", progress_call_id="round-2", public_progress="阶段三"))
    c.feed(_done("progress_note", call_id="other", progress_call_id="parallel", public_progress="阶段二"))
    assert [s["public_progress"] for s in c.tool_steps] == ["阶段一", "阶段二", "阶段三"]
    assert c.tool_steps[0]["duration_ms"] == 250


def test_legacy_preview_and_non_success_are_not_public_progress(clock):
    c = StreamCollector()
    c.feed(_start("progress_note", call_id="legacy"))
    c.feed(_done("progress_note", call_id="legacy", result_preview="unattested legacy value"))
    c.feed(_start("progress_note", call_id="failed", progress_call_id="failure"))
    c.feed(ToolEvent("progress_note", "", "error", tool_call_id="failed",
                     progress_call_id="failure", public_progress="failed text"))
    c.feed(_start("progress_note", call_id="unmarked", progress_call_id="unmarked"))
    c.feed(_done("progress_note", call_id="unmarked", progress_call_id="unmarked", result_preview="generic preview"))
    assert not any("public_progress" in s for s in c.tool_steps)


@pytest.mark.parametrize("progress_call_id", ["", "current-call"])
def test_progress_start_delimits_prose_without_hoisting_it(clock, progress_call_id):
    c = StreamCollector()
    c.feed("before the call")
    start = _start("progress_note", call_id="model", progress_call_id=progress_call_id)
    c.feed(start)
    assert c.full == ""
    assert c.tool_steps[0]["thought"] == ""

    c.feed("first part of the answer")
    if progress_call_id:
        c.feed(start)  # A replayed marked start must not delimit prose again.
        c.feed(_done("progress_note", call_id="model", progress_call_id=progress_call_id,
                     public_progress="explicit report"))
    else:
        c.feed(_done("progress_note", call_id="model", result_preview="legacy generic result"))
    c.feed(" and the second part")
    assert c.full == "first part of the answer and the second part"
    assert len(c.tool_steps) == 1
    assert c.tool_steps[0].get("public_progress") == ("explicit report" if progress_call_id else None)
