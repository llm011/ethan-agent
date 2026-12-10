"""服务端日志按天轮转配置。

为什么需要这个模块：服务由 launchd 托管，stdout/stderr 被直接重定向到
``~/.ethan/logs/api.{out,err}.log``。这两个文件本身不会轮转 —— uvicorn 的
access log 通过 ``log_config`` 挂的是 ``StreamHandler(sys.stdout)``，走 fd 1，
**不经过任何 Python logging handler**，所以进程内给 ``ethan`` logger 配什么
轮转都覆盖不到它。前端轮询（``/api/health``、``/api/poll``）是主要增长来源，
实测不轮转会攒到数百 MB。

所以在「写日志的地方」处理：给 uvicorn 传自定义 ``log_config``，把 access /
default 两个 handler 换成 ``TimedRotatingFileHandler``，``ethan`` logger 也挂一个
（各自独立文件，原因见 ``build_log_config``）。这样：

- 按天轮转由 logging 自己完成，不需要外部定时任务，也不需要重启服务；
- launchd 那两个 fd 仍然重定向到 ``api.{out,err}.log``，但进程内不再往它们写，
  ``keepalive`` 依赖文件名而非 inode，不会出现「进程继续往旧 inode 写」。

**不用 copytruncate**：``TimedRotatingFileHandler`` 内部是 rename + 新建，
进程自己的 fd 在 rename 之后跟着走，不会丢日志。

**文件对应关系**：

- ``api.out.log`` —— uvicorn access log（前端轮询刷屏的那个，就是它撑到 245MB）
- ``api.err.log`` —— ``ethan`` 业务日志（原有排错习惯 ``tail -f`` 不用改）
- ``uvicorn.err.log`` —— uvicorn 自身 + 未配置 handler 的第三方库 warning
"""
from __future__ import annotations

import copy
import logging
import logging.handlers
from pathlib import Path
from typing import Any

from ethan.core.config import CONFIG_DIR

# 归档文件名形如 api.out.log.2026-12-11（TimedRotatingFileHandler 的 date suffix）
_LOG_DIR_NAME = "logs"
_RETENTION_DAYS = 14


def logs_dir() -> Path:
    """日志目录（随 ETHAN_DATA_DIR 走，不写死 ~/.ethan）。"""
    return CONFIG_DIR / _LOG_DIR_NAME


def _ensure_dir() -> Path:
    """确保日志目录存在。

    ``delay=True`` 只推迟「建文件」，不会建目录；目录缺失时首次写入会抛
    FileNotFoundError。放在模块内部而不是让调用方记得 mkdir，避免顺序依赖。
    """
    directory = logs_dir()
    directory.mkdir(parents=True, exist_ok=True)
    return directory


def _rotating_handler(filename: str, formatter: str) -> dict[str, Any]:
    """构造一个按天轮转的 file handler 配置。

    ``when="midnight"`` 在本地时区 0 点切分；``backupCount`` 控制保留天数。
    ``delay=True`` 让文件在第一次写入时才创建，避免启动期就产生空文件。
    """
    _ensure_dir()
    return {
        "class": "logging.handlers.TimedRotatingFileHandler",
        "formatter": formatter,
        "filename": str(logs_dir() / filename),
        "when": "midnight",
        "interval": 1,
        "backupCount": _RETENTION_DAYS,
        "encoding": "utf-8",
        "delay": True,
        "utc": False,
    }


def build_log_config() -> dict[str, Any]:
    """返回传给 ``uvicorn.run(log_config=...)`` 的配置。

    在 uvicorn 默认配置基础上只改 handler：``default`` 写 ``uvicorn.err.log``，
    ``access`` 写 ``api.out.log``。

    **每个文件只挂一个 handler。** 实测两个 ``TimedRotatingFileHandler`` 指向同一
    个路径时，先动手的那个把文件 rename 走并新建，后一个 ``doRollover()`` 发现
    ``baseFilename`` 已经不存在、直接 return —— 它的 stream 还指着被 rename 走的
    旧 inode，于是后续日志写进归档文件，新文件里只剩先动手那个 handler 的内容。
    跨天那一刻两个 handler 都会触发 rollover，必然有一方的日志错位。所以 uvicorn
    的 ``default`` 和 ``ethan`` logger（见 ``configure_ethan_logger``）各自独立文件。

    root 兜底：第三方库（apscheduler 等）没显式配 handler 的 warning 原本会走
    lastResort 打到 stderr → launchd 的 api.err.log。现在也进轮转文件，保证
    「所有日志都在轮转体系内」，launchd 那两个 fd 只剩进程崩溃前的输出。
    """
    from uvicorn.config import LOGGING_CONFIG

    config = copy.deepcopy(LOGGING_CONFIG)
    config["handlers"]["default"] = _rotating_handler("uvicorn.err.log", "default")
    config["handlers"]["access"] = _rotating_handler("api.out.log", "access")
    config["root"] = {"handlers": ["default"], "level": "WARNING"}
    return config


def configure_ethan_logger() -> None:
    """把 ``ethan`` logger 的 handler 换成按天轮转的 file handler。

    必须在 lifespan 早期调用。lifespan 里原有代码只在 ``handlers`` 为空时加
    ``StreamHandler``，所以这里要先清空再加，否则会双写。

    ``propagate=False`` 保持原语义：不冒泡到 root，避免重复打印。
    """
    _ensure_dir()
    ethan_logger = logging.getLogger("ethan")
    for old in list(ethan_logger.handlers):
        ethan_logger.removeHandler(old)
        # 只关我们自己创建的，测试里注入的 fake handler 不该被 close
        if getattr(old, "_ethan_owned", False):
            old.close()

    handler = logging.handlers.TimedRotatingFileHandler(
        logs_dir() / "api.err.log",
        when="midnight",
        interval=1,
        backupCount=_RETENTION_DAYS,
        encoding="utf-8",
        delay=True,
        utc=False,
    )
    handler._ethan_owned = True  # type: ignore[attr-defined]
    handler.setFormatter(logging.Formatter("%(asctime)s [%(name)s] %(message)s", "%H:%M:%S"))
    ethan_logger.addHandler(handler)
    ethan_logger.setLevel(logging.INFO)
    ethan_logger.propagate = False
