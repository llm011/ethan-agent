"""统一的 stream_chat 消费器。

chat 路由（SSE）、lark、heartbeat、repl 四处都在做「遍历 agent.stream_chat()，
把 ToolEvent 收集成 tool_steps + 计时，文本累积到 full/thought」。本类收口该逻辑。

用法：
    collector = StreamCollector()
    async for item in agent.stream_chat(messages):
        text = collector.feed(item)  # ToolEvent→None（已记录）；文本→返回该块
        if text: ...  # 渠道特化处理（yield SSE / Live 渲染）
    # 结束后：collector.full / .thought / .tool_steps / .usage_dict
"""
from __future__ import annotations

import time
from typing import Any

from ethan.providers.base import InjectEvent, SkillsMatchedEvent, ThinkingEvent, ToolEvent


def _card_has_inline_image(card: Any) -> bool:
    """卡片是否带内联图片数据（base64 data URI）。

    这类卡片体积可达 MB 级，绝不能重复挂到 tool_steps 上。落盘为资产文件的
    卡片 url 形如 "assets/images/..."，不算内联，可以照常挂。
    """
    if not isinstance(card, dict):
        return False
    url = card.get("url")
    if isinstance(url, str) and url.startswith("data:"):
        return True
    # 兼容其他把 base64 直接放字段里的卡片形态
    for key in ("data", "dataUrl", "b64", "base64"):
        v = card.get(key)
        if isinstance(v, str) and len(v) > 4096:
            return True
    return False


class StreamCollector:
    def __init__(self):
        self.full: str = ""
        self.thought: str = ""
        self._reasoning: str = ""  # 模型思考链（reasoning_content / thinking），与正文分流：
                                 # - 用于 DeepSeek / Anthropic 等 reasoning 模型的续轮回传
                                 #   （API 要求：上一轮返回过 reasoning_content，下一轮必须原样
                                 #   带回；否则返回 400）
                                 # - 前端不展示该字段，仅内部持久化与回放使用
        self.tool_steps: list[dict] = []
        self.a2ui: list = []  # ui_card 工具汇总的 A2UI envelopes（持久化进 assistant 消息）
        self.mcp_apps: list = []  # 工具 UI 资源数据列表 [{uri, data}]，透传给前端 iframe 渲染
        self.cards: list = []  # 结构化卡片数据（web_search/image_search 产出），持久化后前端渲染横向滚动卡片
        self.matched_skills: list = []  # 本次对话命中的 Skill 列表 [{name, is_default}]
        self._times: dict[tuple[str, str], float] = {}
        self._progress_calls: dict[str, dict] = {}
        self._agent = None  # 可选，用于取 usage
        self._started_at: float | None = None
        self._first_text_at: float | None = None
        # 用户「看到第一个东西」的时刻：第一次工具调用开始 或 首段文本，取较早者。
        # TTFB 以此为基准（而非仅首字），这样先跑工具再出正文的场景也能正确反映「首响应」。
        self._first_visible_at: float | None = None
        # 用户「运行中补充信息」：InjectEvent 来了存这里，下一个 tool start 时挂到 step 上并清空。
        self._pending_injected: list[str] = []

    def bind(self, agent) -> "StreamCollector":
        """绑定 agent，结束时从 agent.usage 取 token。"""
        self._agent = agent
        self._started_at = time.time()
        return self

    def feed(self, item: Any) -> str | None:
        """处理一个 stream_chat 产出项。返回文本块（str）或 None（ToolEvent / ThinkingEvent / SkillsMatchedEvent）。"""
        if isinstance(item, ToolEvent):
            self.record_tool_event(item)
            return None
        if isinstance(item, ThinkingEvent):
            self._reasoning += item.delta
            return None  # 思考内容不计入正文
        if isinstance(item, InjectEvent):
            self._pending_injected.extend(item.messages)
            return None
        if isinstance(item, SkillsMatchedEvent):
            self.matched_skills = item.skills
            return None
        # 先累积 reasoning（与 content/text 独立字段）：DeepSeek reasoning_content 或
        # Anthropic thinking 作为 StreamChunk.reasoning 传入，需要回放给下一轮请求。
        rc = getattr(item, "reasoning", "")
        if rc:
            self._reasoning += rc
            # reasoning 只做累积，不对外 yield（渠道 UI 层通常不会显示思考过程）
        # 文本块
        text = item if isinstance(item, str) else getattr(item, "content", "")
        if not text:
            return None
        # Stream chunks are deltas, not replayed messages. Repeated tokens,
        # punctuation and Markdown delimiters must be concatenated verbatim.
        if self._first_text_at is None:
            self._first_text_at = time.time()
        if self._first_visible_at is None:
            self._first_visible_at = time.time()
        # 工具开始前累积的文本算作 thought（思考过程）
        if self.tool_steps and any(s["state"] == "running" for s in self.tool_steps):
            # 工具执行中收到的文本：暂归 full，工具结束后由调用方决定
            self.full += text
        else:
            self.full += text
        return text

    def record_tool_event(self, item: ToolEvent) -> dict | None:
        is_progress = item.tool_name == "progress_note"
        progress_id = item.progress_call_id if is_progress else ""
        if progress_id and progress_id in self._progress_calls and item.state == "start":
            return None  # Duplicate start; never reopen a completed call.
        if is_progress and item.state != "start":
            matched = self._progress_calls.get(progress_id)
            if not matched or matched["id"] != item.tool_call_id or matched["state"] != "running":
                return None  # Never recover a report by name or by the model's call ID alone.
        key = (item.tool_name, progress_id if is_progress else item.tool_call_id)
        if item.state == "start":
            # Every accepted start delimits the reply. Only ordinary tool rows
            # retain the preceding prose in their existing details.
            pre_thought = "" if is_progress else self.full
            self.full = ""
            # 第一次工具调用开始 = 用户看到第一个东西，记为 TTFB 起点
            if self._first_visible_at is None:
                self._first_visible_at = time.time()
            self._times[key] = time.time()
            self.tool_steps.append({
                "tool": item.tool_name,
                "id": item.tool_call_id or "",
                "args": item.args_summary,
                "intent": item.intent or "",
                "state": "running",
                "duration_ms": None,
                "gen_ms": item.gen_ms,
                "result_preview": "",
                "result_detail": "",
                "thought": pre_thought,
                "sub_steps": [],
                "cards": [],
                "entity_type": item.entity_type or "",
                "entity_id": item.entity_id or "",
                "injected": self._pending_injected.copy() if self._pending_injected else [],
            })
            self._pending_injected.clear()
            step = self.tool_steps[-1]
            if progress_id and item.tool_call_id:
                step["progress_call_id"] = progress_id
                self._progress_calls[progress_id] = step
            return step
        else:  # done / error
            _ended_ts = time.time()
            duration_ms = int(
                (_ended_ts - self._times.pop(key, _ended_ts)) * 1000
            )
            if getattr(item, "ui", None):
                self.a2ui.extend(item.ui)
            if getattr(item, "mcp_app", None):
                self.mcp_apps.append(item.mcp_app)
            if getattr(item, "cards", None):
                self.cards.extend(item.cards)
            if not is_progress:
                # Keep legacy recovery for ordinary tools, never select a report.
                running = [s for s in reversed(self.tool_steps)
                           if s["state"] == "running" and s["tool"] != "progress_note"]
                matched = next((s for s in running if item.tool_call_id and s["id"] == item.tool_call_id), None)
                if matched is None:
                    matched = next((s for s in running if s["tool"] == item.tool_name), None)
            if matched is not None:
                step = matched
                step["state"] = item.state
                step["duration_ms"] = duration_ms
                # 完成时刻（epoch 秒）。落库后重开会话仍能显示「完成于 hh:mm」；
                # 老消息没有这个字段，前端按 duration_ms 兜底（仅显示耗时）。
                step["ended_at"] = getattr(item, "ended_at", None) or _ended_ts
                step["result_preview"] = item.result_preview or ""
                if is_progress and item.state == "done" and item.public_progress.strip():
                    step["public_progress"] = item.public_progress
                step["result_detail"] = item.result_detail or ""
                step["sub_steps"] = item.sub_steps or []
                # 结构化卡片（如 web_search 结果）挂到该 step，供前端时间线直接渲染。
                # 只挂「轻量」卡片：带内联图片 base64 的卡片（file_read / image_search 的
                # data URI）一旦也挂一份，同一份数据会同时写进 messages.cards 和
                # tool_steps 两列，单条消息能膨胀到数 MB，前端点开会话要等好几秒。
                # 这类卡片前端从消息级 cards 渲染即可（tool-timeline 的 fallbackCards
                # 已覆盖 web_search 的老会话回退）。
                if getattr(item, "cards", None):
                    light = [c for c in item.cards if not _card_has_inline_image(c)]
                    if light:
                        step["cards"] = light
                # done/error 时补全 entity_type/entity_id（start 时已设，但兜底）
                if not step.get("entity_type") and item.entity_type:
                    step["entity_type"] = item.entity_type
                if not step.get("entity_id") and item.entity_id:
                    step["entity_id"] = item.entity_id
            return matched

    def flush_pending_injected(self) -> None:
        """流结束时兜底：若仍有未挂载的补充信息（inject 之后模型只回文本、没再调工具，
        `_pending_injected` 就永远等不到 tool start 来消费），挂到最后一个工具步骤上，
        避免这条补充信息既不展示也不持久化而静默丢失。无任何工具步骤时无处可挂，只能放弃
        （此时内容已进模型上下文、模型已据此回复，仅时间线标记缺失）。"""
        if self._pending_injected and self.tool_steps:
            last = self.tool_steps[-1]
            last["injected"] = (last.get("injected") or []) + self._pending_injected
            self._pending_injected.clear()

    @property
    def wire_transcript(self) -> list:
        return list(getattr(self._agent, "_wire_transcript", []) or [])

    @property
    def reasoning(self) -> str:
        # The UI bubble aggregates many rounds; never attach concatenated
        # reasoning to that single assistant. Full rounds live in the transcript.
        assistants = [m for m in self.wire_transcript if m.role == "assistant"]
        if assistants:
            return assistants[-1].reasoning or ""
        return self._reasoning

    @property
    def usage_dict(self) -> dict:
        if self._agent is not None:
            u = self._agent.usage
            if callable(getattr(u, "to_dict", None)):
                return u.to_dict()
            return {"input": u.input_tokens, "output": u.output_tokens, "cache": u.cache_tokens}
        return {"input": 0, "output": 0, "cache": 0}

    @property
    def ttfb_ms(self) -> int | None:
        if self._first_visible_at and self._started_at:
            return int((self._first_visible_at - self._started_at) * 1000)
        return None

    @property
    def total_ms(self) -> int | None:
        if self._started_at:
            return int((time.time() - self._started_at) * 1000)
        return None
