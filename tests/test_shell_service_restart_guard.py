"""Hosted shells must not kill their own service during an active answer."""
import asyncio
from unittest.mock import Mock, patch

import pytest

from ethan.tools.builtin.shell import ShellTool
from ethan.tools.service_restart_guard import self_restart_error


@pytest.mark.parametrize('command', [
    'launchctl kickstart -k gui/$(id -u)/com.ethan.agent',
    'launchctl unload ~/Library/LaunchAgents/com.ethan.agent.plist',
    'ethan server restart', '/tmp/.venv/bin/ethan server stop',
    'ethan update --yes', 'ethan server install',
    'sudo /usr/local/bin/ethan server restart',
    'env ETHAN_HOME=/tmp ethan server uninstall',
    'echo done; ethan server restart',
    'true && ethan server stop',
    'sh -c "ethan server restart"',
    "bash -lc 'ethan server install'",
    "sh -c 'sh -c \"ethan server restart\"'",
    'echo "$(ethan server restart)"',
    'printf "%s" "`ethan server stop`"',
    'echo $(echo $(ethan server restart))',
    "cat <<EOF\n$(ethan server restart)\nEOF",
    "sh <<'EOF'\nethan server restart\nEOF",
    'launchctl bootout gui/501/com.ethan.agent',
    'launchctl remove com.ethan.agent',
])
def test_hosted_self_restart_is_rejected_without_subprocess(command):
    with patch('ethan.tools.builtin.schedule.get_server_loop', return_value=Mock(is_running=lambda: True)), \
            patch('asyncio.create_subprocess_shell') as spawn:
        result = asyncio.run(ShellTool().run(command))
    assert '不能通过 shell 重启' in result
    spawn.assert_not_called()


@pytest.mark.parametrize('command', ['launchctl list', 'ethan server status',
                                     'launchctl kickstart gui/501/com.other.service',
                                     'git log -1',
                                     'echo "ethan server restart"',
                                     'printf "%s" "ethan server install"',
                                     'git log --grep="ethan server restart"',
                                     'git log --grep="launchctl stop com.ethan.agent"',
                                     "echo '$(ethan server restart)'",
                                     "echo '`ethan server stop`'",
                                     'echo "ok; ethan server restart"',
                                     'printf "launchctl stop com.ethan.agent"',
                                     'sh -c \'echo "ethan server restart"\'',
                                     'echo launchctl stop com.ethan.agent',
                                     'echo com.ethan.agent; launchctl stop com.other',
                                     'ethan -p "server restart"',
                                     '# ethan server restart\necho ok',
                                     "cat <<'EOF' > /tmp/script\nethan server restart\n$(ethan server stop)\nEOF",
                                     'cat <<EOF\nethan server install\nEOF'])
def test_safe_commands_are_not_rejected(command):
    with patch('ethan.tools.builtin.schedule.get_server_loop', return_value=Mock(is_running=lambda: True)):
        assert self_restart_error(command) is None


def test_standalone_cli_is_not_hosted():
    with patch('ethan.tools.builtin.schedule.get_server_loop', return_value=None):
        assert self_restart_error('ethan server restart') is None
