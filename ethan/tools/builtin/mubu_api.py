"""幕布内部 API 客户端 —— 读写/搜索幕布大纲文档。

为什么不用官方 MCP：官方 MCP（https://mubu.com/help/124）只对领航员（Max）会员开放，
普通会员用不了。本模块走幕布桌面端/网页端实际使用的内部接口（api2.mubu.com），
普通会员即可用。

接口面与实现思路参考 zxsos/mubu-mcp（MIT 协议，https://github.com/zxsos/mubu-mcp），
已用 Python 重写并按本项目规范调整。

前置条件：
- 在「设置 → 插件」里启用「幕布」（写 config.tools.mubu.enabled）；
- 账号密码放 ~/.ethan/.secrets/mubu.env 的 MUBU_PHONE / MUBU_PASSWORD
  （或同名环境变量），**不写 config.yaml**。首次调用工具时自动换 JWT，
  落 ~/.ethan/.secrets/mubu.json（0700 目录 / 0600 文件），之后长期复用。

已知限制（幕布服务端限制，与走哪条通道无关）：
- 加密文档读不了；
- 加密文件夹与「今日速记」文件夹不出现在目录列表里。

接口可能随幕布版本变化，届时需要同步更新本文件。
"""
from __future__ import annotations

import datetime
import json
import logging
import os
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

# ── 幕布 API 常量（逆向自幕布桌面端 v6.2.0 / 网页端）──
_API_BASE = "https://api2.mubu.com"
_TIMEOUT = 30

# 鉴权失败关键词：命中时提示重新登录，而不是抛一个笼统的 code=2
_AUTH_KEYWORDS = re.compile(r"token|jwt|auth|login|登录|过期", re.IGNORECASE)

_TAG_RE = re.compile(r"<[^>]+>")
_BR_RE = re.compile(r"<br\s*/?>", re.IGNORECASE)
_P_RE = re.compile(r"</p>\s*<p[^>]*>", re.IGNORECASE)
_ENTITIES = {
    "&nbsp;": " ",
    "&lt;": "<",
    "&gt;": ">",
    "&quot;": '"',
    "&#39;": "'",
}


class MubuAuthError(RuntimeError):
    """凭据缺失或已过期 —— 提示用户重新登录。"""


class MubuApiError(RuntimeError):
    """幕布接口返回业务错误（code != 0）。"""

    def __init__(self, message: str, code: int | str | None = None) -> None:
        super().__init__(message)
        # 幕布的 {code, msg} 业务码；本地校验失败（没给 id 之类）时为 None，靠 message 判。
        self.code = code


# ── 凭据存储（~/.ethan/.secrets/mubu.json）──

def _secret_path() -> Path:
    from ethan.core.config import CONFIG_DIR

    return CONFIG_DIR / ".secrets" / "mubu.json"


def load_credentials() -> dict[str, Any]:
    """读出已保存的凭据；没有/坏了都返回空 dict，绝不抛异常。"""
    try:
        data = json.loads(_secret_path().read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def save_credentials(token: str, user_id: str = "", user_name: str = "") -> bool:
    """写入凭据（0600 文件 / 0700 目录）。失败只记日志。"""
    p = _secret_path()
    try:
        p.parent.mkdir(parents=True, exist_ok=True)
        os.chmod(p.parent, 0o700)
        tmp = p.with_suffix(".json.tmp")
        tmp.write_text(
            json.dumps(
                {"token": token, "user_id": user_id, "user_name": user_name},
                ensure_ascii=False,
                indent=2,
            ),
            encoding="utf-8",
        )
        os.chmod(tmp, 0o600)
        tmp.replace(p)
        os.chmod(p, 0o600)
    except OSError:
        logger.warning("[mubu] 写凭据失败", exc_info=True)
        return False
    return True


def clear_credentials() -> bool:
    """删除本地凭据（退出登录时调用）。"""
    try:
        _secret_path().unlink()
    except FileNotFoundError:
        return True
    except OSError:
        return False
    return True


def _secret_env(name: str) -> str:
    """从环境变量或 ~/.ethan/.secrets/*.env 读一个值（不写 config.yaml）。"""
    val = (os.environ.get(name) or "").strip()
    if val:
        return val
    try:
        from ethan.core.services.secrets_store import load_secret_env

        return (load_secret_env().get(name) or "").strip()
    except Exception:  # noqa: BLE001 — 读不到就当没配
        return ""


def auto_login() -> dict[str, str]:
    """用 MUBU_PHONE + MUBU_PASSWORD 换 JWT 并落盘。

    账号密码只从环境变量或 ~/.ethan/.secrets/mubu.env 读，绝不进 config.yaml。
    """
    phone, password = _secret_env("MUBU_PHONE"), _secret_env("MUBU_PASSWORD")
    if not phone or not password:
        raise MubuAuthError(
            "还没登录幕布。请在 ~/.ethan/.secrets/mubu.env 里写两行：\n"
            "  MUBU_PHONE=<手机号>\n"
            "  MUBU_PASSWORD=<密码>\n"
            "（或设置同名环境变量），然后在「设置 → 插件」里启用「幕布」。"
        )
    return phone_login(phone, password)


def get_token() -> str:
    """取当前 JWT；本地没有就尝试用 .secrets 里的账号密码自动登录一次。"""
    tok = (load_credentials().get("token") or "").strip()
    if tok:
        return tok
    return auto_login()["token"]


# ── HTTP 请求 ──

def _request(path: str, body: dict[str, Any], extra_headers: dict[str, str] | None = None) -> Any:
    """POST 到幕布内部接口并解包 {code, data}。"""
    token = get_token()
    headers = {
        "Content-Type": "application/json",
        "jwt-token": token,
        "Jwt-Token": token,  # 桌面端同时发大小写两个变体
    }
    if extra_headers:
        headers.update(extra_headers)
    req = urllib.request.Request(
        f"{_API_BASE}{path}",
        data=json.dumps(body, ensure_ascii=False).encode("utf-8"),
        method="POST",
        headers=headers,
    )
    return _unwrap(_send(req), path)


def _send(req: urllib.request.Request) -> Any:
    try:
        with urllib.request.urlopen(req, timeout=_TIMEOUT) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
    except urllib.error.HTTPError as e:
        if e.code in (401, 403):
            raise MubuAuthError("幕布鉴权失败（HTTP %d），凭据可能已过期，请重新登录。" % e.code) from e
        raise MubuApiError(f"幕布接口 HTTP {e.code}") from e
    except urllib.error.URLError as e:
        raise MubuApiError(f"连不上幕布接口：{e.reason}") from e
    try:
        return json.loads(raw)
    except json.JSONDecodeError as e:
        raise MubuApiError(f"幕布接口返回的不是 JSON：{raw[:200]}") from e


def _unwrap(payload: Any, path: str) -> Any:
    if not isinstance(payload, dict):
        raise MubuApiError(f"幕布接口返回格式异常（{path}）")
    if payload.get("code") == 0:
        return payload.get("data")
    code = payload.get("code")
    msg = payload.get("msg") or (payload.get("data") or {}).get("message") or "未知错误"
    # code=2 是幕布统一的「登录态失效」码（实测返回 {"code":2,"msg":"Login Expired"}）。
    # 只靠关键词匹配不稳：文案改了就落到通用错误里，用户不知道该重新登录。
    if code == 2 or _AUTH_KEYWORDS.search(str(msg)):
        raise MubuAuthError(
            f"幕布鉴权失败（{msg}），凭据可能已过期。\n"
            "  删掉 ~/.ethan/.secrets/mubu.json 即可用 mubu.env 里的账号密码自动重新登录。"
        )
    raise MubuApiError(f"幕布接口错误 code={code}：{msg}", code=code)


def api_post(path: str, body: dict[str, Any] | None = None,
             extra_headers: dict[str, str] | None = None) -> Any:
    """带鉴权的 POST（绝大多数接口都走它）。"""
    return _request(path, body or {}, extra_headers)


def api_get(path: str, params: dict[str, Any] | None = None) -> Any:
    """带鉴权的 GET。

    少数接口只提供 GET（速记的 `/v3/api/document/dailyNotes`、用户偏好
    `/v4/api/user/preferences/settings`），参数走 query string 而不是 body。
    """
    token = get_token()
    url = f"{_API_BASE}{path}"
    if params:
        url += "?" + urllib.parse.urlencode(params)
    req = urllib.request.Request(url, method="GET", headers={
        "jwt-token": token,
        "Jwt-Token": token,
    })
    return _unwrap(_send(req), path)


# ── 登录（无需鉴权）──

def phone_login(phone: str, password: str) -> dict[str, str]:
    """手机号 + 密码换 JWT，并落盘。返回 {"token", "user_id", "user_name"}。"""
    req = urllib.request.Request(
        f"{_API_BASE}/v3/api/user/phone_login",
        data=json.dumps(
            {"phone": phone, "password": password, "callbackType": 0}, ensure_ascii=False
        ).encode("utf-8"),
        method="POST",
        headers={"Content-Type": "application/json"},
    )
    data = _unwrap(_send(req), "/v3/api/user/phone_login")
    token = (data or {}).get("token") or ""
    if not token:
        raise MubuApiError("登录成功但没拿到 token，幕布接口可能已变更。")
    creds = {
        "token": token,
        "user_id": str(data.get("id") or ""),
        "user_name": str(data.get("name") or ""),
    }
    save_credentials(creds["token"], creds["user_id"], creds["user_name"])
    return creds


def whoami() -> dict[str, Any]:
    """当前登录用户信息（顺带验证 token 是否还有效）。"""
    return api_post("/v3/api/user/info", {"enhance": True}) or {}


# ── HTML / 节点树 → Markdown ──

def html_to_text(html: str | None) -> str:
    """幕布的 text/note 是 HTML，转成纯文本。"""
    if not html:
        return ""
    text = _BR_RE.sub("\n", str(html))
    text = _P_RE.sub("\n", text)
    text = _TAG_RE.sub("", text)
    for entity, char in _ENTITIES.items():
        text = text.replace(entity, char)
    return text.replace("&amp;", "&")


def node_to_markdown(node: dict[str, Any], depth: int = 0) -> str:
    """单个节点（及其子树）转 Markdown 列表项。"""
    indent = "  " * depth
    text = html_to_text(node.get("text")).strip()
    prefix = "## " if depth == 0 else "- "
    out = ""
    if text:
        if node.get("done"):
            marker = "[x] "
        elif node.get("task"):
            marker = "[ ] "
        else:
            marker = ""
        out += f"{indent}{prefix}{marker}{text}\n"
    note = html_to_text(node.get("note")).strip()
    if note:
        for line in note.split("\n"):
            out += f"{indent}  > {line}\n"
    for child in node.get("children") or []:
        out += node_to_markdown(child, depth + 1)
    return out


def doc_to_markdown(title: str, nodes: list[dict[str, Any]]) -> str:
    """整篇文档转 Markdown。"""
    out = f"# {title or '未命名'}\n\n"
    for node in nodes:
        out += node_to_markdown(node, 0)
    return out.rstrip() + "\n"


# ── 文档读取 ──

def _parse_definition(raw: Any) -> dict[str, Any]:
    """document/edit/get 的 definition 是 JSON 字符串，需要二次 parse。"""
    if isinstance(raw, dict):
        return raw
    if isinstance(raw, str) and raw.strip():
        try:
            parsed = json.loads(raw)
        except json.JSONDecodeError:
            return {}
        return parsed if isinstance(parsed, dict) else {}
    return {}


def get_document(doc_id: str) -> dict[str, Any]:
    """读一篇文档，返回 {"id", "name", "nodes", "base_version", "markdown"}。"""
    data = api_post(
        "/v3/api/document/edit/get",
        {"docId": doc_id, "password": "", "isFromDocDir": True},
    ) or {}
    definition = _parse_definition(data.get("definition"))
    nodes = definition.get("nodes") or []
    name = data.get("name") or data.get("title") or ""
    return {
        "id": doc_id,
        "name": name,
        "nodes": nodes,
        "base_version": data.get("baseVersion") or 0,
        "markdown": doc_to_markdown(name, nodes),
    }


def _new_node_id() -> str:
    return "n" + format(int(time.time() * 1000), "x") + os.urandom(2).hex()


def _html_node(text: str, note: str = "") -> dict[str, Any]:
    """构造一个幕布节点。text / note 必须是 HTML（服务端按 HTML 存）。"""
    node: dict[str, Any] = {
        "id": _new_node_id(),
        "taskStatus": 0,
        "text": f"<p>{text}</p>" if text else "",
        "modified": int(time.time() * 1000),
        "children": [],
    }
    if note:
        node["note"] = f"<p>{note}</p>"
    return node


def _push_create_events(doc_id: str, items: list[dict[str, Any]], base_version: int) -> int:
    """提交一批 create 事件，返回最新版本号。

    body 格式（逆向自幕布桌面端 postChangeset）：
        {memberId, type:"CHANGE", version, documentId,
         events:[{name:"create", created:[{index, parentId, node, path}]}]}

    `path` 是从根到该节点的「子节点下标」路径，根节点本身不在路径里；
    `parentId` 为 None 表示挂在根节点下。
    早期版本按参考实现发 `{name:"update", updated:[{updated: root}]}` 整棵树，
    服务端会返回 latestVersion 但**不落盘**（读回来节点数不变），不要用那种写法。
    """
    member_id = (load_credentials().get("user_id") or "").strip()
    if not member_id:
        raise MubuAuthError("没找到 userId，请重新登录幕布。")
    resp = api_post(
        "/v3/api/colla/events",
        {
            "memberId": member_id,
            "type": "CHANGE",
            "version": base_version,
            "documentId": doc_id,
            "events": [{"name": "create", "created": items}],
        },
        extra_headers={"x-reg-entrance": f"https://mubu.com/app/edit/home/{doc_id}"},
    ) or {}
    return resp.get("latestVersion") or base_version


def append_node(doc_id: str, text: str, note: str = "") -> int:
    """在文档末尾追加一个顶层节点，返回最新版本号。"""
    doc = get_document(doc_id)
    index = len(doc["nodes"])
    node = _html_node(text, note)
    return _push_create_events(
        doc_id,
        [{"index": index, "parentId": None, "node": node, "path": [index]}],
        doc["base_version"],
    )


def _find_by_id(nodes: list[dict[str, Any]], node_id: str) -> tuple[dict[str, Any], list[int]] | None:
    """按节点 id 找节点，同时返回它**从根开始的下标路径**（create 事件的 path 要用）。"""
    def walk(siblings: list[dict[str, Any]], prefix: list[int]):
        for i, node in enumerate(siblings):
            path = prefix + [i]
            if node.get("id") == node_id:
                return node, path
            found = walk(node.get("children") or [], path)
            if found:
                return found
        return None

    return walk(nodes, [])


def _is_version_conflict(exc: BaseException) -> bool:
    """5009 DUPLICATE_REQUEST = 提交时带的 baseVersion 已经落后（别处改过文档）。"""
    code = getattr(exc, "code", None)
    return code == 5009 or "DUPLICATE_REQUEST" in str(exc)


def _retry_on_version_conflict(push, base_version: int, doc_id: str) -> int:
    """用给定版本号提交 write；撞 5009 就重读文档、按最新版本再提交一次。

    连续两轮「读 + 写」之间又被别处改了就放弃，把原始错误抛给调用方（提示重试），
    不做无上限重试——真撞上持续冲突时无限重试比报错更难查。
    """
    version = base_version
    for attempt in range(2):
        try:
            return push(version)
        except MubuApiError as e:
            if attempt or not _is_version_conflict(e):
                raise
            version = get_document(doc_id)["base_version"]
    return version  # pragma: no cover - 上一行必然 return / raise


def append_children(doc_id: str, parent_text: str, items: list[str],
                    parent_id: str = "") -> int:
    """在父节点下追加子节点；找不到就在末尾新建一个顶层父节点。

    parent_id 优先于 parent_text：速记的日节点在月节点**下面**，按文本只能搜到顶层，
    会误在顶层新建一个同名节点。传了 id 就整棵树找，并按真实层级算 path。

    **只能新建子节点，不能把已有节点挪进来**：服务端只认 create/delete 两种事件
    （`move`、`update` 都报 `event name is illegal` / `updateItem is illegal`，
    临时文档实测）。所以「把已有的一段挪到某个父节点下」只能用 delete + 重建子节点。
    """
    doc = get_document(doc_id)
    nodes = doc["nodes"]
    created: list[dict[str, Any]] = []
    target_index = None
    parent_node: dict[str, Any] | None = None
    if parent_id.strip():
        found = _find_by_id(nodes, parent_id.strip())
        if not found:
            raise MubuApiError(f"文档里没有 id={parent_id} 的节点。")
        parent_node, parent_path = found
    else:
        target_index = next(
            (i for i, n in enumerate(nodes)
             if html_to_text(n.get("text")).strip() == parent_text.strip()),
            None,
        )
        parent_path = [target_index] if target_index is not None else []
        if target_index is not None:
            parent_node = nodes[target_index]
    if parent_node is None:
        # 没有匹配的父节点：末尾新建父节点，子节点各发一个 create 事件挂进去。
        # 父节点本身不带 children 数组 —— 和命中分支走同一条路（扁平 create 事件），
        # 不依赖服务端对「嵌套 children」的解析。
        parent_index = len(nodes)
        parent_id_new = _new_node_id()
        parent = _html_node(parent_text)
        parent["id"] = parent_id_new
        created.append({"index": parent_index, "parentId": None, "node": parent,
                        "path": [parent_index]})
        for offset, child in enumerate(_html_node(t) for t in items):
            created.append({
                "index": offset,
                "parentId": parent_id_new,
                "node": child,
                "path": [parent_index, offset],
            })
    else:
        node_id = parent_node.get("id")
        existing = len(parent_node.get("children") or [])
        for offset, child in enumerate(_html_node(t) for t in items):
            index = existing + offset
            created.append({
                "index": index,
                "parentId": node_id,
                "node": child,
                "path": parent_path + [index],
            })
    return _retry_on_version_conflict(
        lambda ver: _push_create_events(doc_id, created, ver), doc["base_version"], doc_id)


# ── 一次性写入整棵子树 ──────────────────────────────────────────────

_BULLET_RE = re.compile(r"^(?P<indent>[ \t]*)(?:[-*+]|\d+[.)])\s+(?P<text>.*)$")
_FAILED_STATUS = 2  # taskStatus：0 = 普通，1 = 已完成，2 = 未完成
_MAX_NODE_TEXT = 20000  # 单节点文本上限，防模型把整篇文档塞进一个节点


def tree_to_nodes(tree: Any) -> list[dict[str, Any]]:
    """树形输入 → 内部的 [{"text", "note"?, "children"?, "done"?}, ...] 列表。

    接受三种写法（够宽松，模型不必猜）：

    - **嵌套**：`[{"text": "上午", "children": [{"text": "9:00 起床"}]}]`
      （`name` / `title` 也认，当 `text` 用）
    - **指针**：`[{"id": "a", "text": "上午"}, {"id": "b", "text": "9:00", "parent": "a"}]`
      —— 允许先引用后定义；同名 id 冲突、指向不存在的 id 都明确报错，不静默丢节点
    - **Markdown 缩进**：`"- 上午\\n  - 9:00 起床\\n- 下午"`（Tab 或空格都行，只要一致）

    返回的是深拷贝后的新结构，调用方可以放心改。
    """
    items = _parse_tree_input(tree) if isinstance(tree, str) else tree
    if not isinstance(items, list) or not items:
        raise MubuApiError("tree 必须是节点列表（或带缩进的 Markdown 文本），且不能为空。")
    # 指针写法判据：每条都带 id，且每条都显式给了 parent（字符串 id 或 None 表示根）
    if all(isinstance(i, dict) and "id" in i and "parent" in i for i in items):
        return _flatten_pointer_list(items)
    return [_normalize_tree_item(i) for i in items]


def _parse_tree_input(text: str) -> list[dict[str, Any]]:
    """把带缩进的 Markdown 列表解析成嵌套结构。

    缩进宽度不要求是 2：用第一行的缩进差当基准，Tab 按 4 个空格算。
    """
    roots: list[dict[str, Any]] = []
    stack: list[tuple[int, dict[str, Any]]] = []  # (indent, node)
    for raw in text.splitlines():
        if not raw.strip():
            continue
        m = _BULLET_RE.match(raw)
        if not m:
            raise MubuApiError(
                f"缩进语法只认列表行，这行看不懂：{raw!r}\n"
                "  要写「- 一级」/「  - 二级」这样的列表，或者改用树形 JSON。")
        indent = len(m.group("indent").replace("\t", "    "))
        node: dict[str, Any] = {"text": m.group("text").strip(), "children": []}
        while stack and stack[-1][0] >= indent:
            stack.pop()
        (stack[-1][1]["children"] if stack else roots).append(node)
        stack.append((indent, node))
    if not roots:
        raise MubuApiError("缩进语法里没有解析出任何列表行。")
    return roots


def _normalize_tree_item(item: Any) -> dict[str, Any]:
    if isinstance(item, str):
        item = {"text": item}
    if not isinstance(item, dict):
        raise MubuApiError(f"节点必须是对象或字符串，收到 {type(item).__name__}：{item!r}")
    text = (item.get("text") or item.get("name") or item.get("title") or "")
    if not isinstance(text, str):
        raise MubuApiError(f"节点文本必须是字符串：{item!r}")
    text = text.strip()
    if not text:
        raise MubuApiError(f"节点文本不能为空：{item!r}")
    if len(text) > _MAX_NODE_TEXT:
        raise MubuApiError(f"节点文本太长（{len(text)} 字，上限 {_MAX_NODE_TEXT}）：{text[:30]}…")
    node: dict[str, Any] = {"text": text}
    note = item.get("note")
    if isinstance(note, str) and note.strip():
        node["note"] = note.strip()
    done = item.get("done")
    if done is not None:
        node["done"] = bool(done)
    children = item.get("children")
    if children is not None:
        if not isinstance(children, list):
            raise MubuApiError(f"children 必须是列表：{item!r}")
        node["children"] = [_normalize_tree_item(c) for c in children]
    return node


def _flatten_pointer_list(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """指针写法 → 嵌套结构：按 parent 挂树，按输入顺序排；先引用后定义也认。"""
    by_id: dict[str, dict[str, Any]] = {}
    for it in items:
        node_id = it.get("id")
        if not isinstance(node_id, str) or not node_id.strip():
            raise MubuApiError(f"指针写法里每条都要有非空 id：{it!r}")
        if node_id in by_id:
            raise MubuApiError(f"id 重复了：{node_id}（每条节点的 id 必须唯一）")
        node = _normalize_tree_item({k: v for k, v in it.items() if k != "children"})
        node["children"] = []
        by_id[node_id] = node
    roots: list[dict[str, Any]] = []
    for it in items:  # 按输入顺序挂树
        node_id = it["id"]
        parent = it.get("parent")
        if parent in (None, "", "null"):
            roots.append(by_id[node_id])
            continue
        if not isinstance(parent, str) or parent not in by_id:
            raise MubuApiError(f"节点 {node_id} 的 parent={parent!r} 不存在。")
        if parent == node_id:
            raise MubuApiError(f"节点 {node_id} 的 parent 指向自己。")
        by_id[parent]["children"].append(by_id[node_id])
    if not roots:
        raise MubuApiError("指针写法里没有根节点（所有节点都挂了 parent，成了环）。")
    return roots


def _tree_events(roots: list[dict[str, Any]], parent_id: str | None,
                 path: list[int], start_index: int = 0) -> list[dict[str, Any]]:
    """递归生成 create 事件。

    实测（2026-12-14，临时文档）结论：
    - `parentId` 决定挂在哪，**可以**是同一批里刚建出来的节点 id，一次请求写完整棵子树；
    - `path` 是记录用的，给错也不影响层级，但给对了更稳（和 app 客户端保持一致）；
    - `parentId` 指向不存在的节点 → 服务端 code 0 但**整批静默不落盘**，所以必填项提前校验。
    """
    events: list[dict[str, Any]] = []
    for offset, item in enumerate(roots):
        index = start_index + offset
        node = _html_node(item["text"], item.get("note") or "")
        if "done" in item:
            node["taskStatus"] = 1 if item["done"] else _FAILED_STATUS
        events.append({
            "index": index,
            "parentId": parent_id,
            "node": node,
            "path": path + [index],
        })
        events.extend(_tree_events(item.get("children") or [], node["id"],
                                   path + [index]))
    return events


def append_tree(doc_id: str, tree: Any, parent_id: str = "",
                parent_text: str = "") -> dict[str, Any]:
    """把一整棵子树**一次请求**写进文档，返回 {"count", "version", "parent_id", "parent_path"}。

    这是「快速+高效」的主入口：模型只要给带层级的结构，不管多深、多少条，都只发一个
    `colla/events` 请求（不是每层一次工具调用，也不像 indent_nodes 那样建副本再删）。

    tree 支持嵌套 / 指针 / Markdown 缩进三种写法，见 `tree_to_nodes`。

    parent_id 优先于 parent_text（和 append_children 一样）。**两者都找不到时直接报错，
    不会在顶部新建同名父节点**——tree 的语义是「写进某个已存在的节点里」；要新建父节点，
    就把父节点一起写进 tree 的顶层。
    """
    roots = tree_to_nodes(tree)
    doc = get_document(doc_id)
    nodes = doc["nodes"]
    if parent_id.strip():
        found = _find_by_id(nodes, parent_id.strip())
        if not found:
            raise MubuApiError(
                f"文档里没有 id={parent_id} 的父节点。要新建父节点，把它一起写进 tree 的顶层。")
        parent, parent_path = found
    elif parent_text.strip():
        wanted = parent_text.strip()
        matches: list[tuple[dict[str, Any], list[int]]] = [
            (n, [i]) for i, n in enumerate(nodes)
            if html_to_text(n.get("text")).strip() == wanted
        ]
        if not matches:
            raise MubuApiError(
                f"顶层没有文本正好是「{wanted}」的父节点。改传 parent_id，"
                "或者把父节点一起写进 tree 的顶层。")
        if len(matches) > 1:
            raise MubuApiError(
                f"顶层有 {len(matches)} 个「{wanted}」，分不清写进哪个，请改传 parent_id。")
        parent, parent_path = matches[0]
    else:
        raise MubuApiError("必须给 parent_id 或 parent_text：tree 要写进哪个节点下面？")

    parent_node_id = parent.get("id") or ""
    if not parent_node_id:
        raise MubuApiError("父节点没有 id，无法写入。")

    def _locate(cur_nodes: list[dict[str, Any]]) -> tuple[dict[str, Any], list[int]]:
        if parent_id.strip():
            found_now = _find_by_id(cur_nodes, parent_id.strip())
            if found_now:
                return found_now
        else:
            dupes = [(n, [i]) for i, n in enumerate(cur_nodes)
                     if html_to_text(n.get("text")).strip() == parent_text.strip()]
            if len(dupes) == 1:
                return dupes[0]
        raise MubuApiError("父节点在重试时不见了（可能被别处删/改名了），中止写入。")

    # 事件下标按「当前 parent 子节点数」算。撞 5009 重试时**必须按重读后的文档重新展开**：
    # 这期间 parent 下可能又被别处加了子节点，沿用旧下标会覆盖/错位。
    # 所以不直接复用 `_retry_on_version_conflict`（它只回传版本号），自己重读 + 重算。
    # 5009 = 版本校验失败、整批未落盘（实测与 indent/append_children 同），重写不会写两套。
    cur_doc = doc
    for attempt in range(2):
        p_now, p_path = _locate(cur_doc["nodes"])
        pid = p_now.get("id") or ""
        if not pid:
            raise MubuApiError("父节点没有 id，无法写入。")
        events = _tree_events(roots, pid, p_path, len(p_now.get("children") or []))
        try:
            version = _push_create_events(doc_id, events, cur_doc["base_version"])
            break
        except MubuApiError as e:
            if attempt or not _is_version_conflict(e):
                raise
            cur_doc = get_document(doc_id)
    else:  # pragma: no cover - 循环里要么 break 要么 raise
        raise MubuApiError("写入失败：版本冲突重试后仍未成功。")
    return {
        "count": len(events),
        "version": version,
        "parent_id": parent_node_id,
        "parent_path": parent_path,
    }


def indent_nodes(doc_id: str, node_ids: list[str], parent_id: str) -> dict[str, Any]:
    """把**已存在**的节点缩进成 parent_id 的子节点，返回 {"moved", "missing", "duplicates"}。

    服务端没有 move 事件（见 append_children 的说明），所以这里用两步实现：
    1. 按原顺序读回这批节点的文本，在 parent 末尾 create 出同名副本；
    2. 把原节点删掉。
    节点 id 会变（是新节点），文本、子节点结构保持一致；父节点下的相对顺序保持。

    已知副作用：新节点会落在 parent 子节点列表的**末尾**（原有子节点在前）。
    想保留中间位置只能用同一批事件「先删后建」，而同一 batch 里的下标语义没验证过，
    不敢拿用户的真实文档赌，所以只做「追加到末尾」。
    """
    wanted: list[str] = []
    seen: set[str] = set()
    dup = 0
    for nid in (i.strip() for i in node_ids if i and i.strip()):
        if nid in seen:
            dup += 1
            continue
        seen.add(nid)
        wanted.append(nid)
    if not wanted:
        raise MubuApiError("没有给要缩进的节点 id。")
    if not parent_id.strip():
        raise MubuApiError("必须给 parent_id：缩进要指定缩进到哪个节点下面。")

    doc = get_document(doc_id)
    nodes = doc["nodes"]
    found = _find_by_id(nodes, parent_id.strip())
    if not found:
        raise MubuApiError(f"文档里没有 id={parent_id} 的父节点。")
    parent, parent_path = found
    parent_node_id = parent.get("id") or ""
    if not parent_node_id:
        raise MubuApiError("父节点没有 id，无法缩进。")

    # 按文档里的真实顺序取节点（不是调用方给的顺序），缩进后视觉顺序才不变
    located = {nid: _find_by_id(nodes, nid) for nid in wanted}
    hits = [(nid, located[nid]) for nid in wanted if located[nid]]
    hits.sort(key=lambda x: tuple(x[1][1]))  # 按文档里的真实下标排，保持视觉顺序
    ordered = [found_node for _, found_node in hits]
    missing = [nid for nid in wanted if not located[nid]]
    hit_ids = {nid for nid, _ in hits}
    if parent_node_id in hit_ids:
        # 放在判空之前：node_ids 全传错时也会命中这里，不能当「无事发生」直接成功返回
        raise MubuApiError("不能把节点缩进到它自己下面。")
    if not ordered:
        return {"moved": 0, "missing": missing, "duplicates": dup}

    created: list[dict[str, Any]] = []
    existing = len(parent.get("children") or [])
    for offset, (node, _path) in enumerate(ordered):
        index = existing + offset
        clone = {k: v for k, v in node.items() if k != "id"}
        clone["id"] = _new_node_id()
        created.append({
            "index": index,
            "parentId": parent_node_id,
            "node": clone,
            "path": parent_path + [index],
        })
    _push_create_events(doc_id, created, doc["base_version"])
    moved_ids = [node.get("id") for node, _ in ordered if node.get("id")]
    deleted = delete_nodes(doc_id, moved_ids)
    return {
        "moved": len(moved_ids) - len(deleted.get("missing") or []),
        "missing": missing + (deleted.get("missing") or []),
        "duplicates": dup,
    }


def delete_nodes(doc_id: str, node_ids: list[str]) -> dict[str, Any]:
    """删掉一批节点（连同各自的整棵子树），返回 {"deleted", "missing", "duplicates"}。

    body 格式（逆向自幕布客户端，实机验证过）：
        events: [{name:"delete", deleted:[{id, node:{id}}]}]

    几个坑（都在临时文档上实测确认）：
    - `deleted` 这个键名必须对；写 `deleteItem` 会报 `deleteItem is illegal`。
    - 每个元素**必须有 `node` 字段**（哪怕只给 `{"id": ...}`），只写 `{id, path}`
      同样报 `deleteItem is illegal`——服务端不是按 id 找节点，是按这个结构校验。
    - 幂等：id 不存在时不报错、静默跳过（版本号照样 +1）。
    - 删父节点会连带整棵子树，不需要把子节点一并列出来。
    - 版本冲突报 `code=5009 DUPLICATE_REQUEST`，这里会重读文档按最新版本自动重试一次。

    找不到的 id 与**重复出现**的 id 都单独报出来：重复对 id 在 `deleted` 里出现两次
    会触发一次不受控的删除，提前去重更安全。
    """
    wanted = [i.strip() for i in node_ids if i and i.strip()]
    if not wanted:
        raise MubuApiError("没有给要删的节点 id。")
    # 去重同时保序；重复的报给调用方，别让它以为删了两次
    uniq: list[str] = []
    seen: set[str] = set()
    dup = 0
    for nid in wanted:
        if nid in seen:
            dup += 1
            continue
        seen.add(nid)
        uniq.append(nid)

    doc = get_document(doc_id)
    found = {nid: _find_by_id(doc["nodes"], nid) for nid in uniq}
    present = [nid for nid in uniq if found[nid]]
    missing = [nid for nid in uniq if not found[nid]]
    if not present:
        return {"deleted": 0, "missing": missing, "duplicates": dup}

    events = [{
        "name": "delete",
        "deleted": [{"id": nid, "node": {"id": nid}} for nid in present],
    }]
    member_id = (load_credentials().get("user_id") or "").strip()
    if not member_id:
        raise MubuAuthError("没找到 userId，请重新登录幕布。")

    def push(version: int) -> int:
        resp = api_post(
            "/v3/api/colla/events",
            {
                "memberId": member_id,
                "type": "CHANGE",
                "version": version,
                "documentId": doc_id,
                "events": events,
            },
            extra_headers={"x-reg-entrance": f"https://mubu.com/app/edit/home/{doc_id}"},
        ) or {}
        return resp.get("latestVersion") or version

    _retry_on_version_conflict(push, doc["base_version"], doc_id)
    return {"deleted": len(present), "missing": missing, "duplicates": dup}


# ── 目录 / 文档列表 ──

def list_docs(folder_id: str = "") -> list[dict[str, Any]]:
    """列目录；folder_id 为空时列根目录。"""
    body: dict[str, Any] = {}
    if folder_id:
        body["folderId"] = folder_id
    data = api_post("/v3/api/list/get", body) or {}
    return _flatten_listing(data)


def _flatten_listing(data: Any) -> list[dict[str, Any]]:
    """把目录接口返回的 folders/documents 拍平成统一结构。

    实测三个接口（list/get、list/search、list/get_all_documents_page）用的都是
    `folders` + `documents` 两个键，时间字段是毫秒时间戳 `updateTime`。
    """
    out: list[dict[str, Any]] = []
    if not isinstance(data, dict):
        return out
    for folder in data.get("folders") or []:
        out.append({
            "type": "folder",
            "id": folder.get("id") or folder.get("folderId") or "",
            "name": folder.get("name") or folder.get("title") or "",
            "updated_at": folder.get("updateTime") or 0,
            "encrypted": bool(folder.get("encrypted")),
        })
    for doc in data.get("documents") or data.get("docs") or []:
        out.append({
            "type": "doc",
            "id": doc.get("id") or doc.get("documentId") or "",
            "name": doc.get("name") or doc.get("title") or "",
            "updated_at": doc.get("updateTime") or doc.get("updatedAt") or 0,
            "encrypted": bool(doc.get("encrypted")),
            "folder_id": doc.get("folderId") or "",
        })
    return out


def search_docs(keyword: str) -> list[dict[str, Any]]:
    """按关键词搜索文档。

    参数名是 `keywords`（复数）—— 传 `keyword` 幕布直接回 code=1 system error。
    返回 {folders, documents}；documents 里带 nodes / paths / total（命中节点数）。
    """
    data = api_post("/v3/api/list/search", {"keywords": keyword}) or {}
    return _flatten_listing(data)


def recent_docs(limit: int = 20) -> list[dict[str, Any]]:
    """最近编辑的文档。

    `/v3/api/list/get_all_documents_page` 实测**不认 page / pageSize / folderId**：
    这三个参数怎么传都返回完全相同的全量 {folders, documents}（167 篇 + 47 个文件夹）。
    所以这里拉全量后按 updateTime 倒序取前 limit 条 —— 实测整包约 114 KB / 0.26s，
    且调用频率低，暂时不值得为它加缓存；文档量再涨一个量级再说。
    """
    data = api_post("/v3/api/list/get_all_documents_page", {}) or {}
    items = _flatten_listing(data)
    docs = [it for it in items if it["type"] == "doc"]
    docs.sort(key=lambda d: d.get("updated_at") or 0, reverse=True)
    return docs[: max(1, limit)]


# ── 今日速记（daily notes）──
#
# 逆向自幕布网页端 app bundle：
#   GetDailyNotesList = GET /v3/api/document/dailyNotes?action=0|1
#     action=0 AUTO_CREATE（会顺手把今天的日节点建出来）、action=1 NO_AUTO_CREATE（只列）。
#     返回 {folderId, docs:[{id, name, ...}]}。
#   节点结构靠两个**非通用**字段被幕布识别成日期节点（没有它们就只是普通节点）：
#     dailyNoteDate     本地零点毫秒时间戳（实测 1797091200000 = 本地 2026-12-13 00:00）
#     dailyNoteDateType 1 = 日节点 / 2 = 月节点
#   文案格式（bundle 里的 formatMonthText / formatDateText）：
#     月 "12月"、日 "12 月 13 日，周日"；heading 月=2、日=3；层级是 根→月→日。
# 幕布自己的判定（isDailyDateNode）还要求「父节点是月节点」+ dailyNoteDateType===Day，
# 所以日节点必须挂在月节点下，直接挂根上幕布不认。

_DAILY_WEEKDAYS = ("周日", "周一", "周二", "周三", "周四", "周五", "周六")
DAILY_NOTE_TYPE_DAY = 1
DAILY_NOTE_TYPE_MONTH = 2


def list_daily_notes(auto_create: bool = False) -> dict[str, Any]:
    """列「今日速记」文件夹下的大笔记（按年一篇）。

    auto_create=False → 只读列表（action=1）；True → 让幕布顺手创建今天的日节点（action=0），
    **会往用户笔记里写东西**，默认别开。
    """
    data = api_get(
        "/v3/api/document/dailyNotes",
        {"action": 0 if auto_create else 1},
    ) or {}
    return {
        "folder_id": data.get("folderId") or "",
        "docs": [
            {"id": d.get("id") or "", "name": d.get("name") or "",
             "updated_at": d.get("updateTime") or 0}
            for d in (data.get("docs") or [])
        ],
    }


def find_daily_doc(year: int) -> dict[str, Any] | None:
    """按年份找速记大笔记（幕布按年开一篇，名字形如「2026年」）。

    找不到返回 None —— 跨年时幕布还没建新一年的笔记，得让用户先在幕布里点一次。
    """
    want = f"{year}年"
    for doc in list_daily_notes()["docs"]:
        if doc["name"].strip() == want:
            return doc
    return None


def _local_midnight_ms(dt: datetime.datetime) -> int:
    """把日期截到本地零点再转毫秒 —— dailyNoteDate 认的就是本地零点。

    不能用 `dt.timestamp()*1000` 直接算：那样带上了当前时分秒，幕布按日期节点找不到它，
    会在同一天里重复建节点。
    """
    return int(datetime.datetime(dt.year, dt.month, dt.day).timestamp() * 1000)


def daily_month_text(dt: datetime.datetime) -> str:
    return f"{dt.month}月"


def daily_date_text(dt: datetime.datetime) -> str:
    # datetime.weekday() 周一=0，幕布文案按周日打头，+1 再取模对齐
    return f"{dt.month} 月 {dt.day} 日，{_DAILY_WEEKDAYS[(dt.weekday() + 1) % 7]}"


def _daily_node(text: str, date_ms: int, date_type: int) -> dict[str, Any]:
    """构造一个带 dailyNoteDate 的节点。

    text 用 `<span>` 包（和幕布自己建的节点一致），heading 按类型固定。
    """
    return {
        "id": _new_node_id(),
        "text": f"<span>{text}</span>",
        "heading": 3 if date_type == DAILY_NOTE_TYPE_DAY else 2,
        "dailyNoteDate": date_ms,
        "dailyNoteDateType": date_type,
        "modified": int(time.time() * 1000),
        "children": [],
    }


def _iter_nodes(nodes: list[dict[str, Any]]):
    """深度优先遍历节点（含自己），用于按 dailyNoteDate 找月/日节点。"""
    for node in nodes:
        yield node
        yield from _iter_nodes(node.get("children") or [])


def _is_date_node(node: dict[str, Any]) -> bool:
    return node.get("dailyNoteDateType") in (DAILY_NOTE_TYPE_DAY, DAILY_NOTE_TYPE_MONTH)


def _insert_index(siblings: list[dict[str, Any]], date_ms: int) -> int:
    """新日期节点该插在 siblings 的第几位：保持 dailyNoteDate 升序。

    插在「最后一个日期更小的日期节点」之后；一个都没有就插在第一个日期节点之前；
    全是普通节点（用户自己手写的）就追加到末尾。
    """
    after = -1
    first_date: int | None = None
    for i, node in enumerate(siblings):
        if not _is_date_node(node):
            continue
        if first_date is None:
            first_date = i
        if (node.get("dailyNoteDate") or 0) < date_ms:
            after = i
    if after >= 0:
        return after + 1
    return first_date if first_date is not None else len(siblings)


def find_daily_node(nodes: list[dict[str, Any]], date_ms: int,
                    date_type: int = DAILY_NOTE_TYPE_DAY) -> dict[str, Any] | None:
    """按 dailyNoteDate + 类型找已存在的日期节点（整棵树深度优先）。"""
    for node in _iter_nodes(nodes):
        if node.get("dailyNoteDateType") == date_type and node.get("dailyNoteDate") == date_ms:
            return node
    return None


def _find_month_node(nodes: list[dict[str, Any]], month_ms: int) -> dict[str, Any] | None:
    """只在根下找月节点 —— 月节点按约定就是顶层，跑到深层去找 path 会算错。"""
    for node in nodes:
        if (node.get("dailyNoteDateType") == DAILY_NOTE_TYPE_MONTH
                and node.get("dailyNoteDate") == month_ms):
            return node
    return None


def ensure_daily_note(doc_id: str, date: datetime.date | None = None,
                      children: list[str] | None = None) -> dict[str, Any]:
    """确保某天的速记日节点存在，返回 {"created", "date", "node_id", "version"}。

    已存在就原样返回（created=False），**不会**动里面的内容 —— 幂等。
    月节点同理：只在缺失时建。层级固定 根 → 月 → 日，写入走 colla create 事件。
    children 是日节点下要带的模板子节点（文本列表），可为空。
    """
    dt = datetime.datetime.combine(date or datetime.date.today(), datetime.time())
    day_ms = _local_midnight_ms(dt)
    month_start = datetime.datetime(dt.year, dt.month, 1)
    month_ms = _local_midnight_ms(month_start)

    doc = get_document(doc_id)
    nodes = doc["nodes"]
    version = doc["base_version"]

    day_node = find_daily_node(nodes, day_ms, DAILY_NOTE_TYPE_DAY)
    if day_node:
        return {"created": False, "date": dt.strftime("%Y-%m-%d"),
                "node_id": day_node.get("id") or "", "version": version}

    month_node = _find_month_node(nodes, month_ms)
    if month_node:
        month_id = month_node.get("id") or ""
        month_index = nodes.index(month_node)
        # 日节点按 dailyNoteDate 升序插到月节点下，别 append 到末尾——否则时间线会乱。
        day_index = _insert_index(month_node.get("children") or [], day_ms)
    else:
        # 月节点必须**单独**提交：月+日两个 create 事件塞同一批实测报 code=5007，
        # 拿到新版本号后再提日节点就没问题。
        month_index = _insert_index(nodes, month_ms)
        new_month = _daily_node(daily_month_text(month_start), month_ms, DAILY_NOTE_TYPE_MONTH)
        version = _push_create_events(
            doc_id,
            [{"index": month_index, "parentId": None, "node": new_month,
              "path": [month_index]}],
            version,
        )
        month_id = new_month["id"]
        day_index = 0

    new_day = _daily_node(daily_date_text(dt), day_ms, DAILY_NOTE_TYPE_DAY)
    created: list[dict[str, Any]] = [
        {"index": day_index, "parentId": month_id, "node": new_day,
         "path": [month_index, day_index]},
    ]
    # 模板子节点：扁平 create 事件挂到日节点下（和 append_children 同一套写法）
    for offset, text in enumerate(t for t in (children or []) if t.strip()):
        created.append({
            "index": offset,
            "parentId": new_day["id"],
            "node": _html_node(text),
            "path": [month_index, day_index, offset],
        })

    version = _push_create_events(doc_id, created, version)
    return {"created": True, "date": dt.strftime("%Y-%m-%d"),
            "node_id": new_day["id"], "version": version}


def read_daily_note(doc_id: str, date: datetime.date | None = None) -> dict[str, Any]:
    """读某天的速记日节点，返回 {"exists", "date", "node_id", "markdown", "duplicates"}。

    不存在就 exists=False，不做任何写入。
    duplicates：同一天还有几个**重复**的日节点（用户手点过 / 历史残留）——只读第一个，
    但要报出来，否则另一个里的内容会被悄悄漏掉。
    """
    dt = datetime.datetime.combine(date or datetime.date.today(), datetime.time())
    doc = get_document(doc_id)
    day_ms = _local_midnight_ms(dt)
    matches = [
        n for n in _iter_nodes(doc["nodes"])
        if n.get("dailyNoteDateType") == DAILY_NOTE_TYPE_DAY
        and n.get("dailyNoteDate") == day_ms
    ]
    if not matches:
        return {"exists": False, "date": dt.strftime("%Y-%m-%d"), "node_id": "",
                "markdown": "", "duplicates": 0}
    node = matches[0]
    return {
        "exists": True,
        "date": dt.strftime("%Y-%m-%d"),
        "node_id": node.get("id") or "",
        "markdown": node_to_markdown(node).rstrip(),
        "duplicates": len(matches) - 1,
    }


def daily_note_template_id() -> str:
    """读用户偏好里的速记模板 id（`daily_note_template.template_id`）。

    只是 id：模板文档本体走常规接口读不到（实测 code=16），所以拿不到模板内容，
    调用方只能自己带 children。
    """
    data = api_get("/v4/api/user/preferences/settings") or {}
    tpl = data.get("daily_note_template") or {}
    if not isinstance(tpl, dict):
        return ""
    return tpl.get("template_id") or ""


# ── 分享（生成对外可访问的链接）──
#
# 逆向自幕布网页端 ShareDocModalContainer / app bundle。
# 字段名必须是 `docId` —— 实测 `id` / `documentId` 都回 `code=1 system error`。
# create_link 只是「生成/重取链接」，不动文档权限；默认 7 天有效、不允许另存。
# 关闭用 close_link（带同样的 docId）。

def create_share_link(doc_id: str) -> dict[str, Any]:
    """给整篇文档生成（或重取）分享链接，返回可访问的完整 URL 与有效期。

    注意：分享链接是**对外可访问**的 —— 等同于把内容公开给拿到链接的人。
    幕布默认 7 天有效（shareValidDays）且不允许另存（shareSave=0）。
    接口只有文档级，没有「只分享某个节点及子树」的参数；节点级请用 export_file。
    """
    data = api_post("/v3/api/document/create_link", {"docId": doc_id}) or {}
    share_id = data.get("shareId") or ""
    if not share_id:
        raise MubuApiError("幕布没返回 shareId，分享链接生成失败。")
    return {
        "doc_id": doc_id,
        "share_id": share_id,
        "url": f"https://{share_domain()}/doc/{share_id}",
        "valid_days": data.get("shareValidDays") or 0,
        "expire_at": data.get("shareExpireAt") or 0,
        "allow_save": bool(data.get("shareSave")),
    }


def close_share_link(doc_id: str) -> None:
    """关闭分享链接（撤掉对外可访问性）。已关闭时幂等成功。"""
    api_post("/v3/api/document/close_link", {"docId": doc_id})


def share_domain() -> str:
    """分享链接用的域名。实测固定返回 share.imubu.com，留接口是为了幕布换域名时不用改代码。"""
    data = api_post("/v3/api/common/share_domain", {}) or {}
    return (data.get("domain") or "share.imubu.com").strip()


# ── 导出（服务端异步任务）──
#
# ExportV2（POST /convert/export/v2）入参 {type, definition, title, userId, nodeId}：
#   definition —— 文档模型 JSON（document/edit/get 的 definition 原样透传）；
#   nodeId     —— 传节点 id 即「只导出该节点及其子树」，留空导出整篇。
# 返回 {taskId, path, errorPath, state}，path 就绪后 HEAD 200 即可下载。
#
# 服务端类型白名单（实测其他值一律 400）：
#   markdown / pdf / docx / doc / html
# **没有图片**：导图是幕布前端 minder 组件在浏览器里渲染的，没有服务端接口，所以这里导不出图片。

_EXPORT_TYPES = ("markdown", "pdf", "docx", "doc", "html")
_EXPORT_POLL_INTERVAL = 2.0
_EXPORT_TIMEOUT = 120.0


def load_definition(doc_id: str) -> tuple[dict[str, Any], str]:
    """取导出要用的 (definition, 标题)。definition 必须原样透传，服务端按它渲染。

    节点级导出需要先在这里拿 definition 换 node_id，再把同一份 definition 传给
    export_file —— 这样整条链路只拉一次文档。
    """
    data = api_post(
        "/v3/api/document/edit/get",
        {"docId": doc_id, "password": "", "isFromDocDir": True},
    ) or {}
    return _parse_definition(data.get("definition")), (data.get("name") or data.get("title") or "")


def _head_ok(url: str) -> bool:
    try:
        req = urllib.request.Request(url, method="HEAD")
        with urllib.request.urlopen(req, timeout=_TIMEOUT) as resp:
            return resp.status == 200
    except (urllib.error.URLError, OSError):
        return False


def _read_error(url: str) -> str:
    """读 errorPath；只有真报了错（带 code）才返回描述，否则返回空串。

    任务排队期间 errorPath 也可能返回 200 但内容是良性的（比如 {"code": ""}），
    不能一看到有响应就判失败。
    """
    if not url:
        return ""
    try:
        with urllib.request.urlopen(url, timeout=_TIMEOUT) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
    except (urllib.error.URLError, OSError):
        return ""
    try:
        payload = json.loads(raw)
    except json.JSONDecodeError:
        return ""
    if not isinstance(payload, dict) or not payload.get("code"):
        return ""
    return str(payload.get("message") or payload.get("code"))[:300]


def export_file(
    doc_id: str,
    file_type: str = "pdf",
    node_id: str = "",
    definition: dict[str, Any] | None = None,
    title: str = "",
) -> dict[str, Any]:
    """导出文档（或某个节点及子树）为文件，返回 {"url", "file_type", "node_id", "title"}。

    file_type 只支持 markdown / pdf / docx / doc / html —— 图片没有服务端接口，导图是幕布前端渲染的。
    node_id 留空导出整篇；传节点 id 则只导出该节点及子树。
    definition / title 省略时自己拉一次文档；调用方已经拉过（load_definition）就传进来，省一次请求。
    """
    ftype = (file_type or "pdf").strip().lower()
    if ftype not in _EXPORT_TYPES:
        raise MubuApiError(
            f"幕布不支持导出 {ftype!r}，可选：{', '.join(_EXPORT_TYPES)}。"
            "（幕布没有服务端的图片导出接口，导不出图片。）"
        )
    if definition is None:
        definition, fetched_title = load_definition(doc_id)
        title = title or fetched_title
    if not definition.get("nodes"):
        raise MubuApiError("文档是空的或读不到内容（加密文档读不了），没法导出。")

    user_id = str(load_credentials().get("user_id") or "")
    try:
        task = api_post("/convert/export/v2", {
            "type": ftype,
            "definition": json.dumps(definition, ensure_ascii=False),
            "title": title or "未命名",
            "userId": user_id,
            "nodeId": node_id or "",
        }) or {}
    except MubuApiError as e:
        # 幕布对非法 type 回 HTTP 400 而非 {code,msg}，_send 会抛成通用错误；这里补上白名单提示。
        raise MubuApiError(f"创建导出任务失败：{e}") from e

    path = task.get("path") or ""
    if not path:
        raise MubuApiError("幕布没返回导出文件地址，任务创建失败。")

    deadline = time.monotonic() + _EXPORT_TIMEOUT
    while time.monotonic() < deadline:
        if _head_ok(path):
            return {"url": path, "file_type": ftype, "node_id": node_id or "", "title": title}
        err = _read_error(task.get("errorPath") or "")
        if err:
            raise MubuApiError(f"幕布导出失败：{err}")
        time.sleep(_EXPORT_POLL_INTERVAL)
    raise MubuApiError(f"导出超时（{int(_EXPORT_TIMEOUT)}s），文件还没生成，稍后重试。")


# ── 节点查找 ──

def find_node(nodes: list[dict[str, Any]], text: str) -> dict[str, Any] | None:
    """按节点文本（去 HTML 标签、去首尾空白）精确找节点，含子树。找不到返回 None。

    导出/分享节点级操作都靠它把「用户说的那个节点」换成 node_id。
    """
    want = text.strip()
    for node in nodes:
        if html_to_text(node.get("text")).strip() == want:
            return node
        found = find_node(node.get("children") or [], text)
        if found:
            return found
    return None
