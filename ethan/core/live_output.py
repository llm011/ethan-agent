"""运行中工具的实时输出：只给有权查看该会话的客户端看，不进模型上下文。

背景：安装/构建类 shell 命令动辄跑几十秒到几分钟，期间界面上只有一个转圈。
本模块把「已经执行的那条命令」写出的 stdout/stderr 按批推给正在观看的客户端。

边界（与功能同等重要）：
- 只读不写：这里没有任何执行能力，只是把工具已经产生的字节转发出去。
- 不落库、不回放：实时输出只走内存，经 ``ChatRun.emit_transient`` 发给**当前在线**的
  订阅者，不进 ``run.events`` 回放缓冲，因此不会被 SSE 重连回放，也不会随
  ``tool_steps`` 落库、进检查点或被导出。断线重连的客户端拿到的是一份「当前已清洗
  输出」的快照，而不是逐字回放。
- 不改模型结果：工具返回给模型的字符串由工具自己决定，这里完全不参与。
- 隔离：输出按 ``(ChatRun, tool_call_id)`` 归属。别的会话、别的 run、同一 run 里并发
  的另一个工具调用都拿不到。
- 清洗：ANSI/终端控制序列、不可打印字符先剥掉；已知密钥真值与常见凭据形态脱敏；
  单批与累计都有上限，超限丢弃并如实标注「已省略」。
"""
from __future__ import annotations

import asyncio
import codecs
import re
import time
from dataclasses import dataclass, field

# 单次推送的最大字符数。超过的部分直接丢弃（不是攒着下次发）——实时输出是「最近
# 在输出什么」的提示，不是日志采集；攒着只会把内存占用和推送延迟一起拖大。
MAX_CHUNK_CHARS = 2000
# 每个工具调用累计保留在内存里的上限（环形缓冲）。到达后丢弃最旧的输出。
MAX_BUFFER_CHARS = 64_000
# 两次推送之间的最小间隔。安装日志每秒可产生上百行，逐行推送既浪费带宽，
# 也会让前端每秒重渲染上百次。
MIN_FLUSH_INTERVAL = 0.35
# 解码时一次最多处理的字节数，避免一个巨大的 write 阻塞事件循环。
MAX_READ_BYTES = 65536

# ── 终端控制序列清洗 ──────────────────────────────────────────────
#
# 目标是把输出变成「可以安全放进 JSON、再用纯文本渲染」的字符串。前端按纯文本
# 渲染（不走 innerHTML），所以这里要防的不是 XSS，而是：
#   1. 转义序列被原样显示成乱码（进度条的 \r、颜色码）；
#   2. 终端控制字符在复制粘贴、写日志、被别的消费者读到时产生副作用
#      （光标移动、清屏、OSC 剪贴板/超链接序列）。
#
# 处理顺序很重要：先整体移除转义序列，再逐字符处理剩余控制字符。反过来
# （先删 ESC）会把 `ESC[2J` 变成可见的 `[2J`。

# CSI：ESC [ ... 终止字节（@ 到 ~）。覆盖颜色、光标移动、清屏、滚动等。
_CSI_RE = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]")
# OSC：ESC ] ... BEL 或 ESC \。覆盖窗口标题、超链接（OSC 8）、剪贴板（OSC 52）等。
# OSC 8/52 尤其要整段删掉：只删起始符会把里面的 URL/剪贴板内容当成正文显示。
_OSC_RE = re.compile(r"\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)?")
# 其余两字节/三字节转义序列（字符集切换、私有序列如 ESC[?25h 之外的 ESC =、ESC > 等）。
_ESC_MISC_RE = re.compile(r"\x1b(?:[()][0-9A-Za-z]|[0-9A-Za-z=><78DEHMNOPQSTUVWXYZ\[\]\\\\^_{}~]|P[^\x07\x1b]*(?:\x07|\x1b\\)?)")
# 除换行/制表符外的 C0 控制字符与 DEL。保留 \t（列对齐的输出很常见）；
# \r 单独处理（见下）。
_CTRL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
# 孤立的 ESC（上面没匹配上的残片）。
_LONE_ESC_RE = re.compile(r"\x1b")
# C1 控制字符（U+0080–U+009F）：UTF-8 解码后可能出现的 8 位控制符。
_C1_RE = re.compile("[\u0080-\u009f]")
# 双向覆盖/控制字符：会把后续文字的显示顺序打乱，用来做「显示 A 实际是 B」的欺骗。
_BIDI_RE = re.compile("[\u200b\u200e\u200f\u202a-\u202e\u2060-\u2064\u2066-\u2069\ufeff]")

# ── 脱敏 ──────────────────────────────────────────────────────────
#
# 两层：① 已知密钥真值（与模型侧 mask_text 同源，保证「模型看不到的，实时流里也
# 看不到」）；② 形态启发式（输出里回显的 token、Authorization 头、带密钥的 URL）。
# 启发式不可能穷尽——这是降低误泄面的措施，不是「输出里绝不含敏感信息」的保证。
# 真正的闸门仍然是 shell 的 consent：命令要执行，先得用户授权。

# 形态固定的常见凭据前缀。
_TOKEN_SHAPE_RE = re.compile(
    r"\b(?:sk|ghp|gho|ghu|ghs|ghr|github_pat|xox[baprs]|AKIA|ASIA|AIza|ya29|glpat|shpat|npm_)"
    r"[-_][A-Za-z0-9_\-]{8,}\b"
)
# key/token/password/secret 等名字后的赋值或冒号。值不以认证方案词开头——
# `Authorization: Bearer xxx` 交给 _AUTH_SCHEME_RE 处理，这里若把 `Bearer` 当成值，
# 结果会变成 `Authorization: [redacted] [redacted]`（方案词被误吞）。
_NAMED_SECRET_RE = re.compile(
    r"(?i)\b([a-z0-9_]*(?:api[_-]?key|access[_-]?key|secret[_-]?key|token|secret|password|passwd|pwd|"
    r"authorization|credential|private[_-]?key|client[_-]?key|session[_-]?key)[a-z0-9_]*)"
    r"(\s*[=:]\s*)(\"[^\"]*\"|'[^']*'|(?!Bearer\b|Basic\b|Token\b)[^\s,;\"'&|)]{4,})"
)
# Bearer / Basic / Token 认证头（值可能不带引号，也可能跨空白）。
_AUTH_SCHEME_RE = re.compile(r"(?i)\b(Bearer|Basic|Token)\s+([A-Za-z0-9._~+/=\-]{8,})")
# URL 查询串里的密钥参数。
_URL_SECRET_RE = re.compile(r"(?i)([?&])(api[_-]?key|access[_-]?key|token|secret|password|sig|signature|key)=[^&\s]*")
# AWS 风格的签名 ID（40 位大写字母数字，出现在 SecretAccessKey 之后）。
_AWS_SECRET_RE = re.compile(r"(?i)(aws_secret_access_key\s*[=:]\s*)[A-Za-z0-9/+=]{20,}")

_REDACTED = "[redacted]"


def strip_ansi(text: str) -> str:
    """去掉终端转义序列与不可打印控制字符，保留换行与制表符。

    ``\\r`` 的处理：``进度 10%\\r进度 20%\\r`` 这类回车刷新，只保留最后一段
    （与终端上最终看到的一致）；``\\r\\n`` 折成 ``\\n``。
    """
    if not text:
        return ""
    text = _CSI_RE.sub("", text)
    text = _OSC_RE.sub("", text)
    text = _ESC_MISC_RE.sub("", text)
    text = _LONE_ESC_RE.sub("", text)
    text = text.replace("\r\n", "\n")
    # 回车刷新：同一行里最后一个 \r 之后的内容才是终端上留下的。
    if "\r" in text:
        text = "\n".join(seg.rsplit("\r", 1)[-1] for seg in text.split("\n"))
    text = _CTRL_RE.sub("", text)
    text = _C1_RE.sub("", text)
    text = _BIDI_RE.sub("", text)
    return text


# mask_text 产出的占位符（<secret:NAME>）。后续的形态脱敏不得再改写它，
# 否则用户看到的是 [redacted] 而不是「这里原来是哪个密钥」的引用。
_PLACEHOLDER_RE = re.compile(r"<secret:[^<>]*>")


def redact(text: str) -> str:
    """把已知密钥真值与常见凭据形态替换为占位符。"""
    if not text:
        return ""
    try:
        from ethan.core.services.secrets_store import mask_text

        text = mask_text(text)
    except Exception:
        # 脱敏失败时不能把原文放行：宁可这一段不显示。
        return ""
    # 先把占位符摘出来，形态脱敏后再放回。
    held: list[str] = []

    def _hold(m):
        held.append(m.group(0))
        return "\x00"

    text = _PLACEHOLDER_RE.sub(_hold, text)
    text = _TOKEN_SHAPE_RE.sub(_REDACTED, text)
    text = _AUTH_SCHEME_RE.sub(lambda m: f"{m.group(1)} {_REDACTED}", text)
    text = _AWS_SECRET_RE.sub(lambda m: m.group(1) + _REDACTED, text)
    text = _NAMED_SECRET_RE.sub(lambda m: f"{m.group(1)}{m.group(2)}{_REDACTED}", text)
    text = _URL_SECRET_RE.sub(lambda m: f"{m.group(1)}{m.group(2)}={_REDACTED}", text)
    for placeholder in held:
        text = text.replace("\x00", placeholder, 1)
    return text


@dataclass
class LiveOutput:
    """一次工具调用的实时输出状态。"""

    run: object = None  # ChatRun；类型不写死，避免 core 内循环 import
    tool_call_id: str = ""
    tool: str = ""
    started_at: float = field(default_factory=time.time)
    # 环形缓冲：只保留最近的输出，供重连的客户端取快照。
    buffer: str = ""
    dropped_chars: int = 0  # 因超限被丢弃的字符数（如实告知，不假装完整）
    _pending: str = ""
    _last_flush: float = 0.0
    _closed: bool = False

    @property
    def closed(self) -> bool:
        return self._closed

    def snapshot(self) -> dict:
        """当前已清洗输出的快照（重连/新订阅者用）。"""
        return {
            "tool_output_snapshot": True,
            "id": self.tool_call_id,
            "tool": self.tool,
            "output": self.buffer,
            "dropped_chars": self.dropped_chars,
        }

    def feed(self, text: str) -> None:
        """送入一段**原始**输出。清洗后进入待发区，由 ``flush`` 决定何时推送。"""
        if self._closed or not text:
            return
        cleaned = redact(strip_ansi(text))
        if not cleaned:
            return
        self._pending += cleaned
        # 待发区也要封顶：flush 间隔内输出再多，也不能无限攒。
        if len(self._pending) > MAX_CHUNK_CHARS * 4:
            self.dropped_chars += len(self._pending) - MAX_CHUNK_CHARS * 4
            self._pending = self._pending[-MAX_CHUNK_CHARS * 4:]

    def flush(self, *, force: bool = False) -> dict | None:
        """把待发区推出去。返回要发给客户端的事件，或 None（无新输出/未到间隔）。

        调用方负责把事件交给 ``run.emit_transient``。这里不持有 run 的订阅者，
        也不自己起定时器——推送节奏由读取循环驱动，命令结束即停。
        """
        if self._closed and not self._pending:
            return None
        now = time.monotonic()
        if not force and now - self._last_flush < MIN_FLUSH_INTERVAL:
            return None
        # 单批封顶，但**不丢弃**：超出部分留在待发区，下一批继续发。
        chunk = self._pending[:MAX_CHUNK_CHARS]
        self._pending = self._pending[MAX_CHUNK_CHARS:]
        if not chunk:
            return None
        self._last_flush = now
        self.buffer += chunk
        if len(self.buffer) > MAX_BUFFER_CHARS:
            overflow = len(self.buffer) - MAX_BUFFER_CHARS
            self.buffer = self.buffer[overflow:]
            self.dropped_chars += overflow
        event = {
            "tool_output": True,
            "id": self.tool_call_id,
            "tool": self.tool,
            "output": chunk,
        }
        if self.dropped_chars:
            # 如实告知：这份输出不完整。不标注就等于谎报「这就是全部输出」。
            event["dropped_chars"] = self.dropped_chars
        return event

    def close(self) -> None:
        self._closed = True


class LiveOutputRegistry:
    """进程内注册表：``(id(run), tool_call_id) → LiveOutput``。

    用 ``id(run)`` 而不是 ``session_id`` 作键的一部分：同一会话先后两个 run
    是不同对象，旧 run 的输出绝不能被新 run 的订阅者看到。
    """

    def __init__(self) -> None:
        self._items: dict[tuple[int, str], LiveOutput] = {}

    def open(self, run: object, tool_call_id: str, tool: str) -> LiveOutput | None:
        if run is None or not tool_call_id:
            return None
        key = (id(run), tool_call_id)
        item = LiveOutput(run=run, tool_call_id=tool_call_id, tool=tool)
        self._items[key] = item
        return item

    def get(self, run: object, tool_call_id: str) -> LiveOutput | None:
        if run is None or not tool_call_id:
            return None
        return self._items.get((id(run), tool_call_id))

    def for_run(self, run: object) -> list[LiveOutput]:
        if run is None:
            return []
        rid = id(run)
        return [item for (r, _), item in self._items.items() if r == rid]

    def close(self, item: LiveOutput | None) -> None:
        if item is None:
            return
        item.close()
        self._items.pop((id(item.run), item.tool_call_id), None)


_REGISTRY: LiveOutputRegistry | None = None


def get_live_output_registry() -> LiveOutputRegistry:
    global _REGISTRY
    if _REGISTRY is None:
        _REGISTRY = LiveOutputRegistry()
    return _REGISTRY


async def pump(proc: asyncio.subprocess.Process, item: LiveOutput) -> bytes:
    """边读边推：读取子进程 stdout 直到 EOF，返回**原始**字节（给模型用）。

    读取过程中把每个数据块交给 ``item.feed``，并把 ``item.flush()`` 产出的
    事件经 ``run.emit_transient`` 推给在线订阅者。推送是同步的 ``put_nowait``，
    不会拖慢读取；慢客户端的队列满了会丢实时输出（见 ``ChatRun.emit_transient``）。

    给模型的返回值是未经清洗的原始字节，与改造前 ``communicate()`` 拿到的一致。
    """
    chunks: list[bytes] = []
    assert proc.stdout is not None
    decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")
    while True:
        data = await proc.stdout.read(MAX_READ_BYTES)
        if not data:
            break
        chunks.append(data)
        # 增量解码：多字节字符可能被 read 切开，尾部不完整的序列留到下一轮，
        # 避免中文/emoji 被切成乱码。
        item.feed(decoder.decode(data))
        event = item.flush()
        if event is not None:
            _emit(item, event)
    return b"".join(chunks)


def _emit(item: LiveOutput, event: dict) -> None:
    """把一个实时事件交给 run 的 ``emit_transient``。失败只影响这次展示，不影响工具。"""
    emit = getattr(item.run, "emit_transient", None)
    if emit is None:
        return
    try:
        emit(event)
    except Exception:
        pass


__all__ = [
    "MAX_BUFFER_CHARS",
    "MAX_CHUNK_CHARS",
    "LiveOutput",
    "LiveOutputRegistry",
    "get_live_output_registry",
    "pump",
    "redact",
    "strip_ansi",
]
