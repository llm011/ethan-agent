"""飞书事件监听器对 lark-cli `event consume` 错误 envelope 的分类处理。

背景：lark-cli 把订阅/校验错误以 JSON 打在 stderr（stdout 只输出事件）。
其中 `failed_precondition` 同时涵盖两种情况：
- `another consumer (pid N) is already running`：别的进程占着 single_consumer
  订阅，属暂时冲突，应退避重试，不能永久停掉本进程的监听器；
- `EventKey ... not subscribed in console`：真未在飞书后台订阅，应停止并给指引。
"""
from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from ethan.interface.channels.lark import events


def _envelope(err_type: str, subtype: str, message: str, hint: str = "") -> bytes:
    payload = {
        "ok": False,
        "identity": "bot",
        "error": {"type": err_type, "subtype": subtype, "message": message, "hint": hint},
    }
    return ("[event] consuming as app (app)\n" + json.dumps(payload, indent=2)).encode()


class _FakeStream:
    def __init__(self, lines=()):
        self._lines = list(lines)

    def __aiter__(self):
        async def gen():
            for line in self._lines:
                yield line
        return gen()


class _FakeProc:
    def __init__(self, stderr_bytes: bytes = b"", returncode: int = 2, pid: int = 123456):
        self.stdout = _FakeStream()
        self.stderr = SimpleNamespace(read=AsyncMock(return_value=stderr_bytes))
        self.returncode = returncode
        self.pid = pid
        self.wait = AsyncMock(return_value=returncode)


def _run_loop(stderr_bytes: bytes, stop_after: int = 2, event_key="card.action.trigger"):
    """跑一次 _event_loop，返回 (sleep_calls, terminated, returned)。"""
    from ethan.core import config
    from ethan.interface.channels.lark import deps

    proc = _FakeProc(stderr_bytes)
    sleep_calls = []
    terminate = AsyncMock()

    async def fake_sleep(delay):
        sleep_calls.append(delay)
        if len(sleep_calls) >= stop_after:
            raise asyncio.CancelledError

    async def run():
        with patch.object(events.shutil, "which", return_value="cli"), patch.object(
            config,
            "get_config",
            return_value=SimpleNamespace(lark=SimpleNamespace(app_id="app", app_secret="secret")),
        ), patch.object(deps, "_lark_cli_current_app", return_value="app"), patch.object(
            events, "_terminate_proc_group", terminate
        ), patch.object(events.asyncio, "create_subprocess_exec", AsyncMock(return_value=proc)), \
                patch.object(events.asyncio, "sleep", fake_sleep):
            try:
                await events._event_loop(event_key)
                return "returned"
            except asyncio.CancelledError:
                return "cancelled"

    outcome = asyncio.run(run())
    return sleep_calls, terminate, outcome


def test_consumer_conflict_retries_with_backoff_and_does_not_stop():
    stderr = _envelope(
        "validation",
        "failed_precondition",
        "cannot start consumer: another consumer (pid 657) is already running for this subscription",
        "EventKey card.action.trigger allows only one consumer",
    )
    sleep_calls, terminate, outcome = _run_loop(stderr)
    assert outcome == "cancelled"
    assert sleep_calls == [5, 10]
    terminate.assert_not_awaited()


def test_not_subscribed_stops_listener():
    stderr = _envelope(
        "validation",
        "failed_precondition",
        "EventKey application.bot.menu_v6 requires event types not subscribed in console: application.bot.menu_v6",
        "subscribe these event types by scanning: https://open.feishu.cn/page/launcher",
    )
    sleep_calls, terminate, outcome = _run_loop(stderr, event_key="application.bot.menu_v6")
    assert outcome == "returned"
    assert sleep_calls == []
    terminate.assert_awaited_once()


def test_invalid_argument_stops_listener():
    stderr = _envelope("validation", "invalid_argument", "unknown EventKey: foo.bar")
    sleep_calls, terminate, outcome = _run_loop(stderr, event_key="foo.bar")
    assert outcome == "returned"
    assert sleep_calls == []
    terminate.assert_awaited_once()


def test_unknown_failed_precondition_retries_instead_of_stopping():
    stderr = _envelope(
        "validation",
        "failed_precondition",
        "some futures prerequisite is not ready yet",
    )
    sleep_calls, terminate, outcome = _run_loop(stderr)
    assert outcome == "cancelled"
    assert sleep_calls == [5, 10]
    terminate.assert_not_awaited()


def test_parse_consume_error_ignores_plain_stderr_and_stdout_events():
    assert events._parse_consume_error("[event] consuming as app") == {}
    assert events._parse_consume_error('{"ok": true, "event": {}}') == {}
    err = {
        "ok": False,
        "error": {"type": "validation", "subtype": "failed_precondition", "message": "x"},
    }
    parsed = events._parse_consume_error("[event] consuming as app\n" + json.dumps(err))
    assert parsed["subtype"] == "failed_precondition"


def test_backoff_resets_after_stable_connection(monkeypatch):
    # 长时间稳定运行（≥30s）后退避才重置；快速启动即退的冲突不会重置。
    stderr = _envelope(
        "validation",
        "failed_precondition",
        "cannot start consumer: another consumer (pid 657) is already running for this subscription",
    )
    # 两次快速失败把退避涨到 20s，第三次稳定连接 46s 后退避重置回 5s。
    # 替换模块里的 time 引用，不要 monkeypatch 标准库 time.monotonic（asyncio 自己也用）。
    ticks = iter([1000.0, 1001.0, 1002.0, 1003.0, 1004.0, 1050.0])
    monkeypatch.setattr(events, "time", SimpleNamespace(monotonic=lambda: next(ticks, 1050.0)))
    sleep_calls, _terminate, outcome = _run_loop(stderr, stop_after=3)
    assert outcome == "cancelled"
    assert sleep_calls == [5, 10, 5]
