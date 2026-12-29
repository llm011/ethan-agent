import asyncio
import hashlib
import json
from contextvars import ContextVar

from ethan.providers.base import ToolCall
from ethan.tools.base import BaseTool, ToolResult
from ethan.tools.builtin.progress_note import ProgressNoteTool

_JSON_TYPES = {"string", "integer", "number", "boolean", "object", "array"}

# 当前这次工具调用的归属：(ChatRun, tool_call_id)。由 ToolExecutor 在每个工具
# task 里设置——task 各自有独立的 context 副本，所以并发的工具调用互不串。
# 工具（目前只有 shell）据此把实时输出推给**这一次**调用的观看者；
# 没有设置时（单轮 CLI、测试直接调 run()）工具照常执行，只是不推实时输出。
CURRENT_TOOL_CALL: ContextVar[tuple[object, str] | None] = ContextVar(
    "ethan_current_tool_call", default=None,
)


def _coerce_by_schema(value, prop_schema):
    """按 JSON Schema 的 type 把值转成工具期望的类型；转不了就原样返回。

    文本型工具调用（anthropic 风格 <invoke>/<parameter>、DSML、call:tool{args}）
    只携带字符串，而工具签名可能是 int/bool/list。这里做一次保守修正：
    - 值已是目标类型 → 不动
    - integer/number：能解析成数字才转（"608" → 608，"abc" 原样留给工具报错）
    - boolean：只认 "true"/"false"/"1"/"0"，避免把任意非空串都当 True
    - array/object：仅当字符串是合法 JSON 且形状匹配时才转
    - type 缺失或未知（含 anyOf/oneOf 等复合 schema）→ 不动
    - type 是数组（联合类型，如 ["boolean","string"]）→ 不动
    """
    if not isinstance(prop_schema, dict) or not isinstance(value, str):
        return value
    t = prop_schema.get("type")
    # JSON Schema 允许 type 是数组（联合类型，如 browser_tab 的 collapse 声明
    # ["boolean","string"]）。这里必须先挡掉非字符串的 type —— 早前直接
    # `t not in _JSON_TYPES`，而 _JSON_TYPES 是 set，对 list 求 hash 会抛
    # TypeError: unhashable type: 'list'，再被工具执行器的裸 except 吞成
    # 「Tool error: unhashable type: 'list'」。结果是凡带联合类型参数的调用
    # （实测 organize 一附带 collapse 就整轮失败，必须只传 ops）全部走不通。
    # 联合类型不做猜测（与 anyOf/oneOf 同理）：值原样交给工具，由工具自己处理。
    if not isinstance(t, str) or t not in _JSON_TYPES:
        return value
    if t == "string":
        return value
    if t == "integer":
        try:
            return int(value.strip())
        except (TypeError, ValueError):
            return value
    if t == "number":
        try:
            return float(value.strip())
        except (TypeError, ValueError):
            return value
    if t == "boolean":
        low = value.strip().lower()
        if low in ("true", "1"):
            return True
        if low in ("false", "0"):
            return False
        return value
    # array / object：字符串里可能就是序列化好的 JSON
    if t == "array" and value.lstrip().startswith("["):
        try:
            parsed = json.loads(value)
        except (json.JSONDecodeError, ValueError):
            return value
        return parsed if isinstance(parsed, list) else value
    if t == "object" and value.lstrip().startswith("{"):
        try:
            parsed = json.loads(value)
        except (json.JSONDecodeError, ValueError):
            return value
        return parsed if isinstance(parsed, dict) else value
    return value


class ToolRegistry:
    def __init__(self):
        self._tools: dict[str, BaseTool] = {}

    def register(self, tool: BaseTool) -> None:
        self._tools[tool.name] = tool

    def get(self, name: str) -> BaseTool | None:
        return self._tools.get(name)

    def all(self) -> list[BaseTool]:
        return list(self._tools.values())


class ToolExecutor:
    def __init__(self, registry: ToolRegistry):
        self._registry = registry
        self._cache: dict[str, str] = {}  # 轮次内缓存：key = "tool_name:args_hash"
        # 当前关联的 ChatRun（由 producer 在 stream_chat 前设置）：用于注册 tool task 引用，
        # 使外部可通过 run.cancel_tool(tool_call_id) 取消单个工具。
        self._current_run = None
        self.checkpoint_hook = None

    def reset_cache(self) -> None:
        """每次新的 chat() 调用前重置。"""
        self._cache.clear()

    @property
    def current_run(self):
        return self._current_run

    @current_run.setter
    def current_run(self, run):
        self._current_run = run

    async def execute(self, tool_calls: list[ToolCall]) -> list[ToolResult]:
        run = self._current_run
        # 逐个创建 asyncio.Task 并注册到 run.tool_tasks，使外部可按 tool_call_id 取消。
        tasks: dict[str, asyncio.Task] = {}
        tasks_list: list[asyncio.Task] = []
        async def _checkpointed(tc):
            # 在本 task 的 context 里绑定归属：并发工具各自拿到自己的 (run, id)。
            CURRENT_TOOL_CALL.set((run, tc.id) if run is not None else None)
            hook = self.checkpoint_hook
            if hook is not None:
                await hook("started", tc, None)
            result = await self._run_one(tc)
            if hook is not None:
                await hook("cancelled" if getattr(result, "is_cancelled", False) else "finished", tc, result)
            return result

        for tc in tool_calls:
            existing = tasks.get(tc.id)
            if existing is not None:
                # 重复 tool_call id：复用首个任务的结果，避免 dict 覆盖导致 results 与调用列表错位。
                tasks_list.append(existing)
                continue
            t = asyncio.create_task(_checkpointed(tc))
            tasks[tc.id] = t
            tasks_list.append(t)
            if run is not None:
                run.tool_tasks[tc.id] = t
        try:
            results = await asyncio.gather(*tasks_list)
        except BaseException:
            # A persistence failure is fatal: do not let sibling tools outlive
            # this run after their cancellation handles have been removed.
            for task in tasks.values():
                if not task.done():
                    task.cancel()
            await asyncio.gather(*tasks.values(), return_exceptions=True)
            raise
        finally:
            # 无论正常完成还是整轮取消，都清理 task 引用
            if run is not None:
                for tc_id in tasks:
                    run.tool_tasks.pop(tc_id, None)
        return results

    async def _run_one(self, tc: ToolCall) -> ToolResult:
        run = self._current_run
        tool = self._registry.get(tc.name)
        if tool is None:
            return ToolResult(
                tool_call_id=tc.id,
                content=f"Unknown tool: {tc.name}",
                is_error=True,
            )

        # 可缓存的工具：命中缓存直接返回，避免重复调用。
        # intent 是展示用的注入参数，不影响工具语义，排除出缓存键（否则同实参不同 intent 会误判未命中）。
        if tool.cacheable:
            cache_args = {k: v for k, v in tc.arguments.items() if k != "intent"}
            args_hash = hashlib.md5(json.dumps(cache_args, sort_keys=True).encode()).hexdigest()
            cache_key = f"{tc.name}:{args_hash}"
            if cache_key in self._cache:
                return ToolResult(tool_call_id=tc.id, content=self._cache[cache_key])

        try:
            # 必填参数预校验：模型偶尔漏传/写错参数名（实测 recall_memory 被写成
            # input=query "..."，run() 抛裸 TypeError "missing 1 required positional
            # argument"）。在这里拦下并给可读错误，模型拿到后能立刻自查重试。
            valid_params = set(tool.parameters.get("properties", {}).keys())
            required = tool.parameters.get("required") or []
            missing = [p for p in required if p not in tc.arguments]
            if missing:
                user_facing = sorted(valid_params - {"intent"})
                return ToolResult(
                    tool_call_id=tc.id,
                    content=(
                        f"Tool error: missing required argument(s) {', '.join(missing)} "
                        f"for '{tool.name}'. Valid arguments: {user_facing}. "
                        f"Received: {sorted(tc.arguments.keys())}. Fix the arguments and retry."
                    ),
                    is_error=True,
                )
            # 只传工具 schema 里声明的参数：剥掉 intent（展示用）以及模型偶尔幻觉出的
            # 多余字段（如 description=），防止 run() 报 unexpected keyword argument。
            run_args = {k: v for k, v in tc.arguments.items() if k in valid_params}
            # 按 schema 把参数值修正成本工具期望的类型：文本型工具调用（XML 标记、
            # call:tool{args}）天然只给字符串，"x": "608" 传进期望 int 的工具会崩。
            schema_props = tool.parameters.get("properties") or {}
            run_args = {
                k: _coerce_by_schema(v, schema_props.get(k))
                for k, v in run_args.items()
            }
            out = await tool.run(**run_args)
            # 工具可返回 str（普通）或 ToolResult（携带 sub_steps 等元信息）
            if isinstance(out, ToolResult):
                result = out
                result.tool_call_id = tc.id  # 工具自身不知道 call id，由执行器回填
            else:
                result = ToolResult(tool_call_id=tc.id, content=out)

            # 安全网：把工具输出里出现的任何已知 secret 真值替换成掩码，
            # 防止 `echo $KEY` 这类把注入的密钥回流进模型上下文。
            # get_secret 是授权取值路径，放行原文（否则 Agent 取出来没法用）。
            if tc.name != "get_secret" and result.content:
                from ethan.core.services.secrets_store import mask_text
                result.content = mask_text(result.content)
                if result.receipt is not None:
                    result.receipt = json.loads(mask_text(json.dumps(result.receipt, ensure_ascii=False)))

            if tool.cacheable:
                self._cache[cache_key] = result.content

            # 超长结果用廉价模型压缩（只压缩 content，保留 sub_steps）
            # no_compress 工具（file_read/shell/web_fetch/skill_read）必须逐字给模型，跳过压缩
            # 其他工具（web_search/grep/browser snapshot）由 compressor 根据阈值判断
            if not getattr(tool, "no_compress", False):
                from ethan.tools.result_compressor import COMPRESS_THRESHOLD, maybe_compress
                if len(result.content) > COMPRESS_THRESHOLD:
                    result.content = await maybe_compress(tc.name, result.content)

            # Only this registered built-in may designate its result as a public report.
            # An empty invocation produces a status string, not a report.
            note = run_args.get("text")
            result.public_progress_report = (
                type(tool) is ProgressNoteTool and isinstance(note, str) and bool(note.strip())
            )
            return result
        except asyncio.CancelledError:
            # 区分「用户取消单个工具」与「整轮生成被取消」：
            # 前者（tc.id in run.cancelled_tool_ids）→ 返回「已取消」结果，生成继续
            # 后者 → 重新抛出，让 gather → producer 的 CancelledError 分支处理
            if run is not None and tc.id in run.cancelled_tool_ids:
                return ToolResult(
                    tool_call_id=tc.id,
                    content="用户已取消此工具调用。",
                    is_cancelled=True,
                )
            raise
        except Exception as e:
            return ToolResult(
                tool_call_id=tc.id,
                content=f"Tool error: {e}",
                is_error=True,
            )
