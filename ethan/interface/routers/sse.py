"""SSE consumer: converts a ChatRun event stream into Server-Sent Events."""
from __future__ import annotations

import asyncio
import json
from typing import AsyncGenerator

# SSE 心跳间隔：每 15 秒发一个注释行，防止 WebKit/WebView2 空闲断连
_SSE_HEARTBEAT_INTERVAL = 15.0


async def _sse_from_run(run, *, after_event_id: int = 0) -> AsyncGenerator[str, None]:
    """Consumer：把一个 ChatRun 的事件流转成 Server-Sent Events。

    按游标回放缓冲（断线重连只补新事件），再实时读队列直到收到结束哨兵。
    每条事件带 SSE `id:`，客户端用 Last-Event-ID 请求头续接。
    本生成器被取消（客户端断开）只退订，不影响 producer。

    心跳：队列空闲时每 15 秒发一个注释行，防止 WebKit/WebView2 空闲断连。
    """
    from ethan.core.run_manager import SENTINEL

    q, backlog = run.subscribe(after_event_id=after_event_id)
    try:
        for evt in backlog:
            # 跳过已解决的 consent 事件：刷新重连时不要再弹已回应过的授权弹窗
            if evt.get("consent_request") and run.consent is not None:
                req_id = evt.get("request_id", "")
                # 仍在 pending 中说明还没回应，需要重新展示
                if req_id and req_id not in getattr(run.consent, "_pending", {}):
                    continue
            # 跳过已解决的浏览器清理确认事件
            if evt.get("confirm_browser_cleanup"):
                req_id = evt.get("request_id", "")
                if req_id:
                    from ethan.browser.cleanup_confirm import _PENDING
                    if req_id not in _PENDING:
                        continue
            # 跳过已解决的 wait_for_user 事件
            if evt.get("wait_for_user_request"):
                req_id = evt.get("request_id", "")
                if req_id:
                    from ethan.core.wait_for_user import _REGISTRY as _WFU_REGISTRY
                    if req_id not in _WFU_REGISTRY:
                        continue
            # 跳过已解决的 ask_user 事件
            if evt.get("ask_user_request"):
                req_id = evt.get("request_id", "")
                if req_id:
                    from ethan.core.ask_user import _REGISTRY as _ASK_REGISTRY
                    if req_id not in _ASK_REGISTRY:
                        continue
            yield _format_sse_event(evt)
        # 若 subscribe 之后 producer 又 emit 并 finish，这些事件在 q 里且带有哨兵；
        # 不能只因 run.done 就跳过队列，否则本次连接会漏事件（只能靠再次重连补救）。
        if run.done and q.empty():
            return
        while True:
            try:
                item = await asyncio.wait_for(q.get(), timeout=_SSE_HEARTBEAT_INTERVAL)
            except asyncio.TimeoutError:
                # 空闲超时：发 SSE 注释心跳保活，前端会忽略
                yield ": keepalive\n\n"
                continue
            if item is SENTINEL:
                break
            yield _format_sse_event(item)
    finally:
        run.unsubscribe(q)


def _format_sse_event(event: dict) -> str:
    """事件带稳定 id，重连按 Last-Event-ID 只取增量。

    实时输出事件（``tool_output`` / ``tool_output_snapshot``）没有 ``event_id``：
    它们不进回放缓冲、不占游标，所以不带 ``id:`` 行。客户端解析时不会把它们
    当成新的游标，重连也就不会要求回放这些事件。
    """
    data = json.dumps(event, ensure_ascii=False)
    if "event_id" not in event:
        return f"data: {data}\n\n"
    return f"id: {event['event_id']}\ndata: {data}\n\n"
