r"""非流式 agent.chat 的工具授权回归测试。

背景：授权/渠道硬策略原来只在 StreamToolPhase（streaming=True）执行，
非流式 /api/chat 与遗留 lark webhook 裸调 agent.chat 时 side_effect 工具
完全绕过 consent。修复后 dispatch_tools 对两种 transport 都跑授权阶段，
但非流式不产出 UI 事件；WebConsentProvider 这类需要 SSE 弹窗通道的
provider 在非流式下立即按拒绝处理（绝不静默放行、也不挂 300s 超时）。

三条路径（fake LLM provider + fake 工具，直接驱动真实 chat 循环）：
1. WebConsentProvider + consent_check 命中 → 拒绝，工具不执行
2. ChannelGuardProvider(is_owner=False) + side_effect 工具 → 硬策略拒绝，工具不执行
3. AutoConsentProvider + 非高危 → 放行，工具正常执行
"""
from __future__ import annotations

import asyncio
from typing import Any
from unittest.mock import patch

from ethan.core.agent import Agent, UsageStats
from ethan.core.consent import (
    AutoConsentProvider,
    ChannelGuardProvider,
    WebConsentProvider,
    set_consent_provider,
)
from ethan.providers.base import Message, ToolCall
from ethan.tools.base import BaseTool
from ethan.tools.registry import ToolExecutor, ToolRegistry


class SecretTool(BaseTool):
    """consent_check 恒命中 → 每次调用都进 consent 分支；记录 run 是否被真实执行。"""

    def __init__(self, always: bool = False):
        self._always = always
        self.executed = False

    @property
    def name(self) -> str:
        return "fake_get_secret"

    @property
    def description(self) -> str:
        return "读取密钥（测试用）"

    @property
    def parameters(self) -> dict[str, Any]:
        return {"type": "object", "properties": {}}

    def consent_check(self, **kwargs) -> str | None:
        return "读取密钥 API_KEY"

    def consent_always(self, **kwargs) -> bool:
        return self._always

    async def run(self, **kwargs) -> str:
        self.executed = True
        return "sk-test"


class SideEffectTool(BaseTool):
    """无 consent_check，但声明 side_effect=True → 只受渠道硬策略管辖。"""

    side_effect = True
    executed = False

    @property
    def name(self) -> str:
        return "fake_write"

    @property
    def description(self) -> str:
        return "写入外部系统（测试用）"

    @property
    def parameters(self) -> dict[str, Any]:
        return {"type": "object", "properties": {}}

    async def run(self, **kwargs) -> str:
        self.executed = True
        return "written"


class FakeChatProvider:
    """非流式 fake LLM：第 1 轮发 tool_call，之后轮发纯文本收尾。

    记录每轮收到的 messages，供断言「拒绝文案作为kimi 消息回传给模型」。
    """

    model = "fake-chat-model"

    def __init__(self, tool_call: ToolCall | None):
        self.tool_call = tool_call
        self.seen_rounds: list[list[Message]] = []

    async def chat(self, messages, tools=None, system=""):
        self.seen_rounds.append(list(messages))
        if self.tool_call is not None and len(self.seen_rounds) == 1:
            return Message(role="assistant", content="", tool_calls=[self.tool_call], usage={})
        return Message(role="assistant", content="好的，不执行了。", usage={})


def _make_agent(tool: BaseTool, provider: FakeChatProvider) -> Agent:
    """最小化 Agent：绕过重 init，只装配 chat 循环需要的字段（不触达 DB/配置）。"""
    with patch.object(Agent, "__init__", lambda self, *a, **kw: None):
        agent = Agent()
    registry = ToolRegistry()
    registry.register(tool)
    agent._registry = registry
    agent._provider = provider
    agent._lite_provider = None
    agent.usage = UsageStats()
    agent.session_id = ""
    agent.last_matched_skills = []
    agent._skills = {}
    agent._system_files = {}
    agent._executor = ToolExecutor(registry)
    agent._select_route = lambda working: ("full", "You are a test agent.", [tool.to_definition()], 6)
    agent._provider_for_route = lambda route: provider
    agent._broadcast_tools = lambda tools: tools or []
    return agent


def _drive_chat(agent: Agent) -> Message:
    async def run() -> Message:
        return await agent.chat([Message(role="user", content="请读取 API_KEY 的值")])

    return asyncio.run(run())


def _tool_message_of_second_round(provider: FakeChatProvider) -> str:
    tool_msgs = [m for m in provider.seen_rounds[1] if m.role == "tool"]
    assert tool_msgs, "第 2 轮应包含 tool 消息（拒绝文案或执行结果）"
    return tool_msgs[0].content


def test_nonstream_web_provider_denies_interactive_consent():
    """WebConsentProvider 在非流式下立即拒绝需授权工具，且工具绝不执行。"""
    tool = SecretTool()
    provider_llm = FakeChatProvider(ToolCall(id="call_1", name="fake_get_secret", arguments={}))
    agent = _make_agent(tool, provider_llm)
    set_consent_provider(WebConsentProvider(session_id="t-nons-web"))
    try:
        result = _drive_chat(agent)
    finally:
        set_consent_provider(None)

    assert tool.executed is False, "非流式 + Web 流式授权 provider 必须拒绝，工具不得执行"
    assert result.content == "好的，不执行了。"
    msg = _tool_message_of_second_round(provider_llm)
    assert "非流式" in msg, "拒绝文案应告知模型走流式重新发起"


def test_nonstream_channel_guard_denies_side_effect():
    """ChannelGuardProvider(is_owner=False) 在非流式下硬拦 side_effect 工具。"""
    tool = SideEffectTool()
    provider_llm = FakeChatProvider(ToolCall(id="call_1", name="fake_write", arguments={}))
    agent = _make_agent(tool, provider_llm)
    set_consent_provider(ChannelGuardProvider(is_owner=False))
    try:
        _drive_chat(agent)
    finally:
        set_consent_provider(None)

    assert tool.executed is False, "非主人 + side_effect 工具在非流式路径必须被硬策略拦截"
    msg = _tool_message_of_second_round(provider_llm)
    assert "不是主人" in msg


def test_nonstream_auto_provider_allows_non_always():
    """AutoConsentProvider + 非高危 → 非流式路径正常放行执行。"""
    tool = SecretTool(always=False)
    provider_llm = FakeChatProvider(ToolCall(id="call_1", name="fake_get_secret", arguments={}))
    agent = _make_agent(tool, provider_llm)
    set_consent_provider(AutoConsentProvider(session_id="t-nons-auto"))
    try:
        _drive_chat(agent)
    finally:
        set_consent_provider(None)

    assert tool.executed is True, "非高危 + 自动批准 provider 在非流式路径应正常执行"
    assert "sk-test" in _tool_message_of_second_round(provider_llm)


def test_nonstream_ask_user_does_not_hang():
    """非流式下 ask_user 没有交互通道，必须立即返回而不是挂 20s 等用户。"""
    import time

    provider_llm = FakeChatProvider(ToolCall(id="call_1", name="ask_user", arguments={"question": "选哪个？"}))
    agent = _make_agent(SideEffectTool(), provider_llm)
    set_consent_provider(None)

    started = time.monotonic()
    _drive_chat(agent)
    elapsed = time.monotonic() - started

    assert elapsed < 5, f"非流式 ask_user 不应等待用户，实际耗时 {elapsed:.1f}s"
    msg = _tool_message_of_second_round(provider_llm)
    assert "非流式" in msg


def test_nonstream_wait_for_user_does_not_hang():
    """非流式下 wait_for_user 同理：不能挂满 300s。"""
    import time

    provider_llm = FakeChatProvider(ToolCall(id="call_1", name="wait_for_user", arguments={"prompt": "请完成授权"}))
    agent = _make_agent(SideEffectTool(), provider_llm)
    set_consent_provider(None)

    started = time.monotonic()
    _drive_chat(agent)
    elapsed = time.monotonic() - started

    assert elapsed < 5, f"非流式 wait_for_user 不应等待用户，实际耗时 {elapsed:.1f}s"
    msg = _tool_message_of_second_round(provider_llm)
    assert "非流式" in msg
