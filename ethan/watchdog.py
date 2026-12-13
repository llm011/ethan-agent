"""进程互相监控：server ↔ watchdog 相互检查、相互拉起。

架构：
- Server（web + lark listener）：单进程，启动时自动拉起 watchdog
- Watchdog：独立进程，定期 ping server /api/health，死了就重启

互相感知通过 PID 文件（位于 _PID_DIR = /tmp/ethan）：
- /tmp/ethan/server.pid  — server 写入自己的 PID
- /tmp/ethan/watchdog.pid — watchdog 写入自己的 PID

Server 的 heartbeat 里检查 watchdog 是否存活，如不在则重新拉起。
Watchdog 循环检查 server health，如不通则 kill + 重启。
"""
from __future__ import annotations

import logging
import os
import signal
import subprocess
import sys
import time
from pathlib import Path

logger = logging.getLogger(__name__)

_PID_DIR = Path("/tmp/ethan")
SERVER_PID_FILE = _PID_DIR / "server.pid"
WATCHDOG_PID_FILE = _PID_DIR / "watchdog.pid"
# watchdog 自己的日志。不能用 DEVNULL：watchdog 是「发现 server 不健康 → kill →
# 重启」这条链上唯一的决策者，它的日志一旦丢弃，事后就只能看到 server 被反复重启
# （表现为「桌面端老失联」），却查不到是谁、因为什么触发的重启。
WATCHDOG_LOG_FILE = _PID_DIR / "watchdog.log"
# watchdog 正在监控的端口。单独存一个文件而不是塞进 watchdog.pid：PID 文件
# 被别处按「一行整数」读取，混入端口会解析失败。少了这个文件就没法判断
# 复用到的 watchdog 盯的是不是我们这次的端口。
WATCHDOG_PORT_FILE = _PID_DIR / "watchdog.port"

DEFAULT_PORT = 8900
HEALTH_CHECK_INTERVAL = 15  # 每15秒检查一次
HEALTH_CHECK_TIMEOUT = 5    # HTTP 超时
MAX_FAILURES = 3            # 连续N次失败才判定死亡
# 连续多少次「拉起 server 但 30s 内没健康」后判定「主人已不存在」并退役。
# 见 watchdog_main 的说明：拉起 watchdog 的 serve 退出后，watchdog 会无限复活
# 一个没人要的端口实例，与主实例双写 sessions.db。
# **只统计失败次数，复活成功即清零**——否则计数退化为累计值，一个正常跑几个月、
# 偶发崩过几次的实例会被永久退役（非 launchd 场景下 watchdog 是唯一的 supervisor，
# 退役后就再没人重启它了）。
MAX_RESURRECT_ATTEMPTS = 5

# 启动时端口上就没监听者（孤儿 watchdog，主人已不存在）时，容忍的复活失败次数。
# 取 1：第一个「拉起来但 30s 内没健康」的实例就足以证明没人需要这个端口，继续试
# 只会顺手制造更多争抢同一 sessions.db 的幽灵实例。
ORPHAN_RESURRECT_ATTEMPTS = 1


def watchdog_disabled() -> bool:
    """`ETHAN_NO_WATCHDOG=1` 是否生效（开发/测试开关）。

    统一判法，别再各处自己写 env 判断：之前 cli.py 用真值判断
    （`not os.environ.get(...)`），api.py 用 `!= "1"`，于是
    `ETHAN_NO_WATCHDOG=0` 会「过了 cli 检测、却被 api 守卫拦下」——
    用户看到的是自相矛盾的报错。只认 "1"（文档里唯一宣传的取值）。
    """
    return os.environ.get("ETHAN_NO_WATCHDOG") == "1"


def _pid_alive(pid: int) -> bool:
    """检查 PID 对应进程是否存活。"""
    try:
        os.kill(pid, 0)
        return True
    except (ProcessLookupError, PermissionError):
        return False


def _read_pid(pid_file: Path) -> int | None:
    """读取 PID 文件，返回 PID 或 None。"""
    try:
        if pid_file.exists():
            pid = int(pid_file.read_text().strip())
            if _pid_alive(pid):
                return pid
    except (ValueError, OSError):
        pass
    return None


def _remove_pid_if(pid_file: Path, pid: int) -> None:
    """只在文件仍指向 ``pid`` 时才删——别人的 PID 文件不能碰。

    ``watchdog.pid`` 是全局单份，而历史上 watchdog 没有单实例保护（见
    :func:`_acquire_watchdog_lock`），多份 watchdog 会互相覆盖、互相删除它。
    退出时无条件删会让「活着的那个」在别人眼里凭空消失。
    """
    try:
        if pid_file.read_text().strip() == str(pid):
            pid_file.unlink(missing_ok=True)
    except (ValueError, OSError):
        pass


#: 本进程持有的 watchdog 单实例锁 fd。必须是全局：函数栈一退 fd 就被关闭，
#: 锁跟着释放，等于没加。
_WATCHDOG_LOCK_FDS: list[int] = []


def _acquire_watchdog_lock(port: int) -> bool:
    """拿 ``watchdog-{port}.lock`` 的非阻塞排他锁；拿到才允许继续跑。

    为什么必须加：``watchdog_main`` 原来开头就是无条件 ``_write_pid``，全文没有
    任何「是不是已经有一个在盯这个端口」的检查，于是**任何一次不带
    ``ETHAN_NO_WATCHDOG=1`` 的 serve 都会留下一个 watchdog**。2026-12-13 实测同
    一台机器上 3 个 watchdog 同时盯 8900：``watchdog.pid`` 只记最后一个，另外
    两个对 ``ensure_watchdog_running`` 完全不可见；每个都握着 ``_kill_server``
    的端口扫描 + SIGKILL，等于三把对着同一个端口的枪。

    锁由内核随进程退出释放，不会留下需要手工清理的死锁；拿不到就立刻退出，
    让 ``ensure_watchdog_running`` 的「已有就复用」语义在结构上成立。
    """
    try:
        import fcntl
    except ImportError:  # pragma: no cover - 仅 Windows；退回旧行为
        return True
    path = _PID_DIR / f"watchdog-{port}.lock"
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o644)
    except OSError:
        # 锁文件建不出来（/tmp 只读等）：不因为防御性机制让 watchdog 起不来。
        logger.warning("[Watchdog] 无法创建锁文件 %s，跳过单实例锁", path, exc_info=True)
        return True
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        os.close(fd)
        return False
    try:
        os.ftruncate(fd, 0)
        os.lseek(fd, 0, os.SEEK_SET)
        os.write(fd, f"{os.getpid()}\n".encode("ascii"))
    except OSError:
        logger.debug("[Watchdog] 写入锁持有者 pid 失败（不影响锁本身）", exc_info=True)
    _WATCHDOG_LOCK_FDS.append(fd)
    return True


def _release_watchdog_lock() -> None:
    """显式放掉本进程持有的 watchdog 锁（退出路径与测试用）。

    正常运行时进程退出由内核释放，但 watchdog 有几条主动 ``sys.exit`` 的退役
    路径；同进程内再次进入 ``watchdog_main``（测试、未来的 in-process 复用）时
    不放锁就会自己挡住自己。
    """
    while _WATCHDOG_LOCK_FDS:
        fd = _WATCHDOG_LOCK_FDS.pop()
        try:
            os.close(fd)
        except OSError:
            pass


def _watchdog_lock_held(port: int) -> bool:
    """该端口的 watchdog 锁是否**已被别的进程持有**（探测，不长期占）。

    ``ensure_watchdog_running`` 原本只看 ``watchdog.pid``，而 pid 文件可能与锁
    不一致（被 /tmp 清理、SIGKILL 后没机会跑 ``_cleanup``）。此时拉起的新
    watchdog 会因抢不到锁立刻退出，pid 文件仍然没有——下一次 heartbeat 又拉一个，
    变成「每 tick 造一个注定失败的进程」。锁才是唯一真源。

    探测本身是「拿一下立刻放」：极短窗口内若有 watchdog 正好在启动，它的非阻塞
    加锁会失败并退出，由下一轮 heartbeat 重试，代价远小于无限造进程。
    """
    try:
        import fcntl
    except ImportError:  # pragma: no cover - 仅 Windows
        return False
    path = _PID_DIR / f"watchdog-{port}.lock"
    try:
        fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o644)
    except OSError:
        return False
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        return True
    else:
        return False
    finally:
        os.close(fd)


def _project_root() -> Path:
    """watchdog 所属的仓库根（与 ``_start_server`` 用的是同一个推导）。"""
    return Path(__file__).parent.parent


def _project_root_alive() -> bool:
    """本 watchdog 的代码目录是否还在。

    worktree 被删掉后，已经跑起来的进程仍握着内存里的模块，但 ``_start_server``
    的 ``cwd`` 已经不存在——2026-12-13 实测一个孤儿 watchdog 每次检查都抛
    ``FileNotFoundError: .../ethan-agent-mubu-internal``，然后因为端口上有别人
    监听又判「健康」继续活着。目录没了就该退役，而不是继续占着端口的锁。
    """
    try:
        return _project_root().is_dir()
    except OSError:
        return False


def _write_pid(pid_file: Path) -> None:
    """写入当前进程 PID。"""
    pid_file.parent.mkdir(parents=True, exist_ok=True)
    pid_file.write_text(str(os.getpid()))


def _remove_pid(pid_file: Path) -> None:
    """清理 PID 文件。"""
    try:
        pid_file.unlink(missing_ok=True)
    except OSError:
        pass


def _read_watchdog_port() -> int | None:
    """读 watchdog 正在监控的端口，读不到（老版本/文件被删）返回 None。"""
    try:
        return int(WATCHDOG_PORT_FILE.read_text().strip())
    except (ValueError, OSError):
        return None


def _write_watchdog_port(port: int) -> None:
    try:
        WATCHDOG_PORT_FILE.parent.mkdir(parents=True, exist_ok=True)
        WATCHDOG_PORT_FILE.write_text(str(port))
    except OSError:
        pass


def _remove_watchdog_port_if(port: int) -> None:
    """只在端口文件仍指向 ``port`` 时才删（同 :func:`_remove_pid_if` 的理由）。"""
    try:
        if int(WATCHDOG_PORT_FILE.read_text().strip()) == port:
            WATCHDOG_PORT_FILE.unlink(missing_ok=True)
    except (ValueError, OSError):
        pass


# ── Server 侧：启动/检查 watchdog ─────────────────────────────────────


def write_server_pid() -> None:
    """Server 启动时调用：写 PID 文件。"""
    _write_pid(SERVER_PID_FILE)
    logger.info("[Watchdog] Server PID %d written to %s", os.getpid(), SERVER_PID_FILE)


def _stop_watchdog(pid: int) -> None:
    """停掉一个 watchdog 进程并等它退出（SIGTERM 优先，超时再 KILL）。

    只在「复用到盯错端口的 watchdog」时调用。先 SIGTERM 让它走自己的 _cleanup
    清掉 PID 文件，比直接 KILL 干净。

    收尾**只删指向 ``pid`` 的那一份**。``watchdog.pid`` / ``watchdog.port`` 是
    全局单份：别的 watchdog（历史遗留，或正在被 ``ensure_watchdog_running``
    拉起的）可能已经写了它们，无条件删会让那个活着的 watchdog 在别人眼里凭空
    消失——这正是「多个 watchdog 互相踩」的另一半。
    """
    import signal

    try:
        os.kill(pid, signal.SIGTERM)
    except (ProcessLookupError, PermissionError):
        # 进程已经不在了：它自己的 _cleanup 没机会跑，这里替它收尾。
        _remove_pid_if(WATCHDOG_PID_FILE, pid)
        return

    for _ in range(20):  # 最多等 2 秒
        time.sleep(0.1)
        if not _pid_alive(pid):
            break
    else:
        try:
            os.kill(pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            pass

    _remove_pid_if(WATCHDOG_PID_FILE, pid)


def ensure_watchdog_running(port: int = DEFAULT_PORT) -> None:
    """Server 侧确保 watchdog 进程在运行，且盯的正是 port。不在/盯错了就拉起。

    port 必须传 server 的实际监听端口：watchdog 靠 HTTP ping 该端口判活，
    盯错端口会把健康的 server 误判为死亡并反复重启（且 `_kill_server` 的端口
    扫描会误杀恰好占用该端口的其它实例）。

    端口可配之后，「已有 watchdog」不再等于「盯的是对的端口」——把端口改到
    8981 时，之前为 8900 拉起的 watchdog 还活着，直接复用会让它继续 ping 8900。
    因此复用前要比对端口，不一致就把旧的换掉。

    **锁优先于 pid 文件**：pid 文件可能与锁不一致（被 /tmp 清理、SIGKILL 后没
    机会跑 ``_cleanup``），而锁是内核维护的真源。锁被占就一律视为「已有 watchdog
    在盯这个端口」，直接复用——不再按 pid 文件去 kill 它，否则会把一个正在正常
    工作的 watchdog 杀掉、然后拉起一个抢不到锁立刻退出的新进程。
    """
    if _watchdog_lock_held(port):
        logger.info("[Watchdog] 端口 %d 已有 watchdog 持有锁，复用", port)
        return

    existing_pid = _read_pid(WATCHDOG_PID_FILE)
    if existing_pid:
        watched_port = _read_watchdog_port()
        if watched_port == port:
            logger.info(
                "[Watchdog] Watchdog already running (pid=%d, port=%d)",
                existing_pid,
                port,
            )
            return
        if watched_port is None:
            # 老版本留下的进程/端口文件缺失：无法确认它盯的是哪个端口，
            # 但它在 ping 错端口时会自己把（错的）server 重启，风险大于收益，
            # 故一并换掉。只警告不静默。
            logger.warning(
                "[Watchdog] Existing watchdog (pid=%d) has unknown port, replacing...",
                existing_pid,
            )
        else:
            logger.warning(
                "[Watchdog] Existing watchdog (pid=%d) monitors port %d, "
                "but we need %d — replacing it",
                existing_pid,
                watched_port,
                port,
            )
        _stop_watchdog(existing_pid)

    # 拉起 watchdog 作为独立后台进程
    project_root = Path(__file__).parent.parent
    venv_python = project_root / ".venv" / "bin" / "python3"
    python = str(venv_python) if venv_python.exists() else sys.executable

    # 日志落盘而非 DEVNULL，见 WATCHDOG_LOG_FILE 的说明
    try:
        WATCHDOG_LOG_FILE.parent.mkdir(parents=True, exist_ok=True)
        log_f = open(WATCHDOG_LOG_FILE, "a", buffering=1)
    except OSError:
        log_f = subprocess.DEVNULL

    proc = subprocess.Popen(
        [python, "-m", "ethan.watchdog", "--daemon", "--port", str(port)],
        cwd=str(project_root),
        stdout=log_f,
        stderr=subprocess.STDOUT,
        start_new_session=True,  # 脱离父进程会话，父死不影响子
    )
    logger.info("[Watchdog] Started watchdog (pid=%d), monitoring port %d", proc.pid, port)


def check_watchdog_health(port: int = DEFAULT_PORT) -> None:
    """Server 的 heartbeat 里调用：检查 watchdog 是否存活，不在就重新拉起。

    同样锁优先：pid 文件可能与锁不一致（被 /tmp 清理、SIGKILL 后没机会清理），
    只看 pid 文件会每 tick 拉一个抢不到锁、立刻退出的进程。
    """
    if _watchdog_lock_held(port):
        return
    if _read_pid(WATCHDOG_PID_FILE):
        return
    logger.warning("[Watchdog] Watchdog process not found, restarting...")
    ensure_watchdog_running(port=port)


# ── Watchdog 侧：主循环 ──────────────────────────────────────────────


def _check_server_health(port: int) -> bool:
    """HTTP ping server health endpoint。

    注意：这里「返回 False」只表示「这次探测没拿到 200」，不等于 server 已死。
    单纯的超时常发生在 server 事件循环被长任务占住时（LLM 流式、memory reindex、
    SQLite 忙等），此时进程健康、端口也在监听。调用方需结合 _port_in_use 判断，
    否则会把健康的 server 误杀重启——每次重启都会踢断桌面端连接。
    """
    import urllib.error
    import urllib.request
    try:
        req = urllib.request.Request(
            f"http://127.0.0.1:{port}/api/health",
            method="GET",
        )
        with urllib.request.urlopen(req, timeout=HEALTH_CHECK_TIMEOUT) as resp:
            return resp.status == 200
    except Exception:
        return False


def _server_is_dead(port: int) -> bool:
    """判定 server 是否「真的死了」——端口上已没有任何监听进程。

    只有这种情况才值得 kill + 重启：进程没了/没绑上端口。进程还在监听但 health
    超时，属于「忙」，应当继续观察而不是重启。
    """
    return not _port_in_use(port)


def _port_in_use(port: int) -> bool:
    """端口上是否还有进程在监听。"""
    try:
        import subprocess as sp
        result = sp.run(
            ["lsof", "-ti", f":{port}", "-sTCP:LISTEN"],
            capture_output=True, text=True, timeout=3,
        )
        return bool(result.stdout.strip())
    except Exception:
        return False


def _wait_port_released(port: int, timeout: float = 10.0) -> bool:
    """等端口真正释放（上限 timeout 秒）。

    固定 sleep(2) 不够稳：SIGKILL 之后 socket 可能仍处于 TIME_WAIT / 未回收，
    2 秒后拉起新进程照样 Errno 48，于是进入「起不来就再杀再起」的循环——每次
    循环都会把桌面端连接踢断一次。这里轮询到真释放为止。
    """
    deadline = time.time() + timeout
    while time.time() < deadline:
        if not _port_in_use(port):
            return True
        time.sleep(0.25)
    return False


def _listener_pids(port: int) -> list[int]:
    """正在**监听**该端口的进程 pid。

    必须带 ``-sTCP:LISTEN``，与 :func:`_port_in_use` 完全同判据：只看连接会让
    「端口上没有监听者（已死）」和「端口上有 launchd 实例」同时成立，主循环就会
    在该动手时选择跳过。
    """
    try:
        import subprocess as sp
        result = sp.run(
            ["lsof", "-ti", f":{port}", "-sTCP:LISTEN"],
            capture_output=True, text=True, timeout=3,
        )
        return [int(x) for x in result.stdout.split() if x.strip().isdigit()]
    except Exception:
        return []


def _is_launchd_managed(pid: int) -> bool:
    """该进程是否由 launchd 托管（launchd 注入 ``XPC_SERVICE_NAME``）。

    launchd 自己就是 supervisor（KeepAlive），而 ``_kill_server`` 是「按端口扫描 +
    SIGKILL」——一个遗留的 watchdog 可以把 launchd 刚拉起来的健康实例直接杀掉，
    两个保姆互相打（plist 模板的注释里记着「实测能刷出上千次 Errno 48」）。
    2026-12-13 实测确认 launchd 实例的环境里有这个变量、watchdog 拉起的子进程没有。
    """
    try:
        import subprocess as sp
        result = sp.run(
            ["ps", "eww", "-p", str(pid)],
            capture_output=True, text=True, timeout=3,
        )
        return "XPC_SERVICE_NAME=" in result.stdout
    except Exception:
        return False


def _port_is_launchd_managed(port: int) -> bool:
    return any(_is_launchd_managed(pid) for pid in _listener_pids(port))


def _kill_server(port: int = DEFAULT_PORT) -> None:
    """强杀 server 进程（通过 PID 文件或端口扫描）。

    端口扫描必须用实际监控端口：写死 8900 会在服务跑在非默认端口时，
    误杀恰好占用 8900 的其它实例。

    **launchd 托管的实例不杀**：launchd 的 KeepAlive 会立刻把它拉起来，两个保姆
    互相 kill/restart（见 :func:`_is_launchd_managed`）。此时 watchdog 只保留
    监控职责——health 不通时它仍然记失败、仍然按复活守卫计数，但不动手。
    """
    if _port_is_launchd_managed(port):
        logger.warning(
            "[Watchdog] 端口 %d 上是 launchd 托管的实例（XPC_SERVICE_NAME），"
            "watchdog 不再 kill/restart，交由 launchd 独占守护",
            port,
        )
        return

    pid = _read_pid(SERVER_PID_FILE)
    if pid:
        logger.warning("[Watchdog] Killing server (pid=%d)", pid)
        try:
            os.kill(pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        time.sleep(1)

    # 同时检查端口占用（应对 PID 文件过期的情况）
    for listener in _listener_pids(port):
        try:
            os.kill(listener, signal.SIGKILL)
        except (ValueError, ProcessLookupError):
            pass

    _remove_pid(SERVER_PID_FILE)
    if not _wait_port_released(port):
        logger.error(
            "[Watchdog] Port %d still in use after kill — new server will fail to bind",
            port,
        )


def _start_server(port: int = DEFAULT_PORT) -> bool:
    """拉起 server 进程（监听 port）。

    返回是否成功（拉起来后 30s 内变健康）。调用方用这个值区分「复活成功」与
    「复活的实例根本没起来」——后者是 watchdog 该退役的信号，见 watchdog_main。
    """
    # 幂等：已经有健康的 server 在监听就不要再拉一个。
    # 重复拉起必然绑不上端口，而绑失败的进程曾经会挂成僵尸（见 api.run_server 的
    # 说明），白白污染 server.pid / heartbeat / 调度器，还会踢断桌面端连接。
    if _check_server_health(port):
        logger.info("[Watchdog] Server already healthy on port %d — skipping start", port)
        return True

    # launchd 已经在管这个端口 → 不抢。它拉起的实例带 XPC_SERVICE_NAME，watchdog
    # 拉一个只会绑不上端口（serve_lock 的锁名也会因 env 不同而分裂），并多一份
    # 双写同一个 sessions.db 的风险。
    if _port_is_launchd_managed(port):
        logger.warning(
            "[Watchdog] 端口 %d 由 launchd 托管，watchdog 不再拉起 server", port
        )
        return False

    project_root = _project_root()
    venv_python = project_root / ".venv" / "bin" / "python3"

    if venv_python.exists():
        # 直接用 venv python 启动，不依赖 uv（避免 PATH 问题）
        cmd = [
            str(venv_python), "-c",
            f"from ethan.interface.api import run_server; run_server(port={port})",
        ]
    else:
        cmd = [
            "uv", "run", "python", "-c",
            f"from ethan.interface.api import run_server; run_server(port={port})",
        ]

    env = os.environ.copy()
    # watchdog 自己就是保姆：子 server 不许再写 server.pid / 再拉一个 watchdog
    # （原来 env 是原样继承，子进程会拉出第二个 watchdog，正是多 watchdog 的来源之一）。
    #
    # 刻意**不**设 ETHAN_NO_WATCHDOG=1：那个开关还门控「同 sessions.db 冲突」守卫
    # 与 lark 事件总线收尾（api.py / bus_lifecycle.py），关掉它等于把 #374 修过的
    # 双写问题放回来。用一个只关「拉 watchdog」这一件事的窄标记。
    env["ETHAN_WATCHDOG_CHILD"] = "1"
    # 确保子进程能找到系统命令
    extra_paths = [
        str(Path.home() / ".local" / "bin"),
        str(Path.home() / ".cargo" / "bin"),
        "/opt/homebrew/bin",
        "/usr/local/bin",
    ]
    env["PATH"] = ":".join(extra_paths) + ":" + env.get("PATH", "")

    # 重定向到日志文件（非 DEVNULL），方便排查 server 启动/运行期错误。
    # _PID_DIR 可能还不存在（全新机器 / /tmp 被清理过），不建目录这里会直接
    # FileNotFoundError——watchdog 在「要重启 server」这条最需要它的路径上崩掉。
    log_path = _PID_DIR / "server_subprocess.log"
    try:
        log_path.parent.mkdir(parents=True, exist_ok=True)
        log_f = open(log_path, "a", buffering=1)  # 行缓冲，实时写
    except OSError:
        log_f = subprocess.DEVNULL
    proc = subprocess.Popen(
        cmd,
        cwd=str(project_root),
        stdout=log_f,
        stderr=subprocess.STDOUT,
        start_new_session=True,
        env=env,
    )
    logger.info("[Watchdog] Started server (pid=%d)", proc.pid)

    # 等待 server 启动成功（最多 30 秒）
    for _ in range(30):
        time.sleep(1)
        if _check_server_health(port):
            logger.info("[Watchdog] Server is up and healthy")
            return True
    logger.error("[Watchdog] Server failed to start within 30s")
    return False


def _check_lark_event_bus() -> bool:
    """检查 lark event bus 进程是否存活。"""
    try:
        import subprocess as sp
        result = sp.run(
            ["pgrep", "-f", "lark-cli event _bus"],
            capture_output=True, text=True, timeout=3,
        )
        return bool(result.stdout.strip())
    except Exception:
        return False


def watchdog_main(port: int = DEFAULT_PORT) -> None:
    """Watchdog 主循环：守护 server 进程。"""
    # 单实例：同一端口只允许一个 watchdog。拿不到锁说明已经有一个在盯这个端口，
    # 本进程直接退出——它的存在只会让 `watchdog.pid` 指向错的那个，并多一把
    # `_kill_server` 的枪（见 :func:`_acquire_watchdog_lock`）。
    if not _acquire_watchdog_lock(port):
        logger.info(
            "[Watchdog] 端口 %d 已有 watchdog 在运行（锁被占），本进程退出", port
        )
        return
    # 代码目录没了（worktree 被删）→ 立刻退役。它每次 `_start_server` 都会抛
    # FileNotFoundError，却因为端口上有别人监听又判「健康」，于是一直活着。
    if not _project_root_alive():
        logger.error("[Watchdog] 代码目录 %s 已不存在，退役", _project_root())
        _release_watchdog_lock()
        return

    pid = os.getpid()
    _write_pid(WATCHDOG_PID_FILE)
    # 记下监控端口，供 ensure_watchdog_running 复用前比对（见那里的说明）
    _write_watchdog_port(port)
    logger.info("[Watchdog] Watchdog started (pid=%d), monitoring server on port %d", pid, port)

    consecutive_failures = 0

    def _cleanup(signum, frame):
        _remove_pid_if(WATCHDOG_PID_FILE, pid)
        _remove_watchdog_port_if(port)
        _release_watchdog_lock()
        sys.exit(0)

    signal.signal(signal.SIGTERM, _cleanup)
    signal.signal(signal.SIGINT, _cleanup)

    # 启动后先等待一个周期，给 server 时间完成启动（绑端口）
    time.sleep(HEALTH_CHECK_INTERVAL)

    # 因为「被 launchd 拉起（ETHAN_NO_WATCHDOG=1）」以外的任何一次 serve 启动都会
    # 留下一个脱离会话的 watchdog，而它只认端口、不认「主人还在不在」，于是会出现：
    # 拉起它的那个 serve 早退出了，watchdog 却继续 ping 那个端口、发现没人监听、
    # 判定「server 死亡」并无限复活一个幽灵实例。
    # 实测代价：幽灵实例跑完整个 lifespan（scheduler/heartbeat 全起）与主实例双写
    # 同一个 DELETE 模式 sessions.db，把库锁死到连 SELECT 都 `database is locked`。
    #
    # 判据：**端口上原本就没有任何「主实例」在监听**时，才允许靠「连续 N 次复活
    # 失败」退役。启动时端口上已有监听者 = 这是个真在服役的实例，它的 crash 循环
    # 交给上层 supervisor 处理，watchdog 不轻易退役（否则一个正常跑几个月、偶发崩
    # 过的实例会被永久剥夺守护——非 launchd 场景下它就是唯一的 supervisor）。
    #
    # 注意不能只看「拉起失败」：幽灵场景下 `_start_server` 会**成功**拉起一个实例
    # 且 30s 内健康（它只是和主实例抢同一个 sessions.db），每次都算复活成功、计数
    # 一路清零，退役逻辑永远不触发——正是实测里 84 次无限重启的样子。所以判据的
    # 主项是「孤儿端口」，拉起失败只是加速退役的辅助项。
    started_orphan = not _port_in_use(port)
    _resurrect_failures = 0

    try:
      while True:
        try:
            healthy = _check_server_health(port)

            if healthy:
                if consecutive_failures > 0:
                    logger.info("[Watchdog] Server recovered after %d failures", consecutive_failures)
                consecutive_failures = 0
            else:
                # 区分「忙」和「死」：端口上还有监听进程 → 大概率只是事件循环被占住
                # （LLM 流式 / reindex / SQLite 忙等），重启反而会打断正在跑的任务、
                # 踢断桌面端连接。只有端口上彻底没人监听了才判定死亡并重启。
                if not _server_is_dead(port):
                    logger.warning(
                        "[Watchdog] Health check timed out but port %d still has a "
                        "listener — treating as busy, not restarting",
                        port,
                    )
                    consecutive_failures = 0
                else:
                    consecutive_failures += 1
                    logger.warning(
                        "[Watchdog] Server health check failed (%d/%d)",
                        consecutive_failures, MAX_FAILURES,
                    )

                    if consecutive_failures >= MAX_FAILURES:
                        logger.error("[Watchdog] Server unresponsive, restarting...")
                        _kill_server(port)
                        started_ok = _start_server(port)
                        consecutive_failures = 0

                        # 复活守卫：只统计「复活**失败**」——即拉起来了但 30s 内
                        # 始终没变健康。这才是「没人需要这个端口了」的信号
                        # （典型场景：拉起本 watchdog 的那个 serve 已退出/被换成
                        # launchd 托管的另一个端口实例）。继续硬复活只会不断制造
                        # 争抢同一 sessions.db 的幽灵实例，必须退役。
                        #
                        # 关键：**复活成功就清零**。否则计数变成累计值，一个正常
                        # 跑了几个月、偶发崩过 5 次的实例会永久失去守护——
                        # 那比它要修的问题更糟（非 launchd 场景下 watchdog 是唯一
                        # 的 supervisor，退役后就再没人重启它了）。
                        if started_ok:
                            if _resurrect_failures:
                                logger.info(
                                    "[Watchdog] 复活成功，重置连续复活失败计数"
                                    "（此前 %d 次）",
                                    _resurrect_failures,
                                )
                            _resurrect_failures = 0
                        else:
                            _resurrect_failures += 1
                            if started_orphan:
                                logger.warning(
                                    "[Watchdog] 本 watchdog 启动时端口 %d 上就没有任何"
                                    "监听者（判断为被遗留的孤儿 watchdog），本次重启只"
                                    "拉到 %d 次失败即退役",
                                    port,
                                    ORPHAN_RESURRECT_ATTEMPTS,
                                )
                            if _resurrect_failures >= (
                                ORPHAN_RESURRECT_ATTEMPTS
                                if started_orphan
                                else MAX_RESURRECT_ATTEMPTS
                            ):
                                logger.error(
                                    "[Watchdog] 已连续 %d 次拉起端口 %d 上的 server "
                                    "但均在 30s 内未能健康 —— 判定本 watchdog 的主人"
                                    "已不存在（可能是被替代的旧实例遗留），停止复活"
                                    "并退出，避免继续制造争抢同一 sessions.db 的"
                                    "重复实例。",
                                    _resurrect_failures,
                                    port,
                                )
                                _remove_pid_if(WATCHDOG_PID_FILE, pid)
                                _remove_watchdog_port_if(port)
                                _release_watchdog_lock()
                                sys.exit(0)

                        # 重启后等一个周期再检查
                        time.sleep(HEALTH_CHECK_INTERVAL)
                        continue

            # 顺便检查 lark event bus（如果 server 在，bus 不在说明可能静默断连）
            if healthy and not _check_lark_event_bus():
                logger.warning("[Watchdog] Lark event bus not found — server may need restart for reconnection")
                # 不立刻重启 server，因为 server 内部有重连逻辑
                # 但如果持续没有 bus，说明 server 的重连也失败了

        except Exception:
            logger.exception("[Watchdog] Check loop error")

        time.sleep(HEALTH_CHECK_INTERVAL)
    finally:
        # 主循环被打断（异常/测试里 monkeypatch sleep 抛错）时也要放锁，
        # 否则同进程内再进 watchdog_main 会被自己上一次留下的锁挡住。
        _remove_pid_if(WATCHDOG_PID_FILE, pid)
        _remove_watchdog_port_if(port)
        _release_watchdog_lock()


# ── 入口 ────────────────────────────────────────────────────────────


if __name__ == "__main__":
    import argparse
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(name)s] %(message)s",
        datefmt="%H:%M:%S",
    )
    parser = argparse.ArgumentParser(description="Ethan server watchdog")
    parser.add_argument("--daemon", action="store_true", help="Run as daemon")
    parser.add_argument("--port", type=int, default=DEFAULT_PORT, help="Server port to monitor")
    args = parser.parse_args()
    watchdog_main(port=args.port)
