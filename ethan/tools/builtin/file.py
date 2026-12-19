"""File Tool — 读取和写入本地文件。"""
import base64
import json
import logging
from pathlib import Path

from ethan.tools.base import BaseTool, ToolResult
from ethan.tools.file_execution import digest, execute_file_change

logger = logging.getLogger(__name__)


def _resolve_path(path: str) -> Path:
    """解析文件工具路径：绝对路径保持不变，相对路径优先基于请求工作目录。

    ACP 的 session cwd 通过 ContextVar 注入；Web/REPL 等既有渠道没有设置它，
    继续沿用 Path.resolve() 基于进程 cwd 的旧语义。
    """
    p = Path(path).expanduser()
    if not p.is_absolute():
        from ethan.core.context import get_working_dir

        working_dir = get_working_dir()
        if working_dir:
            p = Path(working_dir).expanduser() / p
    return p.resolve()


# 图片扩展名 → MIME 映射（按扩展名快速识别）
_IMAGE_MIME = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".gif": "image/gif",
    ".webp": "image/webp",
    ".bmp": "image/bmp",
    ".svg": "image/svg+xml",
}

# 文件头魔数 → MIME（扩展名不可靠时兜底）
_MAGIC_MIME = [
    (b"\x89PNG\r\n\x1a\n", "image/png"),
    (b"\xff\xd8\xff", "image/jpeg"),
    (b"GIF87a", "image/gif"),
    (b"GIF89a", "image/gif"),
    (b"RIFF", "image/webp"),  # RIFF....WEBP
]

# VLM API 接受的图片格式。svg 是矢量文本、bmp 基本无人用，两家主流 API 都不收
# 作为 image block，这两类只给前端卡片 + 路径说明，不附图给模型。
_VLM_MIMES = {"image/png", "image/jpeg", "image/gif", "image/webp"}


def _is_browser_shot(p: Path) -> bool:
    """判断文件是否为浏览器截图（/tmp/ethan-browser-shots/shot-*）。

    浏览器截图本身是临时文件（30min / 200 张自动清理），file_read 读到它时
    不再复制一份进长期资产 assets/images，而是直接引用临时路径的 HTTP URL。
    """
    try:
        from ethan.browser import screenshot as shot_mod

        if not p.name.startswith("shot-"):
            return False
        resolved = p.resolve()
        root = shot_mod.SHOTS_DIR.resolve()
        # 截图按用户分目录（root/<user>/shot-*），兼容旧顶层文件
        return resolved.parent == root or resolved.parent.parent == root
    except Exception:
        return False


def _persist_image_asset(filename: str, data: bytes, mime: str, source_path: Path | None = None) -> str | None:
    """把图片写入会话资产目录，返回可直接给前端 <img> 用的相对 URL。

    返回形如 "assets/images/<session_id>/<file>.png"；无 session 上下文或
    落盘异常时返回 None，由调用方决定降级策略。

    浏览器截图（/tmp/ethan-browser-shots/shot-*）是临时文件：不复制进长期资产，返回
    "browser/shot/<name>"，由 /api/browser/shot/ 路由直接服务。

    走 assets 目录而非内联 base64 的原因：卡片数据会随消息持久化到
    messages.cards / tool_steps，内联一张 1MB 截图会让整个会话的详情响应
    膨胀到数 MB，前端点开会话要等数秒。落盘后这些端点带 immutable 缓存。
    """
    try:
        if source_path is not None and _is_browser_shot(source_path):
            return f"browser/shot/{source_path.name}"
        from ethan.core.assets import save_image
        from ethan.core.context import get_session_id

        sid = get_session_id() or "no_session"
        idx = 0  # 单图场景固定 0；save_image 用时间戳+内容哈希保证唯一
        segments = save_image(sid, idx, base64.b64encode(data).decode("ascii"), mime)
        if not segments:
            return None
        rel_path, _ = segments[0]
        return f"assets/images/{rel_path}"
    except Exception:
        logger.warning("persist image asset failed: %s", filename, exc_info=True)
        return None


def _detect_image_mime(path: Path) -> str | None:
    """判断文件是否为图片，返回 MIME 或 None。扩展名 + 魔数双重判定。"""
    ext = path.suffix.lower()
    if ext in _IMAGE_MIME:
        return _IMAGE_MIME[ext]
    # 扩展名未命中，读前 16 字节看魔数
    try:
        with open(path, "rb") as f:
            head = f.read(16)
        for magic, mime in _MAGIC_MIME:
            if head.startswith(magic):
                if mime == "image/webp" and not head[8:12] == b"WEBP":
                    continue
                return mime
    except Exception:
        pass
    return None


def _is_inside_secrets(path: str) -> bool:
    """路径是否落在 ~/.ethan/.secrets/ 目录内。"""
    try:
        from ethan.core.config import CONFIG_DIR
        secrets_dir = (CONFIG_DIR / ".secrets").resolve()
        p = _resolve_path(path)
        return secrets_dir in p.parents or p == secrets_dir
    except Exception:
        return ".secrets" in Path(path).parts


def _trusted_roots() -> list[Path]:
    """用户配置的信任目录白名单（config.yaml tools.trusted_dirs，见 `ethan trust`）。

    跳过空串和 "/"（白名单根目录等于全盘放行，属误配置，静默忽略）。
    """
    try:
        from ethan.core.config import get_config

        roots = []
        for d in get_config().tools.trusted_dirs:
            if not d or d.strip() == "/":
                continue
            roots.append(Path(d).expanduser().resolve())
        return roots
    except Exception:
        return []


def _is_safe_path(path: str) -> bool:
    """是否落在「默认豁免」目录内（写入无需授权）：系统临时目录 /tmp 等，
    或用户配置的信任目录（tools.trusted_dirs，含子目录）。
    安全起见：密钥目录永不豁免。"""
    if _is_inside_secrets(path):
        return False
    try:
        import tempfile
        p = _resolve_path(path)
        safe_roots = [Path("/tmp").resolve(), Path(tempfile.gettempdir()).resolve()]
        safe_roots.extend(_trusted_roots())
        return any(root == p or root in p.parents for root in safe_roots)
    except Exception:
        return False


def _dir_scope(path: str) -> str:
    """授权记忆作用域 = 文件所在目录的绝对路径（授权该目录后，子目录/同目录文件免问）。"""
    try:
        return str(_resolve_path(path).parent)
    except Exception:
        return path


class FileReadTool(BaseTool):
    no_compress = True  # 文件原文必须逐字给模型，绝不压成摘要（否则模型反复重读拿不到真内容）
    cacheable = False   # 不缓存：图片需返回 cards（缓存只存 content 会丢 cards），且文件可能被修改
    name = "file_read"
    description = "Read the contents of a local file. Use when you need to see what's in a file."
    parameters = {
        "type": "object",
        "properties": {
            "path": {
                "type": "string",
                "description": "Absolute or relative file path.",
            },
            "offset": {
                "type": "integer",
                "description": "Start reading from this line number (1-based). Use for paginated reading of large files.",
                "default": 0,
            },
            "max_lines": {
                "type": "integer",
                "description": "Maximum lines to read (default: all). Combined with offset for pagination.",
                "default": 0,
            },
        },
        "required": ["path"],
    }

    def consent_check(self, path: str = "", **kwargs) -> str | None:
        if _is_inside_secrets(str(path)):
            # .secrets 目录硬拦截在 run() 中，这里无需弹授权
            return None
        return None

    def consent_scope(self, path: str = "", **kwargs) -> str:
        # 密钥文件按单文件授权（每个 secret 单独问一次），不做目录级放行
        try:
            return str(_resolve_path(path))
        except Exception:
            return path or self.name

    async def run(self, path: str, max_lines: int = 0, offset: int = 0) -> str | ToolResult:
        p = _resolve_path(path)
        if _is_inside_secrets(str(p)):
            return (
                "Error: 禁止读取 .secrets 目录下的文件。"
                "密钥只能通过 list_secrets / get_secret 工具访问。"
                "如果密钥不存在，请提示用户用 set_secret 配置。"
            )
        if not p.exists():
            return f"File not found: {p}"
        if not p.is_file():
            return f"Not a file: {p}"

        # 图片：返回 ToolResult（content 给模型简短说明，cards 给前端渲染图片）
        # offset/max_lines 对图片无意义，整张返回
        mime = _detect_image_mime(p)
        if mime:
            size = p.stat().st_size
            if size > 5_000_000:
                return f"📷 图片 {p.name}（{mime}）过大（{size} 字节），未渲染。建议缩小后重试。"
            try:
                data = p.read_bytes()
                # 给模型：文字说明 + 图片本体。模型（VLM）读截图后能直接「看到」内容，
                # 这是「截个图看看界面啥状态」的主通路；仅当格式被 VLM API 接受时附图，
                # svg/bmp 不附，文案也不能声称「已附上」（模型会以为看到了其实没有）。
                # 非 VLM 模型由 agent 层 reactive strip（图片报错写盘重试）/
                # provider 层 supports_vision 兜底剥离，不会 400。
                attach = mime in _VLM_MIMES
                model_content = (
                    f"📷 已读取图片文件 {p.name}（{mime}），"
                    + ("图片内容已附在本结果中，可直接查看分析；" if attach else "")
                    + "图片已在前端以卡片形式渲染展示，无需在回复中重复贴出。"
                )
                card = {
                    "type": "image",
                    "title": p.name,
                    # 落盘为资产文件后 url 已是相对路径，必须留空 local_path：
                    # 前端 getImageSrc() 优先吃 local_path 并拼成 /api/images/<basename>，
                    # 那是 image_search 下载图的端点（强制 img_ 前缀 + 只服务 /tmp/ethan_images），
                    # 填本机路径会 400 破图。与 _migrate_inline_image_cards 的产出结构保持一致。
                    "local_path": "",
                    "source": "file_read",
                    "page_url": "",
                    "width": None,
                    "height": None,
                    "size_kb": round(size / 1024, 1),
                }
                # 给前端：图片落盘为资产文件，卡片只带相对路径，由 /api/assets/images/
                # 端点（带 immutable 缓存）提供。绝不内联 base64——它会被写进 messages.cards
                # 和 tool_steps，让单条会话的响应膨胀到数 MB，点开会话要等好几秒。
                asset = _persist_image_asset(p.name, data, mime, source_path=p)
                if asset:
                    card["url"] = asset
                else:
                    # 落盘失败（无 session 上下文/磁盘异常）：退回 data URI 至少保证能看，
                    # 但记录告警——这是应尽量避免的降级路径。
                    logger.warning("file_read: 图片资产落盘失败，降级为内联 base64: %s", p)
                    card["url"] = f"data:{mime};base64,{base64.b64encode(data).decode('ascii')}"
                # 附图给模型：先缩到视觉 API 的经济尺寸（1568px，超出部分纯浪费 token），
                # 与落盘用的 _MAX_IMAGE_DIM=8000（长图切分阈值）不是一个口径。
                # 这些图只进会话内存上下文（tool 消息不入库），不会像 cards 那样写进 DB。
                images = None
                if attach:
                    from ethan.core.assets import VISION_MAX_DIM, downscale_image_b64

                    # media_type 必须取 downscale 返回值：>1568px 的 gif/webp 缩放后
                    # 会被重编码为 PNG，沿用原 mime 会造成「PNG 字节 + image/gif 标注」
                    # 的错配，API 端解码失败。
                    scaled_b64, _, img_mime = downscale_image_b64(
                        base64.b64encode(data).decode("ascii"), mime, max_dim=VISION_MAX_DIM
                    )
                    # 附图前校验「图是否可解码」：图损坏时（如 adb 截图被 CRLF 污染）
                    # 原样附出去必然 400 + reactive strip 循环，改为如实告知未附图，
                    # 避免模型以为看到了其实没有。Pillow 缺失时无法本地校验，维持附图
                    # 交由 reactive 兜底（Pillow 是正式依赖，这只在异常环境里发生）。
                    try:
                        import io as _io

                        from PIL import Image as _Image
                    except ImportError:
                        _Image = None
                    _undecodable = False
                    if _Image is not None:
                        try:
                            with _Image.open(_io.BytesIO(data)):
                                pass
                        except Exception:
                            _undecodable = True
                    if _undecodable:
                        model_content = (
                            f"📷 已尝试读取图片文件 {p.name}（{mime}），但图片数据无法解码（文件可能已损坏）。"
                            "未能附图，你无法直接看到图片内容。"
                        )
                    else:
                        images = [{"data": scaled_b64, "media_type": img_mime}]
                return ToolResult(tool_call_id="", content=model_content, cards=[card], images=images)
            except Exception as e:
                return f"Read image error: {e}"

        if p.stat().st_size > 1_000_000 and max_lines == 0:
            return f"File too large ({p.stat().st_size} bytes). Use offset + max_lines to read partially."

        try:
            text = p.read_text(encoding="utf-8", errors="replace")
        except Exception as e:
            return f"Read error: {e}"

        lines = text.splitlines()
        start = max(offset - 1, 0) if offset > 0 else 0
        if max_lines > 0:
            lines = lines[start:start + max_lines]
        elif start > 0:
            lines = lines[start:]
        text = "\n".join(lines)

        # 不截断，file_read 有 no_compress=True，原样进 context
        return text or "(empty file)"


def _file_tool_result(content: str) -> ToolResult:
    try:
        evidence = json.loads(content)
    except (ValueError, TypeError):
        evidence = None
    structured = isinstance(evidence, dict)
    if not structured:
        evidence = {"status": "rejected" if content.startswith(("Error", "Write error")) else "no_op",
                    "executed": False, "verified": False}
    status = evidence.get("status")
    evidence["limitations"] = [
        "Readback proves bytes at the verification instant, not business correctness or durability.",
        "Process-local locking does not isolate external writers; no automatic side-effect retry.",
    ]
    if structured:
        content = json.dumps(evidence, ensure_ascii=False)
    return ToolResult(tool_call_id="", content=content,
                      is_error=status in {"failed", "rejected", "unverified"}, receipt=evidence)


class FileWriteTool(BaseTool):
    fast_path = True  # fast 档也需要写文件（沉淀经验/改技能等），否则模型只能用 terminal python 硬写，绕路又危险
    side_effect = True
    cacheable = False
    name = "file_write"
    no_compress = True  # Receipt hashes must be reusable verbatim.
    description = (
        "Write a local file and verify exact bytes by rereading. Use preview=true first "
        "and pass its expected_sha256 to bind execution to that version. "
        "Only status=verified proves successful readback; preview does not write."
    )
    parameters = {
        "type": "object",
        "properties": {
            "preview": {"type": "boolean", "description": "Return a nonmutating plan; default false."},
            "expected_sha256": {"type": "string", "description": "Preview version hash, or missing for a new file. Reject if changed."},
            "path": {
                "type": "string",
                "description": "Absolute or relative file path.",
            },
            "content": {
                "type": "string",
                "description": "Content to write.",
            },
            "append": {
                "type": "boolean",
                "description": "Append to file instead of overwriting (default: false).",
                "default": False,
            },
        },
        "required": ["path", "content"],
    }

    def consent_check(self, path: str = "", **kwargs) -> str | None:
        # 写文件有副作用，执行前请求授权。/tmp 等临时目录默认豁免（无需授权）。
        # 同一会话内授权过该目录后，其子目录/同目录文件不再弹（见 consent_scope + is_granted）。
        if _is_safe_path(str(path)):
            return None
        # 文案显式告知 scope 是目录级，避免用户以为只授了单个文件
        scope = _dir_scope(str(path))
        return f"写入文件 {path}（授权后本会话对 {scope} 目录及其子目录的写入都不再询问）"

    def consent_scope(self, path: str = "", **kwargs) -> str:
        # 目录级授权：授权某目录后，该目录及子目录内的写入都免问
        return _dir_scope(str(path))

    def _run(self, path: str, content: str, append: bool = False,
                  preview: bool = False, expected_sha256: str | None = None, cancel_event=None) -> str:
        p = _resolve_path(path)
        if _is_inside_secrets(str(p)):
            return (
                "Error: 禁止写入 .secrets 目录下的文件。"
                "密钥只能通过 set_secret 工具 / ethan secret 命令管理。"
            )
        return execute_file_change(p, content, append=append, preview=preview,
                                   expected_sha256=expected_sha256, cancel_event=cancel_event)


    async def run(self, *args, **kwargs) -> ToolResult:
        import asyncio
        import threading

        cancel_event = threading.Event()
        worker = asyncio.create_task(asyncio.to_thread(self._run, *args, **kwargs, cancel_event=cancel_event))
        try:
            content = await asyncio.shield(worker)
        except asyncio.CancelledError:
            cancel_event.set()
            # Drain the worker: no hidden writes after the caller reports cancellation.
            while not worker.done():
                try:
                    await asyncio.shield(worker)
                except asyncio.CancelledError:
                    cancel_event.set()
                except Exception:
                    break  # Preserve the caller's cancellation, not worker failure.
            try:
                worker.result()
            except Exception:
                pass
            raise
        except Exception as exc:
            content = f"Error: {exc}"
        return _file_tool_result(content)


class FileEditTool(BaseTool):
    """在现有文件里做搜索替换式局部修改，避免 model 整文件覆写丢失上下文。

    支持两种模式：
    1. replace：给定 old_string / new_string，替换首次出现的片段。old_string 必须在文件里
       精确唯一地出现一次；多处或零处都会报错，告知现状并让模型换片段重发或退用 file_write。
    2. insert：给定 anchor + text + position (before|after)，在锚定行的上方/下方插入，
       anchor 必须精确唯一匹配。
    """
    fast_path = True
    side_effect = True
    no_compress = True
    cacheable = False
    name = "file_edit"
    description = (
        "Edit a local file in-place by search-and-replace (replace) or anchor-based insert "
        "(insert). Use this when only a small section of a file should be changed; for full "
        "rewrites use file_write. old_string must appear exactly once in the file."
    )
    parameters = {
        "type": "object",
        "properties": {
            "preview": {"type": "boolean", "description": "Return a nonmutating plan; default false."},
            "expected_sha256": {"type": "string", "description": "Preview version hash, or missing for a new file. Reject if changed."},
            "path": {
                "type": "string",
                "description": "Absolute or relative file path.",
            },
            "mode": {
                "type": "string",
                "enum": ["replace", "insert"],
                "description": "replace = substitute old_string → new_string exactly once; "
                               "insert = insert text before/after a single anchor line.",
                "default": "replace",
            },
            "old_string": {
                "type": "string",
                "description": "[mode=replace] The exact text to match in the file (must be unique). "
                               "Include surrounding indentation/context so it matches exactly once.",
            },
            "new_string": {
                "type": "string",
                "description": "[mode=replace] The replacement text.",
            },
            "anchor": {
                "type": "string",
                "description": "[mode=insert] The exact line/block to anchor on (must match exactly once).",
            },
            "text": {
                "type": "string",
                "description": "[mode=insert] The text to insert.",
            },
            "position": {
                "type": "string",
                "enum": ["before", "after"],
                "description": "[mode=insert] Insert before or after the anchor match.",
                "default": "after",
            },
        },
        "required": ["path"],
    }

    def consent_check(self, path: str = "", **kwargs) -> str | None:
        if _is_safe_path(str(path)):
            return None
        scope = _dir_scope(str(path))
        return f"编辑文件 {path}（授权后本会话对 {scope} 目录及其子目录的写入都不再询问）"

    def consent_scope(self, path: str = "", **kwargs) -> str:
        return _dir_scope(str(path))

    def _run(
        self,
        path: str,
        mode: str = "replace",
        old_string: str | None = None,
        new_string: str | None = None,
        anchor: str | None = None,
        text: str | None = None,
        position: str = "after",
        preview: bool = False,
        expected_sha256: str | None = None,
        cancel_event=None,
    ) -> str:
        if not isinstance(preview, bool) or position not in {"before", "after"}:
            return "Error: preview 必须为布尔值，position 只能是 before/after。"
        p = _resolve_path(path)
        if _is_inside_secrets(str(p)):
            return "Error: 禁止编辑 .secrets 目录下的文件。密钥只能通过 set_secret 工具管理。"
        if not p.exists():
            return f"Error: file not found: {p}. 新建文件请用 file_write。"
        if not p.is_file():
            return f"Error: not a file: {p}"
        try:
            original_bytes = p.read_bytes()
            original = original_bytes.decode("utf-8")
        except UnicodeDecodeError as e:
            return f"Error: 二进制文件无法编辑：{e}"
        except Exception as e:
            return f"Error reading {p}: {e}"

        if mode == "replace":
            if not old_string:
                return "Error: mode=replace 必须提供 old_string。"
            if new_string is None:
                return "Error: mode=replace 必须提供 new_string（空替换传空串）。"
            count = original.count(old_string)
            lines = original.splitlines()
            if count == 0:
                context = _find_context_for_missing(lines, old_string)
                return (
                    f"Error: old_string 在 {p} 中没有出现。"
                    f"请确认缩进/换行完全一致。{context}"
                )
            if count > 1:
                line_num = _first_line_of(lines, old_string)
                return (
                    f"Error: old_string 在 {p} 中出现了 {count} 次（第一次在第 {line_num} 行），"
                    "必须唯一匹配。请包含更多上下文缩小到唯一处，或改用 file_write 整文件写入。"
                )
            if old_string == new_string:
                return f"No-op: old_string 与 new_string 完全相同，未修改 {p}。"
            modified = original.replace(old_string, new_string, 1)
            return execute_file_change(p, modified, preview=preview, expected_sha256=expected_sha256,
                                       original_sha256=digest(original_bytes), cancel_event=cancel_event)

        if mode == "insert":
            if not anchor:
                return "Error: mode=insert 必须提供 anchor。"
            if text is None:
                return "Error: mode=insert 必须提供 text。"
            count = original.count(anchor)
            if count == 0:
                lines = original.splitlines()
                context = _find_context_for_missing(lines, anchor)
                return f"Error: anchor 在 {p} 中没有出现。{context}"
            if count > 1:
                return (
                    f"Error: anchor 在 {p} 中出现了 {count} 次，必须唯一匹配。"
                    "请包含更多上下文。"
                )
            idx = original.index(anchor)
            if position == "before":
                modified = original[:idx] + text + original[idx:]
            else:  # after
                modified = original[: idx + len(anchor)] + text + original[idx + len(anchor) :]
            return execute_file_change(p, modified, preview=preview, expected_sha256=expected_sha256,
                                       original_sha256=digest(original_bytes), cancel_event=cancel_event)

        return f"Error: 不支持的 mode={mode}。可选 replace / insert。"


    async def run(self, *args, **kwargs) -> ToolResult:
        import asyncio
        import threading

        cancel_event = threading.Event()
        worker = asyncio.create_task(asyncio.to_thread(self._run, *args, **kwargs, cancel_event=cancel_event))
        try:
            content = await asyncio.shield(worker)
        except asyncio.CancelledError:
            cancel_event.set()
            # Drain the worker: no hidden writes after the caller reports cancellation.
            while not worker.done():
                try:
                    await asyncio.shield(worker)
                except asyncio.CancelledError:
                    cancel_event.set()
                except Exception:
                    break  # Preserve the caller's cancellation, not worker failure.
            try:
                worker.result()
            except Exception:
                pass
            raise
        except Exception as exc:
            content = f"Error: {exc}"
        return _file_tool_result(content)


def _first_line_of(lines: list[str], needle: str) -> int:
    """needle 在第几行（1-based）。找不到返回 -1。"""
    for i, line in enumerate(lines, 1):
        if needle in line:
            return i
    return -1


def _find_context_for_missing(lines: list[str], needle: str) -> str:
    """old_string/anchor 未命中时给最接近的 2 行含公共首 token 的上下文，方便模型调参。"""
    try:
        # 取 needle 前 3 行 / 后 10 字符作为「最相似候选」的弱信号：第一行（前 40 字）
        first = needle.splitlines()[0][:40].strip() if needle else ""
        if not first:
            return ""
        for i, line in enumerate(lines, 1):
            if first and first in line:
                # 返回 3 行上下文
                start = max(0, i - 2)
                end = min(len(lines), i + 1)
                snippet = "\n".join(
                    f"{n}: {ln}" for n, ln in zip(range(start + 1, end + 1), lines[start:end])
                )
                return f"最接近的上下文（第 {i} 行附近）：\n{snippet}"
    except Exception:
        pass
    return ""


def _diff_changed_lines(original: str, modified: str) -> str:
    """弱描述：前后行数变化 + 首尾 40 字差异摘要，给人快速判断改对没。"""
    before = original.splitlines()
    after = modified.splitlines()
    delta = len(after) - len(before)
    sign = "+" if delta > 0 else ""
    return f"行数 {len(before)} → {len(after)}（{sign}{delta}）"


class FileListTool(BaseTool):
    fast_path = False
    name = "file_list"
    description = "List files and directories at a given path."
    parameters = {
        "type": "object",
        "properties": {
            "path": {
                "type": "string",
                "description": "Directory path (default: current directory).",
                "default": ".",
            },
        },
        "required": [],
    }

    async def run(self, path: str = ".") -> str:
        p = _resolve_path(path)
        if _is_inside_secrets(str(p)):
            return (
                "Error: 禁止列出 .secrets 目录。"
                "密钥只能通过 list_secrets / get_secret 工具访问。"
                "如果密钥不存在，请提示用户用 set_secret 配置。"
            )
        if not p.exists():
            return f"Path not found: {p}"
        if not p.is_dir():
            return f"Not a directory: {p}"

        entries = []
        try:
            for item in sorted(p.iterdir()):
                prefix = "📁 " if item.is_dir() else "📄 "
                entries.append(f"{prefix}{item.name}")
        except PermissionError:
            return f"Permission denied: {p}"

        if not entries:
            return "(empty directory)"
        return "\n".join(entries[:100])
