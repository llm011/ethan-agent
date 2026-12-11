"""Computer Use 工具包：控制本机 macOS 桌面（截图/鼠标/键盘/窗口/AX）。

由原 1277 行的单文件按职责拆分：
- ``image``：截图 PNG→WebP 压缩
- ``sdk``：模式 1，cua-computer SDK 直连单例
- ``bridge``：模式 2，Docker/宿主机 bridge 检测与 TCP 客户端
- ``tool``：``ComputerUseTool`` 动作分发与两种执行路径

本门面 re-export 全部公开符号与历史私有符号，保持
``from ethan.tools.builtin.computer_use import ComputerUseTool``
以及测试里 ``cu._to_webp`` / ``cu._BridgeClient`` / ``cu._SDK_UNSUPPORTED``
等引用路径不变。单例状态（``_computer`` / ``_bridge_client``）的权威位置在
各自子模块，测试 patch 应指向 ``cu.sdk.*`` / ``cu.bridge.*``。
"""
from __future__ import annotations

import os  # noqa: F401  # 供 monkeypatch cu.os.path 使用

from . import bridge, image, sdk
from .bridge import (
    _bridge_client,
    _bridge_enabled,
    _bridge_lock,
    _BridgeClient,
    _ensure_docker_bridge_env,
    _get_bridge_client,
)
from .image import _to_webp
from .sdk import (
    _computer,
    _computer_init_failed,
    _computer_lock,
    _get_interface,
)
from .tool import _SDK_UNSUPPORTED, ComputerUseTool

__all__ = [
    "ComputerUseTool",
    "_SDK_UNSUPPORTED",
    "_BridgeClient",
    "_to_webp",
    "_bridge_enabled",
    "_ensure_docker_bridge_env",
    "_get_bridge_client",
    "_bridge_client",
    "_bridge_lock",
    "_get_interface",
    "_computer",
    "_computer_lock",
    "_computer_init_failed",
    "bridge",
    "image",
    "sdk",
    "os",
]
