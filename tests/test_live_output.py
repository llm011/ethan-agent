"""运行中 shell 的实时输出：清洗、上限、隔离、重连、终态。只用无害的合成命令。"""
import asyncio
import json

import pytest

from ethan.core import live_output as lo
from ethan.core.live_output import (
    MAX_BUFFER_CHARS,
    MAX_CHUNK_CHARS,
    LiveOutput,
    LiveOutputRegistry,
    get_live_output_registry,
    redact,
    strip_ansi,
)
from ethan.core.run_manager import ChatRun
from ethan.interface.routers.sse import _format_sse_event, _sse_from_run
from ethan.tools.builtin.shell import ShellTool
from ethan.tools.registry import CURRENT_TOOL_CALL, ToolExecutor, ToolRegistry


@pytest.fixture(autouse=True)
def _fresh_registry():
    """每个用例独立的注册表，避免 (id(run), call_id) 在用例间串台。"""
    lo._REGISTRY = LiveOutputRegistry()
    yield
    lo._REGISTRY = None


def drain(q):
    out = []
    while not q.empty():
        out.append(q.get_nowait())
    return out


# ── 清洗 ──────────────────────────────────────────────────────────

def test_strip_ansi_removes_color_cursor_and_osc():
    raw = "\x1b[31mred\x1b[0m plain \x1b[2K\x1b[1;1Hdone\x1b]8;;https://evil.example\x07link\x1b]8;;\x07"
    assert strip_ansi(raw) == "red plain done" + "link"


def test_strip_ansi_carriage_return_keeps_last_progress_frame():
    assert strip_ansi("10%\r20%\r30%\nnext") == "30%\nnext"
    assert strip_ansi("a\r\nb") == "a\nb"


def test_strip_ansi_drops_control_bidi_and_c1():
    assert strip_ansi("a\x00b\x07c\x7fd") == "abcd"
    assert strip_ansi("a\u202eb\u202cc\u200bd") == "abcd"
    assert strip_ansi("a\u0085b\u009bc") == "abc"


def test_strip_ansi_keeps_tab_and_unicode():
    assert strip_ansi("col1\tcol2\n中文 emoji 🚀") == "col1\tcol2\n中文 emoji 🚀"


def test_redact_masks_token_shapes_auth_headers_and_url_secrets():
    assert redact("token ghp_abcdefghijklmnop1234 here") == "token [redacted] here"
    assert redact("Authorization: Bearer abcdefghij1234567890") == "Authorization: Bearer [redacted]"
    assert redact("curl https://x.example/a?api_key=abcd1234&z=1") == "curl https://x.example/a?api_key=[redacted]&z=1"
    assert redact("PASSWORD=hunter42 x") == "PASSWORD=[redacted] x"


def test_redact_masks_known_secret_values_like_model_side(monkeypatch):
    import ethan.core.services.secrets_store as ss

    monkeypatch.setattr(ss, "all_secret_values", lambda min_len=4: [("s3cr3t-value-xyz", "MY_KEY")])
    assert redact("export MY_KEY=s3cr3t-value-xyz ok") == "export MY_KEY=<secret:MY_KEY> ok"


def test_redact_fails_closed_when_masking_breaks(monkeypatch):
    """脱敏自身出错时不能把原文放行。"""
    import ethan.core.services.secrets_store as ss

    def boom(min_len=4):
        raise RuntimeError("boom")

    monkeypatch.setattr(ss, "all_secret_values", boom)
    monkeypatch.setattr(ss, "mask_text", lambda text: (_ for _ in ()).throw(RuntimeError("x")))
    assert redact("sensitive raw text") == ""


# ── 上限与节流 ────────────────────────────────────────────────────

def test_chunk_is_capped_and_remainder_is_not_lost():
    item = LiveOutput(run=None, tool_call_id="c", tool="shell")
    item.feed("x" * (MAX_CHUNK_CHARS + 500))
    first = item.flush(force=True)
    assert len(first["output"]) == MAX_CHUNK_CHARS
    second = item.flush(force=True)
    assert len(second["output"]) == 500
    assert "dropped_chars" not in first and "dropped_chars" not in second


def test_buffer_is_bounded_and_reports_dropped_chars():
    item = LiveOutput(run=None, tool_call_id="c", tool="shell")
    total = MAX_BUFFER_CHARS + 10_000
    fed = 0
    while fed < total:
        item.feed("y" * 5000)
        fed += 5000
        while True:
            ev = item.flush(force=True)
            if ev is None:
                break
    assert len(item.buffer) == MAX_BUFFER_CHARS
    # 缓冲按 2000 字符的块增长，所以溢出量是「超出部分向上取整到块大小」。
    assert item.dropped_chars == 11_000
    snap = item.snapshot()
    assert snap["dropped_chars"] == item.dropped_chars


def test_flush_throttles_within_interval(monkeypatch):
    item = LiveOutput(run=None, tool_call_id="c", tool="shell")
    clock = {"t": 100.0}
    monkeypatch.setattr(lo.time, "monotonic", lambda: clock["t"])
    item.feed("a")
    assert item.flush() is not None
    item.feed("b")
    assert item.flush() is None  # 间隔内不推
    clock["t"] += lo.MIN_FLUSH_INTERVAL + 0.01
    assert item.flush()["output"] == "b"


def test_closed_item_ignores_new_output():
    item = LiveOutput(run=None, tool_call_id="c", tool="shell")
    item.close()
    item.feed("late")
    assert item.flush(force=True) is None


# ── 隔离 ──────────────────────────────────────────────────────────

def test_transient_events_skip_replay_buffer_and_cursor():
    run = ChatRun("s")
    q, _ = run.subscribe()
    run.emit({"content": "hello"})
    assert run.emit_transient({"tool_output": True, "output": "log"}) is True
    assert [e["event_id"] for e in run.events] == [1]
    assert [e.get("tool_output") for e in drain(q)] == [None, True]
    run.unsubscribe(q)


def test_transient_event_has_no_sse_id_so_it_is_never_a_cursor():
    text = _format_sse_event({"tool_output": True, "output": "x"})
    assert text.startswith("data: ") and "\nid:" not in text and not text.startswith("id:")
    assert _format_sse_event({"event_id": 3, "content": "x"}).startswith("id: 3\n")


def test_transient_is_dropped_for_a_stalled_subscriber_without_blocking():
    run = ChatRun("s")
    q, _ = run.subscribe()
    from ethan.core import run_manager as rm

    for _ in range(rm._SUBSCRIBER_QUEUE_LIMIT):
        q.put_nowait({"filler": True})
    assert run.emit_transient({"tool_output": True}) is False
    run.emit({"content": "still delivered"})
    assert q.qsize() == rm._SUBSCRIBER_QUEUE_LIMIT + 1
    run.unsubscribe(q)


def test_output_is_isolated_per_run_and_per_tool_call():
    a1, a2, b = ChatRun("same-session"), ChatRun("same-session"), ChatRun("other-session")
    qa1, _ = a1.subscribe()
    qa2, _ = a2.subscribe()
    qb, _ = b.subscribe()
    reg = get_live_output_registry()
    item = reg.open(a1, "call-1", "shell")
    item.feed("secret of a1/call-1")
    lo._emit(item, item.flush(force=True))
    assert [e["output"] for e in drain(qa1) if e.get("tool_output")] == ["secret of a1/call-1"]
    assert drain(qa2) == [] and drain(qb) == []
    # 同一 run 的另一个工具调用 id 拿不到
    assert reg.get(a1, "call-2") is None
    assert reg.get(a2, "call-1") is None
    reg.close(item)
    assert reg.get(a1, "call-1") is None


def test_registry_key_survives_id_reuse_only_while_run_is_alive():
    reg = LiveOutputRegistry()
    run = ChatRun("s")
    item = reg.open(run, "c", "shell")
    assert reg.for_run(run) == [item]
    reg.close(item)
    assert reg.for_run(run) == []


# ── 重连 ──────────────────────────────────────────────────────────

def test_reconnecting_subscriber_gets_snapshot_of_cleaned_output():
    run = ChatRun("s")
    first, _ = run.subscribe()
    item = get_live_output_registry().open(run, "call-1", "shell")
    item.feed("\x1b[32minstalled 3 packages\x1b[0m\n")
    lo._emit(item, item.flush(force=True))
    drain(first)
    # 新订阅者（刷新页面）：回放缓冲里没有实时输出，但能拿到快照
    second, backlog = run.subscribe()
    snaps = [e for e in backlog if e.get("tool_output_snapshot")]
    assert len(snaps) == 1
    assert snaps[0]["output"] == "installed 3 packages\n"
    assert snaps[0]["id"] == "call-1"
    run.unsubscribe(first)
    run.unsubscribe(second)


def test_snapshot_is_not_sent_once_the_call_has_ended():
    run = ChatRun("s")
    item = get_live_output_registry().open(run, "call-1", "shell")
    item.feed("done stuff")
    lo._emit(item, item.flush(force=True))
    get_live_output_registry().close(item)
    _, backlog = run.subscribe()
    assert not [e for e in backlog if e.get("tool_output_snapshot")]


# ── 真实子进程：退出前可见、终态、模型结果不变 ─────────────────────

CMD = "for i in 1 2 3 4 5; do echo line-$i; sleep 0.3; done"


def collect(run):
    """后台读 SSE，记录每个事件相对启动的时刻。"""
    log = []

    async def reader():
        async for raw in _sse_from_run(run):
            for line in raw.split("\n"):
                if line.startswith("data: "):
                    log.append((asyncio.get_running_loop().time(), json.loads(line[6:])))

    return log, reader


async def run_shell(run, call_id, command=CMD, **kw):
    CURRENT_TOOL_CALL.set((run, call_id) if run is not None else None)
    return await ShellTool().run(command=command, **kw)


def test_output_is_visible_before_the_command_exits():
    async def scenario():
        run = ChatRun("s")
        log, reader = collect(run)
        task = asyncio.create_task(reader())
        await asyncio.sleep(0.05)
        t0 = asyncio.get_running_loop().time()
        result = await run_shell(run, "call-1")
        exited = asyncio.get_running_loop().time() - t0
        run.finish()
        await asyncio.wait_for(task, 3)
        live = [t - t0 for t, e in log if e.get("tool_output")]
        assert result == "line-1\nline-2\nline-3\nline-4\nline-5"
        assert len(live) >= 3, "应分多批到达，而不是结束时一次性出现"
        assert live[0] < exited - 0.5, "首批输出必须明显早于命令退出"
        assert not any(e.get("tool_output") for e in run.events), "实时输出不得进回放缓冲"
        assert any(e.get("tool_output_end") for _, e in log)

    asyncio.run(scenario())


def test_model_result_is_identical_with_and_without_live_output():
    async def scenario():
        plain = await run_shell(None, "", command="printf 'a\\nb\\n'; printf 'err' >&2")
        run = ChatRun("s")
        q, _ = run.subscribe()
        live = await run_shell(run, "call-1", command="printf 'a\\nb\\n'; printf 'err' >&2")
        run.finish()
        assert plain == live == "a\nb\nerr"

    asyncio.run(scenario())


def test_ansi_in_real_output_is_cleaned_for_clients_but_not_for_model():
    async def scenario():
        run = ChatRun("s")
        log, reader = collect(run)
        task = asyncio.create_task(reader())
        await asyncio.sleep(0.05)
        cmd = "printf '\\033[32mgreen\\033[0m\\n'"
        result = await run_shell(run, "call-1", command=cmd)
        run.finish()
        await asyncio.wait_for(task, 3)
        assert "\x1b[32m" in result, "模型侧保持原样"
        shown = "".join(e["output"] for _, e in log if e.get("tool_output"))
        assert shown == "green\n"

    asyncio.run(scenario())


def test_concurrent_shell_calls_keep_separate_outputs():
    async def scenario():
        run = ChatRun("s")
        log, reader = collect(run)
        task = asyncio.create_task(reader())
        await asyncio.sleep(0.05)

        async def one(call_id, tag):
            CURRENT_TOOL_CALL.set((run, call_id))
            return await ShellTool().run(command=f"for i in 1 2 3; do echo {tag}-$i; sleep 0.2; done")

        results = await asyncio.gather(one("A", "alpha"), one("B", "beta"))
        assert results == ["alpha-1\nalpha-2\nalpha-3", "beta-1\nbeta-2\nbeta-3"]
        run.finish()
        await asyncio.wait_for(task, 3)
        by_id = {}
        for _, e in log:
            if e.get("tool_output"):
                by_id.setdefault(e["id"], []).append(e["output"])
        assert "".join(by_id["A"]) == "alpha-1\nalpha-2\nalpha-3\n"
        assert "".join(by_id["B"]) == "beta-1\nbeta-2\nbeta-3\n"
        assert "alpha" not in "".join(by_id["B"]) and "beta" not in "".join(by_id["A"])
        assert sorted(e["id"] for _, e in log if e.get("tool_output_end")) == ["A", "B"]
        assert get_live_output_registry().for_run(run) == []

    asyncio.run(scenario())


def test_executor_binds_each_concurrent_call_to_its_own_id():
    """归属由 ToolExecutor 设置：并发调用各自拿到自己的 (run, id)。"""
    async def scenario():
        run = ChatRun("s")
        seen = {}

        class Probe(ShellTool):
            name = "probe_shell"

            async def run(self, command="", timeout=120):
                seen[CURRENT_TOOL_CALL.get()[1]] = command
                await asyncio.sleep(0.2)
                return "ok"

        registry = ToolRegistry()
        registry.register(Probe())
        executor = ToolExecutor(registry)
        executor.current_run = run
        from ethan.providers.base import ToolCall

        calls = [ToolCall("x1", "probe_shell", {"command": "one"}), ToolCall("x2", "probe_shell", {"command": "two"})]
        results = await executor.execute(calls)
        assert [r.content for r in results] == ["ok", "ok"]
        assert seen == {"x1": "one", "x2": "two"}
        assert CURRENT_TOOL_CALL.get() is None or CURRENT_TOOL_CALL.get()[1] not in seen

    asyncio.run(scenario())


def test_timeout_kills_process_and_reports_end():
    async def scenario():
        run = ChatRun("s")
        log, reader = collect(run)
        task = asyncio.create_task(reader())
        await asyncio.sleep(0.05)
        t0 = asyncio.get_running_loop().time()
        result = await run_shell(run, "call-1", command="echo started; sleep 30", timeout=1)
        took = asyncio.get_running_loop().time() - t0
        run.finish()
        await asyncio.wait_for(task, 3)
        assert result == "Command timed out after 1s"
        assert took < 5, "超时后必须及时返回（进程组被杀）"
        assert [e["output"] for _, e in log if e.get("tool_output")] == ["started\n"]
        assert any(e.get("tool_output_end") for _, e in log)
        assert get_live_output_registry().for_run(run) == []

    asyncio.run(scenario())


def test_timeout_still_applies_when_stdout_closes_before_the_process_exits():
    """命令提前关闭 stdout 却继续运行时，配置的超时必须仍然生效。

    回归防护：读取与等待退出若各自计时，`exec 1>/dev/null; long_job &` 这类命令
    会在 EOF 后无限等待进程退出，配置的 timeout 形同虚设（改造前 communicate()
    是整体超时的）。
    """
    async def scenario():
        run = ChatRun("s")
        CURRENT_TOOL_CALL.set((run, "call-1"))
        t0 = asyncio.get_running_loop().time()
        result = await ShellTool().run(
            command="exec 1>/dev/null 2>&1; sleep 20 & wait", timeout=1,
        )
        took = asyncio.get_running_loop().time() - t0
        assert result == "Command timed out after 1s"
        assert took < 6, f"超时未生效：耗时 {took:.1f}s（配置 1s）"
        assert get_live_output_registry().for_run(run) == []

    asyncio.run(scenario())


def test_cancelling_the_tool_kills_process_and_reports_end():
    async def scenario():
        run = ChatRun("s")
        log, reader = collect(run)
        reader_task = asyncio.create_task(reader())
        await asyncio.sleep(0.05)
        CURRENT_TOOL_CALL.set((run, "call-1"))
        work = asyncio.create_task(ShellTool().run(command="echo started; sleep 30"))
        await asyncio.sleep(0.8)
        assert [e["output"] for _, e in log if e.get("tool_output")] == ["started\n"]
        work.cancel()
        with pytest.raises(asyncio.CancelledError):
            await work
        run.finish()
        await asyncio.wait_for(reader_task, 3)
        assert any(e.get("tool_output_end") for _, e in log)
        assert get_live_output_registry().for_run(run) == []

    asyncio.run(scenario())


def test_silent_command_emits_no_output_events():
    """没有输出时不虚构进度：只有结束事件，没有任何 tool_output。"""
    async def scenario():
        run = ChatRun("s")
        log, reader = collect(run)
        task = asyncio.create_task(reader())
        await asyncio.sleep(0.05)
        result = await run_shell(run, "call-1", command="sleep 0.6")
        run.finish()
        await asyncio.wait_for(task, 3)
        assert result == "(no output)"
        assert not [e for _, e in log if e.get("tool_output")]
        assert any(e.get("tool_output_end") for _, e in log)

    asyncio.run(scenario())


def test_multibyte_output_split_across_reads_is_not_corrupted():
    async def scenario():
        run = ChatRun("s")
        log, reader = collect(run)
        task = asyncio.create_task(reader())
        await asyncio.sleep(0.05)
        # 足够长，必然跨多次 64KB 读取边界
        cmd = "python3 -c \"print('中文🚀' * 20000)\""
        await run_shell(run, "call-1", command=cmd)
        run.finish()
        await asyncio.wait_for(task, 5)
        shown = "".join(e["output"] for _, e in log if e.get("tool_output"))
        assert "\ufffd" not in shown, "多字节字符被切断会产生替换字符"
        assert shown.startswith("中文🚀中文🚀")

    asyncio.run(scenario())
