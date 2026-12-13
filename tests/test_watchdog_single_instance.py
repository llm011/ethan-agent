"""watchdog 单实例 + launchd 感知 + 孤儿退役（2026-12-13 实测事故的回归）。

事故现场：同一台机器上 3 个 watchdog 同时盯 8900（`watchdog.pid` 只记最后一个，
另外两个对 `ensure_watchdog_running` 完全不可见），每个都握着 `_kill_server` 的
端口扫描 + SIGKILL；其中两个把 launchd 刚拉起来的健康实例杀掉再自己拉一个，
`ethan serve` 绑端口一直 Errno 48。根因是 watchdog **没有任何单实例保护**，
`watchdog_main` 开头就是无条件 `_write_pid`。

这里钉住四件事：
1. 同一端口只允许一个 watchdog（flock，拿不到立刻退出）；
2. pid / port 文件只由持有者改（退出、停别人时都不许动别人的）；
3. launchd 托管的端口（XPC_SERVICE_NAME）不 kill、不拉起、不计入复活守卫；
4. 代码目录没了（worktree 被删）→ 立刻退役，而不是每次检查抛 FileNotFoundError。
"""
from __future__ import annotations

import os
import signal

import pytest

from ethan import watchdog as w


@pytest.fixture()
def pid_dir(tmp_path, monkeypatch):
    monkeypatch.setattr(w, "_PID_DIR", tmp_path)
    monkeypatch.setattr(w, "SERVER_PID_FILE", tmp_path / "server.pid")
    monkeypatch.setattr(w, "WATCHDOG_PID_FILE", tmp_path / "watchdog.pid")
    monkeypatch.setattr(w, "WATCHDOG_PORT_FILE", tmp_path / "watchdog.port")
    w._WATCHDOG_LOCK_FDS.clear()
    yield tmp_path
    for fd in w._WATCHDOG_LOCK_FDS:
        try:
            os.close(fd)
        except OSError:
            pass
    w._WATCHDOG_LOCK_FDS.clear()


# ── 单实例锁 ────────────────────────────────────────────────────────


def test_lock_acquired_once_and_blocks_second(pid_dir):
    assert w._acquire_watchdog_lock(8900) is True
    # 同一个进程内重复拿同一端口：flock 是 per-fd 的，新 fd 抢不到已持有的锁。
    assert w._acquire_watchdog_lock(8900) is False


def test_lock_is_per_port(pid_dir):
    assert w._acquire_watchdog_lock(8900) is True
    assert w._acquire_watchdog_lock(8981) is True, "不同端口的 watchdog 互不影响"


def test_lock_file_records_holder_pid(pid_dir):
    w._acquire_watchdog_lock(8900)
    assert (pid_dir / "watchdog-8900.lock").read_text().strip() == str(os.getpid())


def test_second_watchdog_exits_without_touching_pid_files(pid_dir, monkeypatch):
    """拿不到锁的 watchdog 必须立刻退出，且不能覆盖别人的 pid / port 文件。"""
    w._acquire_watchdog_lock(8900)
    w.WATCHDOG_PID_FILE.write_text("424242")
    w._write_watchdog_port(8900)

    started = []
    monkeypatch.setattr(w, "_write_pid", lambda f: started.append(f))

    w.watchdog_main(port=8900)

    assert started == [], "第二个 watchdog 不该写 pid 文件"
    assert w.WATCHDOG_PID_FILE.read_text() == "424242"
    assert w._read_watchdog_port() == 8900


def test_retired_watchdog_leaves_files_alone(pid_dir, monkeypatch):
    """代码目录没了 → 退役，同样不许动别人的 pid / port 文件。"""
    w.WATCHDOG_PID_FILE.write_text("424242")
    w._write_watchdog_port(8900)
    monkeypatch.setattr(w, "_project_root_alive", lambda: False)

    w.watchdog_main(port=8900)

    assert w.WATCHDOG_PID_FILE.read_text() == "424242"
    assert w._read_watchdog_port() == 8900


def test_lock_probe_detects_foreign_holder(pid_dir):
    """探测只读不占：别的进程持锁时返回 True，本进程自己持锁时也返回 True
    （探测不能破坏已有持有者）。"""
    assert w._watchdog_lock_held(8900) is False
    assert w._acquire_watchdog_lock(8900) is True
    assert w._watchdog_lock_held(8900) is True, "持锁者被探测挤掉了"
    w._release_watchdog_lock()
    assert w._watchdog_lock_held(8900) is False


def test_ensure_reuses_when_lock_held_even_if_pid_file_missing(pid_dir, monkeypatch):
    """pid 文件丢了/指向死进程，但锁还在 → 必须复用，不许再拉一个。

    否则新拉起的 watchdog 抢不到锁立刻退出，pid 文件还是没有，下一轮 heartbeat
    又拉一个——变成每 tick 造一个注定失败的进程。
    """
    assert w._acquire_watchdog_lock(8900) is True
    spawned = []
    monkeypatch.setattr(w.subprocess, "Popen", lambda *a, **kw: spawned.append(a))
    killed = []
    monkeypatch.setattr(w, "_stop_watchdog", lambda pid: killed.append(pid))

    w.ensure_watchdog_running(port=8900)

    assert spawned == [], "锁被占时不该再拉起 watchdog"
    assert killed == [], "锁被占时不该去 kill"
    w._release_watchdog_lock()


def test_ensure_spawns_when_no_lock_and_no_pid(pid_dir, monkeypatch):
    spawned = []
    monkeypatch.setattr(w.subprocess, "Popen", lambda *a, **kw: spawned.append(a) or type(
        "P", (), {"pid": 4242})())
    w.ensure_watchdog_running(port=8900)
    assert len(spawned) == 1


def test_check_health_does_not_spawn_when_lock_held(pid_dir, monkeypatch):
    assert w._acquire_watchdog_lock(8900) is True
    spawned = []
    monkeypatch.setattr(w.subprocess, "Popen", lambda *a, **kw: spawned.append(a))
    w.check_watchdog_health(port=8900)
    assert spawned == []
    w._release_watchdog_lock()


def test_project_root_alive_detects_deleted_worktree(monkeypatch, tmp_path):
    """worktree 被删后，已跑起来的进程仍握着模块，但目录不在了。"""
    gone = tmp_path / "deleted-worktree"
    monkeypatch.setattr(w, "_project_root", lambda: gone)
    assert w._project_root_alive() is False
    gone.mkdir()
    assert w._project_root_alive() is True


# ── pid / port 文件归属 ─────────────────────────────────────────────


def test_remove_pid_if_only_removes_own(pid_dir):
    w.WATCHDOG_PID_FILE.write_text("424242")
    w._remove_pid_if(w.WATCHDOG_PID_FILE, 999)
    assert w.WATCHDOG_PID_FILE.read_text() == "424242"
    w._remove_pid_if(w.WATCHDOG_PID_FILE, 424242)
    assert not w.WATCHDOG_PID_FILE.exists()


def test_remove_port_if_only_removes_own(pid_dir):
    w._write_watchdog_port(8900)
    w._remove_watchdog_port_if(8981)
    assert w._read_watchdog_port() == 8900
    w._remove_watchdog_port_if(8900)
    assert w._read_watchdog_port() is None


def test_cleanup_signal_keeps_foreign_files(pid_dir, monkeypatch):
    """SIGTERM 的 _cleanup 只能删自己的那份。

    直接跑 watchdog_main 会进无限循环，这里只验证 handler 的行为：让它自己拿锁、
    写文件，然后让「另一个 watchdog」接管 pid / port 文件，再触发 cleanup。
    （不能在测试里预先拿锁——同进程内新 fd 抢不到已持有的 flock，watchdog_main
    会按设计直接退出，handler 也就不会注册。）
    """
    captured = {}

    class _Stop(Exception):
        pass

    def _fake_signal(signum, handler):
        captured[signum] = handler

    monkeypatch.setattr(w.signal, "signal", _fake_signal)
    # 让主循环在第一轮就退出（sleep 抛异常），只为了拿到注册好的 handler。
    monkeypatch.setattr(w.time, "sleep", lambda s: (_ for _ in ()).throw(_Stop()))
    with pytest.raises(_Stop):
        w.watchdog_main(port=8900)

    assert signal.SIGTERM in captured, "SIGTERM handler 没注册"
    # 另一个 watchdog 接管了这两个文件
    w.WATCHDOG_PID_FILE.write_text("424242")
    w._write_watchdog_port(8981)
    cleanup = captured[signal.SIGTERM]
    with pytest.raises(SystemExit):
        cleanup(signal.SIGTERM, None)
    assert w.WATCHDOG_PID_FILE.read_text() == "424242", "别人的 pid 文件被删了"
    assert w._read_watchdog_port() == 8981, "别人的 port 文件被删了"


# ── launchd 感知 ────────────────────────────────────────────────────


def test_launchd_managed_detection(monkeypatch):
    def _ps(stdout: str):
        class _R:
            pass
        r = _R()
        r.stdout = stdout
        return r

    monkeypatch.setattr(w.subprocess, "run", lambda *a, **kw: _ps(
        "XPC_SERVICE_NAME=com.ethan.agent PATH=/usr/bin"))
    assert w._is_launchd_managed(123) is True

    monkeypatch.setattr(w.subprocess, "run", lambda *a, **kw: _ps(
        "PATH=/usr/bin ETHAN_NO_WATCHDOG=1"))
    assert w._is_launchd_managed(123) is False


def test_launchd_detection_failure_is_not_managed(monkeypatch):
    """探测失败按「不归 launchd 管」处理：宁可退回旧行为，也不能让 watchdog
    因为一次 ps 抖动就放弃守护职责。"""
    def _boom(*a, **kw):
        raise OSError("ps unavailable")
    monkeypatch.setattr(w.subprocess, "run", _boom)
    assert w._is_launchd_managed(123) is False


def test_kill_server_refuses_launchd_managed_port(pid_dir, monkeypatch):
    killed = []
    monkeypatch.setattr(w, "_listener_pids", lambda port: [777])
    monkeypatch.setattr(w, "_is_launchd_managed", lambda pid: True)
    monkeypatch.setattr(w.os, "kill", lambda pid, sig: killed.append((pid, sig)))
    w._write_pid(w.SERVER_PID_FILE)

    w._kill_server(8900)

    assert killed == [], "launchd 托管的实例被 kill 了"
    assert w.SERVER_PID_FILE.exists(), "server.pid 不该被动"


def test_kill_server_still_kills_unmanaged(pid_dir, monkeypatch):
    killed = []
    monkeypatch.setattr(w, "_listener_pids", lambda port: [777])
    monkeypatch.setattr(w, "_is_launchd_managed", lambda pid: False)
    monkeypatch.setattr(w.os, "kill", lambda pid, sig: killed.append((pid, sig)))
    monkeypatch.setattr(w.time, "sleep", lambda s: None)
    monkeypatch.setattr(w, "_wait_port_released", lambda port, timeout=10.0: True)
    w._write_pid(w.SERVER_PID_FILE)
    server_pid = w._read_pid(w.SERVER_PID_FILE)

    w._kill_server(8900)

    assert (server_pid, signal.SIGKILL) in killed
    assert (777, signal.SIGKILL) in killed
    assert not w.SERVER_PID_FILE.exists()


def test_start_server_refuses_launchd_managed_port(monkeypatch):
    """端口归 launchd 管时 watchdog 不拉起 server（它只会绑不上端口并双写 db）。"""
    popped = []
    monkeypatch.setattr(w, "_check_server_health", lambda port: False)
    monkeypatch.setattr(w, "_port_is_launchd_managed", lambda port: True)
    monkeypatch.setattr(w.subprocess, "Popen", lambda *a, **kw: popped.append(a))

    assert w._start_server(8900) is False
    assert popped == []


def test_start_server_marks_child_with_narrow_flag(pid_dir, monkeypatch):
    """watchdog 拉起的子 server 必须带 ETHAN_WATCHDOG_CHILD=1。

    它只关「写 server.pid / 再拉一个 watchdog」这一件事。**不能**用
    ETHAN_NO_WATCHDOG=1：那个开关还门控「同 sessions.db 冲突」守卫与 lark 事件
    总线收尾，关掉它等于把 #374 修过的双写问题放回来。
    """
    captured = {}

    def _fake_popen(cmd, **kw):
        captured["env"] = kw.get("env") or {}
        raise RuntimeError("stop here")

    monkeypatch.setattr(w, "_check_server_health", lambda port: False)
    monkeypatch.setattr(w, "_port_is_launchd_managed", lambda port: False)
    monkeypatch.setattr(w.subprocess, "Popen", _fake_popen)
    monkeypatch.setenv("ETHAN_NO_WATCHDOG", "")  # 父进程环境不带也不能漏

    with pytest.raises(RuntimeError):
        w._start_server(8900)

    assert captured["env"]["ETHAN_WATCHDOG_CHILD"] == "1"
    assert captured["env"].get("ETHAN_NO_WATCHDOG") != "1", \
        "子 server 仍需保留 DB 冲突守卫与 lark 收尾"


def test_listener_pids_parses_lsof(monkeypatch):
    class _R:
        stdout = "123\n456\n"
    monkeypatch.setattr(w.subprocess, "run", lambda *a, **kw: _R())
    assert w._listener_pids(8900) == [123, 456]


def test_listener_pids_tolerates_garbage(monkeypatch):
    class _R:
        stdout = "not-a-pid\n"
    monkeypatch.setattr(w.subprocess, "run", lambda *a, **kw: _R())
    assert w._listener_pids(8900) == []
