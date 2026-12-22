"""飞书 lark_oapi client 构建。"""
from __future__ import annotations


def _lark_client():
    """构建 lark_oapi client，未配置返回 None。"""
    import lark_oapi as lark

    from ethan.core.config import get_config
    lark_cfg = getattr(get_config(), "lark", None)
    if not lark_cfg or not lark_cfg.app_id:
        return None
    return (
        lark.Client.builder()
        .app_id(lark_cfg.app_id)
        .app_secret(lark_cfg.app_secret)
        .build()
    )


# ── bot 身份解析（open_id + 显示名）──────────────────────────────────────────
# mention_only 过滤必须知道「本 bot 是谁」，否则群里 @ 别人也会误触发。
# 飞书 /open-apis/bot/v3/info 返回 bot 的 open_id 与 app_name；按 app_id 缓存，
# 避免每条群消息都打一次 API。配置里显式填了 bot_open_id / bot_name 时优先用配置。
_bot_identity_cache: dict[str, tuple[str, str]] = {}
_bot_identity_failed_at: dict[str, float] = {}
_BOT_IDENTITY_RETRY_SEC = 300.0


async def _resolve_bot_identity(lark_cfg) -> tuple[str, str]:
    """返回 (bot_open_id, bot_name)。失败时返回配置里的值（可能为空）。"""
    app_id = getattr(lark_cfg, "app_id", "") or ""
    cfg_open_id = getattr(lark_cfg, "bot_open_id", "") or ""
    cfg_name = getattr(lark_cfg, "bot_name", "") or ""
    if cfg_open_id and cfg_name:
        return cfg_open_id, cfg_name

    cached = _bot_identity_cache.get(app_id)
    if cached and (cached[0] or cached[1]):
        return (cfg_open_id or cached[0], cfg_name or cached[1])

    if not app_id or not getattr(lark_cfg, "app_secret", ""):
        return cfg_open_id, cfg_name

    # 拉取失败后 5 分钟内不重试，避免每条群消息都卡在失败的 API 调用上。
    import time as _time

    failed_at = _bot_identity_failed_at.get(app_id)
    if failed_at is not None and (_time.monotonic() - failed_at) < _BOT_IDENTITY_RETRY_SEC:
        return cfg_open_id, cfg_name

    def _fetch() -> tuple[str, str]:
        import json

        import lark_oapi as lark
        from lark_oapi.core.enum import AccessTokenType, HttpMethod
        from lark_oapi.core.model.base_request import BaseRequest

        client = (
            lark.Client.builder()
            .app_id(app_id)
            .app_secret(lark_cfg.app_secret)
            .build()
        )
        req = BaseRequest()
        req.http_method = HttpMethod.GET
        req.uri = "/open-apis/bot/v3/info"
        req.token_types = {AccessTokenType.TENANT}
        resp = client.request(req)
        raw = getattr(resp, "raw", None)
        content = getattr(raw, "content", b"") if raw is not None else b""
        if not content:
            return "", ""
        data = json.loads(content.decode("utf-8", errors="replace"))
        bot = data.get("bot") or {}
        return (bot.get("open_id") or "").strip(), (bot.get("app_name") or "").strip()

    import asyncio

    try:
        open_id, name = await asyncio.to_thread(_fetch)
    except Exception:
        import logging

        logging.getLogger(__name__).warning(
            "[Lark] resolve bot identity failed (app_id=%s)", app_id, exc_info=True
        )
        open_id, name = "", ""

    if open_id or name:
        _bot_identity_cache[app_id] = (open_id, name)
        _bot_identity_failed_at.pop(app_id, None)
    else:
        _bot_identity_failed_at[app_id] = _time.monotonic()
    return (cfg_open_id or open_id, cfg_name or name)
