"""Prevent an in-process agent shell from stopping the server that hosts it.

This is a best-effort guard for normal deployment commands, not a shell sandbox.
External CLI deployment remains available after active work has completed.
"""
import re

_SERVICE_LABEL = re.compile(r"com\.ethan\.agent(?:\.plist)?(?=$|[\s/'\";|&])")
_LAUNCHCTL_STOP = re.compile(r"\blaunchctl\s+(?:kickstart|stop|unload|bootout|remove)\b")
_ETHAN_STOP = re.compile(r"\bethan(?:\s+[^\s;&|]+)*\s+server\s+(?:restart|stop|uninstall)\b")
_ETHAN_UPDATE = re.compile(r"\bethan\s+update\b")


def self_restart_error(command: str) -> str | None:
    from ethan.tools.builtin.schedule import get_server_loop

    loop = get_server_loop()
    if loop is None or not loop.is_running():
        return None  # Standalone CLI work is not hosted by the service.
    if ((_SERVICE_LABEL.search(command) and _LAUNCHCTL_STOP.search(command))
            or _ETHAN_STOP.search(command) or _ETHAN_UPDATE.search(command)):
        return (
            'Error: 当前 Agent 正在 Ethan 服务内运行，不能通过 shell 重启或停止承载自己的服务；'
            '这会中断当前回复及其他会话/定时任务，网络退避重试无法恢复被杀的进程。'
            '请完成提交、合并和结果回复后，由独立终端执行 ethan server restart；'
            '有在途任务时等待其结束，不要改用 launchctl、延迟 shell 或其他进程绕过。'
        )
    return None
