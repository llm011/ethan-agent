"""Independent HTTP recovery consumer; durable state belongs to the server.

Run under launchd on macOS, or an external supervisor on Linux/Windows.
No database writes, server restarts, automatic consent, or local replay state.
"""
from __future__ import annotations

import json
import logging
import os
import random
import threading
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import quote, urlsplit

import yaml

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class Credential:
    user_id: str
    token: str = field(repr=False)


@dataclass(frozen=True)
class WorkerSettings:
    url: str
    credentials: tuple[Credential, ...]


def default_data_dir() -> Path:
    return Path(os.environ.get("ETHAN_DATA_DIR") or Path.home() / ".ethan").expanduser()


def read_settings(config_file: Path, url: str | None = None, profile: str | None = None) -> WorkerSettings:
    """Read config without bootstrap/save; never fall back to another user's token."""
    from ethan.core.users import UserConfig, UserStore

    raw = yaml.safe_load(config_file.read_text()) or {}
    users = [UserConfig.model_validate(user) for user in raw.get("users", [])]
    store = UserStore(users)
    default_token = (raw.get("network") or {}).get("auth_token", "")
    store.set_default_tokens(web_token=default_token)
    candidates = [Credential("", default_token)] + [Credential(u.id, u.web_token) for u in users]
    # Reject ambiguous tokens, including a named profile reusing the default token.
    scopes: dict[str, set[str]] = {}
    for credential in candidates:
        if credential.token:
            scopes.setdefault(credential.token, set()).add(credential.user_id)
    credentials = tuple(
        c for c in candidates
        if c.token and len(scopes[c.token]) == 1
        and store.resolve_web_token(c.token) == c.user_id
        and (profile is None or profile == c.user_id)
    )
    if not credentials:
        raise ValueError("No unambiguous web credential for the selected profile")
    server = raw.get("server") or {}
    host = os.environ.get("ETHAN_SERVER_HOST") or server.get("host", "127.0.0.1")
    if host in {"0.0.0.0", "::"}:
        host = "127.0.0.1"
    if ":" in host and not host.startswith("["):
        host = f"[{host}]"
    port = os.environ.get("ETHAN_SERVER_PORT") or server.get("port", 8900)
    base = (url or f"http://{host}:{port}").rstrip("/")
    parsed = urlsplit(base)
    if parsed.scheme not in {"http", "https"} or not parsed.hostname or parsed.username or parsed.password or parsed.query or parsed.fragment:
        raise ValueError("Recovery URL must be HTTP(S) without credentials, query or fragment")
    if parsed.scheme == "http" and parsed.hostname not in {"localhost", "127.0.0.1", "::1"}:
        raise ValueError("Remote recovery requires HTTPS")
    return WorkerSettings(base, credentials)


class RecoveryHTTP:
    """Small injectable HTTP boundary. Redirects must not leak Authorization."""

    def __init__(self, timeout: float = 15.0):
        class NoRedirect(urllib.request.HTTPRedirectHandler):
            def redirect_request(self, req, fp, code, msg, headers, newurl):
                return None

        self.opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect())
        self.timeout = timeout

    def request(self, method: str, url: str, credential: Credential | None = None):
        headers = {"Accept": "application/json, text/event-stream"}
        if credential:
            headers["Authorization"] = f"Bearer {credential.token}"
        data = b"{}" if method == "POST" else None
        if data is not None:
            headers["Content-Type"] = "application/json"
        request = urllib.request.Request(url, data=data, headers=headers, method=method)
        with self.opener.open(request, timeout=self.timeout) as response:
            if "text/event-stream" in response.headers.get("Content-Type", ""):
                # Drain the stream without printing model output or credentials.
                for _line in response:
                    pass
                return {}
            body = response.read()
            return json.loads(body) if body else {}


def ready_to_resume(run: dict, now: float | None = None) -> bool:
    # Backend retries remain failed until due; all other states are excluded.
    message_id = run.get("message_id")
    if run.get("status") not in {"waiting", "failed"}:
        return False
    if isinstance(message_id, bool) or not isinstance(message_id, (str, int)) or message_id == "":
        return False
    due = run.get("next_retry_at")
    if due is None:
        return run.get("status") == "waiting"
    try:
        if isinstance(due, (float, int)):
            timestamp = float(due)
        else:
            timestamp = datetime.fromisoformat(str(due).replace("Z", "+00:00"))
            if timestamp.tzinfo is None:
                timestamp = timestamp.replace(tzinfo=timezone.utc)
            timestamp = timestamp.timestamp()
        return timestamp <= (time.time() if now is None else now)
    except (ValueError, TypeError, OverflowError):
        return False


class RecoveryWorker:
    def __init__(self, settings_loader, *, http=None, poll_interval: float = 5.0,
                 max_backoff: float = 60.0, stop_event=None, jitter=None):
        self.settings_loader = settings_loader
        self.http = http or RecoveryHTTP()
        self.poll_interval = max(0.1, poll_interval)
        self.max_backoff = max(self.poll_interval, max_backoff)
        self.stop_event = stop_event or threading.Event()
        self.jitter = jitter or random.uniform

    def list_runs(self, settings: WorkerSettings, credential: Credential) -> list[dict]:
        result = self.http.request("GET", f"{settings.url}/api/runs/recovery", credential)
        runs = result.get("runs")
        if not isinstance(runs, list) or any(not isinstance(run, dict) for run in runs):
            raise ValueError("Invalid recovery response")
        return runs

    def tick(self) -> bool:
        """One health/list/claim cycle. False triggers bounded backoff, not replay."""
        try:
            settings = self.settings_loader()  # Pick up config/token changes after restart.
            self.http.request("GET", f"{settings.url}/api/health")
        except Exception:
            log.warning("Recovery waiting for configuration or server health")
            return False
        healthy = True
        for credential in settings.credentials:
            if self.stop_event.is_set():
                break
            try:
                runs = self.list_runs(settings, credential)
                for run in runs:
                    if self.stop_event.is_set():
                        break
                    if not ready_to_resume(run):
                        continue
                    # A lost POST response is ambiguous. Always re-read backend state
                    # before each POST (also across cycles/process restarts).
                    current = self.list_runs(settings, credential)
                    if not any(r.get("message_id") == run["message_id"] and ready_to_resume(r) for r in current):
                        continue
                    message_id = quote(str(run["message_id"]), safe="")
                    self.http.request("POST", f"{settings.url}/api/runs/recovery/{message_id}/resume", credential)
            except Exception:
                # Do not log exception bodies/URLs, which may carry secrets.
                log.warning("Recovery request unavailable; will reconcile before retry")
                healthy = False
        return healthy

    def run(self) -> None:
        failures = 0
        while not self.stop_event.is_set():
            failures = 0 if self.tick() else min(failures + 1, 20)
            ceiling = min(self.max_backoff, self.poll_interval * (2 ** failures))
            delay = self.jitter(ceiling / 2, ceiling) if failures else self.poll_interval
            self.stop_event.wait(delay)
