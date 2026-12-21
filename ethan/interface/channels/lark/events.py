"""飞书 WebSocket 事件监听器（入口 + 生命周期）。

通过 `lark-cli event consume <EventKey>` 建立长连接，
无需公网 IP 和 Webhook 配置，ethan serve 启动时自动开始监听。

实现已拆分到同目录的子模块：
- lark_render：消息渲染（post / 卡片 content JSON）
- lark_send：收发 IO（client / 发送/编辑/删除/通知/图片）
- lark_stream：消息处理（命令路由 + Agent 流式回复）
本模块只保留事件消费循环和 start/stop，并 re-export 外部用到的符号
（api.py 用 start/stop_lark_listener，browser 模块用 send_lark_image 等）。
"""
import asyncio
import json
import logging
import shutil
import time

from ethan.interface.channels.lark.send import (  # re-export: 外部（browser/定时任务）依赖这些
    send_lark_image,
    send_lark_notification,
)

__all__ = [
    "start_lark_listener",
    "stop_lark_listener",
    "send_lark_notification",
    "send_lark_image",
]

logger = logging.getLogger(__name__)

_listeners: list[asyncio.Task] = []

# 杀子进程后等多久没退出就升级到 SIGKILL（秒）
_GROUP_TERM_TIMEOUT = 5


async def _terminate_proc_group(proc) -> None:
    """杀掉子进程及其整个进程组（SIGTERM → 探活 → SIGKILL 补刀）。

    lark-cli `event consume` 会再 fork 出 `event _bus` 孙子进程，真正握着飞书长连接。
    只 terminate() 直接子进程时，孙子会被 init 收养成孤儿（PPID=1）继续占着
    「一个 app 一个长连接订阅者」的名额，导致重启后新实例收不到任何事件。

    因为 spawn 时带了 start_new_session=True，子进程是进程组（兼会话）leader，
    pgid == pid。这里直接用 proc.pid 当 pgid 按组投递信号：
    - 不走 os.getpgid()：consume 退出被 asyncio 自动 reap 后 getpgid 会失败；
    - 即便 consume 已退，只要孙子还在组里，PGID 就不会被回收，killpg 仍精确命中整组。
    SIGTERM 后探活整组（killpg(pgid, 0) 只探测不发信号），还活着就 SIGKILL 补刀——
    这正是本函数要堵的「consume 先退、孙子赖着」孤儿场景。
    """
    import os
    import signal

    if proc is None:
        return
    pgid = proc.pid  # start_new_session 保证组 leader，pgid == pid

    def _killpg(sig: int) -> bool:
        try:
            os.killpg(pgid, sig)
            return True
        except ProcessLookupError:
            return False  # 整组已没了

    if not _killpg(signal.SIGTERM):
        return
    try:
        await asyncio.wait_for(proc.wait(), timeout=_GROUP_TERM_TIMEOUT)
    except Exception:
        pass  # 超时或 proc 已被 reap 都无妨，下面按整组探活决定是否补刀

    # consume 退出 ≠ 整组退出：孙子 _bus 可能装了 SIGTERM handler 慢慢优雅关，
    # 甚至脱离 consume 单独赖着。探一下整组是否还活着，还在就 SIGKILL 补刀。
    try:
        os.killpg(pgid, 0)
    except ProcessLookupError:
        return  # 整组已清空，无孤儿
    _killpg(signal.SIGKILL)
    try:
        await asyncio.wait_for(proc.wait(), timeout=_GROUP_TERM_TIMEOUT)
    except Exception:
        pass

# EventKey 常量：通过 lark-cli event list 获取
# 注意：card.action.trigger 需 lark-cli ≥ 1.0.58（PR #1528）且在飞书开发者后台开启该 Console Event。
_EVENT_KEYS = [
    "im.message.receive_v1",          # 收消息
    "im.message.reaction.created_v1", # 消息被加 reaction
    "card.action.trigger",            # 交互卡片按钮/表单回调（lark-cli ≥ 1.0.58）
    # "im.message.message_read_v1",   # 需在飞书开发者后台订阅后才能启用
    # "im.message.reaction.deleted_v1", # reaction 被删（可后续添加）
]


def _parse_consume_error(stderr_out: str) -> dict:
    """从 lark-cli `event consume` 的 stderr 提取错误 envelope。

    lark-cli 在失败时把 JSON 打在 stderr（前面可能还有 `[event] consuming as ...`
    等提示行），stdout 只输出事件。返回 error 对象；非错误输出返回空 dict。
    """
    lines = stderr_out.splitlines()
    for idx, line in enumerate(lines):
        if not line.lstrip().startswith("{"):
            continue
        try:
            data, _ = json.JSONDecoder().raw_decode("\n".join(lines[idx:]).lstrip())
        except json.JSONDecodeError:
            continue
        if isinstance(data, dict) and data.get("ok") is False:
            err = data.get("error")
            return err if isinstance(err, dict) else {}
    return {}


def _is_consumer_conflict(err: dict) -> bool:
    """single_consumer 的 EventKey 被其他进程占用（暂时冲突，可自行恢复）。"""
    return (
        err.get("type") == "validation"
        and err.get("subtype") == "failed_precondition"
        and "another consumer" in str(err.get("message", ""))
    )


def _is_not_subscribed(err: dict) -> bool:
    """EventKey 确实未在飞书开发者后台订阅（需要人工去后台勾选）。"""
    return (
        err.get("type") == "validation"
        and err.get("subtype") == "failed_precondition"
        and "not subscribed in console" in str(err.get("message", ""))
    )


async def _event_loop(event_key: str) -> None:
    """持续运行 lark-cli event consume <event_key>，断线自动重连。

    每个 EventKey 各跑一个本函数（在独立的 task 里），子进程挂了只重启自己，不影响其他 key。
    """
    import os

    # 先看渠道开关：停用后不再触发 lark-cli 自动安装，也不建立连接。
    from ethan.core.config import get_config
    cfg = get_config()
    lark_cfg = getattr(cfg, "lark", None)
    if lark_cfg and getattr(lark_cfg, "enabled", True) is False:
        logger.info("[Lark] channel disabled (lark.enabled=false) — skipping event listener")
        return

    lark_cli = shutil.which("lark-cli")
    if not lark_cli:
        # 镜像不再内置 lark-cli（插件化：由 plugin/channel 配置或此处自动补装）。
        # npm 安装放后台线程跑，不阻塞 lifespan 端口绑定；幂等，多个 event key
        # 并发触发由 lark_deps 的进程级 _INSTALL_LOCK 串行化。装不上仅本 listener 不工作。
        from ethan.core.config import get_config as _gcfg
        from ethan.interface.channels.lark.deps import ensure_lark_deps
        _lc = getattr(_gcfg(), "lark", None)
        logger.info("[Lark] lark-cli not found — auto-installing (brew/npm)...")
        status = await asyncio.to_thread(
            ensure_lark_deps,
            (_lc.app_id if _lc else "") or "",
            (_lc.app_secret if _lc else "") or "",
            triggered_by="serve",
        )
        lark_cli = shutil.which("lark-cli")
        if not lark_cli:
            detail = f": {status.last_error}" if status and status.last_error else ""
            logger.error("[Lark] lark-cli auto-install failed%s — event listener not started", detail)
            return

    if not lark_cfg or not lark_cfg.app_id or not lark_cfg.app_secret:
        logger.info("[Lark] app_id/app_secret not configured — skipping event listener")
        return

    logger.info("[Lark] Starting WebSocket event listener for %s via lark-cli...", event_key)

    # 确保 lark-cli 已绑定正确的 app（容器重启后 ~/.lark-cli/ 丢失时自动重建）
    from ethan.interface.channels.lark.deps import _lark_cli_current_app, _sync_lark_cli_app
    current_app = _lark_cli_current_app()
    if current_app != lark_cfg.app_id:
        logger.info("[Lark] Syncing lark-cli app config (current=%s, expected=%s)...",
                    current_app, lark_cfg.app_id)
        ok, err = _sync_lark_cli_app(lark_cfg.app_id, lark_cfg.app_secret)
        if not ok:
            logger.error("[Lark] Failed to sync lark-cli app: %s — event listener not started", err)
            return

    # 延迟导入 _dispatch，避免模块加载时拉起 lark_oapi（与原实现一致：lark_oapi 留给子进程）。
    from ethan.interface.channels.lark.stream import _dispatch

    backoff = 5
    while True:
        # lark-cli 把 stdin EOF 当退出信号。DEVNULL=/dev/null 立即 EOF；PIPE 在父端关闭时 EOF。
        # 正确做法：用 os.pipe()，把读端给子进程，写端留在父进程不关，子进程永远拿不到 EOF。
        r_fd = w_fd = -1
        proc = None
        connected_at = 0.0
        try:
            r_fd, w_fd = os.pipe()
            proc = await asyncio.create_subprocess_exec(
                lark_cli, "event", "consume", event_key,
                "--as", "bot",
                stdin=r_fd,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                # 自成一个进程组（与 ethan 主进程隔离），停止时按组杀，连同
                # lark-cli fork 出的 `event _bus` 孙子一起带走，不留孤儿。
                start_new_session=True,
            )
            os.close(r_fd)  # 子进程已继承读端，父进程关掉自己的副本
            r_fd = -1
            connected_at = time.monotonic()
            logger.info("[Lark] Connected to Feishu event bus for %s (pid=%s)", event_key, proc.pid)

            async for line in proc.stdout:
                raw = line.decode(errors="replace").strip()
                if not raw:
                    continue
                try:
                    data = json.loads(raw)
                except json.JSONDecodeError:
                    continue

                # Events have nested structure: data.event.message
                event = data.get("event", data)
                try:
                    await _dispatch(event_key, event)
                except Exception:
                    logger.exception("[Lark] _dispatch failed for %s", event_key)

            await proc.wait()
            # 读取 stderr 帮助诊断 lark-cli 退出原因
            stderr_out = ""
            if proc.stderr:
                stderr_bytes = await proc.stderr.read()
                stderr_out = stderr_bytes.decode(errors="replace").strip()
            # consume 的订阅/校验错误以 JSON envelope 输出在 stderr（不是 stdout），
            # 只有「确认未订阅」或参数无效才永久停止；consumer 被占用等暂时冲突退避重试。
            err = _parse_consume_error(stderr_out)
            if err.get("type") == "validation" and not _is_consumer_conflict(err):
                if _is_not_subscribed(err):
                    logger.error(
                        "[Lark] EventKey '%s' not subscribed in Feishu console — listener stopped.\n"
                        "  → 前往 https://open.feishu.cn → 你的应用 → [事件与回调] → [长连接] \n"
                        "    勾选事件：%s\n"
                        "  → 保存后无需重启，下次 ethan serve 启动时自动恢复监听。\n"
                        "  → 原始错误：%s",
                        event_key, event_key, err.get("message", "")
                    )
                    await _terminate_proc_group(proc)
                    return
                if err.get("subtype") == "invalid_argument":
                    logger.error(
                        "[Lark] EventKey '%s' consumer invalid configuration — listener stopped: %s",
                        event_key, err.get("message", ""),
                    )
                    await _terminate_proc_group(proc)
                    return
                # 未知的 failed_precondition / 其它 prerequisite：按暂时错误退避重试，
                # 不要因为新增的前置条件就误停监听器。
                logger.warning(
                    "[Lark] EventKey '%s' validation failed (%s); retrying in %ss: %s",
                    event_key, err.get("subtype", ""), backoff, err.get("message", ""),
                )
            elif _is_consumer_conflict(err):
                logger.warning(
                    "[Lark] EventKey '%s' consumer busy (another consumer is running); retrying in %ss: %s",
                    event_key, backoff, err.get("message", ""),
                )
            elif stderr_out:
                logger.warning("[Lark] Event stream for %s ended (exit=%s), stderr: %s",
                               event_key, proc.returncode, stderr_out[:500])
            else:
                logger.warning("[Lark] Event stream for %s ended (exit=%s), reconnecting in %ss...",
                               event_key, proc.returncode, backoff)

        except asyncio.CancelledError:
            logger.info("[Lark] Event listener for %s cancelled.", event_key)
            # 必须杀掉整个进程组，否则 lark-cli 的 `event _bus` 孙子进程会被 init 收养成
            # 孤儿（PPID=1），继续占着飞书 WebSocket 订阅名额，重启后新进程收不到任何事件。
            await _terminate_proc_group(proc)
            return
        except Exception:
            logger.exception("[Lark] Event listener for %s crashed, reconnecting in %ss...", event_key, backoff)
        finally:
            # 关闭写端（向子进程发 EOF），确保子进程能退出
            if r_fd != -1:
                try:
                    os.close(r_fd)
                except OSError:
                    pass
            try:
                os.close(w_fd)
            except OSError:
                pass

        # 稳定运行过一段时间才清零退避；consumer 冲突/启动即退则继续指数退避，
        # 否则每次“启动成功”都会把 backoff 重置回 5s，冲突时变成每 5s 刷一次日志。
        if connected_at and time.monotonic() - connected_at >= 30:
            backoff = 5
        await asyncio.sleep(backoff)
        backoff = min(backoff * 2, 60)


_listener_app_id = ""


async def _start_listener_group(app_id: str) -> None:
    from .bus_lifecycle import stop_idle_bus
    await stop_idle_bus(app_id)
    tasks = [asyncio.create_task(_event_loop(key)) for key in _EVENT_KEYS]
    try:
        await asyncio.gather(*tasks)
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)


def start_lark_listener() -> None:
    """在当前 event loop 中启动飞书事件监听器（FastAPI startup 时调用）。

    为 _EVENT_KEYS 里每个 EventKey 各起一个 _event_loop task，独立断线重连、互不影响。
    多次调用幂等：已有 task 在跑则直接返回。
    """
    global _listeners, _listener_app_id
    if _listeners and any(not t.done() for t in _listeners):
        return
    from ethan.core.config import get_config
    cfg = getattr(get_config(), "lark", None)
    if cfg is not None and getattr(cfg, "enabled", True) is False:
        logger.info("[Lark] channel disabled (lark.enabled=false) — not starting event listener")
        return
    _listener_app_id = getattr(cfg, "app_id", "") if cfg else ""
    _listeners = [asyncio.create_task(_start_listener_group(_listener_app_id))]
    logger.info("[Lark] Event listener tasks created: %s", ", ".join(_EVENT_KEYS))


def stop_lark_listener() -> None:
    """停止飞书事件监听器（FastAPI shutdown 时调用）。取消所有子 task。
    注意：此函数只发取消信号。调用方须 await _wait_lark_listener_stopped() 等子进程真正退出，
    否则 lark-cli 孤儿进程会继续占着飞书 WebSocket，重启后新进程无法连接。"""
    global _listeners
    for t in _listeners:
        if not t.done():
            t.cancel()


async def _wait_lark_listener_stopped() -> None:
    """等待所有 _event_loop task 完成（含子进程退出）。在 stop_lark_listener 之后调用。"""
    global _listeners
    if _listeners:
        await asyncio.gather(*_listeners, return_exceptions=True)
        from .bus_lifecycle import stop_idle_bus
        await stop_idle_bus(_listener_app_id)
    _listeners = []
