"""LarkAgentX 私有子进程的启动、健康检查、停止与 loopback HTTP 代理。"""
from __future__ import annotations

import asyncio
import os
import secrets
import signal
import socket
import time
from pathlib import Path
from typing import Any

import httpx

from ethan.core import install_status

from . import constants
from .constants import (
    logs_dir,
    python_bin,
    read_state,
    sanitize_error,
    source_dir,
    update_state,
)


class RuntimeError_(RuntimeError):
    """运行/上游调用错误（detail 可直接给前端）。"""

    def __init__(self, status_code: int, detail: str):
        super().__init__(detail)
        self.status_code = status_code
        self.detail = detail


class UpstreamError(RuntimeError_):
    pass


def _install_log(line: str) -> None:
    install_status.log("larkagentx", line)


def _pid_alive(pid: int) -> bool:
    if not isinstance(pid, int) or pid <= 1:
        return False
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False


def _choose_port(preferred: int) -> int:
    for candidate in (preferred, 0):
        if candidate == 0:
            with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
                sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
                sock.bind(("127.0.0.1", 0))
                return int(sock.getsockname()[1])
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            try:
                sock.bind(("127.0.0.1", candidate))
                return int(candidate)
            except OSError:
                continue
    raise RuntimeError_("500", "无法分配本地回环端口")


def _parent_base_url() -> str:
    host, port = "127.0.0.1", 8900
    try:
        from ethan.interface import api as api_mod

        bind = getattr(api_mod, "_SERVER_BIND", ("0.0.0.0", 8900))
        host = "127.0.0.1" if bind[0] in ("0.0.0.0", "::", "") else bind[0]
        port = int(bind[1])
    except Exception:
        pass
    return f"http://{host}:{port}"


def build_child_env(
    *,
    port: int,
    web_token: str,
    bridge_token: str,
    parent_url: str,
    autostart: bool = True,
) -> dict[str, str]:
    """最小白名单环境：不带入宿主 API key / ETHAN_* / 旧 LARKX_*。"""
    keep = (
        "PATH", "TMPDIR", "TEMP", "TMP", "LANG", "LC_ALL", "LC_CTYPE",
        "SYSTEMROOT", "COMSPEC", "WINDIR", "SSL_CERT_FILE", "SSL_CERT_DIR",
        "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy",
    )
    env = {k: os.environ[k] for k in keep if k in os.environ}
    env.update(
        {
            "LARKX_HOME": str(constants.home_dir()),
            "LARKX_NO_DOTENV": "1",
            "LARKX_WEB_TOKEN": web_token,
            "LARKX_WEB_PORT": str(port),
            "LARKX_ETHAN_URL": parent_url.rstrip("/"),
            "LARKX_ETHAN_BRIDGE_TOKEN": bridge_token,
            "LARKX_ETHAN_AUTOSTART": "1" if autostart else "0",
            "PYTHONNOUSERSITE": "1",
            "PYTHONIOENCODING": "utf-8",
            "NO_PROXY": "127.0.0.1,localhost,::1",
            "no_proxy": "127.0.0.1,localhost,::1",
        }
    )
    return env


async def _health(port: int, web_token: str, timeout: float = 2.0) -> bool:
    try:
        async with httpx.AsyncClient(trust_env=False, timeout=timeout) as client:
            resp = await client.get(
                f"http://127.0.0.1:{port}/api/meta",
                headers={"Authorization": f"Bearer {web_token}"},
            )
            return resp.status_code == 200
    except Exception:
        return False


def _tail_log(path: Path, max_chars: int = 600) -> str:
    try:
        data = path.read_bytes()[-4096:].decode("utf-8", errors="replace")
        return sanitize_error(data[-max_chars:], max_chars)
    except Exception:
        return ""


async def start_runtime(
    *,
    preferred_port: int = 8765,
    autostart: bool = True,
    wait_seconds: float = 25.0,
) -> dict[str, Any]:
    """启动私有 LarkAgentX 子进程；仅在健康检查通过后写运行状态。"""
    if not python_bin().is_file() or not (source_dir() / "larkx" / "ethan_entry.py").is_file():
        raise RuntimeError_("409", "LarkAgentX 尚未安装")
    _install_log("检查 LarkAgentX 运行状态")
    existing = read_state().get("runtime") or {}
    if existing.get("pid") and _pid_alive(int(existing["pid"])):
        port, token = int(existing.get("port") or 0), str(existing.get("web_token") or "")
        if port and token and await _health(port, token, timeout=1.5):
            _install_log(f"复用已运行的 LarkAgentX 服务（端口 {port}）")
            return {"running": True, "reused": True}
    await stop_runtime(quiet=True)
    port = _choose_port(preferred_port)
    _install_log(f"分配本地端口 {port}")
    web_token = secrets.token_urlsafe(32)
    bridge_token = secrets.token_urlsafe(32)
    parent_url = _parent_base_url()
    logs_dir().mkdir(parents=True, exist_ok=True)
    logic = logs_dir() / "runtime.log"
    fd = os.open(str(logic), os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
    env = build_child_env(
        port=port,
        web_token=web_token,
        bridge_token=bridge_token,
        parent_url=parent_url,
        autostart=autostart,
    )
    try:
        try:
            _install_log("启动 LarkAgentX 子进程")
            proc = await asyncio.create_subprocess_exec(
                str(python_bin()),
                "-m",
                "larkx.ethan_entry",
                cwd=str(source_dir()),
                env=env,
                stdin=asyncio.subprocess.DEVNULL,
                stdout=fd,
                stderr=fd,
                start_new_session=True,
            )
        finally:
            try:
                os.close(fd)
            except OSError:
                pass
    except OSError as exc:
        raise RuntimeError_("500", f"无法启动 LarkAgentX 服务: {sanitize_error(str(exc), 120)}") from exc
    started_at = time.time()
    runtime_state = {
        "pid": proc.pid,
        "port": port,
        "web_token": web_token,
        "bridge_token": bridge_token,
        "started_at": started_at,
        "healthy": False,
    }
    update_state(runtime=runtime_state)
    _install_log("等待 LarkAgentX 服务健康检查")
    deadline = time.time() + wait_seconds
    healthy = False
    while time.time() < deadline:
        if proc.returncode is not None:
            break
        if await _health(port, web_token, timeout=1.5):
            healthy = True
            break
        await asyncio.sleep(0.25)
    if not healthy:
        code = proc.returncode
        try:
            if os.name != "nt":
                os.killpg(proc.pid, signal.SIGTERM)
            else:
                proc.terminate()
            await asyncio.wait_for(proc.wait(), timeout=5)
        except Exception:
            try:
                if os.name != "nt":
                    os.killpg(proc.pid, signal.SIGKILL)
                else:
                    proc.kill()
            except Exception:
                pass
        update_state(runtime={})
        tail = _tail_log(logic)
        if tail:
            for line in tail.splitlines()[-8:]:
                _install_log(f"runtime: {line}")
        _install_log(f"LarkAgentX 服务启动失败（退出码 {code}）" if code is not None else "LarkAgentX 服务启动失败")
        detail = "LarkAgentX 服务启动失败"
        if code is not None:
            detail += f"（退出码 {code}）"
        raise RuntimeError_("500", sanitize_error(detail + (f": {tail}" if tail else ""), 400))
    update_state(runtime={**runtime_state, "healthy": True})
    _install_log(f"LarkAgentX 服务已就绪（端口 {port}）")
    return {"running": True, "reused": False}


def _terminate_pid(pid: int, timeout: float = 5.0) -> None:
    """只结束自己记录的进程组；不做模糊进程匹配。"""
    if not _pid_alive(pid) or pid == os.getpid():
        return
    try:
        if os.name != "nt":
            os.killpg(pid, signal.SIGTERM)
        else:
            os.kill(pid, signal.SIGTERM)
    except OSError:
        return
    deadline = time.time() + timeout
    while time.time() < deadline:
        if not _pid_alive(pid):
            return
        time.sleep(0.1)
    try:
        if os.name != "nt":
            os.killpg(pid, signal.SIGKILL)
        else:
            os.kill(pid, signal.SIGKILL)
    except OSError:
        pass


async def stop_runtime(*, quiet: bool = False) -> None:
    state = read_state()
    runtime = state.get("runtime") or {}
    pid = runtime.get("pid")
    if pid:
        try:
            if os.name != "nt":
                await asyncio.to_thread(_terminate_pid, int(pid))
            else:
                await asyncio.to_thread(_terminate_pid, int(pid))
        except Exception:
            if not quiet:
                raise
    if state.get("runtime"):
        update_state(runtime={})


async def runtime_status(port_hint: int | None = None) -> dict[str, Any]:
    runtime = read_state().get("runtime") or {}
    pid = runtime.get("pid")
    if not pid or not _pid_alive(int(pid)):
        return {"state": "stopped", "healthy": False, "started_at": runtime.get("started_at")}
    port, token = int(runtime.get("port") or 0), str(runtime.get("web_token") or "")
    healthy = bool(port and token and await _health(port, token, timeout=1.5))
    return {
        "state": "running" if healthy else "unhealthy",
        "healthy": healthy,
        "started_at": runtime.get("started_at"),
    }


async def upstream_call(
    method: str,
    path: str,
    *,
    json_body: dict[str, Any] | None = None,
    timeout: float = 15.0,
) -> Any:
    runtime = read_state().get("runtime") or {}
    port, token = int(runtime.get("port") or 0), str(runtime.get("web_token") or "")
    if not port or not token:
        raise UpstreamError("409", "LarkAgentX 服务未运行")
    url = f"http://127.0.0.1:{port}/api{path if path.startswith('/') else '/' + path}"
    try:
        async with httpx.AsyncClient(trust_env=False, timeout=timeout) as client:
            resp = await client.request(
                method,
                url,
                json=json_body,
                headers={"Authorization": f"Bearer {token}"},
            )
    except httpx.HTTPError as exc:
        raise UpstreamError("502", "无法连接 LarkAgentX 服务") from exc
    if resp.status_code >= 400:
        detail = ""
        try:
            payload = resp.json()
            detail = payload.get("detail") if isinstance(payload, dict) else ""
        except Exception:
            detail = ""
        detail = sanitize_error(str(detail or ""), 300)
        if resp.status_code in (400, 404, 409, 422):
            raise UpstreamError(str(resp.status_code), detail or "LarkAgentX 请求失败")
        raise UpstreamError("502", detail or "LarkAgentX 服务返回错误")
    try:
        return resp.json()
    except Exception as exc:
        raise UpstreamError("502", "LarkAgentX 响应格式错误") from exc
