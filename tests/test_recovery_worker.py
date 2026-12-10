"""Independent worker protocol tests: no real service, config writes or launchctl."""
import io
import logging
import plistlib
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml
from rich.console import Console
from typer.testing import CliRunner

from ethan.core.recovery_worker import (
    Credential,
    RecoveryHTTP,
    RecoveryWorker,
    WorkerSettings,
    read_settings,
    ready_to_resume,
)
from ethan.interface.commands import recovery, server


class FakeHTTP:
    def __init__(self, *, lose_response=False):
        self.calls = []
        self.runs = {"alice-secret": [{"message_id": "a/b", "status": "waiting"}],
                     "bob-secret": [{"message_id": "b", "status": "needs_confirmation"}]}
        self.lose_response = lose_response
        self.offline = False

    def request(self, method, url, credential=None):
        self.calls.append((method, url, credential.user_id if credential else None))
        if self.offline:
            raise OSError("alice-secret must never appear in logs")
        if url.endswith("/health"):
            return {}
        runs = self.runs[credential.token]
        if method == "GET":
            return {"runs": [dict(run) for run in runs]}
        runs[0]["status"] = "recovering"
        if self.lose_response:
            raise TimeoutError("alice-secret")
        return {"status": "recovering"}


def settings():
    return WorkerSettings("http://127.0.0.1:8919", (Credential("alice", "alice-secret"), Credential("bob", "bob-secret")))


def test_lost_post_response_reconciles_and_never_blind_replays(caplog):
    http = FakeHTTP(lose_response=True)
    worker = RecoveryWorker(settings, http=http)
    with caplog.at_level(logging.WARNING):
        assert not worker.tick()
        assert worker.tick()
    assert [c[0] for c in http.calls].count("POST") == 1
    assert "alice-secret" not in caplog.text
    assert http.calls[1:4] == [
        ("GET", settings().url + "/api/runs/recovery", "alice"),
        ("GET", settings().url + "/api/runs/recovery", "alice"),
        ("POST", settings().url + "/api/runs/recovery/a%2Fb/resume", "alice"),
    ]


def test_server_down_and_restart_worker_stays_alive():
    http = FakeHTTP()
    http.offline = True
    worker = RecoveryWorker(settings, http=http)
    assert not worker.tick()
    assert all(call[0] == "GET" for call in http.calls)
    http.offline = False
    assert worker.tick()
    assert len([call for call in http.calls if call[0] == "POST"]) == 1


@pytest.mark.parametrize("state", ["stopped", "cancelled", "needs_confirmation", "recovering", "failed", "completed", "running", "unknown"])
def test_non_waiting_never_resumes(state):
    assert not ready_to_resume({"message_id": "a", "status": state})


def test_due_dates():
    assert not ready_to_resume({"message_id": "a", "status": "waiting", "next_retry_at": 100}, now=99)
    assert ready_to_resume({"message_id": "a", "status": "waiting", "next_retry_at": "1970-01-01T00:01:40Z"}, now=101)
    assert not ready_to_resume({"message_id": "a", "status": "waiting", "next_retry_at": "bad"})


def test_integer_message_id_and_failed_due_retry():
    http = FakeHTTP()
    http.runs["alice-secret"] = [{"message_id": 42, "status": "failed", "next_retry_at": 1.0}]
    assert RecoveryWorker(settings, http=http).tick()
    assert ("POST", settings().url + "/api/runs/recovery/42/resume", "alice") in http.calls
    assert not ready_to_resume({"message_id": 42, "status": "failed", "next_retry_at": 1e20})
    assert not ready_to_resume({"message_id": True, "status": "waiting"})


def test_changed_state_between_gets_is_not_posted():
    http = FakeHTTP()
    original = http.request
    seen = 0

    def request(method, url, credential=None):
        nonlocal seen
        if credential and credential.user_id == "alice" and method == "GET":
            seen += 1
            if seen == 2:
                http.runs[credential.token][0]["status"] = "cancelled"
        return original(method, url, credential)

    http.request = request
    assert RecoveryWorker(settings, http=http).tick()
    assert not any(c[0] == "POST" for c in http.calls)


def test_backoff_is_bounded_and_shutdown_interruptible():
    class Stop:
        def __init__(self):
            self.delays = []
        def is_set(self):
            return len(self.delays) == 8
        def wait(self, delay):
            self.delays.append(delay)
    stop = Stop()
    worker = RecoveryWorker(lambda: None, stop_event=stop, max_backoff=20, jitter=lambda lo, hi: hi)
    worker.tick = lambda: False
    worker.run()
    assert stop.delays == [10, 20, 20, 20, 20, 20, 20, 20]


def test_credentials_are_user_scoped_readonly_and_reloadable(tmp_path):
    config = tmp_path / "config.yaml"
    config.write_text(yaml.safe_dump({"network": {"auth_token": "default-secret"}, "users": [
        {"id": "alice", "web_token": "alice-secret"}, {"id": "bob", "web_token": "bob-secret"}]}))
    before = config.read_bytes()
    result = read_settings(config, profile="bob")
    assert result.credentials == (Credential("bob", "bob-secret"),)
    assert "bob-secret" not in repr(result)
    with pytest.raises(ValueError):
        read_settings(config, profile="missing")
    assert config.read_bytes() == before
    assert list(tmp_path.iterdir()) == [config]


def test_ambiguous_default_named_token_rejected(tmp_path):
    config = tmp_path / "config.yaml"
    config.write_text("network:\n  auth_token: shared\nusers:\n  - id: alice\n    web_token: shared\n")
    with pytest.raises(ValueError):
        read_settings(config)


@pytest.mark.parametrize("url", ["http://remote.example", "https://secret@localhost", "http://localhost?token=secret"])
def test_unsafe_urls_rejected(tmp_path, url):
    config = tmp_path / "config.yaml"
    config.write_text("network:\n  auth_token: secret\n")
    with pytest.raises(ValueError):
        read_settings(config, url=url)


@pytest.mark.parametrize("sse", [False, True])
def test_http_consumes_json_or_sse_without_exposing_tokens(sse):
    class Response:
        headers = {"Content-Type": "text/event-stream" if sse else "application/json"}
        def __enter__(self): return self
        def __exit__(self, *args): pass
        def __iter__(self): return iter([b"data: secret-output\n", b"data: [DONE]\n"])
        def read(self): return b'{"status":"recovering"}'
    calls = []
    http = RecoveryHTTP()
    http.opener = SimpleNamespace(open=lambda request, **kwargs: calls.append(request) or Response())
    result = http.request("POST", "http://127.0.0.1/resume", Credential("alice", "secret"))
    assert result == ({} if sse else {"status": "recovering"})
    assert calls[0].get_header("Authorization") == "Bearer secret"
    assert calls[0].data == b"{}"
    assert "secret" not in calls[0].full_url


def test_recovery_cli_registered_status_does_not_consume(monkeypatch, tmp_path):
    from ethan.interface.cli import app
    config = tmp_path / "config.yaml"
    config.write_text("network:\n  auth_token: secret\n")
    calls = []
    monkeypatch.setattr(server, "_launchctl", lambda *args: SimpleNamespace(returncode=1))
    monkeypatch.setattr(RecoveryHTTP, "request", lambda self, method, url, credential=None: calls.append(method) or {"runs": [{"status": "waiting", "last_error": "secret"}]})
    result = CliRunner().invoke(app, ["recovery", "status", "--data-dir", str(tmp_path)])
    assert result.exit_code == 0, result.output
    assert "waiting" in result.output and "secret" not in result.output
    assert calls == ["GET"]
    assert CliRunner().invoke(app, ["recovery", "run", "--help"]).exit_code == 0


def test_cli_install_only_recovery_with_mock_launchctl(monkeypatch, tmp_path):
    from ethan.interface.cli import app
    monkeypatch.setattr(recovery.sys, "platform", "darwin")
    monkeypatch.setattr(server, "_ethan_exe", lambda: tmp_path / "ethan")
    calls = []
    monkeypatch.setattr(server, "_launchctl", lambda *args: calls.append(args) or SimpleNamespace(returncode=0))
    config = tmp_path / "config.yaml"
    config.write_text("network:\n  auth_token: secret\n")
    agents = tmp_path / "agents"
    result = CliRunner().invoke(app, ["recovery", "install", "--data-dir", str(tmp_path),
                                    "--plist-dir", str(agents), "--url", "http://127.0.0.1:8978"])
    assert result.exit_code == 0, result.output
    path = agents / "com.ethan.recovery.plist"
    assert calls == [("load", str(path))]
    body = plistlib.loads(path.read_bytes())
    assert body["ProgramArguments"][-2:] == ["--url", "http://127.0.0.1:8978"]
    assert "secret" not in path.read_text() and "secret" not in result.output
    assert not (agents / "com.ethan.agent.plist").exists()


def test_cli_install_other_platform_does_not_claim_supervision(monkeypatch, tmp_path):
    monkeypatch.setattr(recovery.sys, "platform", "linux")
    monkeypatch.setattr(server, "_launchctl", lambda *args: pytest.fail("No launchctl on Linux"))
    result = CliRunner().invoke(recovery.app, ["install", "--plist-dir", str(tmp_path)])
    assert result.exit_code == 1 and "supervisor" in result.output
    assert not list(tmp_path.iterdir())


def test_cli_install_bad_config_does_not_write_or_launch(monkeypatch, tmp_path):
    monkeypatch.setattr(recovery.sys, "platform", "darwin")
    monkeypatch.setattr(server, "_launchctl", lambda *args: pytest.fail("Bad config must not launch"))
    result = CliRunner().invoke(recovery.app, ["install", "--data-dir", str(tmp_path), "--plist-dir", str(tmp_path / "agents")])
    assert result.exit_code == 1
    assert not list(tmp_path.iterdir())


def test_launchd_install_is_independent_idempotent_and_secret_free(tmp_path):
    calls = []
    def launchctl(*args):
        calls.append(args)
        return SimpleNamespace(returncode=0)
    path = tmp_path / "agents" / "com.ethan.recovery.plist"
    data = tmp_path / "data & isolated"
    kwargs = dict(exe=tmp_path / "ethan", plist_path=path, data_dir=data, launchctl=launchctl)
    assert recovery.install_service(Console(file=io.StringIO()), **kwargs)
    body = plistlib.loads(path.read_bytes())
    assert body["Label"] == "com.ethan.recovery"
    assert body["ProgramArguments"] == [str(tmp_path / "ethan"), "recovery", "run", "--data-dir", str(data), "--config", str(data / "config.yaml")]
    assert "token" not in path.read_text()
    assert recovery.install_service(Console(file=io.StringIO()), **kwargs)
    assert calls == [("load", str(path)), ("list", "com.ethan.recovery")]


def test_server_install_registers_both_without_real_launchctl_or_home(monkeypatch, tmp_path):
    monkeypatch.setattr(server.sys, "platform", "darwin")
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path))
    monkeypatch.setenv("ETHAN_DATA_DIR", str(tmp_path / "isolated"))
    path = tmp_path / "agents" / "com.ethan.agent.plist"
    monkeypatch.setattr(server, "PLIST_PATH", path)
    monkeypatch.setattr(server, "_ethan_exe", lambda: tmp_path / "ethan")
    monkeypatch.setattr(server, "restart_preflight", lambda *a, **k: True)
    monkeypatch.setattr(server, "_stop_leftover_instances", lambda *a: None)
    monkeypatch.setattr(server, "_wait_for_health", lambda *a: True)
    monkeypatch.setattr(server, "_service_port", lambda: 8919)
    monkeypatch.setattr(server, "_install_cua_driver", lambda *a: None)
    monkeypatch.setattr("ethan.core.config.get_config", lambda: SimpleNamespace(server=SimpleNamespace(host="127.0.0.1", port=8919)))
    calls = []
    monkeypatch.setattr(server, "_launchctl", lambda *args: calls.append(args) or SimpleNamespace(returncode=0))
    server.install()
    assert ("load", str(path.with_name("com.ethan.recovery.plist"))) in calls
    assert plistlib.loads(path.read_bytes())["EnvironmentVariables"]["ETHAN_DATA_DIR"] == str(tmp_path / "isolated")
    calls.clear()
    monkeypatch.setattr(server, "_refresh_plist_if_stale", lambda *a: False)
    monkeypatch.setattr(server, "_wait_port_released", lambda *a: True)
    monkeypatch.setattr(server, "_launchd_service_port", lambda: 8919)
    assert server.restart_service(Console(file=io.StringIO()))
    assert calls == [("unload", str(path)), ("load", str(path))]
    assert path.with_name("com.ethan.recovery.plist").exists()
