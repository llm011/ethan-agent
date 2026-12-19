"""截图回传(方案 Q5):CDP base64 → 落临时目录 → 返回路径,渠道无关。

  - 飞书:复用 send_lark_image(只认本地路径),零改动。
  - Web:经 /api/browser/shot/{name} 文件路由读取。
截图是过程性临时文件，落 /tmp/ethan-browser-shots/<user>/；idle sweep 按用户清理
超龄截图并控制总量上限，不在用户数据目录留长期文件。
"""
from __future__ import annotations

import base64
import json
import logging
import time
from pathlib import Path

logger = logging.getLogger("ethan.browser")

_MAX_AGE_SECONDS = 30 * 60  # 截图保留 30min(需活到飞书上传完成)
_MAX_FILES = 200  # 总量上限
# 临时目录：不写进用户数据目录，避免过程性截图长期占用 profile 空间
SHOTS_DIR = Path("/tmp/ethan-browser-shots")
PDFS_DIR = Path("/tmp/ethan-browser-pdfs")


def _safe_user_segment(user_id: str | None) -> str:
    from ethan.core.context import get_user_id

    uid = get_user_id() if user_id is None else user_id
    cleaned = "".join(ch if ch.isalnum() or ch in "-_" else "_" for ch in (uid or ""))
    return cleaned or "default"


def shots_dir(user_id: str | None = None) -> Path:
    """当前（或指定）用户的截图目录，按用户隔离，避免跨 profile 读取/误删。"""
    d = SHOTS_DIR / _safe_user_segment(user_id)
    d.mkdir(parents=True, exist_ok=True)
    return d


def pdfs_dir() -> Path:
    PDFS_DIR.mkdir(parents=True, exist_ok=True)
    return PDFS_DIR


async def save_screenshot(result: dict | None) -> str:
    """把 CDP 截图结果落盘,返回 JSON {path, format}。

    扩展返回的是整个 page 结果,截图数据在嵌套的 result["screenshot"]["data"]。
    同时兼容顶层直接给 data 的形式。
    默认 webp 格式（比 png 小 60-70%,CDP 原生支持）。
    """
    result = result or {}
    shot = result.get("screenshot")
    src = shot if isinstance(shot, dict) else result
    data_b64 = src.get("data") or src.get("base64") or src.get("dataUrl")
    fmt = src.get("format") or result.get("format", "webp")
    if not data_b64:
        return json.dumps({"error": "扩展未返回截图数据", "raw": result}, ensure_ascii=False)
    # 兼容 data:image/png;base64,xxx 形式
    if isinstance(data_b64, str) and "," in data_b64 and data_b64.strip().startswith("data:"):
        data_b64 = data_b64.split(",", 1)[1]
    try:
        raw = base64.b64decode(data_b64)
    except (ValueError, TypeError) as e:
        return json.dumps({"error": f"截图解码失败: {e}"}, ensure_ascii=False)

    d = shots_dir()
    name = f"shot-{int(time.time() * 1000)}.{fmt}"
    path = d / name
    path.write_bytes(raw)
    return json.dumps({"path": str(path), "name": name, "format": fmt}, ensure_ascii=False)


def _cleanup_dir(d: Path) -> None:
    now = time.time()
    files = sorted(d.glob("shot-*"), key=lambda p: p.stat().st_mtime)
    for p in list(files):
        try:
            if now - p.stat().st_mtime > _MAX_AGE_SECONDS:
                p.unlink(missing_ok=True)
                files.remove(p)
        except OSError:
            pass
    # 总量上限:删最旧的
    excess = len(files) - _MAX_FILES
    for p in files[:max(0, excess)]:
        try:
            p.unlink(missing_ok=True)
        except OSError:
            pass


def cleanup_shots(user_id: str | None = None) -> None:
    """删超龄截图 + 超出总量上限的最旧文件。

    ``user_id`` 指定时只清该用户；不指定时由后台 idle sweep 调用，逐用户目录清理
    并只清理「未归属到任何现有用户」的旧顶层文件（兼容升级前的旧目录布局）。
    """
    if user_id is not None:
        try:
            _cleanup_dir(shots_dir(user_id))
        except Exception:
            return
        return
    try:
        root = SHOTS_DIR
        if not root.is_dir():
            return
        # 兼容升级前未分目录的顶层 shot-* 文件（glob 不会匹配用户子目录）
        _cleanup_dir(root)
        for child in root.iterdir():
            if child.is_dir():
                try:
                    _cleanup_dir(child)
                except Exception:
                    continue
    except Exception:
        return
