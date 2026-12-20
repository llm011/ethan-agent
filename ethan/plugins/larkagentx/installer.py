"""LarkAgentX 上游的私有隔离安装器。

固定 commit、克隆到临时 staging、校验 git HEAD、在私有 venv 安装依赖，
全部成功后才原子替换 source/.venv；失败保留旧安装并清理 staging。
home/（账号数据）永远独立保存，不随升级替换。
"""
from __future__ import annotations

import json
import os
import re
import secrets
import shutil
import subprocess
import sys
import threading
from pathlib import Path
from typing import Any, Callable

from . import constants
from .constants import (
    UPSTREAM_PIN as _PIN,
)
from .constants import (
    UPSTREAM_REPO as _REPO,
)
from .constants import (
    install_root,
    python_bin,
    sanitize_error,
    source_dir,
    venv_dir,
)

UPSTREAM_REPO = _REPO
UPSTREAM_PIN = _PIN
MARKER_NAME = "installed.json"
ENTRY_VERSION = 2

_LOCK = threading.Lock()

_ENV_KEEP = (
    "PATH", "HOME", "TMPDIR", "TEMP", "TMP", "LANG", "LC_ALL", "LC_CTYPE",
    "SYSTEMROOT", "COMSPEC", "WINDIR", "SSL_CERT_FILE", "SSL_CERT_DIR",
    "HTTP_PROXY", "HTTPS_PROXY", "NO_PROXY", "ALL_PROXY",
    "http_proxy", "https_proxy", "no_proxy", "all_proxy",
)


class InstallError(RuntimeError):
    """安装/校验失败（信息可安全展示给前端）。"""


def _emit(on_log: Callable[[str], None] | None, line: str) -> None:
    if on_log is None:
        return
    try:
        on_log(line)
    except Exception:  # noqa: BLE001 — 日志展示失败不能影响安装
        pass


def _clean_env(extra: dict[str, str] | None = None) -> dict[str, str]:
    env = {k: os.environ[k] for k in _ENV_KEEP if k in os.environ}
    env.update(
        {
            "GIT_TERMINAL_PROMPT": "0",
            "PYTHONNOUSERSITE": "1",
            "PIP_DISABLE_PIP_VERSION_CHECK": "1",
            "PIP_NO_INPUT": "1",
            "PIP_PROGRESS_BAR": "off",
            "PYTHONIOENCODING": "utf-8",
        }
    )
    if extra:
        env.update(extra)
    return env


def _run(
    args: list[str],
    *,
    cwd: Path | None = None,
    env: dict[str, str] | None = None,
    timeout: int = 600,
) -> subprocess.CompletedProcess:
    try:
        return subprocess.run(
            args,
            cwd=str(cwd) if cwd else None,
            env=env if env is not None else _clean_env(),
            capture_output=True,
            text=True,
            timeout=timeout,
            shell=False,
        )
    except subprocess.TimeoutExpired as exc:
        raise InstallError(f"命令执行超时: {Path(args[0]).name}") from exc
    except OSError as exc:
        raise InstallError(f"无法执行命令 {Path(args[0]).name}: {sanitize_error(str(exc), 120)}") from exc


def _run_checked(
    args: list[str],
    *,
    cwd: Path | None = None,
    env: dict[str, str] | None = None,
    timeout: int = 600,
    runner: Callable[..., Any] | None = None,
) -> Any:
    result = (runner or _run)(args, cwd=cwd, env=env if env is not None else _clean_env(), timeout=timeout)
    rc = getattr(result, "returncode", 1)
    if rc != 0:
        stderr = sanitize_error(getattr(result, "stderr", "") or getattr(result, "stdout", "") or "", 300)
        raise InstallError(f"命令失败({Path(args[0]).name}): {stderr or '未知错误'}")
    return result


def _marker_path() -> Path:
    return install_root() / MARKER_NAME


def read_marker() -> dict[str, Any]:
    try:
        data = json.loads(_marker_path().read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _entry_file_present(python_path: Path, src: Path) -> bool:
    if not python_path.is_file():
        return False
    if not (src / "larkx" / "__init__.py").is_file():
        return False
    if not (src / "larkx" / "ethan_entry.py").is_file():
        return False
    # 安装后 entry 可能被 pip 装进 venv，也要存在
    try:
        site = python_path.parent.parent / "lib"
        if site.is_dir():
            return True
    except OSError:
        return False
    return True


def is_installed() -> bool:
    """仅检查本地安装产物与 pin 标记，不执行子进程、不读凭证。"""
    marker = read_marker()
    if marker.get("pin") != UPSTREAM_PIN:
        return False
    if int(marker.get("entry_version") or 0) < ENTRY_VERSION:
        return False
    return _entry_file_present(python_bin(), source_dir())


def _verify_git_head(src: Path, runner: Callable[..., Any] | None = None) -> str:
    result = _run_checked(
        ["git", "-C", str(src), "rev-parse", "HEAD"],
        runner=runner,
        timeout=60,
    )
    return (getattr(result, "stdout", "") or "").strip()


def _default_fetch(src: Path) -> str:
    src.mkdir(parents=True, exist_ok=True)
    _run_checked(["git", "init", "-q"], cwd=src, timeout=60)
    _run_checked(["git", "remote", "add", "origin", UPSTREAM_REPO], cwd=src, timeout=60)
    _run_checked(["git", "fetch", "--depth", "1", "origin", UPSTREAM_PIN], cwd=src, timeout=600)
    _run_checked(["git", "checkout", "-q", "FETCH_HEAD"], cwd=src, timeout=120)
    return _verify_git_head(src)


def _copy_entry(src: Path, *, on_log: Callable[[str], None] | None = None) -> None:
    _emit(on_log, f"复制桥接入口到 {src / 'larkx' / 'ethan_entry.py'}")
    entry = Path(__file__).with_name("upstream_entry.py")
    if not entry.is_file():
        raise InstallError("缺少桥接入口文件 upstream_entry.py")
    target = src / "larkx" / "ethan_entry.py"
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(entry, target)
    try:
        os.chmod(target, 0o644)
    except OSError:
        pass


def _venv_python_in(venv: Path) -> Path:
    if os.name == "nt":
        return venv / "Scripts" / "python.exe"
    return venv / "bin" / "python"


def _install_into_venv(
    venv: Path,
    src: Path,
    *,
    python_executable: str,
    runner: Callable[..., Any] | None = None,
    timeout: int = 900,
    on_log: Callable[[str], None] | None = None,
) -> None:
    _emit(on_log, f"创建私有虚拟环境: {venv}")
    _run_checked(
        [python_executable, "-m", "venv", str(venv)],
        env=_clean_env(),
        timeout=180,
        runner=runner,
    )
    vpy = _venv_python_in(venv)
    _emit(on_log, "安装上游依赖（pip install，可能需要几分钟）…")
    _run_checked(
        [
            str(vpy), "-m", "pip", "install", "--disable-pip-version-check",
            "--no-input", "--progress-bar", "off", str(src),
        ],
        env=_clean_env(),
        timeout=timeout,
        runner=runner,
    )
    _emit(on_log, "校验上游模块可导入")
    check_env = _clean_env(
        {
            "LARKX_NO_DOTENV": "1",
            "LARKX_HOME": str(src.parent / "import-home"),
        }
    )
    result = _run_checked(
        [str(vpy), "-c", "import larkx, larkx.ethan_entry"],
        env=check_env,
        timeout=120,
        runner=runner,
    )
    if not vpy.is_file():
        raise InstallError("私有 venv 未生成 Python 可执行文件")
    out = getattr(result, "stdout", "") or ""
    if "Traceback" in out:
        raise InstallError("上游模块导入校验失败")


def _write_marker(pin: str, git_head: str, *, on_log: Callable[[str], None] | None = None) -> None:
    _emit(on_log, "写入安装标记")
    tmp = _marker_path().with_name(f".{MARKER_NAME}.{os.getpid()}.tmp")
    payload = {
        "pin": pin,
        "git_head": git_head,
        "version": constants.UPSTREAM_VERSION,
        "entry_version": ENTRY_VERSION,
    }
    fd = os.open(str(tmp), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        json.dump(payload, fh, ensure_ascii=False, indent=2)
    os.replace(tmp, _marker_path())


def _atomic_swap(staging: Path) -> None:
    root = install_root()
    root.mkdir(parents=True, exist_ok=True)
    suffix = secrets.token_hex(4)
    new_src = staging / "source"
    new_venv = staging / ".venv"
    old_src = root / f"source.old-{suffix}"
    old_venv = root / f".venv.old-{suffix}"
    moved_old: list[tuple[Path, Path]] = []
    installed_new: list[Path] = []
    try:
        if source_dir().exists():
            os.replace(source_dir(), old_src)
            moved_old.append((old_src, source_dir()))
        if venv_dir().exists():
            os.replace(venv_dir(), old_venv)
            moved_old.append((old_venv, venv_dir()))
        os.replace(new_src, source_dir())
        installed_new.append(source_dir())
        os.replace(new_venv, venv_dir())
        installed_new.append(venv_dir())
    except Exception:
        # 回滚：先撤掉已放入的新目录，再把旧目录放回去
        for path in reversed(installed_new):
            if path.exists():
                shutil.rmtree(path, ignore_errors=True)
        for old, target in reversed(moved_old):
            if old.exists():
                try:
                    os.replace(old, target)
                except OSError:
                    pass
        raise InstallError("安装替换失败，已保留原安装")
    for old, _ in moved_old:
        shutil.rmtree(old, ignore_errors=True)


def install(
    *,
    force: bool = False,
    python_executable: str | None = None,
    fetch_fn: Callable[[Path], str] | None = None,
    runner: Callable[..., Any] | None = None,
    timeout: int = 900,
    on_log: Callable[[str], None] | None = None,
) -> dict[str, Any]:
    """真实安装/更新上游到私有目录；返回 {installed, changed, version, pin}。"""
    with _LOCK:
        root = install_root()
        root.mkdir(parents=True, exist_ok=True)
        try:
            os.chmod(root, 0o700)
        except OSError:
            pass
        if is_installed() and not force:
            _emit(on_log, "LarkAgentX 已安装，跳过")
            return {
                "installed": True,
                "changed": False,
                "version": constants.UPSTREAM_VERSION,
                "pin": UPSTREAM_PIN,
            }
        staging = root / f"staging-{secrets.token_hex(6)}"
        src_stage = staging / "source"
        venv_stage = staging / ".venv"
        try:
            _emit(on_log, f"获取上游固定版本 {UPSTREAM_PIN[:12]}")
            head = (fetch_fn or _default_fetch)(src_stage)
            if not head:
                raise InstallError("无法获取上游提交信息")
            _emit(on_log, f"校验上游提交: {str(head)[:12]}")
            if head != UPSTREAM_PIN:
                raise InstallError(f"上游提交 {head[:12]} 与固定版本 {UPSTREAM_PIN[:12]} 不一致")
            if not (src_stage / "larkx").is_dir():
                raise InstallError("上游源码结构不符合预期")
            _copy_entry(src_stage, on_log=on_log)
            _install_into_venv(
                venv_stage,
                src_stage,
                python_executable=python_executable or sys.executable,
                runner=runner,
                timeout=timeout,
                on_log=on_log,
            )
            if not _venv_python_in(venv_stage).is_file():
                raise InstallError("私有 venv 缺少 Python 可执行文件")
            _emit(on_log, "替换为新的安装目录")
            _atomic_swap(staging)
            _write_marker(UPSTREAM_PIN, head, on_log=on_log)
            shutil.rmtree(staging, ignore_errors=True)
            _emit(on_log, "LarkAgentX 安装完成")
            return {
                "installed": True,
                "changed": True,
                "version": constants.UPSTREAM_VERSION,
                "pin": UPSTREAM_PIN,
            }
        except InstallError as exc:
            _emit(on_log, f"安装失败: {sanitize_error(str(exc), 200)}")
            shutil.rmtree(staging, ignore_errors=True)
            raise
        except Exception as exc:
            _emit(on_log, f"安装失败: {sanitize_error(str(exc), 200)}")
            shutil.rmtree(staging, ignore_errors=True)
            raise InstallError(f"安装失败: {sanitize_error(str(exc), 200)}") from exc


def verify_installed() -> bool:
    """安装状态 + git HEAD 校验（安装/更新后调用；比 is_installed 严格）。"""
    if not is_installed():
        return False
    try:
        head = _verify_git_head(source_dir())
    except InstallError:
        return False
    return head == UPSTREAM_PIN


def source_version() -> str:
    try:
        text = (source_dir() / "larkx" / "__init__.py").read_text(encoding="utf-8")
        match = re.search(r'__version__\s*=\s*["\']([^"\']+)["\']', text)
        return match.group(1) if match else constants.UPSTREAM_VERSION
    except Exception:
        return constants.UPSTREAM_VERSION
