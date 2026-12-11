from __future__ import annotations

import asyncio
import logging
from typing import Any

logger = logging.getLogger(__name__)

# ── 模式 1: SDK 直连（宿主机原生） ──────────────────────────────────────────

_computer: Any = None
_computer_lock: asyncio.Lock | None = None
_computer_init_failed: bool = False


async def _get_interface():
    """获取 cua Computer 接口（懒连接）。

    ImportError（包未安装）→ 永久标记，不重试。
    连接失败（cua-driver 没起）→ 每次调用都重试，方便用户启动 driver 后立即可用。
    """
    global _computer, _computer_lock, _computer_init_failed

    if _computer_lock is None:
        _computer_lock = asyncio.Lock()

    async with _computer_lock:
        if _computer_init_failed:
            raise RuntimeError(
                "cua-computer 包未安装。请运行：uv add cua-computer"
            )
        if _computer is not None:
            return _computer.interface

        try:
            from computer import Computer  # noqa: PLC0415
        except ImportError:
            _computer_init_failed = True  # 包不存在，永久标记
            raise RuntimeError(
                "cua-computer 包未安装。请运行：uv add cua-computer"
            )

        try:
            c = Computer(use_host_computer_server=True, api_port=8000, verbosity=0, telemetry_enabled=False)
            await c.run()
            _computer = c
            logger.info("[ComputerUse] 已连接 cua-driver (localhost:8000)")
            return _computer.interface
        except Exception as e:
            # 连接失败不永久标记——driver 没起时 _computer 保持 None，
            # 下次调用会重新尝试，用户启动 driver 后无需重启 ethan。
            raise RuntimeError(
                f"无法连接 cua-driver (localhost:8000)：{e}\n"
                "请先安装并启动 cua-driver：\n"
                "  curl -fsSL https://raw.githubusercontent.com/trycua/cua/main/libs/cua-driver/scripts/install.sh | bash\n"
                "  cua-driver serve"
            ) from e
