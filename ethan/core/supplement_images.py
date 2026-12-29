"""Validated, run-local images for native chat supplements (no durable payload)."""
from __future__ import annotations

import base64
import binascii
import io
from dataclasses import dataclass, field

from PIL import Image

MAX_IMAGES = 4
MAX_BYTES = 10 * 1024 * 1024
MAX_ENCODED = 4 * ((MAX_BYTES + 2) // 3 + MAX_IMAGES)
MAX_BODY = MAX_ENCODED + 128 * 1024
MAX_PIXELS = 16_000_000
MAX_SIDE = 8000
PRIVATE_IMAGE_ERROR = "无法确认补充图片已由当前模型完整处理；没有自动重发。"


_FORMATS = {"image/png": "PNG", "image/jpeg": "JPEG", "image/webp": "WEBP", "image/gif": "GIF", "image/bmp": "BMP"}


@dataclass(frozen=True)
class SupplementImage:
    media_type: str
    raw: bytes = field(repr=False)

    def model_payload(self) -> dict[str, str]:
        return {"media_type": self.media_type, "data": base64.b64encode(self.raw).decode("ascii")}


def validate_images(payload: object) -> list[SupplementImage]:
    """Validate the whole batch before handing it to a run. Never include input in errors."""
    if not isinstance(payload, list) or not 1 <= len(payload) <= MAX_IMAGES:
        raise ValueError("图片数量超出限制（每次 1 至 4 张）")
    encoded = 0
    size = 0
    pixels = 0
    assets = []
    for item in payload:
        if not isinstance(item, dict) or not isinstance(item.get("data"), str):
            raise ValueError("无效的图片格式")
        media = item.get("media_type")
        if not isinstance(media, str) or media not in _FORMATS:
            raise ValueError("不支持的图片类型")
        encoded += len(item["data"])
        if encoded > MAX_ENCODED:
            raise ValueError("图片总大小不得超过 10 MiB")
        try:
            raw = base64.b64decode(item["data"], validate=True)
        except (binascii.Error, ValueError):
            raise ValueError("无效的图片编码") from None
        size += len(raw)
        if size > MAX_BYTES:
            raise ValueError("图片总大小不得超过 10 MiB")
        try:
            with Image.open(io.BytesIO(raw), formats=[_FORMATS[media]]) as pic:
                pixels += pic.width * pic.height
                if pixels > MAX_PIXELS or max(pic.size) > MAX_SIDE:
                    raise ValueError("图片尺寸或总像素数超出限制")
                if getattr(pic, "is_animated", False):
                    raise ValueError("暂不支持动图")
                pic.verify()
            # Some formats only validate their compressed image data on load().
            with Image.open(io.BytesIO(raw), formats=[_FORMATS[media]]) as pic:
                pic.load()
        except (OSError, OverflowError, SyntaxError, Image.DecompressionBombError, Image.DecompressionBombWarning):
            raise ValueError("图片无效或尺寸超出限制") from None
        assets.append(SupplementImage(media, raw))
    return assets


@dataclass
class SupplementCompletion:
    done: bool = False
    finish_reason: str | None = None

    @property
    def verified(self) -> bool:
        return self.done and self.finish_reason in {"stop", "tool_calls"}
