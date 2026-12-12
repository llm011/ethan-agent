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


def _push_nodes(doc_id: str, nodes: list[dict[str, Any]], base_version: int) -> int:
    """通过协作通道提交整棵节点树，返回最新版本号。"""
    member_id = (load_credentials().get("user_id") or "").strip()
    if not member_id:
        raise MubuAuthError("没找到 userId，请重新登录幕布。")
    root = {"id": doc_id, "children": nodes, "modified": int(time.time() * 1000)}
    resp = api_post(
        "/v3/api/colla/events",
        {
            "memberId": member_id,
            "type": "CHANGE",
            "version": base_version,
            "documentId": doc_id,
            "events": [{"name": "update", "updated": [{"updated": root, "original": root}]}],
        },
        extra_headers={"x-reg-entrance": f"https://mubu.com/app/edit/home/{doc_id}"},
    ) or {}
    return resp.get("latestVersion") or base_version


def append_node(doc_id: str, text: str, note: str = "") -> int:
    """在文档末尾追加一个顶层节点，返回最新版本号。"""
    doc = get_document(doc_id)
    node: dict[str, Any] = {"id": _new_node_id(), "text": text, "children": []}
    if note:
        node["note"] = note
    nodes = list(doc["nodes"])
    nodes.append(node)
    return _push_nodes(doc_id, nodes, doc["base_version"])


def append_children(doc_id: str, parent_text: str, items: list[str]) -> int:
    """在标题匹配 parent_text 的节点下追加若干子节点；找不到就追加到末尾。"""
    doc = get_document(doc_id)
    nodes = list(doc["nodes"])
    target: dict[str, Any] | None = None
    for node in nodes:
        if html_to_text(node.get("text")).strip() == parent_text.strip():
            target = node
            break
    children = [
        {"id": _new_node_id(), "text": item, "children": []} for item in items
    ]
    if target is None:
        nodes.append({"id": _new_node_id(), "text": parent_text, "children": children})
    else:
        target["children"] = list(target.get("children") or []) + children
    return _push_nodes(doc_id, nodes, doc["base_version"])


# ── 目录 / 文档列表 ──

def list_docs(folder_id: str = "") -> list[dict[str, Any]]:
    """列目录；folder_id 为空时列根目录。"""
    body: dict[str, Any] = {}
    if folder_id:
        body["folderId"] = folder_id
    data = api_post("/v3/api/list/get", body) or {}
    return _flatten_listing(data)


def _flatten_listing(data: Any) -> list[dict[str, Any]]:
    """把目录接口返回的 folders/docs 拍平成统一结构。"""
    out: list[dict[str, Any]] = []
    if not isinstance(data, dict):
        return out
    for folder in data.get("folders") or []:
        out.append({
            "type": "folder",
            "id": folder.get("id") or folder.get("folderId") or "",
            "name": folder.get("name") or folder.get("title") or "",
        })
    for doc in data.get("docs") or data.get("documents") or []:
        out.append({
            "type": "doc",
            "id": doc.get("id") or doc.get("documentId") or "",
            "name": doc.get("name") or doc.get("title") or "",
            "updated_at": doc.get("updatedAt") or doc.get("updateTime") or "",
        })
    return out


def search_docs(keyword: str) -> list[dict[str, Any]]:
    """按关键词搜索文档。"""
    data = api_post("/v3/api/list/search", {"keyword": keyword}) or {}
    if isinstance(data, list):
        return data
    return _flatten_listing(data) or list(data.get("list") or [])


def recent_docs(page: int = 1, page_size: int = 20) -> list[dict[str, Any]]:
    """最近编辑的文档（分页）。"""
    data = api_post(
        "/v3/api/list/get_all_documents_page", {"page": page, "pageSize": page_size}
    ) or {}
    if isinstance(data, list):
        return data
    return list(data.get("list") or data.get("docs") or [])
