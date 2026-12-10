"""Best-effort protection against ordinary commands stopping their host service.

This recognizes command positions, not arbitrary argument text. It is deliberately
not a security sandbox: dynamic shell programs cannot be resolved statically.
"""
import re
import shlex

_SERVICE_LABEL = re.compile(r"(?:^|/)com\.ethan\.agent(?:\.plist)?$")
_ASSIGNMENT = re.compile(r"^[A-Za-z_]\w*=")
_SHELLS = {"sh", "bash", "zsh", "dash", "ksh"}


def _command_parts(command: str):
    """Yield simple commands and executable substitutions, respecting quotes."""
    part: list[str] = []
    quote = None
    i = 0
    while i < len(command):
        char = command[i]
        if char == "\\" and quote != "'":
            part.append(command[i:i + 2])
            i += 2
            continue
        if char in "\"'" and (quote is None or quote == char):
            quote = None if quote else char
            part.append(char)
            i += 1
            continue
        if quote != "'" and (command.startswith("$(", i) or char == "`"):
            backtick = char == "`"
            start = i + (1 if backtick else 2)
            j, depth, inner_quote = start, 1, None
            while j < len(command):
                c = command[j]
                if c == "\\" and inner_quote != "'":
                    j += 2
                    continue
                if c in "\"'" and (inner_quote is None or inner_quote == c):
                    inner_quote = None if inner_quote else c
                elif backtick and c == "`":
                    break
                elif not backtick and inner_quote is None:
                    if c == "(":
                        depth += 1
                    elif c == ")":
                        depth -= 1
                        if depth == 0:
                            break
                j += 1
            if j < len(command):
                yield from _command_parts(command[start:j])
                part.append("SUBSTITUTION")
                i = j + 1
                continue
        if quote is None and char == "#" and (not part or part[-1].isspace()):
            end = command.find("\n", i)
            i = len(command) if end < 0 else end
            continue
        if quote is None and char in ";|&()\n":
            if part:
                yield "".join(part)
                part = []
        else:
            part.append(char)
        i += 1
    if part:
        yield "".join(part)


def _is_restart(command: str, depth: int = 0) -> bool:
    if depth > 20:
        return False
    for part in _command_parts(command):
        try:
            words = shlex.split(part)
        except ValueError:
            continue  # Malformed or dynamically constructed code is out of scope.
        while words and _ASSIGNMENT.match(words[0]):
            words.pop(0)
        # Common transparent command wrappers, not words anywhere in an argv.
        while words and words[0].rsplit("/", 1)[-1] in {
            "env", "sudo", "doas", "exec", "command", "nohup",
        }:
            wrapper = words.pop(0).rsplit("/", 1)[-1]
            while words and (words[0].startswith("-") or _ASSIGNMENT.match(words[0])):
                option = words.pop(0)
                if wrapper == "sudo" and option in {"-u", "-g", "-h", "-p"} and words:
                    words.pop(0)
        if not words:
            continue
        executable = words[0].rsplit("/", 1)[-1]
        args = words[1:]
        if executable in _SHELLS:
            for index, arg in enumerate(args):
                if arg.startswith("-") and "c" in arg[1:]:
                    if index + 1 < len(args) and _is_restart(args[index + 1], depth + 1):
                        return True
                    break
        elif executable == "ethan":
            # Skip global options only, never search arbitrary argument strings.
            while args and args[0].startswith("-"):
                option = args.pop(0)
                if option in {"-p", "--prompt", "--config", "--model", "--provider"} and args:
                    args.pop(0)
            if args and args[0] == "update":
                return True
            if len(args) >= 2 and args[0] == "server" and args[1] in {
                "restart", "stop", "install", "uninstall",
            }:
                return True
        elif executable == "launchctl" and args:
            if args[0] in {"kickstart", "stop", "unload", "bootout", "remove"}:
                if any(_SERVICE_LABEL.search(arg) for arg in args[1:]):
                    return True
    return False


def self_restart_error(command: str) -> str | None:
    from ethan.tools.builtin.schedule import get_server_loop

    # Local import: shell imports this guard when running a command.
    from ethan.tools.builtin.shell import _strip_heredoc_data_body

    loop = get_server_loop()
    if loop is None or not loop.is_running():
        return None  # Standalone CLI work is not hosted by the service.
    if _is_restart(_strip_heredoc_data_body(command)):
        return (
            'Error: 当前 Agent 正在 Ethan 服务内运行，不能通过 shell 重启或停止承载自己的服务；'
            '这会中断当前回复及其他会话/定时任务，网络退避重试无法恢复被杀的进程。'
            '请完成提交、合并和结果回复后，由独立终端执行 ethan server restart；'
            '有在途任务时等待其结束，不要改用 launchctl、延迟 shell 或其他进程绕过。'
        )
    return None
