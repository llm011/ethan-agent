"""update 命令：自动更新 ethan-agent 到最新版本。

命令：
  ethan update                  更新到最新稳定版（最新 tag）
  ethan update --channel dev    更新到 main 最新 commit
  ethan update --to v0.2.0      更新到指定版本/tag/commit
  ethan update --check          只检查是否有更新，不执行
  ethan update --no-restart     更新后不自动重启 serve 进程
"""
import os
import subprocess
import sys
from pathlib import Path
from typing import Optional

import typer
from rich.console import Console

from ethan.interface.commands.restart_guard import restart_preflight

console = Console()
app = typer.Typer(help="更新 ethan-agent 到最新版本", invoke_without_command=True)

GITHUB_REMOTE = "https://github.com/llm011/ethan-agent.git"
GITEE_REMOTE  = "https://gitee.com/llm011/ethan-agent.git"
FETCH_TIMEOUT = 10  # seconds


def _repo_root() -> Optional[Path]:
    """返回 git 仓库根目录，若不是 git 安装方式则返回 None。"""
    # update.py 位于 ethan/interface/commands/，向上四级到仓库根
    candidate = Path(__file__).resolve().parent.parent.parent.parent
    if (candidate / ".git").exists():
        return candidate
    return None


def _run(cmd: list[str], cwd: Optional[Path] = None, timeout: int = 60) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, timeout=timeout)


def _current_ref(repo: Path) -> str:
    """返回当前 HEAD 的简短 commit hash。"""
    r = _run(["git", "rev-parse", "--short", "HEAD"], cwd=repo)
    return r.stdout.strip()


def _current_tag(repo: Path) -> Optional[str]:
    """返回当前 HEAD 对应的 tag（精确匹配），无则返回 None。"""
    r = _run(["git", "tag", "--points-at", "HEAD"], cwd=repo)
    tags = [t for t in r.stdout.strip().splitlines() if t]
    return tags[-1] if tags else None


def _latest_tag(repo: Path) -> Optional[str]:
    """返回远端最新 tag（按版本排序）。"""
    r = _run(["git", "tag", "--sort=-version:refname"], cwd=repo)
    tags = [t for t in r.stdout.strip().splitlines() if t]
    return tags[0] if tags else None


def _fetch(repo: Path) -> bool:
    """尝试 fetch，先 GitHub 后 Gitee fallback，返回是否成功。"""
    for remote_url in (GITHUB_REMOTE, GITEE_REMOTE):
        console.print(f"[dim]fetch {remote_url} ...[/dim]")
        try:
            r = _run(
                ["git", "fetch", "--tags", "--force", remote_url],
                cwd=repo,
                timeout=FETCH_TIMEOUT,
            )
            if r.returncode == 0:
                return True
            console.print(f"[dim]fetch 失败（returncode={r.returncode}），尝试下一个源...[/dim]")
        except subprocess.TimeoutExpired:
            console.print(f"[dim]fetch 超时（>{FETCH_TIMEOUT}s），尝试下一个源...[/dim]")
    return False


def _head_of_main(repo: Path) -> Optional[str]:
    """返回远端 origin/main 最新 commit hash。"""
    r = _run(["git", "rev-parse", "FETCH_HEAD"], cwd=repo)
    if r.returncode == 0:
        return r.stdout.strip()
    # fallback: ls-remote
    for remote_url in (GITHUB_REMOTE, GITEE_REMOTE):
        try:
            r = _run(
                ["git", "ls-remote", remote_url, "HEAD"],
                timeout=FETCH_TIMEOUT,
            )
            if r.returncode == 0 and r.stdout.strip():
                return r.stdout.strip().split()[0]
        except subprocess.TimeoutExpired:
            pass
    return None


def _checkout(repo: Path, target: str) -> bool:
    r = _run(["git", "checkout", target], cwd=repo)
    if r.returncode != 0:
        console.print(f"[red]checkout 失败：{r.stderr.strip()}[/red]")
        return False
    return True


def _sync_deps(repo: Path) -> bool:
    """重新同步依赖（优先 uv，fallback pip）。"""
    # 检测 uv 是否可用
    uv = _run(["which", "uv"])
    if uv.returncode == 0:
        r = _run(["uv", "sync", "--no-dev"], cwd=repo, timeout=120)
    else:
        r = _run([sys.executable, "-m", "pip", "install", "-e", "."], cwd=repo, timeout=120)
    if r.returncode != 0:
        console.print(f"[red]依赖同步失败：{r.stderr.strip()[-500:]}[/red]")
        return False
    return True


def _get_pypi_latest_version() -> Optional[str]:
    import json
    import urllib.request
    try:
        req = urllib.request.Request("https://pypi.org/pypi/ethan-agent/json")
        with urllib.request.urlopen(req, timeout=5) as res:
            data = json.loads(res.read().decode())
            return data["info"]["version"]
    except Exception:
        return None

def _pip_upgrade() -> bool:
    """PyPI 安装方式：pip install --upgrade ethan-agent。"""
    console.print("[dim]pip install --upgrade ethan-agent ...[/dim]")
    r = _run([sys.executable, "-m", "pip", "install", "--no-cache-dir", "--upgrade", "ethan-agent"], timeout=120)
    if r.returncode != 0:
        console.print(f"[red]pip upgrade 失败：{r.stderr.strip()[-500:]}[/red]")
        return False
    return True


def _find_serve_pid() -> Optional[int]:
    """找到正在运行的 ethan serve 进程 PID。

    用 pgrep 按命令行匹配 `ethan...serve`，并排除当前进程自身——`ethan serve restart`
    调用进程自己的命令行里也含 `ethan.interface.cli serve`，不排除会把自己算进去，
    误判「已在运行」进而 SIGTERM 自己。
    """
    try:
        me = str(os.getpid())
        r = _run(["pgrep", "-f", "ethan.*serve"])
        pids = [int(p) for p in r.stdout.strip().splitlines() if p.strip().isdigit() and p.strip() != me]
        return pids[0] if pids else None
    except Exception:
        return None


def _is_port_listening(port: int = 8900, host: str = "127.0.0.1", timeout: float = 0.5) -> bool:
    """探测端口是否已被监听（TCP connect 探测）。用于确认 serve 已真正起来。"""
    import socket
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def _wait_pid_gone(pid: int, timeout: float = 8.0) -> bool:
    """等 pid 进程退出，超时返回 False。macOS 上 os.kill(pid, 0) 对僵尸/已退出进程会抛
    ProcessLookupError，对仍在运行的进程返回 None。"""
    import time
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            os.kill(pid, 0)  # 信号 0 = 探活，不实际发信号
        except ProcessLookupError:
            return True  # 进程已不在
        except PermissionError:
            return True  # 不是我们的进程，没法管，当作已 gone
        time.sleep(0.2)
    return False


def _launchd_installed() -> bool:
    """plist 文件是否存在（= 装过 launchd 服务）。

    **不要**用它判断「该不该按 launchd 方式重启」——`ethan server stop` 走的是
    ``launchctl unload``，它不删 plist，所以用户明确停掉服务后这个函数仍然是
    True。拿它当判据会把用户停掉的服务又拉起来。要判断「launchd 是否在管着」，
    用 ``_launchd_registered()``。
    """
    try:
        from ethan.interface.commands import server as server_mod

        return server_mod._is_installed()
    except Exception:
        return False


def _launchd_registered() -> bool:
    """launchd 里当前是否登记着这个任务（unload 之后为 False）。

    `_launchd_state()` 的三种返回恰好对应三种真实状态：

    - ``None``      → launchd 里没登记（用户 stop 过 / 从没 install）；
    - ``(0, code)`` → 登记了但进程没在跑（崩溃重试中、或刚被拉起还没起来）；
    - ``(pid, _)``  → 正常运行。

    后两种才是「launchd 在管它」，也才是 ``_restart_serve`` 该接管重启的场景。
    第一种必须尊重用户的 stop 意图，跳过重启。

    判据取「登记状态」而不是「有没有 PID」：服务正在崩溃重试时 PID 列是 `-`，
    按 PID 判断会恰好在最容易撞端口的时刻退回裸 Popen。
    """
    try:
        from ethan.interface.commands import server as server_mod

        return server_mod._launchd_state() is not None
    except Exception:
        return False


def _restart_via_launchd(*, force: bool = False) -> bool:
    """交给 launchd 重启，返回是否就绪。

    这里是**唯一**允许重启 launchd 托管服务的入口。`update` 以前自己
    ``SIGTERM + Popen``，不知道 launchd 的存在，于是出现：

    - KeepAlive 把刚被 SIGTERM 的进程又拉起来，同时本函数也 Popen 了一个，
      两个抢同一端口，抢输的在 ``api.run_server`` 里拒绝启动（日志刷满
      「拒绝重复启动」，实测上千次）；
    - 本函数 Popen 出来的进程不带 ``ETHAN_NO_WATCHDOG=1``，会写 server.pid 并
      再拉起一个 watchdog，与 launchd 形成**双保姆**——这是「桌面端反复失联」
      和孤儿 watchdog 的根源。

    复用 ``server.restart_service`` 而不是在这里重写一遍，保证两条入口的行为
    不会再次分叉。
    """
    try:
        from ethan.interface.commands import server as server_mod

        if force:
            return server_mod.restart_service(console, force=True)
        return server_mod.restart_service(console)
    except Exception as e:
        console.print(f"[yellow]launchd 重启失败：{e}[/yellow]")
        return False


def _restart_serve(repo: Optional[Path], *, force: bool = False) -> bool | None:
    """重启 ethan serve 进程。

    流程：SIGTERM 旧进程 → 等其真正退出（最多 8s，超时 SIGKILL）→ 确认端口已释放 →
    Popen 拉新进程 → 轮询端口确认新进程已监听 → 据实回报成功/失败。

    不再「Popen 完就打印成功」——新进程可能因端口未释放、import 错误等起不来，
    那样会让用户以为重启成功实际没起来（lsof 看不到端口）。改成探测端口后才报成功。

    **launchd 托管时走另一条路**：绝不在本函数里 Popen。launchd 的 KeepAlive 才是
    这个服务的 supervisor，自己再拉一个必然抢端口 + 造双保姆（见
    ``_restart_via_launchd`` 的说明）。
    """
    import signal
    import time

    # 这里用 `_launchd_installed()`（plist 存在）而不是 `_launchd_registered()`：
    # 本函数是「显式要求重启」的入口（server restart / channel·wechat 改完配置
    # 后重启 / update 已在外层确认 launchd 在管），此时把服务拉起来正是调用方
    # 的意图。唯一需要尊重用户 stop 的是 `update` 的收尾自动重启——那一步已在
    # 调用处用 `_launchd_registered()` 把关，不会走到这里。
    if _launchd_installed():
        console.print("[dim]检测到 launchd 托管，交由 launchd 重启...[/dim]")
        restarted = _restart_via_launchd(force=True) if force else _restart_via_launchd()
        if restarted:
            return True
        console.print(
            "[yellow]⚠ launchd 重启未成功，请查看 "
            f"{Path.home() / '.ethan' / 'logs' / 'api.err.log'}[/yellow]"
        )
        return False

    # 非 launchd 的 update fallback 同样必须在发送信号/启动新进程前检查。
    if not restart_preflight(console, installed=False, force=force):
        return False
    pid = _find_serve_pid()
    if pid:
        console.print(f"[dim]发送 SIGTERM 到 ethan serve (pid={pid})...[/dim]")
        try:
            os.kill(pid, signal.SIGTERM)
        except ProcessLookupError:
            pass
        if not _wait_pid_gone(pid, timeout=8):
            console.print(f"[yellow]SIGTERM 超时，改发 SIGKILL (pid={pid})...[/yellow]")
            try:
                os.kill(pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            _wait_pid_gone(pid, timeout=2)

    # 端口探测跟随 config server.port（新进程也不带 --port，会读同一份 config）
    try:
        from ethan.core.config import get_config
        _port = get_config().server.port
    except Exception:
        _port = 8900

    # 等端口释放（旧进程退出后内核可能还短暂持有 TIME_WAIT，但 LISTEN 会立即消失）
    for _ in range(20):
        if not _is_port_listening(_port):
            break
        time.sleep(0.2)

    console.print("[dim]重启 ethan serve ...[/dim]")
    cwd = str(repo) if repo else None
    # 后台启动，不阻塞当前进程，同时丢弃输出防止污染终端
    subprocess.Popen(
        [sys.executable, "-m", "ethan.interface.cli", "serve"],
        cwd=cwd,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
    )

    # 轮询端口确认新进程真的起来了（uvicorn 启动 + lifespan init 需要一两秒）
    for _ in range(30):  # 最多等 ~15s
        if _is_port_listening(_port):
            console.print("[green]✓ ethan serve 已重启（后台运行）[/green]")
            return
        time.sleep(0.5)
    console.print(
        f"[red]⚠ ethan serve 已拉起但端口 {_port} 未就绪，可能启动失败。[/red]\n"
        "[dim]前台运行排查：ethan serve（看 stderr），或查 ~/.ethan/serve.log[/dim]"
    )


@app.callback(invoke_without_command=True)
def update(
    ctx: typer.Context,
    channel: Optional[str] = typer.Option(
        None, "--channel", "-c",
        help="更新渠道：stable（默认，最新 tag）或 dev（main HEAD）",
    ),
    to: Optional[str] = typer.Option(
        None, "--to",
        help="指定版本/tag/commit，如 v0.2.0",
    ),
    check: bool = typer.Option(
        False, "--check",
        help="只检查是否有更新，不执行",
    ),
    restart: bool = typer.Option(
        True, "--restart/--no-restart",
        help="更新完成后是否重启 serve 进程",
    ),
) -> None:
    """更新 ethan-agent 到最新版本。"""
    if ctx.invoked_subcommand is not None:
        return

    repo = _repo_root()
    current_ref = _current_ref(repo) if repo else None
    current_tag = _current_tag(repo) if repo else None

    if repo is None:
        import importlib.metadata
        try:
            current_display = importlib.metadata.version("ethan-agent")
        except Exception:
            current_display = "[pip install]"
    else:
        current_display = current_tag or current_ref

    console.print(f"当前版本：[cyan]{current_display}[/cyan]")

    # ── PyPI 安装方式 ────────────────────────────────────────────
    if repo is None:
        latest = _get_pypi_latest_version()
        if latest and current_display != "[pip install]" and latest == current_display and not to:
            console.print("[green]已是最新版本，无需更新。[/green]")
            return

        if latest and not to:
            console.print(f"可更新到：[cyan]{latest}[/cyan]")

        if check:
            console.print("[yellow]运行 `pip install --upgrade ethan-agent` 更新。[/yellow]")
            return
        if to:
            console.print(f"[dim]pip install ethan-agent=={to.lstrip('v')} ...[/dim]")
            ok = _run(
                [sys.executable, "-m", "pip", "install", f"ethan-agent=={to.lstrip('v')}"],
                timeout=120,
            ).returncode == 0
        else:
            ok = _pip_upgrade()
        if ok:
            # Re-check version to confirm
            try:
                new_display = importlib.metadata.version("ethan-agent")
            except Exception:
                new_display = "新版本"
            if new_display == current_display and not to:
                console.print("[green]已是最新版本。[/green]")
            else:
                console.print(f"[green]✓ 更新完成：{current_display} → {new_display}[/green]")
                from ethan.core.config import get_config
                token = get_config().network.auth_token
                console.print("[yellow]💡 更新已生效。运行 `ethan` 开始对话，或运行 `ethan web` 打开网页界面。[/yellow]")
                if token:
                    console.print(f"[dim]   (你的 Web 登录 Token 是: [cyan]{token}[/cyan])[/dim]")
            if restart:
                _restart_serve(None)
        else:
            raise typer.Exit(1)
        return

    # ── git clone 安装方式 ───────────────────────────────────────
    console.print(f"仓库路径：[dim]{repo}[/dim]")

    console.print("正在获取最新版本信息...")
    if not _fetch(repo):
        console.print("[red]无法连接远端，请检查网络。[/red]")
        raise typer.Exit(1)

    # 确定目标版本
    if to:
        target = to
    elif channel == "dev":
        target = "FETCH_HEAD"
    else:
        target = _latest_tag(repo) or "FETCH_HEAD"

    # 解析目标 commit
    r = _run(["git", "rev-parse", "--short", target], cwd=repo)
    target_ref = r.stdout.strip() if r.returncode == 0 else target

    if target_ref == current_ref and not to:
        console.print("[green]已是最新版本，无需更新。[/green]")
        return

    tag_display = target if target != "FETCH_HEAD" else f"main@{target_ref}"
    console.print(f"可更新到：[cyan]{tag_display}[/cyan]  ({target_ref})")

    if check:
        return

    # 执行更新
    console.print(f"正在切换到 [cyan]{tag_display}[/cyan]...")
    if not _checkout(repo, target):
        raise typer.Exit(1)

    console.print("正在同步依赖...")
    if not _sync_deps(repo):
        raise typer.Exit(1)

    new_ref = _current_ref(repo)
    new_tag = _current_tag(repo)
    new_display = new_tag or new_ref
    console.print(f"[green]✓ 更新完成：{current_display} → {new_display}[/green]")
    from ethan.core.config import get_config
    token = get_config().network.auth_token
    console.print("[yellow]💡 更新已生效。运行 `ethan` 开始对话，或运行 `ethan web` 打开网页界面。[/yellow]")
    if token:
        console.print(f"[dim]   (你的 Web 登录 Token 是: [cyan]{token}[/cyan])[/dim]")

    # 用户 `ethan server stop` 之后 plist 还在，但 launchd 里已 unload——那种情况
    # 要尊重用户意图跳过重启，所以判据用 `_launchd_registered()` 而不是
    # `_launchd_installed()`。崩溃重试中（登记着、PID 是 `-`）仍然算「在管」。
    if restart and (_find_serve_pid() or _launchd_registered()):
        _restart_serve(repo)
    elif restart:
        console.print("[dim]（serve 未在运行，跳过重启）[/dim]")
