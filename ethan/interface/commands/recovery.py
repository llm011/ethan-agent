"""Recovery CLI and independent launchd registration (never managed by restart)."""
from __future__ import annotations

import logging
import plistlib
import signal
import sys
import threading
from pathlib import Path
from typing import Optional

import typer

from ethan.core.recovery_worker import RecoveryWorker, default_data_dir, read_settings

app = typer.Typer(
    help="独立恢复器；macOS 由 server install 托管，Linux/Windows 请用外部 supervisor 启动 recovery run。",
    no_args_is_help=True,
)
LABEL = "com.ethan.recovery"


def _loader(data_dir: Optional[Path], config: Optional[Path], url: Optional[str], profile: Optional[str]):
    path = config or (data_dir or default_data_dir()) / "config.yaml"
    return lambda: read_settings(path, url, profile)


@app.command("run")
def run(
    data_dir: Optional[Path] = typer.Option(None, "--data-dir", help="隔离的数据目录（默认 ETHAN_DATA_DIR）"),
    config: Optional[Path] = typer.Option(None, "--config", help="只读配置文件"),
    url: Optional[str] = typer.Option(None, "--url", help="本地 HTTP 或远程 HTTPS 地址，不含凭据"),
    profile: Optional[str] = typer.Option(None, "--profile", help="仅恢复此用户；空字符串表示 default"),
    poll_interval: float = typer.Option(5.0, "--poll-interval", min=0.1),
) -> None:
    """前台运行，等待 API 重启；不重启 server、不自动授权。"""
    logging.basicConfig(level=logging.WARNING)
    stop = threading.Event()
    worker = RecoveryWorker(_loader(data_dir, config, url, profile), stop_event=stop,
                            poll_interval=poll_interval)
    previous = {}
    for sig in (signal.SIGINT, signal.SIGTERM):
        previous[sig] = signal.signal(sig, lambda *_: stop.set())
    try:
        worker.run()
    finally:
        for sig, handler in previous.items():
            signal.signal(sig, handler)


@app.command("install")
def install(
    data_dir: Optional[Path] = typer.Option(None, "--data-dir"),
    config: Optional[Path] = typer.Option(None, "--config"),
    url: Optional[str] = typer.Option(None, "--url"),
    profile: Optional[str] = typer.Option(None, "--profile"),
    plist_dir: Optional[Path] = typer.Option(None, "--plist-dir", help="launchd plist 目录"),
) -> None:
    """只安装独立恢复器；不会安装、停止或重启主 serve。"""
    from rich.console import Console

    from ethan.interface.commands.server import _ethan_exe, _launchctl

    if sys.platform != "darwin":
        typer.echo("Linux/Windows 请用外部 supervisor 启动 ethan recovery run；未注册托管服务。", err=True)
        raise typer.Exit(1)
    data = (data_dir or default_data_dir()).expanduser().resolve()
    cfg = config.expanduser().resolve() if config else data / "config.yaml"
    try:
        settings = read_settings(cfg, url, profile)
    except Exception:
        typer.echo("恢复器配置不可用；未修改 launchd。", err=True)
        raise typer.Exit(1)
    directory = plist_dir or Path.home() / "Library" / "LaunchAgents"
    if not install_service(Console(), exe=_ethan_exe(), plist_path=directory / f"{LABEL}.plist",
                           data_dir=data, config=cfg, url=settings.url, profile=profile,
                           launchctl=_launchctl):
        raise typer.Exit(1)


@app.command("status")
def status(
    data_dir: Optional[Path] = typer.Option(None, "--data-dir"),
    config: Optional[Path] = typer.Option(None, "--config"),
    url: Optional[str] = typer.Option(None, "--url"),
    profile: Optional[str] = typer.Option(None, "--profile"),
) -> None:
    """只读本用户队列统计（不输出 token、错误正文或消息内容）。"""
    if sys.platform == "darwin":
        from ethan.interface.commands.server import _launchctl

        result = _launchctl("list", LABEL)
        typer.echo("launchd: 已注册" if result.returncode == 0 else "launchd: 未注册")
    else:
        typer.echo("托管状态由外部 supervisor 管理。")
    worker = RecoveryWorker(_loader(data_dir, config, url, profile))
    try:
        settings = worker.settings_loader()
        for credential in settings.credentials:
            counts: dict[str, int] = {}
            for item in worker.list_runs(settings, credential):
                state = item.get("status", "unknown")
                # Never print arbitrary backend strings/errors.
                if state not in {"waiting", "recovering", "completed", "needs_confirmation", "cancelled", "failed"}:
                    state = "unknown"
                counts[state] = counts.get(state, 0) + 1
            typer.echo(f"{credential.user_id or 'default'}: {counts}")
    except Exception:
        typer.echo("恢复队列不可用；请检查配置或服务状态。", err=True)
        raise typer.Exit(1)


def render_plist(exe: Path, data_dir: Path, config: Path | None = None,
                 url: str | None = None, profile: str | None = None) -> str:
    """Secrets stay in config, not plist environment or ProgramArguments."""
    body = {
        "Label": LABEL,
        "ProgramArguments": [str(exe), "recovery", "run", "--data-dir", str(data_dir),
                             "--config", str(config or data_dir / "config.yaml")],
        "RunAtLoad": True,
        "KeepAlive": True,
        "ThrottleInterval": 30,
        "StandardOutPath": str(data_dir / "logs" / "recovery.out.log"),
        "StandardErrorPath": str(data_dir / "logs" / "recovery.err.log"),
        "EnvironmentVariables": {
            "PATH": f"{exe.parent}:/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin",
            "ETHAN_DATA_DIR": str(data_dir),
        },
    }
    if url is not None:
        body["ProgramArguments"].extend(["--url", url])
    if profile is not None:
        body["ProgramArguments"].extend(["--profile", profile])
    return plistlib.dumps(body, sort_keys=False).decode()


def install_service(console, *, exe: Path, plist_path: Path, data_dir: Path, launchctl,
                    config: Path | None = None, url: str | None = None,
                    profile: str | None = None) -> bool:
    """Idempotent independent registration; server restart must not call unload here."""
    (data_dir / "logs").mkdir(parents=True, exist_ok=True)
    plist_path.parent.mkdir(parents=True, exist_ok=True)
    desired = render_plist(exe, data_dir, config, url, profile)
    if plist_path.exists() and plist_path.read_text() == desired:
        result = launchctl("list", LABEL)
        if result.returncode == 0:
            return True
    else:
        if plist_path.exists():
            launchctl("unload", str(plist_path))
        plist_path.write_text(desired)
    result = launchctl("load", str(plist_path))
    if result.returncode != 0:
        console.print("[red]独立恢复器 launchd 注册失败；可运行 ethan recovery run。[/red]")
        return False
    console.print("[green]✓ 独立恢复器已注册（com.ethan.recovery），server restart 不会停止它。[/green]")
    return True
