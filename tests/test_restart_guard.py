"""Mock-only external restart protection; no user DBs, network or services."""
import io
import plistlib
import sqlite3

import pytest
from rich.console import Console
from typer.testing import CliRunner

from ethan.interface.commands import restart_guard as guard
from ethan.interface.commands import server, update


@pytest.fixture(autouse=True)
def isolated(monkeypatch, tmp_path):
    monkeypatch.setattr(guard, "_service_live", lambda installed: True)
    monkeypatch.setattr(guard, "_data_root", lambda installed: tmp_path)
    monkeypatch.setattr(server, "PLIST_PATH", tmp_path / "service.plist")
    monkeypatch.setattr(update, "console", Console(file=io.StringIO()))


def _db(path, messages=0, tasks=0):
    path.parent.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(path) as db:
        for table, count in (("messages", messages), ("background_tasks", tasks)):
            db.execute(f"CREATE TABLE {table} (status TEXT)")
            db.executemany(f"INSERT INTO {table} VALUES (?)", [("running",)] * count)
            db.execute(f"INSERT INTO {table} VALUES ('done')")


@pytest.mark.parametrize("layout", ["db", "profiles/alice/db", "users/bob", "profiles/alice"])
@pytest.mark.parametrize("messages,tasks", [(1, 0), (0, 2), (3, 4)])
def test_reject_counts_all_user_layouts(tmp_path, layout, messages, tasks):
    _db(tmp_path / layout / "sessions.db", messages, tasks)
    output = io.StringIO()
    assert not guard.restart_preflight(Console(file=output, width=240), installed=True)
    assert f"消息 {messages} 条" in output.getvalue()
    assert f"后台任务 {tasks} 个" in output.getvalue()


def test_aggregate_and_ignore_archives(tmp_path):
    _db(tmp_path / "db/sessions.db", 1, 2)
    _db(tmp_path / "profiles/a/db/sessions.db", 3, 4)
    _db(tmp_path / "archive/sessions.db", 100, 100)
    assert guard._running_counts(tmp_path) == (4, 6)


def test_read_only_no_schema_migration(tmp_path):
    path = tmp_path / "db/sessions.db"
    _db(path, 1, 2)
    before = path.read_bytes()
    assert guard._running_counts(tmp_path) == (1, 2)
    assert path.read_bytes() == before
    assert guard._running_counts(tmp_path / "missing") == (0, 0)
    assert not (tmp_path / "missing").exists()


def test_legacy_schema(tmp_path):
    path = tmp_path / "sessions.db"
    with sqlite3.connect(path) as db:
        db.execute("CREATE TABLE messages (content TEXT)")
    assert guard._running_counts(tmp_path) == (0, 0)


def test_dead_service_skips_stale_running_and_db_read(monkeypatch, tmp_path):
    _db(tmp_path / "db/sessions.db", 10, 20)
    monkeypatch.setattr(guard, "_service_live", lambda installed: False)
    monkeypatch.setattr(guard, "_running_counts", lambda root: pytest.fail("must not read DB"))
    assert guard.restart_preflight(Console(file=io.StringIO()), installed=True)


def test_force_skips_all_probes(monkeypatch):
    monkeypatch.setattr(guard, "_service_live", lambda installed: pytest.fail("probe"))
    assert guard.restart_preflight(Console(file=io.StringIO()), installed=True, force=True)


@pytest.mark.parametrize("live", [True, False])
def test_unknown_state_fails_closed(monkeypatch, live):
    def broken(*a):
        raise OSError("unreadable")
    monkeypatch.setattr(guard, "_service_live" if not live else "_running_counts", broken)
    assert not guard.restart_preflight(Console(file=io.StringIO()), installed=True)


def test_idle_allows_restart(tmp_path):
    _db(tmp_path / "sessions.db")
    assert guard.restart_preflight(Console(file=io.StringIO()), installed=False)


@pytest.mark.parametrize("health,pid,conflict,expected", [
    (True, 0, 0, True), (False, 123, 0, True),
    (False, 0, 234, True), (False, 0, 0, False),
])
def test_health_or_live_pid(monkeypatch, health, pid, conflict, expected):
    # Restore function hidden by autouse fixture without running real probes.
    monkeypatch.undo()
    monkeypatch.setattr(guard, "_health_live", lambda port: health)
    monkeypatch.setattr(guard, "_pid_live", lambda value: bool(value))
    monkeypatch.setattr(server, "_launchd_service_port", lambda: 8991)
    monkeypatch.setattr(server, "_launchd_state", lambda: (pid, 0))
    monkeypatch.setattr(update, "_find_serve_pid", lambda: None)
    monkeypatch.setattr(update, "_run", lambda *a: type("Result", (), {
        "returncode": 0, "stdout": str(conflict),
    })())
    assert guard._service_live(True) is expected


@pytest.mark.parametrize("error,expected", [(ProcessLookupError, False), (PermissionError, True)])
def test_pid_probe(monkeypatch, error, expected):
    def probe(pid, sig):
        assert sig == 0
        raise error()
    monkeypatch.setattr(guard.os, "kill", probe)
    assert guard._pid_live(123) is expected


def test_health_probe_local_proxy_bypass(monkeypatch):
    class Response:
        status = 200
        def __enter__(self):
            return self
        def __exit__(self, *a):
            pass
    class Opener:
        def open(self, url, timeout):
            assert url == "http://127.0.0.1:8992/api/health"
            assert timeout == 1
            return Response()
    def build(handler):
        assert handler.proxies == {}
        return Opener()
    monkeypatch.setattr(guard.urllib.request, "build_opener", build)
    assert guard._health_live(8992)


def test_installed_root_ignores_shell(monkeypatch, tmp_path):
    monkeypatch.undo()
    plist = tmp_path / "service.plist"
    plist.write_bytes(plistlib.dumps({"EnvironmentVariables": {}}))
    monkeypatch.setattr(server, "PLIST_PATH", plist)
    monkeypatch.setenv("ETHAN_DATA_DIR", str(tmp_path / "worktree"))
    assert guard._data_root(True) == guard.Path.home() / ".ethan"
    plist.write_bytes(plistlib.dumps({"EnvironmentVariables": {"ETHAN_DATA_DIR": str(tmp_path)}}))
    assert guard._data_root(True) == tmp_path


def test_shared_restart_refuses_before_any_mutation(monkeypatch, tmp_path):
    _db(tmp_path / "db/sessions.db", 1, 1)
    monkeypatch.setattr(server, "_is_installed", lambda: True)
    for name in ("_refresh_plist_if_stale", "_launchctl", "_stop_leftover_instances"):
        monkeypatch.setattr(server, name, lambda *a: pytest.fail("must not mutate"))
    assert server.restart_service(Console(file=io.StringIO())) is False
    # update must not fallback to signals or Popen on rejection.
    monkeypatch.setattr(update.os, "kill", lambda *a: pytest.fail("kill"))
    monkeypatch.setattr(update.subprocess, "Popen", lambda *a, **kw: pytest.fail("spawn"))
    assert update._restart_serve(None) is False


def test_uninstalled_fallback_rejects_before_kill(monkeypatch, tmp_path):
    _db(tmp_path / "sessions.db", 0, 1)
    monkeypatch.setattr(server, "_is_installed", lambda: False)
    monkeypatch.setattr(update, "_find_serve_pid", lambda: 123)
    monkeypatch.setattr(update.os, "kill", lambda *a: pytest.fail("kill"))
    monkeypatch.setattr(update.subprocess, "Popen", lambda *a, **kw: pytest.fail("spawn"))
    assert update._restart_serve(None) is False


@pytest.mark.parametrize("installed", [True, False])
def test_cli_force_only_explicit(monkeypatch, installed):
    seen = []
    monkeypatch.setattr(server, "_is_installed", lambda: installed)
    def restart(*a, force=False):
        seen.append(force)
        return force
    monkeypatch.setattr(server, "restart_service", restart)
    monkeypatch.setattr(update, "_restart_serve", restart)
    runner = CliRunner()
    assert runner.invoke(server.app, ["restart"]).exit_code == 1
    assert runner.invoke(server.app, ["restart", "--force"]).exit_code == 0
    assert seen == [False, True]
