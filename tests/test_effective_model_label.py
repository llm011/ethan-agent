"""落库 / 前端 model 标签必须报「本轮实际使用的模型」，而不是主 provider 的模型。

线上误导现场（worker 查实）：用户问「查下深圳的天气」命中 fast 路由，
`fast_use_lite_model=True` → `_provider_for_route("fast")` 把本轮切给了
lite 模型 `buddy-proxy/deepseek-v4.1-flash`；但消息落库的 model 字段来自
`agent._provider.model`（主 provider 的 gpt-6.3-astra），前端气泡也显示
gpt-6.3-astra——实际调用是 deepseek，完全误导。

修法：
- `Agent._effective_provider` 记录本轮实际生效的 provider：
  run_loop 选定 route 的 provider 后写入；generation 里回退主 provider /
  timeout fallback 切换时同步，每轮 main 生成结束后再刷新一次；
- `Agent.effective_model` 返回它（未设置回退主模型）；
- `KernelRunner.model`（原生内核）跟随 `_effective_provider.model`，
  于是 producer 的 model 事件 / done 事件 / 落库 model 都如实报实际模型；
- 外部内核仍报内核名（语义不变）；后台任务仍走 `real_model`（不变）。
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

from ethan.core import agent as agent_mod
from ethan.core.agent import Agent, UsageStats
from ethan.core.run_manager import ChatRun
from ethan.providers.base import Message, StreamChunk
from ethan.tools.registry import ToolRegistry

# ── 装配 ────────────────────────────────────────────────────────────────


class _Provider:
    def __init__(self, model_name, script):
        self._model = model_name
        self.script = list(script)
        self.calls = 0

    @property
    def model(self):
        return self._model

    async def stream_chat(self, messages, tools=None, system=None, **kw):
        self.calls += 1
        item = self.script[min(self.calls - 1, len(self.script) - 1)]
        if isinstance(item, Exception):
            raise item
        for chunk in item:
            yield chunk

    async def chat(self, messages, tools=None, system=None, **kw):
        self.calls += 1
        return Message(role="assistant", content="chat reply")


class _Executor:
    def __init__(self):
        self.calls = []

    def reset_cache(self):
        pass

    async def execute(self, calls):
        from ethan.tools.base import ToolResult

        self.calls.extend(calls)
        return [ToolResult(tool_call_id=c.id, content="ok", is_error=False) for c in calls]


def _wire_agent(monkeypatch, provider, *, route="fast", lite=None, max_iters=6):
    """构造一个走真实 run_loop 的 Agent；`_provider_for_route` 返回 lite（若有）。"""
    agent = Agent.__new__(Agent)
    agent._provider = provider
    agent._lite_provider = lite
    agent._effective_provider = None
    agent._registry = ToolRegistry()
    agent._executor = _Executor()
    agent.usage = UsageStats()
    agent.session_id = ""
    agent.last_matched_skills = []
    agent._skills = None
    agent._system_files = {}
    agent._mode = ""
    agent.is_owner = False
    agent._select_route = lambda msgs: (route, "SYSTEM", [], max_iters)
    agent._provider_for_route = (
        lambda r: lite if (r == "fast" and lite is not None) else provider
    )
    agent._broadcast_tools = lambda ts: list(ts)
    agent._build_extended_memory = _async_value("memory")
    agent._build_all_tools_brief = lambda: "tools"
    agent._build_all_skills_brief = lambda: "skills"
    monkeypatch.setattr(agent_mod, "effective_input_budget", lambda: 10_000_000)
    return agent


def _async_value(value):
    async def fn(*args, **kwargs):
        return value

    return fn


def _final_text(text):
    return [StreamChunk(content=text), StreamChunk(content="", is_final=True,
                                                    usage={"input": 1, "output": 1})]


def _collect(agent):
    async def go():
        return [e async for e in agent.stream_chat([Message(role="user", content="查下深圳的天气")])]

    return asyncio.run(go())


# ── 1. 单元：Agent.effective_model ──────────────────────────────────────


class TestEffectiveModelProperty:
    def test_falls_back_to_main_when_no_effective_provider(self):
        agent = Agent.__new__(Agent)
        agent._provider = SimpleNamespace(model="gpt-6.3-astra")
        agent._effective_provider = None
        assert agent.effective_model == "gpt-6.3-astra"

    def test_returns_effective_provider_model(self):
        agent = Agent.__new__(Agent)
        agent._provider = SimpleNamespace(model="gpt-6.3-astra")
        agent._effective_provider = SimpleNamespace(model="deepseek-v4.1-flash")
        assert agent.effective_model == "deepseek-v4.1-flash"
        # 主模型属性不变（其他地方仍需要主模型 id）
        assert agent.model == "gpt-6.3-astra"


# ── 2. 集成：fast 路由切 lite → 落库/展示的 model 是 lite ─────────────


class TestFastRouteLiteModelLabel:
    def test_fast_route_uses_lite_and_effective_model_reports_it(self, monkeypatch):
        """fast 路由实际用 lite provider：effective_model 报 lite，不是主模型。"""
        main = _Provider("gpt-6.3-astra", [_final_text("主模型回复")])
        lite = _Provider("deepseek-v4.1-flash", [_final_text("deepseek 回复")])
        agent = _wire_agent(monkeypatch, main, route="fast", lite=lite)

        _collect(agent)

        assert lite.calls == 1, "fast 路由应真的走 lite provider"
        assert main.calls == 0
        assert agent.effective_model == "deepseek-v4.1-flash"
        # 主 provider 不变，避免影响后续轮 / 后台任务
        assert agent._provider is main

    def test_full_route_reports_main_model(self, monkeypatch):
        """full 路由（不切 lite）：effective_model 仍是主模型。"""
        main = _Provider("gpt-6.3-astra", [_final_text("主模型回复")])
        lite = _Provider("deepseek-v4.1-flash", [_final_text("不该走到这里")])
        agent = _wire_agent(monkeypatch, main, route="full", lite=lite)

        _collect(agent)

        assert main.calls == 1 and lite.calls == 0
        assert agent.effective_model == "gpt-6.3-astra"

    def test_fallback_to_main_provider_updates_effective_model(self, monkeypatch):
        """lite 调用失败回退主 provider：本轮实际用的是主模型，标签跟着变回主模型。"""
        main = _Provider("gpt-6.3-astra", [_final_text("主模型兜底回复")])
        lite = _Provider("deepseek-v4.1-flash", [RuntimeError("lite 挂了")])
        agent = _wire_agent(monkeypatch, main, route="fast", lite=lite)
        # 让 lite 的 stream_chat 第一次抛通用错误（非图片/长度/超时），
        # 走 `provider is not agent._provider and not content` 回退分支。
        agent._provider_for_route = lambda r: lite

        _collect(agent)

        assert main.calls == 1, "回退后应改用主 provider"
        assert agent.effective_model == "gpt-6.3-astra", "回退后标签要跟实际生效的 provider"

    def test_timeout_fallback_updates_effective_model(self, monkeypatch):
        """首轮超时 → timeout fallback provider 实际生效：标签跟随 fallback。"""
        main = _Provider("gpt-6.3-astra", [TimeoutError("slow")])
        fb = _Provider("fallback-model", [_final_text("fallback 回复")])
        agent = _wire_agent(monkeypatch, main, route="full")
        agent._provider_for_route = lambda r: main
        agent._get_timeout_fallback = lambda current: fb
        agent.same_model_retried = False

        # RunLoop 需要 agent._effective_provider 初始存在
        _collect(agent)

        assert fb.calls == 1, "超时后应改用 fallback provider"
        assert agent.effective_model == "fallback-model"


# ── 3. KernelRunner.model 跟随有效模型；外部内核语义不变 ─────────────


class TestKernelRunnerModelFollowsEffective:
    def _runner(self, kind, agent=None):
        from ethan.kernel.dispatch import KernelRunner
        from ethan.kernel.runtime import KernelRuntime

        rt = KernelRuntime()
        rt.kind = kind
        rt.display_name = "DSH"
        return KernelRunner(rt, agent, model="gpt-6.3-astra")

    def test_ethan_kernel_runner_follows_effective_provider(self):
        from ethan.kernel.runtime import KernelKind

        agent = SimpleNamespace(
            _provider=SimpleNamespace(model="gpt-6.3-astra"),
            _effective_provider=SimpleNamespace(model="deepseek-v4.1-flash"),
        )
        runner = self._runner(KernelKind.ETHAN, agent)
        assert runner.model == "deepseek-v4.1-flash"

    def test_ethan_kernel_runner_falls_back_to_startup_model(self):
        from ethan.kernel.runtime import KernelKind

        agent = SimpleNamespace(_provider=SimpleNamespace(model="gpt-6.3-astra"),
                                _effective_provider=None)
        runner = self._runner(KernelKind.ETHAN, agent)
        assert runner.model == "gpt-6.3-astra"

    def test_external_kernel_still_reports_kernel_name(self):
        from ethan.kernel.runtime import KernelKind

        agent = SimpleNamespace(_provider=SimpleNamespace(model="gpt-6.3-astra"),
                                _effective_provider=SimpleNamespace(model="deepseek-v4.1-flash"))
        runner = self._runner(KernelKind.DSH, agent)
        assert runner.model == "DSH"
        # 后台任务用的真实 model id 仍是启动时的主模型（与本次展示改动无关）
        assert runner.real_model == "gpt-6.3-astra"


# ── 4. producer 层：done 事件 / 落库 model 报实际模型 ─────────────────────


class TestProducerReportsEffectiveModel:
    def test_done_event_and_saved_message_report_lite_model(self, monkeypatch, tmp_path):
        """端到端走 producer：fast 档切 lite 后，done.model 与落库 message.model 都是 lite。"""
        from ethan.interface.routers import producers
        from ethan.kernel import dispatch
        from ethan.memory.session import SessionStore

        main = _Provider("gpt-6.3-astra", [_final_text("主模型不该被用到")])
        lite = _Provider("deepseek-v4.1-flash", [_final_text("深圳今天多云。")])
        agent = _wire_agent(monkeypatch, main, route="fast", lite=lite)

        async def noop(*args, **kwargs):
            return None

        for name in ("_maybe_consolidate", "_maybe_generate_skill", "_maybe_regen_title",
                     "_close_browser_sessions"):
            monkeypatch.setattr(producers, name, noop)
        monkeypatch.setattr("ethan.interface.routers.tasks._maybe_regen_title", noop)
        monkeypatch.setattr(producers, "_RunManager_schedule_removal", lambda *a, **k: None)
        monkeypatch.setattr(dispatch, "build_runner", lambda *a, **k: _RunnerFor(agent))

        async def scenario():
            store = SessionStore(tmp_path / "sessions.db")
            await store.init()
            try:
                session = await store.create(model="gpt-6.3-astra")
                run = ChatRun(session.id)
                agent.session_id = session.id
                await producers._run_generation(
                    run, agent, [Message(role="user", content="查下深圳的天气")], store, session.id,
                )
                return run, await store.load(session.id)
            finally:
                await store.close()

        run, loaded = asyncio.run(scenario())
        done = [e for e in run.events if e.get("done")][-1]
        assert done["model"] == "deepseek-v4.1-flash", "done 事件要报实际生效的模型"
        assert [m for m in loaded.messages if m.role == "assistant"][-1].model == "deepseek-v4.1-flash"


class _RunnerFor:
    """用真实 KernelRunner 语义（但只走原生 ethan 内核）包一个 agent 给 producer。"""

    def __init__(self, agent):
        from ethan.kernel.dispatch import KernelRunner
        from ethan.kernel.runtime import KernelKind, KernelRuntime

        rt = KernelRuntime()
        rt.kind = KernelKind.ETHAN
        rt.display_name = "Ethan 原生"
        self._inner = KernelRunner(rt, agent, model=agent._provider.model)
        self._agent = agent
        self.kernel_kind = "ethan"
        self.kernel_name = "Ethan 原生"
        self.kernel_session_id = ""
        self.kernel_model = ""
        self.usage = agent.usage
        self.model = self._inner.real_model
        self.real_model = self._inner.real_model

    @property
    def model(self):  # noqa: F811 - 动态跟随 _inner.model（KernelRunner 的 property）
        return self._inner.model

    @model.setter
    def model(self, value):
        self._model = value

    def __getattr__(self, item):
        return getattr(self._agent, item)

    async def stream_chat(self, messages):
        async for event in self._agent.stream_chat(messages):
            yield event
