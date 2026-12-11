from __future__ import annotations

import base64
import logging

logger = logging.getLogger(__name__)

# ── 图片压缩辅助 ────────────────────────────────────────────────────────────

def _to_webp(png_b64: str) -> tuple[str, str]:
    """PNG base64 → WebP base64（quality=75）。

    Pillow 不可用时回退 PNG。返回 (b64_data, media_type)。
    """
    try:
        from io import BytesIO  # noqa: PLC0415

        from PIL import Image  # noqa: PLC0415
    except ImportError:
        return png_b64, "image/png"

    try:
        png_bytes = base64.b64decode(png_b64)
        img = Image.open(BytesIO(png_bytes))
        buf = BytesIO()
        img.save(buf, format="WEBP", quality=75)
        webp_b64 = base64.b64encode(buf.getvalue()).decode()
        return webp_b64, "image/webp"
    except Exception as e:
        logger.warning("[ComputerUse] WebP 压缩失败，回退 PNG: %s", e)
        return png_b64, "image/png"
