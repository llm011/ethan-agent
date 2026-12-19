"""External restart preflight, not a drain protocol.

The snapshot cannot prevent a new run between this check and process termination.
Never instantiate SessionStore here: that would migrate/write the user's databases.
"""
from __future__ import annotations

import os
import plistlib
import sqlite3
import time
import urllib.request
from contextlib import closing
from pathlib import Path

from rich.console import Console


def _health_live(port: int) -> bool:
    try:
        # Local probe must not go through the user's HTTP proxy.
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open(f"http://127.0.0.1:{port}/api/health", timeout=1) as response:
            return response.status == 200
    except OSError:
        return False


def _pid_live(pid: int | None) -> bool:
    if not pid or pid <= 0 or pid == os.getpid():
        return False
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True


def _service_live(installed: bool) -> bool:
    from ethan.interface.commands import server, update

    port = server._launchd_service_port() if installed else server._service_port()
    if _health_live(port):
        return True
    if installed:
        state = server._launchd_state()
        if state and _pid_live(state[0]):
            return True
    # Check every candidate, not just the first PID: it may have already exited.
    # Do not call cli._find_conflicting_servers here; it migrates session DBs.
    result = update._run(["pgrep", "-f", "ethan.*serve"])
    if result.returncode not in (0, 1):
        raise OSError("无法探测 ethan serve 进程")
    return any(_pid_live(int(pid)) for pid in result.stdout.splitlines() if pid.strip().isdigit())


def _data_root(installed: bool) -> Path:
    if installed:
        from ethan.interface.commands.server import PLIST_PATH

        with PLIST_PATH.open("rb") as stream:
            env = plistlib.load(stream).get("EnvironmentVariables", {})
        # launchd does not inherit the calling worktree's ETHAN_DATA_DIR.
        return Path(env.get("ETHAN_DATA_DIR") or Path.home() / ".ethan").expanduser()
    from ethan.core.config import CONFIG_DIR

    return CONFIG_DIR


def _session_databases(root: Path) -> list[Path]:
    # Current and legacy layouts, all users, but never archives/backups.
    paths = [root / "db" / "sessions.db", root / "sessions.db"]
    for collection in ("profiles", "users"):
        directory = root / collection
        if directory.exists():
            for user in directory.iterdir():
                if user.is_dir():
                    paths.extend((user / "db" / "sessions.db", user / "sessions.db"))
    return sorted({path.resolve() for path in paths if path.is_file()})


def _read_counts(path: Path) -> tuple[int, int]:
    # mode=ro avoids creating a DB or migrating its schema. Do not use
    # immutable=1: it would ignore live WAL changes. timeout=5 tolerates the
    # short write locks of normal traffic; a persistent lock still fails closed.
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=5)) as db:
        db.execute("PRAGMA query_only=ON")
        db.execute("BEGIN")  # one consistent snapshot for both counts
        counts = []
        for table in ("messages", "background_tasks"):
            columns = {row[1] for row in db.execute(f"PRAGMA table_info({table})")}
            # Old schemas may not yet have this table/status column.
            counts.append(
                db.execute(f"SELECT COUNT(*) FROM {table} WHERE status='running'").fetchone()[0]
                if "status" in columns else 0
            )
        return counts[0], counts[1]


def _running_counts(root: Path) -> tuple[int, int]:
    messages = tasks = 0
    for path in _session_databases(root):
        for attempt in range(3):
            try:
                message_count, task_count = _read_counts(path)
                break
            except sqlite3.OperationalError as exc:
                if "locked" not in str(exc).lower() and "busy" not in str(exc).lower():
                    raise
                if attempt == 2:
                    raise
                time.sleep(0.5)
        messages += message_count
        tasks += task_count
    return messages, tasks


def restart_preflight(console: Console, *, installed: bool, force: bool = False) -> bool:
    """Refuse to interrupt active work; dead servers may restart despite stale rows."""
    if force:
        console.print("[yellow]--force：跳过在途保护，可能中断用户消息和后台任务。[/yellow]")
        return True
    try:
        if not _service_live(installed):
            return True  # stale running rows must not permanently block recovery
        messages, tasks = _running_counts(_data_root(installed))
    except Exception as exc:
        console.print(f"[red]无法确认在途状态，拒绝重启（服务未停止）：{exc}[/red]")
        return False
    if messages or tasks:
        console.print(
            f"[yellow]拒绝重启：running 消息 {messages} 条，running 后台任务 {tasks} 个。"
            "服务未停止，请等待任务结束；显式 ethan server restart --force 可强制中断。[/yellow]"
        )
        return False
    return True
