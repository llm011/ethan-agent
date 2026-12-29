from __future__ import annotations

import asyncio
import json
from contextlib import aclosing
from contextvars import ContextVar
from types import SimpleNamespace
from typing import Any, AsyncIterator, Callable, Optional
from urllib.parse import urlparse

import httpx

from ethan.core.config import ProviderConfig
from ethan.core.supplement_images import PRIVATE_IMAGE_ERROR, SupplementCompletion
from ethan.providers import _responses, _transform
from ethan.providers._text_toolcalls import (
    _MARKED_TOOL_RE,
    _buf_has_unclosed_marked_tool,
    _strip_marked_tool_blocks,
    buf_has_unclosed_invoke,
    contains_invoke,
    parse_invoke_tool_calls,
    parse_marked_text_tool_calls,
    strip_invoke_tool_blocks,
)
from ethan.providers._text_toolcalls import (
    contains_dsml as _contains_dsml_impl,
)
from ethan.providers._text_toolcalls import (
    parse_dsml_tool_calls as _parse_dsml_tool_calls_impl,
)
from ethan.providers._text_toolcalls import (
    parse_text_tool_calls as _parse_text_tool_calls_impl,
)
from ethan.providers.base import (
    MIDSTREAM_BREAK_KEYWORDS,
    BaseProvider,
    Message,
    MidstreamBreakError,
    StreamChunk,
    ToolCall,
    ToolDefinition,
)

# 文本/标记型工具调用解析拆到 ethan/providers/_text_toolcalls.py，请求构造拆到 _transform.py，
# 响应解析拆到 _responses.py。此处 re-import 保留 openai_compat 命名空间对外可见（既有单测
# 从本模块导入 _MARKED_TOOL_RE / _strip_marked_tool_blocks / parse_marked_text_tool_calls，
# 且 stream_chat 状态机内以裸名引用 _buf_has_unclosed_marked_tool 等），避免破坏导入路径。
__all__ = [
    "OpenAICompatProvider",
    "_MARKED_TOOL_RE",
    "_strip_marked_tool_blocks",
    "_buf_has_unclosed_marked_tool",
    "parse_marked_text_tool_calls",
    "buf_has_unclosed_invoke",
    "strip_invoke_tool_blocks",
    "parse_invoke_tool_calls",
]

_CHUNK_TIMEOUT = 120  # 单个 chunk 超时（秒）
_MAX_STREAM_BREAK_RETRIES = 2
# 建连/发请求阶段（create() 调用）对瞬态连接类错误的最大重试次数。
# SDK 内部重试已禁用（max_retries=0，见 __init__ 注释），重试上移到应用层：
# 可观测（有日志）、有界（最坏 ~1.6s 退避）、只对连接类错误生效。
_MAX_CONNECT_RETRIES = 6
_CONNECT_RETRY_BACKOFFS = (2, 10, 30, 60, 180, 300)  # 秒：2s, 10s, 30s, 60s, 3min, 5min
_RETRY_STATUS_HOOK: ContextVar[Optional[Callable[[Optional[str]], None]]] = ContextVar(
    "ethan_retry_status_hook", default=None
)
# 「立即重试」信号：producer 为当前 run 放一个 asyncio.Event（ChatRun.retry_skip_event），
# 倒计时每秒 tick 时顺带等它；前端点按钮 → /chat/{id}/retry-now set 事件 → 立即结束退避。
# 与 hook 一样走 ContextVar，因为重试 sleep 发生在 provider 深层，拿不到 run 对象。
_RETRY_SKIP_EVENT: ContextVar[Optional[asyncio.Event]] = ContextVar(
    "ethan_retry_skip_event", default=None
)


def set_retry_status_hook(hook: Optional[Callable[[Optional[str]], None]]):
    return _RETRY_STATUS_HOOK.set(hook)


def reset_retry_status_hook(token) -> None:
    _RETRY_STATUS_HOOK.reset(token)


def set_retry_skip_event(event: Optional[asyncio.Event]):
    return _RETRY_SKIP_EVENT.set(event)


def reset_retry_skip_event(token) -> None:
    _RETRY_SKIP_EVENT.reset(token)


async def _sleep_with_countdown(wait_s: float, attempt: int, max_attempts: int, label: str) -> None:
    hook = _RETRY_STATUS_HOOK.get()
    skip_event = _RETRY_SKIP_EVENT.get()
    total_s = max(1, int(round(wait_s)))
    if hook is None:
        if skip_event is None:
            await asyncio.sleep(wait_s)
            return
        # 没有 UI hook（后台/测试路径）也要尊重「立即重试」：等满或被信号打断。
        try:
            await asyncio.wait_for(skip_event.wait(), timeout=wait_s)
        except asyncio.TimeoutError:
            return
        skip_event.clear()
        return
    try:
        for rem in range(total_s, 0, -1):
            hook(f"⏳ {label}，{rem}s 后第 {attempt}/{max_attempts} 次重试…")
            if skip_event is None:
                await asyncio.sleep(1)
                continue
            # 每秒最多等 1s，保证倒计时文案逐秒刷新；事件被 set 就立刻进入下一次尝试。
            try:
                await asyncio.wait_for(skip_event.wait(), timeout=1.0)
            except asyncio.TimeoutError:
                continue
            # 消费信号：只跳过「当前这一段」退避，下一次失败后的倒计时必须重新完整等待，
            # 否则一次点击会把后续所有退避都连带跳过。
            skip_event.clear()
            return
    finally:
        hook(None)
# 首请求超时（APITimeoutError）的最大重试次数。与连接类错误的 2 次区分：
# 超时单次要等满 120s 客户端超时，重试多了就是分钟级挂起——但只重试 1 次
# 最坏 2×120s≈4 分钟，能接住「上游偶发 120s 内不吐首字节」的瞬态抖动
# （线上同配置相邻请求时好时坏，日志里反复出现孤立超时）。此前的行为是
# 直接冒泡整轮失败，手机端表现为转圈 2 分钟后「任务已中断」，体验极差。
_MAX_TIMEOUT_RETRIES = 1
_TIMEOUT_RETRY_BACKOFF = 1.0  # 秒

# 建连阶段可重试的错误消息关键词。MIDSTREAM_BREAK_KEYWORDS 覆盖流读取阶段的
# 断连特征（remoteprotocolerror / peer closed 等）；这里额外补上建连阶段常见的
# "server disconnected"（网关接受连接后未回响应即断开，openai SDK 会包装成
# APIConnectionError("Connection error.")，其 __cause__ 是 RemoteProtocolError）。
_CONNECT_RETRY_KEYWORDS = MIDSTREAM_BREAK_KEYWORDS + (
    "server disconnected", "connection error", "fetch failed",
    # 网关把上游 5xx 压成纯文本错误（拿不到 status_code）时兜底识别。
    # 只带状态码前缀，不用裸 "internal server error"——子串匹配不看状态码，
    # 裸词会把 400 正文里引用的上游文案也判成可重试（详见 fallback._is_retriable）。
    "500 internal server error",
)


def _is_transient_connect_error(e: Exception) -> bool:
    """建连阶段的错误是否值得重试：瞬态连接类 + 服务端 5xx，鉴权/参数类立即抛出。

    APITimeoutError 是 APIConnectionError 的子类，必须排除出本判断（走下方
    专属的超时重试路径，次数更少）：网关「接受连接后挂着不响应」时要等满
    120s 客户端超时才抛，若重试 2 次就是 3×120s≈6 分钟——正是 __init__ 禁用
    SDK 重试要避免的最坏情况。超时留给 _is_first_request_timeout 单独重试
    1 次，再由 agent 层备选模型路径兜底。

    HTTP 5xx（含截图里的 500）同属服务端瞬态故障：网关接受请求后回 500 时，
    若判为不可重试，错误会直接冒泡中断整个会话（用户看到「模型调用失败即中断」）。
    429/502/503/504 之外的 5xx 同样重试；4xx（鉴权/参数/上下文超限）仍立即抛出，
    那些重试没有意义，且 400 有专门的裁剪/剥图兜底路径。
    """
    try:
        from openai import (  # lazy: 与 SDK 导入保持同处
            APIConnectionError,
            APIStatusError,
            APITimeoutError,
        )
        if isinstance(e, APIConnectionError):
            return not isinstance(e, APITimeoutError)
        # 429（限流）与所有 5xx 视为瞬态；其余 4xx 立即抛出。
        if isinstance(e, APIStatusError):
            return e.status_code == 429 or e.status_code >= 500
    except ImportError:
        pass
    msg = str(e).lower()
    if "timed out" in msg or "timeout" in msg:
        # 文案层面的超时（如 anthropic 风格网关包出来的）同样走专属路径，不重试
        return False
    return any(k in msg for k in _CONNECT_RETRY_KEYWORDS)


def _is_first_request_timeout(e: Exception) -> bool:
    """首请求超时（建连成功、上游 120s 未吐首字节）：值得重试 1 次。

    openai.APITimeoutError（httpx.ReadTimeout 包装）不继承内置 TimeoutError，
    isinstance 判断必须用 SDK 类型；文案判断兜住其他 SDK/网关包装的同语义错误。
    """
    try:
        from openai import APITimeoutError  # lazy: 与 SDK 导入保持同处
        if isinstance(e, APITimeoutError):
            return True
    except ImportError:
        pass
    msg = str(e).lower()
    return "timed out" in msg


def _observe_supplement_done(stream, completion: SupplementCompletion) -> None:
    # The installed SDK stops iteration at [DONE] and otherwise also permits EOF.
    # Observe the decoder event without altering ordinary stream parsing. If the
    # decoder is unavailable, no evidence is recorded and supplements stay off.
    decoder = getattr(stream, "_decoder", None)
    if decoder is None or not callable(getattr(decoder, "aiter_bytes", None)):
        return

    class ObservedDecoder:
        async def aiter_bytes(self, iterator):
            async for event in decoder.aiter_bytes(iterator):
                if event.data.strip() == "[DONE]":
                    completion.done = True
                yield event

    try:
        stream._decoder = ObservedDecoder()
    except (AttributeError, TypeError):
        pass  # A different SDK layout cannot establish terminal evidence.


class OpenAICompatProvider(BaseProvider):
    def __init__(self, provider_cfg: ProviderConfig, model: str, proxy: Optional[str] = None,
                 vision: Optional[bool] = None):
        from ethan.core.context import get_session_id
        from ethan.providers._usage_observation import ObservedAsyncOpenAI as AsyncOpenAI  # lazy SDK import

        # 透传当前 Ethan 会话 ID，供下游网关（如 buddy-proxy）按会话轮转账号并保持前缀缓存。
        async def _inject_session_header(request: httpx.Request) -> None:
            sid = get_session_id()
            if sid and "x-session-id" not in request.headers:
                request.headers["x-session-id"] = sid

        # 必须显式关闭 trust_env，否则 httpx 会读取环境变量里的 all_proxy/HTTPS_PROXY。
        # 用户机器上常见 `all_proxy=socks5://127.0.0.1:7890`（走本地代理），而 httpx 的
        # SOCKS 支持需要可选的 socksio 包 —— 没装时 httpx 在**构造 client 时**直接抛
        # ImportError，整个对话发起失败（报错文案就是 "Using SOCKS proxy, but the
        # 'socksio' package is not installed"）。这类环境变量本来就该由
        # `network.proxy` / `provider.proxy` 配置接管，不该被隐式读取。
        # 与 create_http_client(trust_env=False) 的默认行为保持一致。
        http_client = httpx.AsyncClient(
            proxy=proxy if proxy else None,
            trust_env=False,
            timeout=httpx.Timeout(120.0, connect=10.0),
            event_hooks={"request": [_inject_session_header]},
        )
        self._http_client = http_client
        self._supplement_unproxied = not proxy and not provider_cfg.proxy and not http_client.trust_env
        self._supplement_endpoint = httpx.URL((provider_cfg.base_url or "https://api.openai.com/v1").rstrip("/"))
        self._supplement_auth = provider_cfg.api_key or "none"
        self._client = AsyncOpenAI(
            api_key=provider_cfg.api_key or "none",
            base_url=provider_cfg.base_url,
            http_client=http_client,
            timeout=120.0,  # 2 分钟超时，防止 LLM 不响应导致无限挂起
            # 禁用 SDK 内部重试：默认 max_retries=2 会静默重试 3 次 × 120s ≈ 6 分钟，
            # 期间 agent 层完全无感知（lite 档回退主模型的逻辑被拖到超时后才触发）。
            # 失败立即冒泡，交给 agent 层回退/流式断连重试兜底。
            max_retries=0,
        )
        self._model = model
        self._supplement_model = model
        self._base_url = (provider_cfg.base_url or "").lower()
        # 配置显式声明的图片能力（None = 未声明 → 照发图片，详见 _supports_vision）
        self._vision = vision

    @property
    def model(self) -> str:
        return self._model

    def _to_openai_messages(self, messages: list[Message], include_reasoning: bool = False) -> list[dict]:
        return _transform.to_openai_messages(
            messages,
            include_reasoning=include_reasoning,
            supports_vision=self._supports_vision(),
        )

    def _to_openai_tools(self, tools: list[ToolDefinition]) -> list[dict]:
        return _transform.to_openai_tools(tools)

    @staticmethod
    def _strip_unsupported_schema_fields(schema: dict | None) -> dict:
        """递归移除 JSON Schema 中 Gemini 等模型不支持的字段（如 default、additionalProperties）。"""
        return _transform.strip_unsupported_schema_fields(schema)

    def _parse_choice(self, choice, usage=None) -> Message:
        return _responses.parse_choice(choice, usage)

    async def _create_with_retry(self, kwargs: dict, *, dump_request_on_fail: bool = False):
        """create() 建连 + 有界重试：仅对瞬态连接类错误重试，其余立即抛出。

        网关/中转上游抖动时常见「接受连接后不回响应直接断开」（SDK 报
        APIConnectionError("Connection error.")），此时退避后重建一次往往就能过。
        首请求超时（APITimeoutError）单列：最多重试 1 次（见 _MAX_TIMEOUT_RETRIES）。
        dump_request_on_fail 时最终失败会打请求摘要帮助排查（流式路径既有行为）。
        """
        import logging as _log
        _lg = _log.getLogger("ethan.providers.openai_compat")
        connect_retries = 0
        timeout_retries = 0
        while True:
            try:
                return await self._client.chat.completions.create(**kwargs)  # type: ignore
            except Exception as e:
                if _is_first_request_timeout(e):
                    # 首请求超时：上游偶发抖动（同配置相邻请求时好时坏），重试 1 次
                    # 就能救回整轮；仍超时才冒泡（交给 agent 层备选模型兜底）。
                    if timeout_retries < _MAX_TIMEOUT_RETRIES:
                        timeout_retries += 1
                        _lg.warning(
                            "[stream_chat] first-request timeout, retry %d/%d: %s",
                            timeout_retries, _MAX_TIMEOUT_RETRIES, e,
                        )
                        await asyncio.sleep(_TIMEOUT_RETRY_BACKOFF)
                        continue
                elif connect_retries < _MAX_CONNECT_RETRIES and _is_transient_connect_error(e):
                    connect_retries += 1
                    wait_s = _CONNECT_RETRY_BACKOFFS[min(connect_retries - 1, len(_CONNECT_RETRY_BACKOFFS) - 1)]
                    _lg.warning(
                        "[stream_chat] connect error with no output, retry %d/%d in %ds: %s",
                        connect_retries, _MAX_CONNECT_RETRIES, wait_s, e,
                    )
                    await _sleep_with_countdown(wait_s, connect_retries, _MAX_CONNECT_RETRIES, "上游连接异常")
                    continue
                if dump_request_on_fail:
                    _lg.error("[stream_chat] API error: %s", e)
                    _lg.error("[stream_chat] model=%s, messages=%d, tools=%d",
                              kwargs.get("model"), len(kwargs.get("messages", [])), len(kwargs.get("tools", [])))
                    if kwargs.get("tools"):
                        _lg.error("[stream_chat] tool_names=%s", [t["function"]["name"] for t in kwargs["tools"]])
                    # dump 第一个 tool schema 帮助定位
                    if kwargs.get("tools"):
                        _lg.error("[stream_chat] first_tool_params=%s", json.dumps(kwargs["tools"][0]["function"].get("parameters", {}), ensure_ascii=False)[:500])
                    # dump messages 摘要
                    for i, m in enumerate(kwargs.get("messages", [])):
                        role = m.get("role", "?")
                        content = m.get("content")
                        content_preview = str(content)[:100] if content else "(None)"
                        _lg.error("[stream_chat] msg[%d] role=%s content=%s", i, role, content_preview)
                raise

    async def _create_stream_with_retry(self, kwargs: dict):
        return await self._create_with_retry(kwargs, dump_request_on_fail=True)

    @staticmethod
    def _parse_usage(usage) -> dict:
        """解析 usage，统一读取 OpenAI 标准 + DeepSeek 专有的缓存字段。"""
        return _responses.parse_usage(usage)

    @staticmethod
    def _parse_dsml_tool_calls(content: str) -> list[ToolCall]:
        """解析 DeepSeek DSML 格式的工具调用文本。

        实现见 _text_toolcalls.parse_dsml_tool_calls。保留本类同名 staticmethod 转发：
        agent.py 以 `OpenAICompatProvider._parse_dsml_tool_calls(...)` 类属性方式调用。
        """
        return _parse_dsml_tool_calls_impl(content)

    @staticmethod
    def _contains_dsml(content: str) -> bool:
        # 保留本类同名 staticmethod 转发：agent.py 以 `OpenAICompatProvider._contains_dsml(...)`
        # 类属性方式调用。实现见 _text_toolcalls.contains_dsml。
        return _contains_dsml_impl(content)

    def _parse_text_tool_calls(self, content: str) -> list[ToolCall]:
        """从文本中解析 `call:<tool_name>{<args>}` 格式的工具调用。

        实现见 _text_toolcalls.parse_text_tool_calls（不依赖实例状态）。
        """
        return _parse_text_tool_calls_impl(content)

    # --- reasoning / thinking 协议（DeepSeek R1 / deepseek-reasoner / 兼容 reasoning_content 的转发）---

    _REASONING_MODEL_PATTERNS = ("deepseek-r1", "deepseek-reasoner")

    def _wants_reasoning(self) -> bool:
        """当前模型是否**主动声明**走 reasoning 协议（注入顶层 thinking extra_body）。

        只看模型名，不看历史：会话中途从 reasoning 模型切到普通模型（如 gpt-4o）时，
        不该再给新端点发 thinking 字段——严格校验的 API 收到额外字段会 400
        (Extra inputs are not permitted)，与 _skip_thinking_field 是同族防护。

        注意：这只控制「主动开启 thinking」。历史 reasoning_content 的**回传**走
        `_history_carries_reasoning()`——后者是证据驱动的，能覆盖模型名表里没有、
        但实际返回了 reasoning_content 的新模型（如 deepseek-v4.1-flash）。
        """
        model = (self._model or "").lower()
        return any(k in model for k in self._REASONING_MODEL_PATTERNS)

    @staticmethod
    def _history_carries_reasoning(messages: list) -> bool:
        """历史里最近一条 assistant 消息是否携带了 reasoning_content。

        证据驱动：只要上一轮 API 返回过 reasoning_content，下一轮带 tools 的请求
        就必须原样回传，否则 400「The reasoning_content in the thinking mode must
        be passed back to the API」。看「最近一条 assistant」而非全部历史：
        会话切到普通模型后，最近一条是普通模型生成的（无 reasoning）→ 不回传，
        避免污染新端点；同模型续跑时最近一条带 reasoning → 回传整条历史。
        """
        for m in reversed(messages):
            if getattr(m, "role", None) == "assistant":
                return bool(getattr(m, "reasoning", None))
        return False

    def _include_reasoning(self, messages: list[Message], tools: list | None) -> bool:
        """Official DeepSeek tools replay all real history, even after an empty round.

        Endpoint AND model identify the contract; unknown gateways retain their
        legacy last-assistant policy. Never invent reasoning for empty rounds.
        """
        try:
            official = urlparse(self._base_url).hostname == "api.deepseek.com"
        except ValueError:
            official = False
        if official and (self._model or "").lower() in {"deepseek-flash", "deepseek-v4-pro"} and tools:
            return any(m.role == "assistant" and bool(m.reasoning) for m in messages)
        return self._wants_reasoning() or self._history_carries_reasoning(messages)

    def _supports_vision(self) -> bool:
        """当前模型是否支持图像输入（content 中可含 image_url blocks）。

        判定顺序：
        1. 配置显式声明（ModelEntry.vision）——权威，True/False 都以此为准；
        2. 未声明 → 默认 True（照发图片）。

        第 2 步刻意与「保守剥掉」相反：剥掉图片是**静默失败**——模型看不到图，
        用户只看到「这个模型读不了图」，没有任何报错线索；而发出去的代价是
        上游 400，agent 层会把图片落盘并重试（_is_image_error 路径），行为
        可观测、可排查。

        此前这里按硬编码关键词表（vision/gpt-4o/claude…）猜模型名，猜不中
        就剥图。该表必然滞后于新模型发布——deepseek-v4.1-flash 这类新多模态
        模型不在表内，于是图片在客户端就被剥掉，表现为「proxy/agent 不支持
        读图」。改为「声明优先、未声明即照发」后，能力判断不再依赖模型名。
        """
        if self._vision is None:
            return True
        return bool(self._vision)

    @staticmethod
    def _strip_images_from_content(content: Any) -> Any:
        """剥离 content 中的图片 blocks，只保留文本部分。
        非 vision 模型（如 GLM-5.2）不接受 image_url content blocks，
        如果不剥离会导致 400 "Input should be a valid string" 格式校验失败。"""
        return _transform.strip_images_from_content(content)

    def _skip_thinking_field(self) -> bool:
        """保留旧 reasoning 型号直连时的 thinking 字段抑制兼容政策。

        当前官方 API 已支持 thinking；这里不是最新官方协议声明。
        本次仅修历史 reasoning 回传，不改变开启/关闭 thinking 的旧行为。
        """
        try:
            host = urlparse(self._base_url).hostname or ""
        except ValueError:
            return False
        return host == "api.deepseek.com" or host.endswith(".deepseek.com")

    async def chat(
        self,
        messages: list[Message],
        tools: list[ToolDefinition] | None = None,
        system: str | None = None,
        max_tokens: int | None = None,
        disable_thinking: bool = False,
    ) -> Message:
        reasoning = self._wants_reasoning()
        # 官方 tools 请求保留全部历史；未知网关继续使用旧证据驱动门禁。
        include_reasoning = self._include_reasoning(messages, tools)
        oai_messages = self._to_openai_messages(messages, include_reasoning=include_reasoning)
        if system:
            oai_messages.insert(0, {"role": "system", "content": system})

        kwargs: dict = {
            "model": self._model,
            "messages": oai_messages,
        }
        if max_tokens:
            kwargs["max_tokens"] = max_tokens
        if tools:
            kwargs["tools"] = self._to_openai_tools(tools)
            kwargs["tool_choice"] = "auto"
        if reasoning and not self._skip_thinking_field():
            state = "disabled" if disable_thinking else "enabled"
            kwargs["extra_body"] = {"thinking": {"type": state}}

        # 建连重试与非流式共用：schedule/标题压缩等后台任务走本路径，上游抖动时
        # 此前是直接失败（日志表现为 "Schedule fire error: Connection error"）。
        response = await self._create_with_retry(kwargs)
        if not response.choices:
            raise RuntimeError("模型返回空 choices（可能触发内容过滤、配额用尽或服务异常）")
        return self._parse_choice(response.choices[0], response.usage)

    async def stream_private_supplement(self, messages, tools=None, system=None, *, completion: SupplementCompletion):
        # Reuse the normal chunk parser. The private HTTP response is always
        # closed by the inner context manager, including cancellation and errors.
        if not self.can_accept_private_supplement():
            raise RuntimeError(PRIVATE_IMAGE_ERROR)
        async with aclosing(self._stream_chat(messages, tools, system, private=True, completion=completion)) as stream:
            async for chunk in stream:
                yield chunk

    def can_accept_private_supplement(self) -> bool:
        return (type(self) is OpenAICompatProvider and self._vision is True and self._supplement_unproxied
                and self._supplement_endpoint.scheme == "https" and bool(self._supplement_endpoint.host)
                and not self._supplement_endpoint.fragment
                and not self._supplement_endpoint.userinfo and not self._supplement_endpoint.query
                and self._supplement_endpoint == httpx.URL(str(self._client.base_url).rstrip("/"))
                and self._supplement_auth == self._client.api_key and self._model == self._supplement_model)

    def _matches_supplement_response(self, stream) -> bool:
        response = getattr(stream, "response", None)
        if not isinstance(response, httpx.Response) or response.history:
            return False
        try:
            return response.url == httpx.URL(str(self._supplement_endpoint) + "/chat/completions")
        except RuntimeError:
            return False

    async def _open_private_stream(self, kwargs):
        from openai import AsyncStream
        from openai.types.chat import ChatCompletionChunk

        payload = {key: value for key, value in kwargs.items() if key != "extra_body"}
        payload.update(kwargs.get("extra_body", {}))
        request = self._http_client.build_request(
            "POST", str(self._supplement_endpoint) + "/chat/completions",
            headers={"Authorization": f"Bearer {self._supplement_auth}", "Accept": "text/event-stream"}, json=payload,
        )
        response = await self._http_client.send(request, stream=True, follow_redirects=False)
        if not response.is_success:
            await response.aclose()
            raise RuntimeError(PRIVATE_IMAGE_ERROR)
        return AsyncStream(cast_to=ChatCompletionChunk, response=response, client=self._client)

    async def stream_chat(self, messages, tools=None, system=None):
        async for chunk in self._stream_chat(messages, tools, system):
            yield chunk

    async def stream_chat_with_supplement_evidence(self, messages, tools=None, system=None, *, completion: SupplementCompletion):
        async for chunk in self._stream_chat(messages, tools, system, completion=completion):
            yield chunk

    async def _stream_chat(
        self,
        messages: list[Message],
        tools: list[ToolDefinition] | None = None,
        system: str | None = None,
        *, private: bool = False, completion: SupplementCompletion | None = None,
    ) -> AsyncIterator[StreamChunk]:
        reasoning = self._wants_reasoning()
        # 与 chat 共用官方/未知网关的历史回传门禁。
        include_reasoning = self._include_reasoning(messages, tools)
        oai_messages = self._to_openai_messages(messages, include_reasoning=include_reasoning)
        if system:
            oai_messages.insert(0, {"role": "system", "content": system})

        kwargs: dict = {
            "model": self._model,
            "messages": oai_messages,
            "stream": True,
            "stream_options": {"include_usage": True},
        }
        if tools:
            kwargs["tools"] = self._to_openai_tools(tools)
            kwargs["tool_choice"] = "auto"
        if reasoning and not self._skip_thinking_field():
            kwargs["extra_body"] = {"thinking": {"type": "enabled"}}

        resp_iter = await self._open_private_stream(kwargs) if private else await self._create_stream_with_retry(kwargs)

        if completion is not None and self._matches_supplement_response(resp_iter):
            _observe_supplement_done(resp_iter, completion)
        if private:
            async with resp_iter, aclosing(self._read_stream(resp_iter, kwargs, private, completion)) as stream:
                async for chunk in stream:
                    yield chunk
        else:
            async for chunk in self._read_stream(resp_iter, kwargs, private, completion):
                yield chunk

    async def _read_stream(self, resp_iter, kwargs, private=False, completion=None):
        tool_calls_acc: dict[int, dict] = {}
        final_tool_calls: list[ToolCall] = []
        _bad_args_warned: set[str] = set()
        stream_usage = None
        last_finish_reason: str | None = None
        content_buf = ""
        aiter = resp_iter.__aiter__()
        _break_retries = 0  # 中途断连（未产出内容时）已重试次数
        _salvaged = False  # 标记是否因中途断连而 salvage 退出
        # 是否已向调用方产出过正文/思考。不能用 content_buf 判断：它只是 DSML 检测
        # 缓冲，正常文本每次 yield 后即清空，多数时刻为空。
        _produced_any = False
        while True:
            try:
                chunk = await asyncio.wait_for(aiter.__anext__(), timeout=_CHUNK_TIMEOUT)
            except StopAsyncIteration:
                break
            except asyncio.TimeoutError:
                # 关闭底层流，归还连接池，防止 socket 泄漏
                try:
                    await (resp_iter.close() if private else resp_iter.aclose())
                except Exception:
                    pass
                raise TimeoutError(
                    f"模型响应超时：超过 {_CHUNK_TIMEOUT} 秒未收到新数据，可能是 API 挂起。"
                    "请稍后重试，或检查网络状况。"
                )
            except Exception as e:
                # 流式读取中途 TLS 记录层失败 / 连接被重置 / 中转提前断开
                # （如 "peer closed connection without sending complete message body"）。
                # 已产出部分内容时直接当作正常结束，保留已生成内容避免整段丢失；
                # 未产出任何内容时带退避重试。
                # 关键词与 interface 层文案分类共用 MIDSTREAM_BREAK_KEYWORDS，防止漂移
                if private:
                    raise RuntimeError(PRIVATE_IMAGE_ERROR) from None
                _msg = str(e).lower()
                is_midstream_break = any(k in _msg for k in MIDSTREAM_BREAK_KEYWORDS)
                if not is_midstream_break:
                    raise
                try:
                    await (resp_iter.close() if private else resp_iter.aclose())
                except Exception:
                    pass
                # 已向调用方产出过内容或 tool_calls → 优雅收尾（标记 truncated，
                # 上层 agent 会自动续接），既不丢用户已等到的输出，也避免整段重发
                # 造成内容重复。
                if _produced_any or content_buf or final_tool_calls or any(
                    tc.get("args_raw") for tc in tool_calls_acc.values()
                ):
                    import logging as _log
                    _log.getLogger("ethan.providers.openai_compat").warning(
                        "[stream_chat] midstream break, salvaging partial output: %s", e
                    )
                    _salvaged = True
                    break
                # 未产出任何内容 → 退避后重建连接重试（中转抖动多为瞬态，立即重试
                # 一次往往不够）
                if _break_retries >= _MAX_STREAM_BREAK_RETRIES:
                    raise MidstreamBreakError(
                        # 零产出：可能是真中途断连，也可能是网关在流里直接回了连接类
                        # 错误（如 "trae error 502 ... SSL handshake failure"），文案
                        # 不说「中途」，避免误导成生成到一半被掐断。
                        "上游连接失败（流式响应未产出任何内容），自动重试 "
                        f"{_MAX_STREAM_BREAK_RETRIES} 次后仍失败：{e}"
                    ) from e
                _break_retries += 1
                import logging as _log
                _log.getLogger("ethan.providers.openai_compat").warning(
                    "[stream_chat] midstream break with no output, retry %d/%d: %s",
                    _break_retries, _MAX_STREAM_BREAK_RETRIES, e
                )
                await asyncio.sleep(0.6 * _break_retries)
                resp_iter = await self._create_stream_with_retry(kwargs)
                if completion is not None:
                    completion.done = False
                    completion.finish_reason = None
                    if self._matches_supplement_response(resp_iter):
                        _observe_supplement_done(resp_iter, completion)
                aiter = resp_iter.__aiter__()
                continue
            delta = chunk.choices[0].delta if chunk.choices else None
            finish_reason = chunk.choices[0].finish_reason if chunk.choices else None
            if finish_reason:
                last_finish_reason = finish_reason
                if completion is not None:
                    completion.finish_reason = finish_reason

            # Usage comes in the final chunk (with empty choices or after finish)
            if chunk.usage:
                stream_usage = self._parse_usage(chunk.usage)

                # If this is the standalone usage chunk (choices is empty), yield it and we're done.
                # 必须携带累积的 tool_calls：部分网关（如 Gemini 经由 openai 兼容端点）在
                # finish_reason chunk（非 final）里给出 tool_call，usage 在独立的 final chunk 里。
                # 若此处不带 tool_calls，消费方只看 final chunk 就会丢掉工具调用 → 表现为"秒退"。
                if not chunk.choices:
                    yield StreamChunk(content="", tool_calls=final_tool_calls, is_final=True,
                                      usage=stream_usage, finish_reason=last_finish_reason)
                    continue

            if delta is None:
                # 有些网关最后一个 chunk 只带 finish_reason + usage、没有 delta 字段
                #（如 minimax-code 的 anthropic→openai 转换），SDK 解析后 delta=None。
                # 不能直接跳过：下面 finish_reason 分支还要汇总 tool_calls 并发出
                # final chunk，跳过会让整轮工具调用静默丢失，表现为模型只回了思考。
                if finish_reason not in ("tool_calls", "stop"):
                    continue
                delta = SimpleNamespace(
                    reasoning_content=None, content=None, tool_calls=None, model_extra={},
                )

            # 思考内容（reasoning_content）：deepseek-reasoner 等 reasoning 模型，以及部分中转把
            # 思考放在 delta.reasoning_content（或 model_extra 里）。与正文分流，避免漏进最终回答。
            rc = getattr(delta, "reasoning_content", None)
            if rc is None:
                me = getattr(delta, "model_extra", None) or {}
                rc = me.get("reasoning_content")
            if rc:
                _produced_any = True
                yield StreamChunk(content="", reasoning=rc)

            if delta.content:
                _produced_any = True
                content_buf += delta.content
                # 标记型工具调用（<tool_call>/<tool_use>）：未闭合 → 持续缓冲；
                # 已闭合 → 同样缓冲到 finish 统一解析。否则闭合标签到达的瞬间
                # opens==closes，整块会被下面的 else 当正文 yield 漏给用户。
                if _buf_has_unclosed_marked_tool(content_buf) or _MARKED_TOOL_RE.search(content_buf):
                    pass
                # Anthropic 风格 <tool_calls>/<invoke> 标记（function calling 退化成文本）：
                # 未闭合 → 持续缓冲，避免半截 XML 漏给用户；已闭合 → 也缓冲到 finish 统一解析。
                elif buf_has_unclosed_invoke(content_buf) or contains_invoke(content_buf):
                    pass
                # DSML 标记开头特征：一旦检测到就持续缓冲直到流结束或 finish
                elif self._contains_dsml(content_buf):
                    pass  # 继续缓冲，不 yield
                elif "<｜" in content_buf or "<|" in content_buf:
                    # 可能是 DSML 片段还没完整，继续缓冲（最多 200 字符探测）
                    if len(content_buf) < 200:
                        pass
                    else:
                        yield StreamChunk(content=content_buf)
                        content_buf = ""
                elif content_buf.rstrip().endswith("<"):
                    # 末尾 < 可能是 DSML 标记的开头，短暂缓冲等待后续字符
                    if len(content_buf) < 50:
                        pass
                    else:
                        yield StreamChunk(content=content_buf)
                        content_buf = ""
                else:
                    yield StreamChunk(content=content_buf)
                    content_buf = ""

            if delta.tool_calls:
                for tc_delta in delta.tool_calls:
                    idx = tc_delta.index
                    if idx not in tool_calls_acc:
                        tool_calls_acc[idx] = {"id": "", "name": "", "args_raw": ""}
                    if tc_delta.id:
                        tool_calls_acc[idx]["id"] = tc_delta.id
                    if tc_delta.function:
                        if tc_delta.function.name:
                            tool_calls_acc[idx]["name"] = tc_delta.function.name
                        if tc_delta.function.arguments:
                            # 标准流是分片增量直接拼接；但部分网关会在后续 chunk 重发
                            # 完整参数快照（见 _merge_tool_arguments），由它区分两种情况
                            tool_calls_acc[idx]["args_raw"] = _responses._merge_tool_arguments(
                                tool_calls_acc[idx]["args_raw"], tc_delta.function.arguments
                            )

            if finish_reason in ("tool_calls", "stop"):
                # 处理缓冲区中可能的文本 tool calls。三种格式**顺序、非互斥**地处理：
                # 同一段 content 可能混排多种标记（如 <tool_call>{...}</tool_call> 与
                # <invoke> 同时出现），若写成互斥 elif，先命中的分支会让后面的块既不被
                # 解析也不被剥离——工具静默丢失，且 XML 原样漏给用户；又因为 tool_calls
                # 非空，agent 层的文本兜底解析会被跳过，兜不回来。
                if content_buf:
                    # ① 标记型 <tool_call>/<tool_use>{json}
                    marked_calls = parse_marked_text_tool_calls(content_buf)
                    if marked_calls or _MARKED_TOOL_RE.search(content_buf):
                        # 哪怕一个块都解析不出来（如截断的半截块）也要剥，
                        # 否则包裹符里的内容会当正文漏给用户
                        content_buf = _strip_marked_tool_blocks(content_buf)
                        for mc in marked_calls:
                            tool_calls_acc[len(tool_calls_acc)] = {
                                "id": mc.id, "name": mc.name,
                                "args_raw": json.dumps(mc.arguments, ensure_ascii=False),
                            }

                    # ② Anthropic 风格 <invoke>/<parameter>（无 DSML 前缀）
                    invoke_calls = parse_invoke_tool_calls(content_buf)
                    if invoke_calls:
                        content_buf = strip_invoke_tool_blocks(content_buf)
                        for ic in invoke_calls:
                            tool_calls_acc[len(tool_calls_acc)] = {
                                "id": ic.id, "name": ic.name,
                                "args_raw": json.dumps(ic.arguments, ensure_ascii=False),
                            }

                    # ③ DSML
                    dsml_calls = self._parse_dsml_tool_calls(content_buf)
                    if dsml_calls:
                        import re as _re
                        dsml_start = _re.search(r'<[｜|][｜|]DSML[｜|][｜|]', content_buf)
                        # 保留 DSML 标记之前的正文
                        content_buf = content_buf[:dsml_start.start()] if dsml_start else ""
                        for dc in dsml_calls:
                            tool_calls_acc[len(tool_calls_acc)] = {
                                "id": dc.id, "name": dc.name, "args_raw": json.dumps(dc.arguments, ensure_ascii=False)
                            }

                    # 剥离后剩下的真正文（如「我来帮你操作。」）照常输出
                    if content_buf.strip():
                        yield StreamChunk(content=content_buf.strip())
                    content_buf = ""

                tool_calls = []
                for tc in tool_calls_acc.values():
                    try:
                        args = json.loads(tc["args_raw"]) if tc["args_raw"] else {}
                    except json.JSONDecodeError:
                        # 拼坏的参数此前被静默吞成 {}（工具照常执行但参数全空），很难排查。
                        # 记一条 warning 留痕（截断前 200 字符，同一工具同一串只 warn 一次）。
                        args = {}
                        _warn_key = f"{tc['name']}\x00{tc['args_raw']}"
                        if not private and _warn_key not in _bad_args_warned:
                            _bad_args_warned.add(_warn_key)
                            import logging as _log
                            _log.getLogger("ethan.providers.openai_compat").warning(
                                "[stream_chat] tool arguments JSON parse failed, using {}: model=%s tool=%s args_raw[:200]=%r",
                                self._model, tc["name"], tc["args_raw"][:200],
                            )
                    tool_calls.append(ToolCall(id=tc["id"], name=tc["name"], arguments=args))
                # If usage is already present in this chunk, it's the true final chunk.
                # If not, and stream_options is enabled, we expect a subsequent standalone usage chunk.
                is_final_now = bool(stream_usage) or not kwargs.get("stream_options")
                final_tool_calls = tool_calls  # 保存：若后续有独立 usage chunk，其 final yield 需要带上
                yield StreamChunk(content="", tool_calls=tool_calls, is_final=is_final_now,
                                  usage=stream_usage if is_final_now else None,
                                  finish_reason=finish_reason or last_finish_reason)

        # 中途断连 salvage：flush 剩余缓冲并标记 truncated，上层 agent 据此自动续接
        if _salvaged:
            if content_buf:
                # 剥除两个文本线格式。注意这里**不能**用「parse 成功」当门槛：断连场景下
                # 块本来就是截断的，parse 必然失败——而剥掉半截 XML 正是 salvage 的目的。
                # 安全性由 strip_invoke_tool_blocks 自身保证：它只在出现 <tool_calls> 或
                # <parameter> 时才动刀，仅提到 `<invoke` 一词的讲解性正文不受影响。
                pre = strip_invoke_tool_blocks(_strip_marked_tool_blocks(content_buf))
                if pre.strip():
                    yield StreamChunk(content=pre.strip())
            yield StreamChunk(content="", is_final=True, truncated=True)
