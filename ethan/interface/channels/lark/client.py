"""飞书 lark_oapi client 构建、连接池与独立线程池。"""
from __future__ import annotations

import asyncio
import atexit
import functools
import os
import threading
import urllib.parse
from concurrent.futures import ThreadPoolExecutor

_FEISHU_DIRECT_HOSTS = ("feishu.cn", "larksuite.com", "larkoffice.com")
_LARK_POOL_WORKERS = 4

_EXECUTOR_LOCK = threading.Lock()
_LARK_HTTP_EXECUTOR: ThreadPoolExecutor | None = None

_CLIENT_LOCK = threading.Lock()
_CLIENT_CACHE: dict[tuple[str, str, str], object] = {}

_TRANSPORT_PATCH_LOCK = threading.Lock()
_TRANSPORT_PATCHED = False

_THREAD_LOCAL = threading.local()


def _is_feishu_url(url: str) -> bool:
    host = (urllib.parse.urlparse(url).hostname or "").lower().rstrip(".")
    if not host:
        return False
    return any(host == d or host.endswith(f".{d}") for d in _FEISHU_DIRECT_HOSTS)


def _should_bypass_proxy(url: str) -> bool:
    if os.environ.get("ETHAN_LARK_USE_SYSTEM_PROXY") == "1":
        return False
    return _is_feishu_url(url)


def _get_lark_session(*, bypass_proxy: bool):
    """返回线程局部复用的 requests.Session（keep-alive 连接池，Feishu 域名默认禁用系统/环境代理）。"""
    import requests
    from requests.adapters import HTTPAdapter

    attr = "direct_session" if bypass_proxy else "env_session"
    session = getattr(_THREAD_LOCAL, attr, None)
    if session is None:
        session = requests.Session()
        session.trust_env = not bypass_proxy
        adapter = HTTPAdapter(pool_connections=4, pool_maxsize=8)
        session.mount("https://", adapter)
        session.mount("http://", adapter)
        setattr(_THREAD_LOCAL, attr, session)
    return session


def _install_lark_transport_patch() -> None:
    """让 lark_oapi 同步 Transport 复用线程局部 Session 并对飞书域名绕过系统代理。"""
    global _TRANSPORT_PATCHED
    if _TRANSPORT_PATCHED:
        return
    with _TRANSPORT_PATCH_LOCK:
        if _TRANSPORT_PATCHED:
            return
        from lark_oapi.core.const import UTF_8
        from lark_oapi.core.http import transport as _lark_transport
        from lark_oapi.core.json import JSON
        from lark_oapi.core.log import logger as _sdk_logger
        from lark_oapi.core.model import RawResponse, RequestOption
        from requests_toolbelt import MultipartEncoder

        def _pooled_execute(conf, req, option=None):
            if option is None:
                option = RequestOption()
            url = _lark_transport._build_url(conf.domain, req.uri, req.paths)
            _lark_transport._build_header(req, option, conf)
            data = req.body
            if data is not None and not isinstance(data, MultipartEncoder):
                data = JSON.marshal(req.body).encode(UTF_8)

            timeout = conf.timeout if (conf.timeout is not None and conf.timeout > 0) else 30.0
            session = _get_lark_session(bypass_proxy=_should_bypass_proxy(url))
            response = session.request(
                str(req.http_method.name),
                url,
                headers=req.headers,
                params=req.queries,
                data=data,
                timeout=timeout,
            )
            _sdk_logger.debug(
                f"{str(req.http_method.name)} {url} {response.status_code}"
            )
            resp = RawResponse()
            resp.status_code = response.status_code
            resp.headers = dict(response.headers)
            resp.content = response.content
            return resp

        _lark_transport.Transport.execute = staticmethod(_pooled_execute)
        _TRANSPORT_PATCHED = True


def _get_lark_executor() -> ThreadPoolExecutor:
    global _LARK_HTTP_EXECUTOR
    if _LARK_HTTP_EXECUTOR is None:
        with _EXECUTOR_LOCK:
            if _LARK_HTTP_EXECUTOR is None:
                _LARK_HTTP_EXECUTOR = ThreadPoolExecutor(
                    max_workers=_LARK_POOL_WORKERS,
                    thread_name_prefix="lark-http",
                )
    return _LARK_HTTP_EXECUTOR


def _shutdown_lark_executor() -> None:
    global _LARK_HTTP_EXECUTOR
    with _EXECUTOR_LOCK:
        ex = _LARK_HTTP_EXECUTOR
        _LARK_HTTP_EXECUTOR = None
    if ex is not None:
        ex.shutdown(wait=False, cancel_futures=True)


atexit.register(_shutdown_lark_executor)


async def run_lark_io(fn, *args, **kwargs):
    """在飞书专用小线程池中执行同步 SDK IO，避免与默认线程池里的重锁任务互相拖慢。"""
    loop = asyncio.get_running_loop()
    call = functools.partial(fn, *args, **kwargs) if kwargs else (
        functools.partial(fn, *args) if args else fn
    )
    return await loop.run_in_executor(_get_lark_executor(), call)


def _build_lark_client(app_id: str, app_secret: str, domain: str = ""):
    """构建（或复用）lark_oapi client，并确保 Transport 补丁已安装。"""
    import lark_oapi as lark

    _install_lark_transport_patch()
    clean_domain = (domain or "").strip()
    key = (app_id, app_secret or "", clean_domain)
    with _CLIENT_LOCK:
        client = _CLIENT_CACHE.get(key)
        if client is None:
            builder = lark.Client.builder().app_id(key[0]).app_secret(key[1])
            if clean_domain:
                builder = builder.domain(clean_domain)
            client = builder.build()
            _CLIENT_CACHE[key] = client
        return client


def _lark_client():
    """构建（或复用）lark_oapi client，未配置返回 None。"""
    from ethan.core.config import get_config
    lark_cfg = getattr(get_config(), "lark", None)
    if not lark_cfg or not lark_cfg.app_id:
        return None
    return _build_lark_client(
        lark_cfg.app_id,
        getattr(lark_cfg, "app_secret", "") or "",
        getattr(lark_cfg, "domain", "") or "",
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

        from lark_oapi.core.enum import AccessTokenType, HttpMethod
        from lark_oapi.core.model.base_request import BaseRequest

        client = _build_lark_client(
            app_id,
            getattr(lark_cfg, "app_secret", "") or "",
            getattr(lark_cfg, "domain", "") or "",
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

    try:
        open_id, name = await run_lark_io(_fetch)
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
