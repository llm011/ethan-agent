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

import json
import logging
import os
import re
import time
import urllib.error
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
    raise MubuApiError(f"幕布接口错误 code={code}：{msg}")


def api_post(path: str, body: dict[str, Any] | None = None,
             extra_headers: dict[str, str] | None = None) -> Any:
    """带鉴权的 POST（绝大多数接口都走它）。"""
    return _request(path, body or {}, extra_headers)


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


def append_children(doc_id: str, parent_text: str, items: list[str]) -> int:
    """在标题匹配 parent_text 的顶层节点下追加子节点；找不到就在末尾新建一个父节点。"""
    doc = get_document(doc_id)
    nodes = doc["nodes"]
    created: list[dict[str, Any]] = []
    target_index = next(
        (i for i, n in enumerate(nodes)
         if html_to_text(n.get("text")).strip() == parent_text.strip()),
        None,
    )
    if target_index is None:
        # 没有匹配的父节点：末尾新建父节点，子节点各发一个 create 事件挂进去。
        # 父节点本身不带 children 数组 —— 和命中分支走同一条路（扁平 create 事件），
        # 不依赖服务端对「嵌套 children」的解析。
        parent_index = len(nodes)
        parent_id = _new_node_id()
        parent = _html_node(parent_text)
        parent["id"] = parent_id
        created.append({"index": parent_index, "parentId": None, "node": parent,
                        "path": [parent_index]})
        for offset, child in enumerate(_html_node(t) for t in items):
            created.append({
                "index": offset,
                "parentId": parent_id,
                "node": child,
                "path": [parent_index, offset],
            })
    else:
        parent_id = nodes[target_index].get("id")
        existing = len(nodes[target_index].get("children") or [])
        for offset, child in enumerate(_html_node(t) for t in items):
            index = existing + offset
            created.append({
                "index": index,
                "parentId": parent_id,
                "node": child,
                "path": [target_index, index],
            })
    return _push_create_events(doc_id, created, doc["base_version"])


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
# **没有图片**：大纲图片在幕布前端是 canvas 渲染（bundle 里 generateImage /
# elementToDataUrl + 「您的浏览器不支持导出图片」文案），没有服务端接口；
# 需要图片时用 export_image() —— 走「导出 PDF 再本地转 PNG」。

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

    file_type 只支持 markdown / pdf / docx / doc / html —— 图片没有服务端接口，
    幕布是在浏览器 canvas 里渲染的；需要图片用 export_image()。
    node_id 留空导出整篇；传节点 id 则只导出该节点及子树。
    definition / title 省略时自己拉一次文档；调用方已经拉过（load_definition）就传进来，省一次请求。
    """
    ftype = (file_type or "pdf").strip().lower()
    if ftype not in _EXPORT_TYPES:
        raise MubuApiError(
            f"幕布不支持导出 {ftype!r}，可选：{', '.join(_EXPORT_TYPES)}。"
            "（图片请用导出 PDF 后转 PNG 的方式，见 mubu_export_image）"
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


def export_image(
    doc_id: str,
    node_id: str = "",
    definition: dict[str, Any] | None = None,
    title: str = "",
) -> dict[str, Any]:
    """导出图片（PNG）。幕布没有服务端图片接口，这里走「导出 PDF → 本地转 PNG」。

    返回 {"paths": [每页一张 PNG], "path": 第一张, "page_count", "url": 源 PDF 地址, "title"}。
    多页 PDF **按页**各出一张（pdftoppm 不加 -singlefile），不做静默截断 —— 否则大文档
    导出来只剩首页，调用方还以为是全文。
    转换器只认 pdftoppm：magick / convert 转 PDF 依赖 ghostscript，没装 gs 时必然失败，
    所以没有 pdftoppm 就直接报错，别先挑一个注定跑不通的。
    """
    import shutil
    import subprocess
    import tempfile

    if not shutil.which("pdftoppm"):
        raise MubuApiError(
            "本机没有 pdftoppm（poppler），导出不了图片。可以先用 mubu_export 导出 PDF。"
        )

    result = export_file(doc_id, "pdf", node_id=node_id, definition=definition, title=title)
    src = _download(result["url"], suffix=".pdf")
    out_dir = Path(tempfile.mkdtemp(prefix="mubu-img-"))
    try:
        proc = subprocess.run(
            ["pdftoppm", "-png", "-r", "144", src, str(out_dir / Path(src).stem)],
            capture_output=True,
            timeout=120,
            check=False,
        )
        pages = sorted(out_dir.glob("*.png"), key=_page_number)
        if proc.returncode != 0 or not pages:
            raise MubuApiError(
                f"PDF 转 PNG 失败（pdftoppm 退出码 {proc.returncode}）："
                f"{proc.stderr.decode('utf-8', errors='replace')[:200]}"
            )
    except Exception:
        Path(src).unlink(missing_ok=True)
        shutil.rmtree(out_dir, ignore_errors=True)  # 失败不留空目录
        raise
    Path(src).unlink(missing_ok=True)
    paths = [str(p) for p in pages]
    return {
        "paths": paths,
        "path": paths[0],
        "page_count": len(paths),
        "url": result["url"],
        "title": result["title"],
    }


def _page_number(png: Path) -> int:
    """按 pdftoppm 的页号后缀排序（<stem>-2.png 要排在 <stem>-10.png 前面）。"""
    tail = png.stem.rsplit("-", 1)[-1]
    return int(tail) if tail.isdigit() else 0


def _download(url: str, suffix: str = "") -> str:
    """把 URL 下到临时文件，返回本地路径。"""
    import tempfile

    fd, path = tempfile.mkstemp(prefix="mubu-export-", suffix=suffix)
    os.close(fd)
    try:
        with urllib.request.urlopen(url, timeout=_TIMEOUT * 3) as resp:
            Path(path).write_bytes(resp.read())
    except Exception:
        Path(path).unlink(missing_ok=True)
        raise
    return path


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
