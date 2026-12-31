"""对话「运行态」管理 —— 把一次 Agent 生成与 HTTP/SSE 连接解耦。

问题：原先 SSE 生成器边跑 `agent.stream_chat` 边 `yield`，生成逻辑绑死在连接上。
浏览器刷新 → 连接断开 → 生成任务被取消（抛 CancelledError，非 Exception，
保存逻辑兜不住）→ 整条回复既没生成完也没入库，刷新后只剩用户那句话。

方案：一次生成 = 一个 ChatRun。
- producer（后台 asyncio.Task）跑生成，把事件 `emit` 进缓冲，并扇出给所有订阅者。
- SSE 响应只是「一个订阅者」：先回放缓冲（断线重连能补齐），再实时读队列。
- 订阅者断开只是退订，**不影响 producer**——生成继续跑到底、正常入库。
- 重连时新建订阅者，回放完整缓冲 + 继续实时，体验类似 ChatGPT 刷新不丢。

并发安全：emit / subscribe 都是同步函数（中间无 await），asyncio 单线程下原子，
所以「快照缓冲 + 注册队列」之间不会有 emit 插队，重连不丢事件也不重复。
"""

from __future__ import annotations

import asyncio
import logging
import secrets
import time
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from ethan.core.supplement_images import SupplementImage

logger = logging.getLogger(__name__)

# 生成结束后保留 run 的宽限期（秒）：让刚好在收尾瞬间刷新的客户端仍能重连回放。
_GRACE_SECONDS = 90

# 订阅队列收到此哨兵表示「流结束」，消费者据此关闭 SSE。
_SENTINEL = object()

# 单个订阅者队列最多积压的事件数。正常情况下 SSE 消费者跟得上；积压说明客户端
# 读取很慢或连接半死。超过后**只丢实时输出**（tool_output），不丢正文/终态事件——
# 实时输出丢了只是少看几行日志，正文和 done 丢了会让界面永远转圈。
_SUBSCRIBER_QUEUE_LIMIT = 2000

# Watchdog 只诊断静默并兜底 producer 已崩溃但未 finish 的异常，不取消运行中的任务。
_WATCHDOG_INTERVAL = 180  # 每次检查间隔（秒），3 分钟
_WATCHDOG_STALL_SECS = 180  # 超过此时间无真实进展时发保活并记录诊断（秒）


@dataclass
class ChatRun:
    """一次 Agent 生成的运行态。"""

    session_id: str
    user_id: str = ""  # 会话归属用户。重连/查活跃时比对，防跨用户 attach（IDOR）
    events: list[dict] = field(default_factory=list)  # 回放缓冲：迄今所有 SSE 事件
    subscribers: set[asyncio.Queue] = field(default_factory=set)
    done: bool = False
    task: asyncio.Task | None = None  # producer 任务引用
    consent: Any = None  # WebConsentProvider，收尾时 cancel_all
    stop_requested: bool = False  # 用户主动停止（区别于「新 run 替换旧 run」的取消）：前者保存已生成的部分内容
    cancel_reason: str | None = None  # user | replaced | watchdog；系统取消不得伪装成用户停止
    finalizing: bool = False  # 最终回复已产出，正在落库/标题/浏览器收尾：不得因静默而取消
    start_time: float = field(default_factory=time.monotonic)
    last_event_time: float = field(default_factory=time.monotonic)  # 最后一次真实进展，heartbeat 不刷新
    watchdog_checks: int = 0  # 最近一次检查是否处于静默状态（0/1，仅用于诊断）
    watchdog_task: asyncio.Task | None = None  # watchdog 强引用，finish() 时取消
    # 用户「运行中补充信息」收件箱：inject() 入队，agent loop 每轮开头 drain_injected() 取走。
    # asyncio 单线程下 list.append / clear 原子，无需 lock。
    # 元素为 {"id": str, "content": str}：id 供前端删除定位（与 sessions.pending_injected 落库结构一致）。
    injected_messages: list[dict] = field(default_factory=list)
    supplement_recipient: object | None = field(default=None, repr=False)
    supplement_capability: str | None = None
    validating_supplement_images: bool = False
    supplement_submissions: dict[str, tuple[bytes, str]] = field(default_factory=dict, repr=False)
    supplement_image_count: int = 0
    supplement_image_bytes: int = 0
    supplement_image_assets: dict[str, list[SupplementImage]] = field(default_factory=dict, repr=False)
    # 当前正在执行的工具 task 引用（tool_call_id → asyncio.Task），由 ToolExecutor 注册/注销。
    # 用户可按 tool_call_id 取消单个工具而不影响整轮生成。
    tool_tasks: dict[str, asyncio.Task] = field(default_factory=dict)
    # 用户主动取消的工具 ID 集合：_run_one 据此区分「单工具取消」与「整轮取消」。
    cancelled_tool_ids: set[str] = field(default_factory=set)
    # 本 run 弹出的交互请求 ID（consent/ask_user/wait_for_user）：
    # producer 收尾时按 id 精确清理注册表，避免全量清理误杀其他并发 run。
    interaction_ids: set[str] = field(default_factory=set)
    # 每次 run 的唯一身份：客户端断线重连时绑定，防止旧游标附着到同会话的新 run。
    run_id: str = field(default_factory=lambda: secrets.token_hex(16))
    # 用户在「Ns 后第 x/y 次重试」倒计时上点「立即重试」的信号。
    # RunManager.create() 在运行中的事件循环里创建；provider 倒计时通过 ContextVar
    # 持有同一对象，端点 set() 即可提前结束退避。None 表示该 run 不支持跳过（测试/旧路径）。
    retry_skip_event: asyncio.Event | None = None
    # 本 run 当前进度消息行。watchdog 崩溃兜底只能更新这一行，绝不能按 session 批量改。
    progress_msg_id: int | None = None
    # 早标题任务：首条 query 发出后立即启动的智能标题生成，不等整轮生成结束。
    # finish() 时取消，避免已结束的 run 之后继续写库或 emit。
    title_task: asyncio.Task | None = None
    # 运行类型：普通对话为 "chat"，定时任务为 "schedule"。
    run_kind: str = "chat"
    # run 结束通知事件：RunManager.create() 在运行中的事件循环里创建，finish() 时 set()，
    # 供需要等待当前 run 结束再接续执行的请求（如定时任务运行中到达的对话消息）await。
    done_event: asyncio.Event | None = field(default=None, repr=False)

    def emit(self, event: dict) -> None:
        """记录一个事件并扇出给所有当前订阅者（同步，无 await）。"""
        # 不修改调用方字典：同一 dict 若被重复 emit，游标不能覆盖历史事件。
        event = {**event, "event_id": len(self.events) + 1, "run_id": self.run_id}
        self.events.append(event)
        # watchdog 自己发的保活不是进展；若用它刷新计时，日志会永远只显示一个 stall 窗口，
        # 真实静默时长被掩盖，且工具执行被误判后还会被自己的 heartbeat 续命一轮。
        if not event.get("heartbeat"):
            self.last_event_time = time.monotonic()
        for q in self.subscribers:
            q.put_nowait(event)

    def emit_transient(self, event: dict) -> bool:
        """只发给**当前在线**的订阅者，不记录、不回放。返回是否有订阅者收到。

        用于运行中工具的实时输出（见 ``ethan.core.live_output``）。与 ``emit`` 的区别：
        - 不进 ``events`` 回放缓冲：断线重连不会把几十 KB 的日志重放一遍，
          也不会让 ``run.events`` 随输出量线性膨胀；
        - 不占用 ``event_id``：游标只属于可回放事件，混入会让 Last-Event-ID 失配；
        - 不刷新 ``last_event_time``：有输出不等于有进展，watchdog 的静默诊断
          不能被日志流「续命」。

        订阅者队列满时丢弃本事件并返回 False，绝不阻塞 producer。
        """
        delivered = False
        for q in self.subscribers:
            if q.qsize() >= _SUBSCRIBER_QUEUE_LIMIT:
                continue
            try:
                q.put_nowait(event)
                delivered = True
            except asyncio.QueueFull:
                continue
        return delivered

    def request_cancel(self, reason: str, *, stop_requested: bool = False) -> bool:
        """请求取消并记录首个来源；返回是否实际发起了取消。

        用户停止后立刻换题、或 watchdog 取消后恰好被新请求替换时，
        不能覆盖最早的取消原因，否则落库状态会随竞态漂移。
        """
        if self.done or self.cancel_reason is not None:
            return False
        self.cancel_reason = reason
        if self.supplement_capability:
            self.set_supplement_recipient(None)
        if stop_requested:
            self.stop_requested = True
        if self.task is not None:
            self.task.cancel()
        return True

    def attach_task(self, task: asyncio.Task) -> None:
        """绑定 producer，并补发绑定前已经到达的取消请求。

        create() 与 task 赋值之间没有 await，但 stop/替换仍可能先被其他入口观察到；
        不能因为 task 当时还是 None 就让取消原因丢失、让 producer 继续跑。
        """
        self.task = task
        if self.cancel_reason is not None and not task.done():
            task.cancel()

    def set_supplement_recipient(self, recipient) -> None:
        if recipient is self.supplement_recipient and ((recipient is None) == (self.supplement_capability is None)):
            return
        self.discard_image_supplements()
        self.supplement_recipient = recipient
        self.supplement_capability = secrets.token_hex(16) if recipient is not None else None
        self.emit({"supplement_images": self.supplement_capability})

    def discard_image_supplements(self) -> None:
        ids = list(self.supplement_image_assets)
        for inj_id in ids:
            self.remove_injected(inj_id)
        if ids:
            self.emit_transient({"injected_ids": ids, "injected": []})

    def inject(self, item: dict) -> None:
        """外部异步注入补充信息：等下一轮调模型前由 agent loop 消费。

        item 形如 {"id": str, "content": str}。同步操作，asyncio 单线程下与 drain_injected() 互不交错。
        """
        self.injected_messages.append(item)

    def remove_injected(self, inj_id: str) -> bool:
        """消费前删除一条补充信息（用户点 X）。返回是否真的删到了。"""
        assets = self.supplement_image_assets.pop(inj_id, [])
        self.supplement_image_count -= len(assets)
        self.supplement_image_bytes -= sum(len(asset.raw) for asset in assets)
        before = len(self.injected_messages)
        self.injected_messages = [m for m in self.injected_messages if m.get("id") != inj_id]
        return len(self.injected_messages) < before

    def durable_pending_injected(self) -> list[dict]:
        return [item for item in self.injected_messages if isinstance(item, dict) and not item.get("image_run_id")]

    def drain_injected(self) -> list[str | dict]:
        """agent loop 每轮开头调一次：取走并清空待消费的补充信息。无则返回空列表。

        文字照旧保留字符串；图片转交一次性内存批次，不在队列中编码。
        """
        if not self.injected_messages:
            return []
        msgs = []
        for item in self.injected_messages:
            if not isinstance(item, dict):
                msgs.append(item)
            elif (item.get("image_run_id") == self.run_id and self.supplement_capability
                  and self.cancel_reason is None and not self.done and not self.finalizing):
                assets = self.supplement_image_assets.pop(item["id"], [])
                if assets:
                    msgs.append({"id": item["id"], "content": item["content"],
                                 "capability": self.supplement_capability, "assets": assets})
            elif not item.get("image_run_id"):
                msgs.append(item["content"])
        self.injected_messages.clear()
        return msgs

    def cancel_tool(self, tool_call_id: str) -> bool:
        """用户取消单个工具调用：标记 cancelled + cancel 对应 asyncio.Task。

        与 stop()（整轮取消）不同——只终止被点击的工具，其他并行工具继续执行，
        整轮生成继续（被取消工具的结果回灌为「用户已取消」，由 LLM 决定下一步）。
        返回是否找到了正在执行的工具 task。
        """
        self.cancelled_tool_ids.add(tool_call_id)
        task = self.tool_tasks.get(tool_call_id)
        if task is not None and not task.done():
            task.cancel()
            return True
        return False

    def subscribe(self, after_event_id: int = 0) -> tuple[asyncio.Queue, list[dict]]:
        """注册一个订阅者，返回 (队列, 游标之后的事件快照)。

        事件 id 从 1 开始单调递增。同步执行，与 emit 互不交错：快照边界之后
        emit 的事件会进队列，因此断线重连既不丢事件也不重复。
        """
        q: asyncio.Queue = asyncio.Queue()
        cursor = max(0, min(after_event_id, len(self.events)))
        backlog = list(self.events[cursor:])
        self.subscribers.add(q)
        # 实时输出不在回放缓冲里：给新订阅者补一份「当前已清洗输出」的快照，
        # 否则刷新页面后要等下一段输出到达才看得到内容。快照只含仍在执行的调用。
        for item in _live_outputs(self):
            if item.buffer:
                backlog.append(item.snapshot())
        return q, backlog

    def unsubscribe(self, q: asyncio.Queue) -> None:
        self.subscribers.discard(q)

    def finish(self) -> None:
        """producer 结束时调用：标记完成并给所有订阅者推哨兵。"""
        self.done = True
        if self.done_event is not None:
            self.done_event.set()
        self.supplement_image_assets.clear()
        self.supplement_submissions.clear()
        self.injected_messages = self.durable_pending_injected()
        self.supplement_recipient = self.supplement_capability = None
        if self.watchdog_task is not None and not self.watchdog_task.done():
            self.watchdog_task.cancel()
        if self.title_task is not None and not self.title_task.done():
            self.title_task.cancel()
        for q in self.subscribers:
            q.put_nowait(_SENTINEL)

    async def wait_done(self) -> None:
        """等待本 run 进入终态（done=True）。"""
        if self.done:
            return
        if self.done_event is None:
            self.done_event = asyncio.Event()
            if self.done:
                self.done_event.set()
        await self.done_event.wait()


def _live_outputs(run: "ChatRun") -> list:
    """本 run 里仍在执行的实时输出（延迟导入：live_output 不依赖本模块的类型）。"""
    try:
        from ethan.core.live_output import get_live_output_registry

        return get_live_output_registry().for_run(run)
    except Exception:
        return []


async def _run_watchdog(run: ChatRun, manager: "RunManager") -> None:
    """诊断静默并兜底崩溃；绝不因「没有新 SSE 事件」取消仍在运行的任务。

    工具、模型传输、外部内核、用户交互和最终收尾都可能是合法的长静默阶段，
    且各自有 deadline。事件流安静只能说明用户看不到进展，不能证明 producer 已死。
    因此本看门狗对运行中的任务只发保活与诊断日志；只有 task 已结束却未 finish
    才补 error/落库 interrupted。取消由用户停止、替换或各执行层自己的 timeout 触发。
    """
    try:
        await asyncio.sleep(_WATCHDOG_INTERVAL)
    except asyncio.CancelledError:
        return

    while True:
        # 是否还是同一个 run（没被新请求替换）
        current = manager._runs.get(run.session_id)
        if current is not run or run.done:
            return

        # producer task 已结束但没走到 finish()（崩溃路径遗漏）
        task = run.task
        if task is not None and task.done():
            exc = task.exception() if not task.cancelled() else None
            if not run.done:
                logger.warning(
                    "[Watchdog] producer for %s ended without finish() (exc=%s), patching",
                    run.session_id,
                    exc,
                )
                err_msg = "任务意外终止（内部错误）。如需继续请重新发送消息。"
                if exc:
                    from ethan.interface.routers.helpers import _friendly_error

                    try:
                        err_msg = _friendly_error(exc, None)
                    except Exception:
                        err_msg = str(exc)[:200]
                # producer 崩溃没走到定稿时，DB 里可能残留 status='running' 的进度
                # 占位行（content 空），不处理的话刷新后该行会无限转圈。标记 interrupted。
                # 只更新本 run 记录的 row id；按 session 批量更新会误伤随后创建的新 run。
                n = 0
                store = None
                try:
                    from ethan.memory.session import get_session_store, retry_on_db_locked

                    store = await get_session_store()
                    if run.progress_msg_id:
                        ok = await retry_on_db_locked(
                            store.update_message_status,
                            run.progress_msg_id,
                            "interrupted",
                            expected="running",
                        )
                        n = 1 if ok else 0
                except Exception:
                    logger.exception("[Watchdog] %s 标记 interrupted 失败", run.session_id)
                    if store is not None and run.progress_msg_id:
                        # 锁可能持续数分钟：脱离看门狗继续重试，别让占位行永远 running。
                        from ethan.memory.session import schedule_interrupted_retry

                        schedule_interrupted_retry(store, run.progress_msg_id)

                # DB await 期间可能已被同会话新 run 替换：旧 run 只关闭自己的流，
                # 不得 emit 到新 run，也不得安排一次会误删新 run 的延迟清理。
                if manager._runs.get(run.session_id) is not run or run.done:
                    run.finish()
                    return

                if n:
                    logger.info(
                        "[Watchdog] %s 已将进度行 %s 标记为 interrupted",
                        run.session_id,
                        run.progress_msg_id,
                    )
                run.emit({"error": err_msg})
                run.finish()
                manager.schedule_removal(run.session_id, expected_run=run)
            return

        # task 仍在运行：事件流安静不是死亡证明。只诊断，绝不自动取消；
        # 工具/模型/内核/交互各自承担 deadline，收尾另有异常兜底。
        stall_secs = time.monotonic() - run.last_event_time
        protected = bool(run.tool_tasks or run.interaction_ids or run.finalizing)
        if stall_secs >= _WATCHDOG_STALL_SECS:
            run.watchdog_checks = 1
            run.emit({"heartbeat": True, "elapsed": int(time.monotonic() - run.start_time)})
            logger.info(
                "[Watchdog] %s silent %.0fs (%s); task still running, not cancelling",
                run.session_id,
                stall_secs,
                "expected long phase" if protected else "no new events",
            )
        else:
            run.watchdog_checks = 0

        # 下一轮
        try:
            await asyncio.sleep(_WATCHDOG_INTERVAL)
        except asyncio.CancelledError:
            return


class RunManager:
    """全局 run 注册表（单例）：session_id → ChatRun。"""

    _instance: "RunManager | None" = None

    def __init__(self) -> None:
        self._runs: dict[str, ChatRun] = {}
        self._session_locks: dict[str, asyncio.Lock] = {}

    def is_session_locked(self, session_id: str) -> bool:
        """检查某会话是否已有排队锁且当前被持有（不惰性创建锁）。"""
        lock = self._session_locks.get(session_id)
        return lock is not None and lock.locked()

    def session_lock(self, session_id: str) -> asyncio.Lock:
        """返回某会话的 FIFO 串行锁（用于定时任务运行中到达的新消息排队）。"""
        lock = self._session_locks.get(session_id)
        if lock is None:
            lock = asyncio.Lock()
            self._session_locks[session_id] = lock
        return lock

    @classmethod
    def instance(cls) -> "RunManager":
        if cls._instance is None:
            cls._instance = RunManager()
        return cls._instance

    def get(self, session_id: str, user_id: str | None = None) -> ChatRun | None:
        """取 run。传 user_id 时校验归属——不匹配返回 None（防跨用户 attach，IDOR）。
        不传 user_id（None）仅供内部无归属语境使用，对外端点必须传。"""
        run = self._runs.get(session_id)
        if run is None:
            return None
        if user_id is not None and run.user_id != user_id:
            return None
        return run

    def has_active(self, session_id: str, user_id: str | None = None) -> bool:
        """是否存在「未完成」的 run（done 后的宽限期不算活跃，DB 已落库）。
        传 user_id 时校验归属，不匹配视为不存在。"""
        run = self.get(session_id, user_id)
        return run is not None and not run.done

    def active_session_ids(self, user_id: str | None = None) -> list[str]:
        """所有「未完成」run 的会话 id（权威全集，不经过会话列表切片）。

        /poll 的 active_sessions 早期实现只遍历 list_recent(50) 的切片，
        超长会话或定时任务很多时，当前会话可能滑出切片而被误报为「不活跃」，
        前端据此做僵尸 streaming 对账会误判。这里直接读 RunManager。
        传 user_id 时只返回该用户的 run（多用户隔离）。
        """
        return [
            sid
            for sid, run in self._runs.items()
            if not run.done and (user_id is None or run.user_id == user_id)
        ]

    def stop(self, session_id: str, user_id: str | None = None) -> bool:
        """用户主动停止某 session 的进行中生成：标记 stop_requested 并取消 producer 任务。

        与 create() 里「新 run 取消旧 run」不同——那是丢弃，这里会保存已生成的部分内容
        （由 _run_generation 的 CancelledError 分支根据 stop_requested 决定）。
        传 user_id 时校验归属，不匹配返回 False（防跨用户停别人的任务）。
        返回是否真的停了一个进行中的 run。"""
        run = self.get(session_id, user_id)
        if run is None or run.done:
            return False
        return run.request_cancel("user", stop_requested=True)

    def cancel_tool(self, session_id: str, tool_call_id: str, user_id: str | None = None) -> bool:
        """用户取消单个工具调用（不影响整轮生成）。

        传 user_id 时校验归属，不匹配返回 False（防跨用户取消别人的工具）。
        返回是否找到了正在执行的工具 task。"""
        run = self.get(session_id, user_id)
        if run is None or run.done:
            return False
        return run.cancel_tool(tool_call_id)

    def retry_now(self, session_id: str, user_id: str | None = None) -> bool:
        """用户在重试倒计时上点「立即重试」：提前结束当前这一段退避等待。

        与 stop() 不同——不取消 producer、不丢已生成内容，只 set 倒计时事件，
        真正的下一次上游尝试仍由 provider 的重试循环发起。
        返回是否存在可接收信号的活跃 run（倒计时是否正在等待由消费端自行判断）。"""
        run = self.get(session_id, user_id)
        if run is None or run.done or run.retry_skip_event is None:
            return False
        run.retry_skip_event.set()
        return True

    def create(
        self,
        session_id: str,
        consent: Any = None,
        user_id: str = "",
        *,
        run_kind: str = "chat",
    ) -> ChatRun:
        """为 session 创建新 run。若已有未完成的 run，先取消它，避免两个 writer。"""
        old = self._runs.get(session_id)
        if (
            old is not None
            and not old.done
            and old.user_id
            and user_id
            and old.user_id != user_id
        ):
            # session_id 在多用户库里可能撞名；全局注册表只按 id 索引，
            # 绝不能让后来的用户取消/顶替前一个人的活跃生成。
            raise PermissionError("该会话正在由其他用户生成，不能接管")
        if old is not None and not old.done:
            logger.warning("session %s 已有活跃 run，取消旧任务", session_id)
            old.request_cancel("replaced")
        run = ChatRun(session_id=session_id, user_id=user_id, consent=consent, run_kind=run_kind)
        # create() 一定在运行中的事件循环里被调用（下面随即 create_task），
        # 这里建的 Event 与 producer/端点同循环，可直接跨协程 set/wait。
        run.retry_skip_event = asyncio.Event()
        run.done_event = asyncio.Event()
        self._runs[session_id] = run
        run.watchdog_task = asyncio.create_task(_run_watchdog(run, self))
        # 一轮刚开始时就把会话行的 updated_at 推到现在。
        #
        # 为什么需要：前端「这条会话在别处被追加了一轮」的观测信号只有 updated_at
        # （/poll 的 active_sessions 帮不上忙 —— 那个标志位很快就会被 producer 翻掉，
        # 实测只在毫秒级窗口里为真，轮询根本抓不到）。而 updated_at 在这一轮里
        # 本来只会在**结束时**被 touch 一次，于是「刚开始」和「已结束」对客户端是同
        # 一个观测：都要等这一轮真的跑完才看得到。长的一轮（工具调用、深度检索）
        # 动辄几十秒，这段时间里界面完全不知道有事在发生；更糟的是如果这一轮是
        # 「跑完了会话、别处又追加一轮」里的那次追加，用户会一直盯着旧内容 ——
        # 正是这次要修的现象。
        #
        # 带 mark_read=True 是刻意的：本轮开始与结束各推一次 updated_at，末次带
        # mark_read 才把未读水位一起推平。若这里不带，本轮存在期间
        # updated_at > last_read_at 会成立，侧边栏立刻冒一个「未读」红点，
        # 而它本轮结束就被抹掉 —— 表现为无端闪一下。
        self._touch_session_soon(session_id, mark_read=True)
        return run

    def _touch_session_soon(self, session_id: str, mark_read: bool = False) -> None:
        """把会话行的 updated_at 推到现在（不阻塞调用方）。

        单独起一个 task 而不是 await：调用方是 RunManager.create()，它在 asyncio
        单线程里被同步调用（HTTP 处理函数里 await agent 之前），这里 await 会把它
        变成协程并拖慢建 run；而这一步只是给前端一个「开始变了」的信号，晚几十毫秒
        无所谓。

        不静默吞失败：updated_at 就是前端唯一的观测信号，DB 被别的 writer 锁住是
        常见情形（会话一多，落库与轮询会互相撞），退避重试几次，仍失败才记日志 ——
        这一轮的收尾 touch 还会再推一次，不会让这一轮彻底从列表顺序上消失。
        """
        if not session_id:
            return

        async def _touch() -> None:
            from ethan.memory.session import get_session_store, retry_on_db_locked

            try:
                store = await get_session_store()
                await retry_on_db_locked(store.touch, session_id, mark_read=mark_read)
            except Exception:
                logger.warning("推进会话 updated_at 失败 session=%s", session_id, exc_info=True)

        try:
            asyncio.create_task(_touch())
        except RuntimeError:
            # 没有运行中的事件循环（同步上下文里建 run）：不值得为一次时间戳推进
            # 拉起循环，这一轮自己的收尾 touch 一样会让前端看到变化。
            pass

    def schedule_removal(
        self, session_id: str, *, expected_run: ChatRun | None = None,
    ) -> None:
        """生成结束后，宽限期到点把 run 从注册表移除。"""
        asyncio.create_task(self._delayed_remove(session_id, expected_run))

    async def _delayed_remove(
        self, session_id: str, expected_run: ChatRun | None = None,
    ) -> None:
        await asyncio.sleep(_GRACE_SECONDS)
        run = self._runs.get(session_id)
        # 绑定对象时只移除发起清理的那一轮；否则旧 timer 可能删掉同会话已完成的新 run。
        if run is not None and run.done and (expected_run is None or run is expected_run):
            self._runs.pop(session_id, None)
            lock = self._session_locks.get(session_id)
            if lock is not None and not lock.locked():
                self._session_locks.pop(session_id, None)


SENTINEL = _SENTINEL
