"""Hosted shells must not call stop on their own session via the HTTP API."""
import asyncio
from unittest.mock import Mock, patch

import pytest

from ethan.core.context import set_session_id
from ethan.tools.builtin.shell import ShellTool
from ethan.tools.self_stop_guard import self_stop_error

SID = "s_20261221_1611_fe61"


def _hosted():
    return patch(
        "ethan.tools.builtin.schedule.get_server_loop",
        return_value=Mock(is_running=lambda: True),
    )


@pytest.mark.parametrize("command", [
    # Exact incident shape (msg_59359 / msg_59395), with and without /api prefix.
    'curl -s --max-time 15 -X POST "http://127.0.0.1:8989/api/chat/s_20261221_1611_fe61/stop" '
    '-H "Authorization: Bearer $TOKEN"',
    'curl -X POST http://127.0.0.1:8989/chat/s_20261221_1611_fe61/stop -H "Authorization: Bearer $TOKEN"',
    "curl -s -X POST https://localhost:8989/api/chat/s_20261221_1611_fe61/stop",
    # Variable carrying the literal id.
    'SID=s_20261221_1611_fe61; curl -X POST "http://127.0.0.1:8989/api/chat/$SID/stop"',
    'SID="s_20261221_1611_fe61"; curl -X POST "http://127.0.0.1:8989/api/chat/${SID}/stop"',
    # Wrapped / nested interpreters.
    'sudo curl -X POST http://127.0.0.1:8989/api/chat/s_20261221_1611_fe61/stop',
    'sh -c \'curl -X POST http://127.0.0.1:8989/api/chat/s_20261221_1611_fe61/stop\'',
    'bash -lc "curl -X POST http://127.0.0.1:8989/api/chat/s_20261221_1611_fe61/stop"',
    # Inline python.
    'python3 -c "import urllib.request; urllib.request.urlopen(\'http://127.0.0.1:8989/api/chat/s_20261221_1611_fe61/stop\', data=b\'{}\')"',
    'python -c \'import requests; requests.post("http://127.0.0.1:8989/api/chat/s_20261221_1611_fe61/stop")\'',
    # Heredoc carrying the curl command.
    "sh <<'EOF'\ncurl -X POST http://127.0.0.1:8989/api/chat/s_20261221_1611_fe61/stop\nEOF",
])
def test_self_stop_is_rejected(command):
    with _hosted():
        err = self_stop_error(command, SID)
    assert err is not None
    assert "停止当前对话" in err


def test_shell_tool_blocks_before_spawn():
    command = (
        'curl -s -X POST "http://127.0.0.1:8989/api/chat/'
        f'{SID}/stop" -H "Authorization: Bearer $TOKEN"'
    )
    set_session_id(SID)
    try:
        with _hosted(), patch("asyncio.create_subprocess_shell") as spawn:
            result = asyncio.run(ShellTool().run(command))
    finally:
        set_session_id("")
    assert "停止当前对话" in result
    spawn.assert_not_called()


@pytest.mark.parametrize("command", [
    # Stopping a *different* session is legitimate.
    "curl -X POST http://127.0.0.1:8989/api/chat/s_20261221_1701_b128/stop",
    "curl -X POST http://127.0.0.1:8989/api/chat/s_20261221_1130_c93c/stop",
    # Read-only inspection of the stop route / this session's state.
    'curl -s "http://127.0.0.1:8989/api/runs/recovery?ui=1"',
    f'curl -s "http://127.0.0.1:8989/api/sessions/{SID}"',
    f'grep -n "{SID}/stop" ~/.ethan/logs/api.out.log',
    f'echo "POST /api/chat/{SID}/stop"',
    'rg "chat/.*/stop" ethan/interface/routers/chat.py',
    # Same URL text but only as a git/grep argument, no HTTP client invocation.
    f'git log --grep="api/chat/{SID}/stop"',
    # Other endpoints / similarly named paths must not match.
    f'curl -X POST "http://127.0.0.1:8989/api/chat/{SID}/stop-all"',
    f'curl -X POST "http://127.0.0.1:8989/api/chat/{SID}/stop/extra"',
    # Variable assigned to something else.
    'SID=s_20261221_1701_b128; curl -X POST "http://127.0.0.1:8989/api/chat/$SID/stop"',
    # Plain unrelated command.
    "ps aux | grep ethan | head",
])
def test_safe_commands_are_not_rejected(command):
    with _hosted():
        assert self_stop_error(command, SID) is None


def test_no_session_context_allows():
    with _hosted():
        assert self_stop_error(
            f"curl -X POST http://127.0.0.1:8989/api/chat/{SID}/stop", ""
        ) is None


def test_standalone_cli_not_guarded():
    # Server loop absent (CLI usage): guard stays silent like restart guard.
    assert self_stop_error(
        f"curl -X POST http://127.0.0.1:8989/api/chat/{SID}/stop", SID
    ) is None
