"""Best-effort protection against a hosted agent stopping its own run via the HTTP API.

The failure mode this guards against (2026-12-21 incident): the agent was asked to
clean up a stuck browser/run, inspected the server, found ``POST /api/chat/<sid>/stop``,
and curl'ed it for the *same session it was running in*. ``RunManager.stop`` then
cancelled the run that was executing the shell command itself — the assistant message
was persisted as ``stopped`` with no tool result, and the user saw an unexplained
interruption. It happened twice in one session.

Like :mod:`ethan.tools.service_restart_guard`, this recognizes command positions
(URLs in curl/wget argv, inline ``python -c`` / ``sh -c`` payloads), not arbitrary
argument text, and is deliberately not a security sandbox: dynamically assembled
commands that never contain the literal session id cannot be resolved statically.
"""
import re
import shlex

from ethan.core.context import get_session_id
from ethan.tools.service_restart_guard import _command_parts

# Matches both "/api/chat/<sid>/stop" and the legacy "/chat/<sid>/stop" prefix.
# The trailing boundary keeps "stop-all" or "stop/extra" from matching.
_STOP_PATH_RE = re.compile(
    r"(?:/api)?/chat/(?P<sid>[A-Za-z0-9_][A-Za-z0-9_-]*)/stop(?![A-Za-z0-9_/-])"
)
_ASSIGNMENT = re.compile(r"^[A-Za-z_]\w*=")
_SHELLS = {"sh", "bash", "zsh", "dash", "ksh"}
_HTTP_CLIENTS = {"curl", "wget", "http", "https", "httpie"}
# Inline scripts that issue HTTP requests. Matching the interpreter is not enough;
# the payload itself must speak HTTP so `python -c "print('chat/x/stop')"` stays allowed.
_HTTP_SCRIPT_HINTS = re.compile(
    r"\b(?:urllib(?:\.request)?|requests|httpx|http\.client|aiohttp|curl)\b"
)
_STOP_HTTP_HINTS = re.compile(r"/stop\b")


def _strip_wrappers(words: list[str]) -> list[str]:
    """Drop leading assignments and transparent command wrappers (env/sudo/...)."""
    while words and _ASSIGNMENT.match(words[0]):
        words.pop(0)
    while words and words[0].rsplit("/", 1)[-1] in {
        "env", "sudo", "doas", "exec", "command", "nohup",
    }:
        wrapper = words.pop(0).rsplit("/", 1)[-1]
        while words and (words[0].startswith("-") or _ASSIGNMENT.match(words[0])):
            option = words.pop(0)
            if wrapper == "sudo" and option in {"-u", "-g", "-h", "-p"} and words:
                words.pop(0)
    return words


def _sid_variable_map(command: str, sid: str) -> set[str]:
    """Return variable names assigned the literal current session id.

    Covers ``SID=s_2026...`` and ``SID="${s_2026...}"``. Dynamic assignments such as
    ``SID=$(python ...)`` are intentionally not resolved.
    """
    names: set[str] = set()
    for match in re.finditer(
        r"(?:^|[\s;&|(])(?P<name>[A-Za-z_]\w*)=(?P<value>[^\s;&|)]+)", command
    ):
        value = match.group("value").strip("\"'")
        if value == sid:
            names.add(match.group("name"))
    return names


def _references_sid_variable(text: str, var_names: set[str]) -> bool:
    for name in var_names:
        pattern = r"\$\{?" + re.escape(name) + r"\}?"
        if re.search(pattern, text):
            return True
    return False


def _payload_targets_self(payload: str, sid: str, sid_vars: set[str], depth: int) -> bool:
    """Whether an inline script / URL-bearing string targets this session's stop endpoint."""
    if depth > 20:
        return False
    for match in _STOP_PATH_RE.finditer(payload):
        if match.group("sid") == sid:
            # The literal path is present; require an actual HTTP client in the payload
            # so grepping/echoing the URL is not treated as a stop call.
            if _HTTP_SCRIPT_HINTS.search(payload) or re.search(r"\bcurl\b|\bwget\b", payload):
                return True
    # Variable-built path: curl .../chat/$SID/stop where SID is assigned this session id.
    if sid_vars and _STOP_HTTP_HINTS.search(payload) and _references_sid_variable(payload, sid_vars):
        if _HTTP_SCRIPT_HINTS.search(payload) or re.search(r"\bcurl\b|\bwget\b", payload):
            return True
    return False


def _part_targets_self(part: str, sid: str, sid_vars: set[str], depth: int) -> bool:
    if depth > 20:
        return False
    try:
        words = shlex.split(part)
    except ValueError:
        # Malformed quoting: fall back to raw-text inspection for the literal URL.
        return _payload_targets_self(part, sid, sid_vars, depth)
    words = _strip_wrappers(words)
    if not words:
        return False
    executable = words[0].rsplit("/", 1)[-1]
    args = words[1:]

    if executable in _HTTP_CLIENTS:
        joined = " ".join(args)
        if any(m.group("sid") == sid for m in _STOP_PATH_RE.finditer(joined)):
            return True
        if sid_vars and _STOP_HTTP_HINTS.search(joined) and _references_sid_variable(joined, sid_vars):
            return True
        # URL may be a standalone argv token that shlex already kept; the joined scan covers it.
        return False

    if executable in _SHELLS:
        for index, arg in enumerate(args):
            if arg.startswith("-") and "c" in arg[1:]:
                if index + 1 < len(args) and _part_targets_self(
                    args[index + 1], sid, sid_vars, depth + 1
                ):
                    return True
                break
        return False

    if executable in {"python", "python3", "pypy", "uv"}:
        # `python -c <code>`: inspect the inline code. `uv run python -c ...` is
        # handled by the wrapper stripping only for direct `uv`; keep it simple and
        # also scan every -c argument positionally.
        for index, arg in enumerate(args):
            if arg in {"-c", "--command"} and index + 1 < len(args):
                code = args[index + 1]
                if _payload_targets_self(code, sid, sid_vars, depth + 1):
                    return True
            elif arg.startswith("-c") and len(arg) > 2:
                if _payload_targets_self(arg[2:], sid, sid_vars, depth + 1):
                    return True
        return False

    # A bare assignment part (e.g. URL="http://.../chat/<sid>/stop") is handled by
    # the whole-command pass below; ordinary read commands never send the request.
    return False


def _targets_self_stop(command: str, sid: str) -> bool:
    sid_vars = _sid_variable_map(command, sid)
    for part in _command_parts(command):
        if _part_targets_self(part, sid, sid_vars, 0):
            return True

    # Whole-command fallback for split forms: a variable/assignment carries the
    # literal stop URL while another command segment performs the HTTP call.
    # This stays narrow: the literal self stop path must exist AND an HTTP client
    # must appear in the same command string.
    if _STOP_PATH_RE.search(command) and any(
        m.group("sid") == sid for m in _STOP_PATH_RE.finditer(command)
    ):
        if re.search(r"(?<![\w-])(curl|wget|httpie|httpx)(?![\w-])", command) or (
            _HTTP_SCRIPT_HINTS.search(command) and re.search(r"\bPOST\b|post\s*=", command)
        ):
            # But don't fire on pure read-only inspection such as
            # `grep "chat/<sid>/stop" file` / `echo ...` — those have no client argv.
            if re.search(r"(?<![\w-])(curl|wget)(?![\w-])", command):
                return True
    return False


def self_stop_error(command: str, session_id: str = "") -> str | None:
    """Return a rejection message when ``command`` stops the current hosted session.

    ``session_id`` defaults to the request ContextVar; tests/CLI can pass it
    explicitly. Returns ``None`` for standalone CLI runs (no hosted RunManager).
    """
    from ethan.tools.builtin.schedule import get_server_loop
    from ethan.tools.builtin.shell import _strip_heredoc_data_body

    sid = session_id or get_session_id()
    if not sid:
        return None
    loop = get_server_loop()
    if loop is None or not loop.is_running():
        return None  # Standalone CLI work is not hosted by the service.
    if _targets_self_stop(_strip_heredoc_data_body(command), sid):
        return (
            "Error: 这条命令会调用 Ethan 的 stop 接口停止当前对话 "
            f"({sid})，而你自己正运行在这个 run 里——RunManager 会取消正在执行本命令的"
            " run，导致这一轮回复被标记为 [已停止] 且工具结果丢失（本次故障就是这样发生的）。"
            "请不要停止当前会话；如果目标是排查/停止另一个卡住的会话，请："
            "1) 先用 GET /api/runs/recovery 或只读命令确认目标 session_id；"
            "2) 对那个 session_id 调 stop，切勿使用当前会话 id；"
            "3) 或提示用户在对应对话界面点击停止按钮。"
        )
    return None
