"""ethan server — macOS launchd service management."""
import os
import re
import subprocess
import sys
from pathlib import Path

import typer
from rich.console import Console

from ethan.interface.commands.restart_guard import restart_preflight

app = typer.Typer(help="管理 Ethan 后台服务（macOS launchd）", no_args_is_help=True)

PLIST_NAME = "com.ethan.agent"
PLIST_PATH = Path.home() / "Library" / "LaunchAgents" / f"{PLIST_NAME}.plist"

_PLIST_TEMPLATE = """\
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
    <key>Label</key>
    <string>com.ethan.agent</string>
    <key>ProgramArguments</key>
    <array>
        <string>{ethan_exe}</string>
        <string>serve</string>
    </array>
    <key>RunAtLoad</key>
    <true/>
    <key>KeepAlive</key>
    <true/>
    <!-- launchd 默认重启节流是 10s。端口被占时进程会立刻退出（见 api.run_server
         的重复实例检测），KeepAlive 便会以这个间隔无限重试。拉到 60s 让重试不至于
         变成刷屏，也给用户留出 `ethan server stop` 的时间。 -->
    <key>ThrottleInterval</key>
    <integer>60</integer>
    <!-- launchd 的 maxfiles 默认只有 256，对 ethan 偏低：Lark 事件监听、微信轮询、
         浏览器插件 WebSocket、多个 SQLite 连接加起来很容易接近上限。fd 耗尽的报错
         是 `OSError: [Errno 24] Too many open files`，而它**可能落在 SQLite 提交
         路径上**——写事务提交失败后 journal 不释放，会把全库写锁卡住，表现为
         「打开会话一直加载」+ 日志刷 `database is locked`。这里显式放行到 65536。 -->
    <key>SoftResourceLimits</key>
    <dict>
        <key>NumberOfFiles</key>
        <integer>65536</integer>
    </dict>
    <key>HardResourceLimits</key>
    <dict>
        <key>NumberOfFiles</key>
        <integer>65536</integer>
    </dict>
    <key>StandardOutPath</key>
    <string>{ethan_home}/logs/api.out.log</string>
    <key>StandardErrorPath</key>
    <string>{ethan_home}/logs/api.err.log</string>
    <key>EnvironmentVariables</key>
    <dict>
        <key>PATH</key>
        <string>{bin_dir}:{user_bin}:/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin</string>
        <!-- launchd 自己就是守护进程（KeepAlive=true）。必须关掉 serve 内置的
             watchdog，否则两个保姆同时管一个端口：谁先抢到 8989，另一个就一直
             绑定失败并重启，实测能刷出上千次 Errno 48，每次都把桌面端连接踢断
             （表现为「桌面端老失联」）。此处让 launchd 独占守护职责。 -->
        <key>ETHAN_NO_WATCHDOG</key>
        <string>1</string>
        <key>ETHAN_DATA_DIR</key>
        <string>{ethan_home}</string>
    </dict>
</dict>
</plist>"""


def _ethan_exe() -> Path:
    bin_dir = Path(sys.executable).parent
    exe = bin_dir / "ethan"
    if exe.exists():
        return exe
    import shutil
    found = shutil.which("ethan")
    if found:
        return Path(found)
    raise typer.BadParameter("找不到 ethan 可执行文件，请确认已正确安装。")


def _is_installed() -> bool:
    return PLIST_PATH.exists()


def _launchctl(*args: str) -> subprocess.CompletedProcess:
    return subprocess.run(["launchctl", *args], capture_output=True, text=True)


@app.command("install")
def install() -> None:
    """安装 Ethan 为 macOS 开机自启服务（launchd）。"""
    console = Console()

    if sys.platform != "darwin":
        console.print("[red]此命令仅支持 macOS。[/red]")
        raise typer.Exit(1)

    if not restart_preflight(console, installed=_is_installed()):
        raise typer.Exit(1)
    exe = _ethan_exe()
    from ethan.core.recovery_worker import default_data_dir

    ethan_home = default_data_dir()
    log_dir = ethan_home / "logs"
    log_dir.mkdir(parents=True, exist_ok=True)
    PLIST_PATH.parent.mkdir(parents=True, exist_ok=True)

    plist_content = _render_plist()

    _launchctl("unload", str(PLIST_PATH))  # 忽略未加载时的错误
    PLIST_PATH.write_text(plist_content)
    # 与 restart 一致：先清掉 launchd 之外的残留实例，否则新进程撞上「同一
    # sessions.db 已有实例」的守卫会直接退出，被 KeepAlive 反复重启。
    _stop_leftover_instances(console)

    result = _launchctl("load", str(PLIST_PATH))
    if result.returncode != 0:
        console.print(f"[red]launchctl load 失败：{result.stderr.strip()}[/red]")
        raise typer.Exit(1)

    # 独立 label，只在 install 管理；restart/stop 不卸载恢复器。
    from ethan.interface.commands.recovery import install_service

    if not install_service(
        console, exe=exe, plist_path=PLIST_PATH.with_name("com.ethan.recovery.plist"),
        data_dir=ethan_home, launchctl=_launchctl,
    ):
        raise typer.Exit(1)

    # 同 restart：load 成功 ≠ 服务起来，等健康检查通过再宣告安装完成。
    port = _service_port()
    console.print(f"[dim]等待服务在 :{port} 就绪...[/dim]")
    if not _wait_for_health(port):
        console.print("[yellow]⚠ 服务已注册但未能就绪[/yellow]")
        console.print(f"  请查看日志：{log_dir / 'api.err.log'}")
        raise typer.Exit(1)

    console.print("[green]✓ 服务已安装并启动，下次开机将自动运行。[/green]")
    console.print(f"  可执行文件：{exe}")
    console.print(f"  日志目录：  {log_dir}/")
    # 端口不写进 plist——serve 启动时读 config server.port，改端口只需 restart
    try:
        from ethan.core.config import get_config

        srv = get_config().server
        console.print(f"  监听地址：  {srv.host}:{srv.port}  [dim](config.yaml 的 server 段，改后 ethan server restart 生效)[/dim]")
    except Exception:
        pass
    console.print()
    console.print("  [dim]ethan server status[/dim]   — 查看运行状态")
    console.print("  [dim]ethan server restart[/dim]  — 重启服务")
    console.print("  [dim]ethan server stop[/dim]     — 停止服务")
    console.print("  [dim]ethan server uninstall[/dim]— 卸载服务")

    # 顺带安装 cua-driver（桌面控制后台服务）
    _install_cua_driver(console)


def _install_cua_driver(console: Console) -> None:
    """安装 cua-driver 桌面控制后台服务（可选依赖，失败不影响主流程）。"""
    import shutil

    console.print()
    console.print("[dim]检查 cua-driver（桌面控制插件）...[/dim]")

    # 已安装则直接跳过
    if shutil.which("cua-driver"):
        result = subprocess.run(["cua-driver", "status"], capture_output=True, text=True)
        if result.returncode == 0:
            console.print("[dim]  cua-driver 已安装且在运行，跳过。[/dim]")
            return
        # 已装但未注册服务，补注册
        reg = subprocess.run(["cua-driver", "install"], capture_output=True, text=True)
        if reg.returncode == 0:
            console.print("[green]  ✓ cua-driver 已注册为开机自启服务。[/green]")
        return

    # 未安装，下载安装脚本
    console.print("[dim]  正在安装 cua-driver...[/dim]")
    try:
        install_result = subprocess.run(
            ["bash", "-c",
             "curl -fsSL https://raw.githubusercontent.com/trycua/cua/main/libs/cua-driver/scripts/install.sh | bash"],
            capture_output=True, text=True, timeout=120,
        )
        if install_result.returncode != 0:
            console.print(f"[yellow]  cua-driver 安装失败（可手动安装后再运行 cua-driver install）：{install_result.stderr.strip()[:200]}[/yellow]")
            return
    except subprocess.TimeoutExpired:
        console.print("[yellow]  cua-driver 安装超时，可稍后手动执行：curl -fsSL .../install.sh | bash[/yellow]")
        return
    except Exception as e:
        console.print(f"[yellow]  cua-driver 安装异常：{e}[/yellow]")
        return

    # 注册为 launchd 服务
    if shutil.which("cua-driver"):
        reg = subprocess.run(["cua-driver", "install"], capture_output=True, text=True)
        if reg.returncode == 0:
            console.print("[green]  ✓ cua-driver 已安装并注册为开机自启服务。[/green]")
        else:
            console.print("[green]  ✓ cua-driver 已安装（launchd 注册失败，可手动运行 cua-driver install）。[/green]")
    else:
        console.print("[yellow]  cua-driver 安装完成，但未找到可执行文件，请检查 PATH。[/yellow]")



@app.command("uninstall")
def uninstall() -> None:
    """卸载 Ethan 开机自启服务。"""
    console = Console()
    if not _is_installed():
        console.print("[yellow]服务未安装。[/yellow]")
        return
    _launchctl("unload", str(PLIST_PATH))
    PLIST_PATH.unlink(missing_ok=True)
    recovery_path = PLIST_PATH.with_name("com.ethan.recovery.plist")
    if recovery_path.exists():
        _launchctl("unload", str(recovery_path))
        recovery_path.unlink()
    console.print("[green]✓ 服务及独立恢复器已卸载。[/green]")


def _installed_exe() -> Path | None:
    """从已安装的 plist 里读出 ethan 可执行文件路径。

    `restart` 不能用 `_ethan_exe()`（那是**当前进程**的 ethan）——在 worktree 里跑
    `ethan server restart` 时，`sys.executable` 指向 worktree 的 .venv，按它重写
    plist 会把常驻服务永久绑到那个临时目录上，worktree 一删服务就再也起不来。
    """
    if not PLIST_PATH.exists():
        return None
    try:
        import plistlib

        body = plistlib.loads(PLIST_PATH.read_bytes())
        exe = Path(body["ProgramArguments"][0])
    except (OSError, ValueError, KeyError, IndexError, TypeError):
        return None
    return exe if exe.exists() else None


def _render_plist(exe: Path | None = None, data_dir: Path | None = None) -> str:
    """按当前代码里的模板渲染 plist 内容。

    ``exe`` 缺省取当前进程的 ethan；``restart`` 会传入已安装 plist 里的路径，
    避免把服务绑到临时 worktree 上。
    """
    from xml.sax.saxutils import escape

    from ethan.core.recovery_worker import default_data_dir

    exe = exe or _ethan_exe()
    ethan_home = data_dir or default_data_dir()
    return _PLIST_TEMPLATE.format(
        ethan_exe=escape(str(exe)),
        bin_dir=escape(str(exe.parent)),
        user_bin=escape(str(Path.home() / ".local" / "bin")),
        ethan_home=escape(str(ethan_home)),
    )


def _refresh_plist_if_stale(console: Console) -> bool:
    """plist 落后于代码模板时重写它，返回是否发生了重写。

    模板里的 `ETHAN_NO_WATCHDOG=1`、`ThrottleInterval`、`NumberOfFiles` 加进去
    之后，`restart` 只看 `PLIST_PATH.exists()` 就把旧 plist 原样 load 回去——老用户
    永远享受不到新模板的修复，表现为双保姆互管一个端口、fd 上限过低导致
    `database is locked`。这里比对内容，不一致就按新模板重写。

    可执行文件路径优先沿用已安装 plist 里的值（见 ``_installed_exe``），只有读不到
    时才回退到当前进程的 ethan。
    """
    if not PLIST_PATH.exists():
        return False
    try:
        current = PLIST_PATH.read_text()
    except OSError:
        return False
    # Preserve installed data scope when restart is invoked from another worktree.
    data_dir = None
    try:
        import plistlib

        env = plistlib.loads(current.encode()).get("EnvironmentVariables", {})
        if env.get("ETHAN_DATA_DIR"):
            data_dir = Path(env["ETHAN_DATA_DIR"])
    except (ValueError, TypeError):
        pass
    desired = _render_plist(_installed_exe(), data_dir=data_dir)
    if current == desired:
        return False
    PLIST_PATH.parent.mkdir(parents=True, exist_ok=True)
    PLIST_PATH.write_text(desired)
    console.print("[dim]检测到 launchd 配置落后于当前版本，已按新模板重写。[/dim]")
    return True


def _launchd_state() -> tuple[int, int] | None:
    """取 launchd 里本服务的 (pid, 退出码)。

    `launchctl list` 每行是 `PID<TAB>状态<TAB>Label`，PID 为 `-` 表示进程当前
    不在运行，此时状态列就是上回退出码（负数为信号）。没登记过则返回 None。
    """
    result = _launchctl("list")
    if result.returncode != 0:
        return None
    for line in result.stdout.splitlines():
        parts = line.split()
        if len(parts) < 3 or parts[2] != PLIST_NAME:
            continue
        pid_text, status_text = parts[0], parts[1]
        pid = int(pid_text) if pid_text.isdigit() else 0
        try:
            status = int(status_text)
        except ValueError:
            status = 0
        return pid, status
    return None


def _service_port() -> int:
    """取 serve 实际监听端口。

    优先级与 serve 自身一致（config._server_bind_defaults）：`ETHAN_SERVER_PORT`
    环境变量 > config.yaml `server.port` > 8900。漏掉环境变量的话，shell 里设了
    端口的人会去探一个没人监听的端口，重启必然误报失败。
    """
    env = os.environ.get("ETHAN_SERVER_PORT", "").strip()
    if env.isdigit():
        return int(env)
    try:
        from ethan.core.config import get_config

        return int(get_config().server.port)
    except Exception:
        return 8900


def _wait_for_health(port: int, timeout: float = 120.0) -> bool:
    """轮询 /api/health 直到服务真正可用。

    launchd 拉起 serve 时，Python 冷启动 import 明显比前台慢（实测 shell 0.5s
    的 import 在 launchd 下要 12s+，完整启动 70s 量级），所以超时给得比较宽。
    返回 True 表示端口已监听且健康检查通过。

    固定探 `127.0.0.1`，与 `cli.py` 的 `_http_ready`、`api.py` 的就绪探测保持一致：
    serve 默认绑 `0.0.0.0`，回环一样可连；而按 config 里的具体 LAN IP 探活，
    换了 WiFi / 网线没插 / 走了 VPN 时就会连不上，把正常运行的实例误判成失败。
    """
    import time
    import urllib.request

    url = f"http://127.0.0.1:{port}/api/health"
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            with urllib.request.urlopen(url, timeout=2) as resp:  # noqa: S310
                if resp.status == 200:
                    return True
        except Exception:
            pass
        time.sleep(1.0)
    return False


def _wait_port_released(port: int, timeout: float = 15.0) -> bool:
    """等端口不再被监听（上限 timeout 秒）。

    `launchctl unload` 只保证「让进程退出」，**不保证它已经退出**。紧接着 `load`
    时旧进程可能还占着端口，新进程绑不上就立刻退出（Errno 48），随后被
    ThrottleInterval 拖到 60s 后才重试——用户看到的就是「restart 卡了很久」。
    轮询到真释放再 load，把这段等待变成确定性的。
    """
    import time

    deadline = time.time() + timeout
    while time.time() < deadline:
        if not _is_port_listening(port):
            return True
        time.sleep(0.25)
    return False


def _is_port_listening(port: int, host: str = "127.0.0.1", timeout: float = 0.5) -> bool:
    """TCP connect 探测端口是否有监听者。"""
    import socket

    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def _launchd_service_port() -> int:
    """launchd 托管实例实际监听的端口。

    不能直接用 ``_service_port()``：它**优先读 shell 的 ETHAN_SERVER_PORT**，
    而 launchd 不继承 shell 环境——plist 的 EnvironmentVariables 里没这个键时，
    服务读的是 config 文件里的端口。于是「终端里设了 ETHAN_SERVER_PORT=8981，
    服务实际跑 8989」时，重启会去探 8981，把一次成功的重启误报成失败。

    因此这里**绕开 get_config()**：``config.load_config`` 自己也会读 shell 的
    ``ETHAN_SERVER_PORT``（env 赢过 config.yaml），照旧会被 shell 污染。只读
    config.yaml 原文，才是 launchd 里那个进程真正看到的值。

    判据顺序：plist 的 ETHAN_SERVER_PORT > config.yaml `server.port` > 8900。
    """
    if PLIST_PATH.exists():
        try:
            text = PLIST_PATH.read_text()
        except OSError:
            text = ""
        m = re.search(
            r"<key>ETHAN_SERVER_PORT</key>\s*<string>\s*(\d+)\s*</string>", text
        )
        if m:
            return int(m.group(1))
    try:
        import yaml

        from ethan.core.config import CONFIG_FILE

        config_file = CONFIG_FILE
        if PLIST_PATH.exists():
            import plistlib

            env = plistlib.loads(PLIST_PATH.read_bytes()).get("EnvironmentVariables", {})
            if env.get("ETHAN_DATA_DIR"):
                config_file = Path(env["ETHAN_DATA_DIR"]) / "config.yaml"
        with open(config_file) as f:
            raw = yaml.safe_load(f) or {}
        port = (raw.get("server") or {}).get("port")
        if port is not None:
            return int(port)
    except Exception:
        pass
    return 8900


def restart_service(console: Console, *, force: bool = False) -> bool:
    """按 launchd 方式重启服务，返回是否真正就绪。

    这是 `ethan server restart` 与 `update._restart_serve` **共用**的唯一重启
    路径。抽出来是为了堵住一个反复出现的坑：`update` 原先自己
    ``SIGTERM + Popen``，完全不知道 launchd 的存在——杀掉 launchd 的进程后
    KeepAlive 会再拉一个，同时 update 也 Popen 了一个，两个抢同一端口；抢输的
    那个在 ``api.run_server`` 里拒绝启动，日志刷满「拒绝重复启动」。更糟的是
    update 拉起的进程不带 ``ETHAN_NO_WATCHDOG=1``，会写 server.pid 并再拉起一个
    watchdog，形成双保姆。

    因此**凡 plist 已安装，重启必须走 launchctl**（unload → 清残留 → 等端口
    释放 → load → 等健康），绝不能自己 Popen。

    调用方区别只在失败处理：`server restart` 要 ``Exit(1)``，`update` 只提示。
    """
    if not _is_installed():
        return False

    # 必须在重写 plist / unload / 清理残留之前检查。这里只是快照，不是 drain；
    # 检查结束到 kill 之间仍可能有新任务进入。
    if not restart_preflight(console, installed=True, force=force):
        return False

    # 旧 plist 缺 ETHAN_NO_WATCHDOG / 资源上限等新配置，先按当前模板对齐，
    # 否则 load 回去的还是那份老配置。
    _refresh_plist_if_stale(console)
    _launchctl("unload", str(PLIST_PATH))

    # launchd 的进程停了，但可能还有别的实例占着端口，先清干净再拉起，
    # 否则新进程绑不上，重启看起来无效。
    _stop_leftover_instances(console)

    port = _launchd_service_port()
    if not _wait_port_released(port):
        console.print(f"[yellow]端口 {port} 仍被占用，仍尝试拉起（可能失败）。[/yellow]")

    result = _launchctl("load", str(PLIST_PATH))
    if result.returncode != 0:
        console.print(f"[red]重启失败：{result.stderr.strip()}[/red]")
        return False

    # `load` 返回 0 只代表任务被登记，不代表 serve 起来了（端口占用、
    # 启动期异常都会让它立刻退出）。必须等健康检查通过再报成功——否则
    # 用户看到「✓ 服务已重启」但访问失败，无从判断到底怎么了。
    console.print(f"[dim]等待服务在 :{port} 就绪...[/dim]")
    if not _wait_for_health(port):
        console.print("[red]✗ 服务未能就绪。[/red]")
        console.print(f"  launchd 已加载任务，但 http://127.0.0.1:{port}/api/health 无响应。")
        state = _launchd_state()
        if state and state[0] == 0:
            # 进程已经不在了：是启动失败退出，不是还在慢慢起
            console.print(f"  serve 进程已退出，退出码 {state[1]}（负数=被信号终止）。")
        else:
            console.print("  serve 进程仍在运行，可能只是启动较慢或端口被占用。")
        console.print(f"  请查看日志：{Path.home() / '.ethan' / 'logs' / 'api.err.log'}")
        return False
    console.print("[green]✓ 服务已重启。[/green]")
    return True


def _stop_leftover_instances(console: Console) -> None:
    """停掉 launchd 之外的残留 ethan 实例（如 watchdog 拉起的那个）。

    `restart` 走 launchd unload/load，只能管到自己拉起的进程。如果端口还被另一个
    实例（watchdog 的、或历史遗留的）占着，launchd 重启出来的新进程照样绑不上——
    重启看起来"成功"了，实际端口上还是旧进程，用户会以为重启无效。这里一并清掉。
    """
    import signal

    try:
        from ethan.interface.cli import _find_conflicting_servers

        conflicts = _find_conflicting_servers()
    except Exception:
        conflicts = []
    if not conflicts:
        return

    console.print(f"[dim]发现 {len(conflicts)} 个残留实例，正在停止...[/dim]")
    for pid, _db in conflicts:
        try:
            os.kill(pid, signal.SIGTERM)
        except (ProcessLookupError, PermissionError):
            continue
    # 给它们一点时间优雅退出，仍在的再强杀
    import time

    time.sleep(2)
    for pid, _db in conflicts:
        try:
            os.kill(pid, 0)  # 存活探测
        except (ProcessLookupError, PermissionError):
            continue
        try:
            os.kill(pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            pass


@app.command("restart")
def restart(
    force: bool = typer.Option(False, "--force", help="跳过在途保护，可能中断用户任务"),
) -> None:
    """重启 Ethan 后台服务（默认拒绝中断在途任务）。"""
    console = Console()
    if _is_installed():
        if not restart_service(console, force=force):
            raise typer.Exit(1)
    else:
        from ethan.interface.commands.update import _restart_serve
        if _restart_serve(None, force=force) is False:
            raise typer.Exit(1)


@app.command("stop")
def stop() -> None:
    """停止 Ethan 后台服务。"""
    console = Console()
    if _is_installed():
        _launchctl("unload", str(PLIST_PATH))
        console.print("[green]✓ 服务已停止。[/green]")
    else:
        import signal

        from ethan.interface.commands.update import _find_serve_pid, _wait_pid_gone
        pid = _find_serve_pid()
        if not pid:
            console.print("[yellow]未发现后台运行的 ethan serve 进程。[/yellow]")
            return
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
        console.print("[green]✓ ethan serve 已停止。[/green]")


def _parse_launchctl_output(text: str) -> dict:
    """Extract key fields from launchctl list output."""
    import re
    fields = {}
    for key, pattern in [
        ("pid", r'"PID"\s*=\s*(\d+)'),
        ("exit", r'"LastExitStatus"\s*=\s*(\d+)'),
        ("exe", r'"Program"\s*=\s*"([^"]+)"'),
    ]:
        m = re.search(pattern, text)
        if m:
            fields[key] = m.group(1)
    return fields


@app.command("status")
def status() -> None:
    """查看 Ethan 服务运行状态。"""
    console = Console()
    if not _is_installed():
        console.print("[yellow]服务未安装。运行 [bold]ethan server install[/bold] 可安装开机自启服务。[/yellow]")
        return
    result = _launchctl("list", PLIST_NAME)
    launchd_pid: int | None = None
    if result.returncode != 0 or not result.stdout.strip() or result.stdout.strip() == "-":
        console.print("[yellow]● 服务已安装但当前未在运行[/yellow]")
        console.print(f"  plist:  {PLIST_PATH}")
    else:
        fields = _parse_launchctl_output(result.stdout)
        console.print("[green]● 服务运行中[/green]")
        if "pid" in fields:
            console.print(f"  PID:    {fields['pid']}")
            try:
                launchd_pid = int(fields["pid"])
            except ValueError:
                launchd_pid = None
        if "exe" in fields:
            console.print(f"  程序:   {fields['exe']}")
        console.print(f"  日志:   {Path.home() / '.ethan' / 'logs' / 'api.out.log'}")
        console.print(f"  plist:  {PLIST_PATH}")

    # 多实例告警：多个 serve 抢同一份 sessions.db / 同一端口时，桌面端会表现为
    # 「反复失联」（连接被踢断）。这种情况在 status 里必须显式提示，否则用户只会
    # 看到「服务运行中」而不知道后台还在互相打架。
    #
    # 但 status 自身是独立的短命 CLI 进程：正常运行的那个常驻 server 并不是当前
    # 进程，若不排除就会被 _find_conflicting_servers 误报成「冲突」——只要有 1 个
    # 健康 server 在跑，status 就永远多报 1 个（它数的那个 pid 恰恰是唯一的正主）。
    #
    # 合法正主有两条来源，必须都给上：
    # 1. /tmp/ethan/server.pid —— serve 自己写的；
    # 2. **launchd 的 PID** —— launchd 托管的实例带 ETHAN_NO_WATCHDOG=1，**不写**
    #    server.pid。只用第 1 条的话，launchd 场景下 legit_pid 恒为 None，唯一的
    #    正主会被报成冲突（实测如此），用户每次 status 都看到假的「多实例」告警。
    exclude: set[int] = set()
    try:
        from ethan.watchdog import SERVER_PID_FILE, _read_pid

        pid_file_pid = _read_pid(SERVER_PID_FILE)
        if pid_file_pid:
            exclude.add(pid_file_pid)
    except Exception:
        pass
    if launchd_pid:
        exclude.add(launchd_pid)

    try:
        from ethan.interface.cli import _find_conflicting_servers

        conflicts = _find_conflicting_servers(
            extra_exclude_pids=exclude or None
        )
    except Exception:
        conflicts = []
    if conflicts:
        console.print()
        console.print("[yellow]⚠ 检测到多个 ethan 实例在运行，会互相抢端口/数据库：[/yellow]")
        for pid, db in conflicts:
            console.print(f"    pid={pid}  →  {db}")
        console.print("  [dim]建议只保留一个：ethan server stop 后重启，或卸载 launchd 服务。[/dim]")
