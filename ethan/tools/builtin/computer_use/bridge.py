from __future__ import annotations

import asyncio
import json
import logging
import os
import socket

logger = logging.getLogger(__name__)

# ── 模式检测（纯检测，无副作用） ────────────────────────────────────────────

def _bridge_enabled() -> bool:
    """是否激活 bridge 模式（纯检测，无副作用）。"""
    if os.environ.get("CUA_BRIDGE_HOST"):
        return True
    return os.path.exists("/.dockerenv")


def _ensure_docker_bridge_env() -> None:
    """Docker 容器内设置 bridge 环境变量默认值（模块加载时调用一次）。"""
    if os.path.exists("/.dockerenv"):
        os.environ.setdefault("CUA_BRIDGE_HOST", "host.docker.internal")
        os.environ.setdefault("CUA_BRIDGE_PORT", "8000")


_ensure_docker_bridge_env()


# ── 模式 2: Bridge 客户端（Docker 容器） ────────────────────────────────────

class _BridgeClient:
    """通过 cua-bridge（TCP）连接宿主机 cua-driver 的客户端。

    纯 stdlib 实现，不需要 cua-computer 包。
    cua-driver 的 UDS 协议是请求-响应模式：客户端发 JSON 后必须半关闭，
    driver 才处理并返回响应。bridge 透明处理这个半关闭。
    """

    def __init__(self, host: str, port: int):
        self.host = host
        self.port = port
        # 自动检测的焦点窗口缓存（screenshot 时自动更新，click/type 等复用）
        self._focus_pid: int | None = None
        self._focus_window: int | None = None
        # 通过 set_focus 显式设置的焦点（持久，直到 clear_focus 清除）
        self._explicit_pid: int | None = None
        self._explicit_window: int | None = None

    def _call_sync(self, name: str, arguments: dict | None = None) -> dict:
        """同步 TCP 调用 cua-driver 工具，返回完整 JSON 响应。"""
        req = json.dumps({"method": "call", "name": name, "args": arguments or {}})
        s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        s.settimeout(30)  # 截图等操作可能较慢
        try:
            s.connect((self.host, self.port))
            s.sendall(req.encode())
            s.shutdown(socket.SHUT_WR)  # 半关闭：告诉 bridge 请求已发完
            chunks: list[bytes] = []
            while True:
                d = s.recv(65536)
                if not d:
                    break
                chunks.append(d)
            resp = b"".join(chunks).decode()
            return json.loads(resp)
        finally:
            try:
                s.close()
            except OSError:
                pass

    async def call(self, name: str, arguments: dict | None = None) -> dict:
        """异步包装（避免阻塞事件循环）。"""
        return await asyncio.to_thread(self._call_sync, name, arguments)

    def set_focus(self, pid: int, window_id: int | None = None) -> None:
        """显式设置焦点 pid/window（持久，直到 clear_focus 清除）。

        后续所有 ensure_focus() 都返回此 pid，不自动检测。
        """
        self._explicit_pid = pid
        self._explicit_window = window_id

    def clear_focus(self) -> None:
        """清除显式设置的焦点，回到自动检测模式。"""
        self._explicit_pid = None
        self._explicit_window = None

    async def ensure_focus(
        self,
        pid_override: int | None = None,
        window_override: int | None = None,
    ) -> tuple[int, int]:
        """获取焦点窗口的 (pid, window_id)。

        三级优先级：
        1. pid_override / window_override 参数（单次调用临时覆盖）
        2. set_focus() 显式设置的 pid（持久，直到 clear_focus）
        3. 自动检测：list_windows 找 z_index 最高的可见窗口（带缓存）

        cua-driver 的 click/type 等工具需要 pid 寻址。
        screenshot 时自动调用此方法，后续 click/type 复用缓存的 pid。
        """
        # 1. 单次覆盖（最高优先级）
        if pid_override is not None:
            return pid_override, window_override or 0

        # 2. 显式 set_focus（持久）
        if self._explicit_pid is not None:
            return self._explicit_pid, self._explicit_window or 0

        # 3. 自动检测（带缓存）
        if self._focus_pid is not None and self._focus_window is not None:
            return self._focus_pid, self._focus_window

        r = await self.call("list_windows")
        if not r.get("ok"):
            raise RuntimeError(f"list_windows 失败: {r.get('error', '?')}")

        sc = r.get("result", {}).get("structuredContent", {})
        windows = sc.get("windows", []) if isinstance(sc, dict) else sc
        if not windows:
            raise RuntimeError("未找到任何窗口，请确认宿主机有可见窗口")

        # 过滤可见窗口（is_on_screen=true），按 z_index 降序找最前台窗口
        visible = [
            w for w in windows
            if isinstance(w, dict) and w.get("is_on_screen") and w.get("pid")
        ]
        if not visible:
            # fallback: 取第一个有 pid 的窗口
            visible = [w for w in windows if isinstance(w, dict) and w.get("pid")]

        if not visible:
            raise RuntimeError("无法确定前台窗口的 pid")

        visible.sort(key=lambda w: w.get("z_index", 0), reverse=True)
        w = visible[0]
        self._focus_pid = w["pid"]
        self._focus_window = w.get("window_id", 0)

        return self._focus_pid, self._focus_window

    def invalidate_focus(self) -> None:
        """清除自动检测的焦点缓存（保留显式 set_focus pid）。

        窗口关闭/切换时调用——只清缓存，不撤销 set_focus 的持久设置。
        """
        self._focus_pid = None
        self._focus_window = None


_bridge_client: _BridgeClient | None = None
_bridge_lock = asyncio.Lock()


async def _get_bridge_client() -> _BridgeClient:
    """获取/创建 bridge 客户端单例（首次调用时验证连接）。"""
    global _bridge_client
    if _bridge_client is not None:
        return _bridge_client

    async with _bridge_lock:
        if _bridge_client is not None:
            return _bridge_client

        host = os.environ.get("CUA_BRIDGE_HOST", "")
        port = int(os.environ.get("CUA_BRIDGE_PORT", "8000"))
        client = _BridgeClient(host, port)

        # 验证连接
        r = await client.call("get_screen_size")
        if not r.get("ok"):
            raise RuntimeError(
                f"cua-bridge 连接失败 ({host}:{port}): {r.get('error', '?')}\n"
                "请确认宿主机已安装并启动 cua-bridge：\n"
                "  curl -fsSL https://raw.githubusercontent.com/llm011/ethan-agent/main/deploy/cua-bridge/install.sh | bash"
            )

        _bridge_client = client
        logger.info("[ComputerUse] bridge 已连接 %s:%s", host, port)
        return _bridge_client
