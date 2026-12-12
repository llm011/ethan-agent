"""幕布内建工具（内部 API）单测 —— 全程打桩，不打真实幕布接口。"""
from __future__ import annotations

import json
from typing import Any

import pytest

from ethan.tools.builtin import mubu_api as api


@pytest.fixture(autouse=True)
def _isolate_secrets(tmp_path, monkeypatch):
    """把 .secrets/mubu.json 指到 tmp，避免污染真实凭据。"""
    import ethan.core.config as cfg_mod

    monkeypatch.setattr(cfg_mod, "CONFIG_DIR", tmp_path, raising=False)
    yield


@pytest.fixture
def creds():
    api.save_credentials("tok-123", user_id="u-1", user_name="测试用户")
    return api.load_credentials()


class _FakeResp:
    def __init__(self, payload: Any, status: int = 200):
        self._payload = json.dumps(payload).encode("utf-8")
        self.status = status

    def read(self) -> bytes:
        return self._payload

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def _mock_urlopen(monkeypatch, payload: Any, capture: list | None = None):
    def fake(req, timeout=None):
        if capture is not None:
            capture.append(req)
        return _FakeResp(payload)

    monkeypatch.setattr(api.urllib.request, "urlopen", fake)


# ── 凭据存储 ──

def test_save_and_load_credentials(tmp_path):
    assert api.load_credentials() == {}
    assert api.save_credentials("tok", "uid", "name")
    creds = api.load_credentials()
    assert creds["token"] == "tok"
    assert creds["user_id"] == "uid"
    assert creds["user_name"] == "name"
    # 文件权限必须是 0600
    assert (tmp_path / ".secrets" / "mubu.json").stat().st_mode & 0o777 == 0o600


def test_load_credentials_broken_json(tmp_path):
    p = tmp_path / ".secrets" / "mubu.json"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text("{ not json", encoding="utf-8")
    assert api.load_credentials() == {}


def test_get_token_missing_raises_auth_error(monkeypatch):
    monkeypatch.delenv("MUBU_PHONE", raising=False)
    monkeypatch.delenv("MUBU_PASSWORD", raising=False)
    monkeypatch.setattr(api, "_secret_env", lambda name: "")
    with pytest.raises(api.MubuAuthError):
        api.get_token()


def test_auto_login_from_secret_env(monkeypatch):
    _mock_urlopen(monkeypatch, {"code": 0, "data": {"token": "jwt-auto", "id": 7, "name": "自动"}})
    monkeypatch.setattr(api, "_secret_env", lambda name: {"MUBU_PHONE": "138", "MUBU_PASSWORD": "pw"}.get(name, ""))
    creds = api.auto_login()
    assert creds["token"] == "jwt-auto"
    assert api.load_credentials()["token"] == "jwt-auto"


def test_get_token_falls_back_to_auto_login(monkeypatch):
    _mock_urlopen(monkeypatch, {"code": 0, "data": {"token": "jwt-fallback", "id": 8}})
    monkeypatch.setattr(api, "_secret_env", lambda name: {"MUBU_PHONE": "138", "MUBU_PASSWORD": "pw"}.get(name, ""))
    assert api.get_token() == "jwt-fallback"


def test_clear_credentials(creds):
    assert api.clear_credentials() is True
    assert api.load_credentials() == {}
    assert api.clear_credentials() is True  # 幂等


# ── 登录 ──

def test_phone_login_saves_token(monkeypatch, tmp_path):
    captured: list = []
    _mock_urlopen(monkeypatch, {
        "code": 0,
        "data": {"token": "jwt-abc", "id": 42, "name": "小明"},
    }, captured)
    creds = api.phone_login("13800000000", "pw")
    assert creds["token"] == "jwt-abc"
    assert creds["user_id"] == "42"
    assert creds["user_name"] == "小明"
    assert api.load_credentials()["token"] == "jwt-abc"
    # 请求体必须带 callbackType
    body = json.loads(captured[0].data.decode("utf-8"))
    assert body == {"phone": "13800000000", "password": "pw", "callbackType": 0}
    # 登录接口不带 jwt-token
    assert "jwt-token" not in captured[0].headers


def test_phone_login_without_token_raises(monkeypatch):
    _mock_urlopen(monkeypatch, {"code": 0, "data": {}})
    with pytest.raises(api.MubuApiError):
        api.phone_login("138", "pw")


def test_phone_login_bad_password(monkeypatch):
    _mock_urlopen(monkeypatch, {"code": 1, "msg": "密码错误"})
    with pytest.raises(api.MubuApiError, match="密码错误"):
        api.phone_login("138", "bad")


# ── 请求封装 ──

def test_api_post_sends_jwt_headers(creds, monkeypatch):
    captured: list = []
    _mock_urlopen(monkeypatch, {"code": 0, "data": {"ok": 1}}, captured)
    assert api.api_post("/v3/api/list/get", {"folderId": ""}) == {"ok": 1}
    headers = {k.lower(): v for k, v in captured[0].headers.items()}
    assert headers["jwt-token"] == "tok-123"


def test_api_post_auth_expired_raises_auth_error(creds, monkeypatch):
    _mock_urlopen(monkeypatch, {"code": 2, "data": {"message": "Login Expired"}})
    with pytest.raises(api.MubuAuthError):
        api.api_post("/v3/api/list/get")


def test_api_post_business_error(creds, monkeypatch):
    _mock_urlopen(monkeypatch, {"code": 5, "msg": "Params invalid"})
    with pytest.raises(api.MubuApiError, match="Params invalid"):
        api.api_post("/v3/api/list/get")


def test_api_post_non_json(creds, monkeypatch):
    class _Raw:
        def read(self):
            return b"<html>oops</html>"

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    monkeypatch.setattr(api.urllib.request, "urlopen", lambda req, timeout=None: _Raw())
    with pytest.raises(api.MubuApiError, match="不是 JSON"):
        api.api_post("/v3/api/list/get")


def test_api_post_without_token_raises(monkeypatch):
    monkeypatch.setattr(api, "_secret_env", lambda name: "")
    with pytest.raises(api.MubuAuthError):
        api.api_post("/v3/api/list/get")


# ── HTML / Markdown ──

@pytest.mark.parametrize("html,expected", [
    ("", ""),
    (None, ""),
    ("<p>你好</p>", "你好"),
    ("第一行<br/>第二行", "第一行\n第二行"),
    ("a</p><p>b", "a\nb"),
    ("&lt;标签&gt;", "<标签>"),
    ("a&amp;b", "a&b"),
    ("&nbsp;空格", " 空格"),
])
def test_html_to_text(html, expected):
    assert api.html_to_text(html) == expected


def test_node_to_markdown_nested():
    node = {
        "id": "1", "text": "<p>根节点</p>", "note": "备注一\n备注二",
        "children": [
            {"id": "2", "text": "子节点", "children": [
                {"id": "3", "text": "孙节点", "task": True, "children": []},
            ]},
        ],
    }
    md = api.node_to_markdown(node, 0)
    assert md == (
        "## 根节点\n"
        "  > 备注一\n"
        "  > 备注二\n"
        "  - 子节点\n"
        "    - [ ] 孙节点\n"
    )


def test_node_to_markdown_done_marker():
    md = api.node_to_markdown({"id": "1", "text": "已完成", "done": True, "children": []})
    assert md == "## [x] 已完成\n"


def test_doc_to_markdown_title_and_nodes():
    md = api.doc_to_markdown("我的文档", [{"id": "1", "text": "一", "children": []}])
    assert md.startswith("# 我的文档\n\n")
    assert "## 一" in md


# ── 文档读取 ──

def test_get_document_parses_definition_string(creds, monkeypatch):
    definition = {"nodes": [{"id": "n1", "text": "<p>标题</p>", "children": []}]}
    _mock_urlopen(monkeypatch, {
        "code": 0,
        "data": {
            "name": "文档A",
            "definition": json.dumps(definition),
            "baseVersion": 7,
        },
    })
    doc = api.get_document("doc-1")
    assert doc["name"] == "文档A"
    assert doc["base_version"] == 7
    assert len(doc["nodes"]) == 1
    assert "## 标题" in doc["markdown"]


def test_get_document_definition_already_dict(creds, monkeypatch):
    _mock_urlopen(monkeypatch, {
        "code": 0,
        "data": {"name": "B", "definition": {"nodes": []}, "baseVersion": 1},
    })
    doc = api.get_document("doc-2")
    assert doc["nodes"] == []
    assert doc["markdown"].strip() == "# B"


def test_get_document_broken_definition(creds, monkeypatch):
    _mock_urlopen(monkeypatch, {
        "code": 0,
        "data": {"name": "C", "definition": "{broken", "baseVersion": 0},
    })
    assert api.get_document("doc-3")["nodes"] == []


# ── 写入 ──

def test_append_node_pushes_full_tree(creds, monkeypatch):
    captured: list = []
    definition = {"nodes": [{"id": "n0", "text": "旧节点", "children": []}]}
    _mock_urlopen(monkeypatch, {
        "code": 0,
        "data": {"name": "D", "definition": json.dumps(definition), "baseVersion": 3},
    }, captured)
    version = api.append_node("doc-1", "新节点", note="备注")
    assert version == 3  # latestVersion 缺失时回落到 baseVersion

    # 第二次请求才是 colla/events
    body = json.loads(captured[1].data.decode("utf-8"))
    assert body["documentId"] == "doc-1"
    assert body["type"] == "CHANGE"
    assert body["version"] == 3
    assert body["memberId"] == "u-1"
    nodes = body["events"][0]["updated"][0]["updated"]["children"]
    assert len(nodes) == 2
    assert nodes[1]["text"] == "新节点"
    assert nodes[1]["note"] == "备注"
    _h = {k.lower(): v for k, v in captured[1].headers.items()}
    assert _h["x-reg-entrance"].endswith("/doc-1")


def test_append_children_under_matched_parent(creds, monkeypatch):
    captured: list = []
    definition = {"nodes": [{"id": "n0", "text": "<p>父节点</p>", "children": []}]}
    _mock_urlopen(monkeypatch, {
        "code": 0,
        "data": {"name": "D", "definition": json.dumps(definition), "baseVersion": 1},
    }, captured)
    api.append_children("doc-1", "父节点", ["子一", "子二"])
    body = json.loads(captured[1].data.decode("utf-8"))
    nodes = body["events"][0]["updated"][0]["updated"]["children"]
    assert [c["text"] for c in nodes[0]["children"]] == ["子一", "子二"]


def test_append_children_creates_parent_when_missing(creds, monkeypatch):
    captured: list = []
    _mock_urlopen(monkeypatch, {
        "code": 0,
        "data": {"name": "D", "definition": json.dumps({"nodes": []}), "baseVersion": 1},
    }, captured)
    api.append_children("doc-1", "不存在的父", ["子一"])
    body = json.loads(captured[1].data.decode("utf-8"))
    nodes = body["events"][0]["updated"][0]["updated"]["children"]
    assert len(nodes) == 1
    assert nodes[0]["text"] == "不存在的父"
    assert nodes[0]["children"][0]["text"] == "子一"


def test_push_nodes_without_userid_raises(monkeypatch):
    api.save_credentials("tok", user_id="", user_name="")
    with pytest.raises(api.MubuAuthError):
        api._push_nodes("doc-1", [], 0)


# ── 列表 / 搜索 ──

def test_list_docs_flattens(creds, monkeypatch):
    _mock_urlopen(monkeypatch, {
        "code": 0,
        "data": {
            "folders": [{"id": "f1", "name": "文件夹"}],
            "docs": [{"id": "d1", "name": "文档", "updatedAt": "2026-12-12"}],
        },
    })
    items = api.list_docs()
    assert items == [
        {"type": "folder", "id": "f1", "name": "文件夹"},
        {"type": "doc", "id": "d1", "name": "文档", "updated_at": "2026-12-12"},
    ]


def test_list_docs_sends_folder_id(creds, monkeypatch):
    captured: list = []
    _mock_urlopen(monkeypatch, {"code": 0, "data": {}}, captured)
    api.list_docs("f9")
    assert json.loads(captured[0].data.decode("utf-8")) == {"folderId": "f9"}


def test_search_docs(creds, monkeypatch):
    _mock_urlopen(monkeypatch, {
        "code": 0,
        "data": {"docs": [{"id": "d1", "name": "周报"}]},
    })
    items = api.search_docs("周报")
    assert items[0]["id"] == "d1"


def test_recent_docs(creds, monkeypatch):
    captured: list = []
    _mock_urlopen(monkeypatch, {"code": 0, "data": {"list": [{"id": "d2"}]}}, captured)
    assert api.recent_docs(2, 5) == [{"id": "d2"}]
    assert json.loads(captured[0].data.decode("utf-8")) == {"page": 2, "pageSize": 5}


# ── 工具层 ──

@pytest.mark.anyio
async def test_tool_list_docs_formats_ids(creds, monkeypatch):
    from ethan.tools.builtin.mubu import MubuListDocsTool

    _mock_urlopen(monkeypatch, {
        "code": 0,
        "data": {"docs": [{"id": "d1", "name": "文档"}]},
    })
    out = await MubuListDocsTool().run()
    assert "id=d1" in out
    assert "文档" in out


@pytest.mark.anyio
async def test_tool_get_doc_returns_markdown(creds, monkeypatch):
    from ethan.tools.builtin.mubu import MubuGetDocTool

    _mock_urlopen(monkeypatch, {
        "code": 0,
        "data": {"name": "标题", "definition": json.dumps(
            {"nodes": [{"id": "n1", "text": "内容", "children": []}]}
        )},
    })
    out = await MubuGetDocTool().run("doc-1")
    assert out.startswith("# 标题")
    assert "## 内容" in out


@pytest.mark.anyio
async def test_tool_errors_are_returned_not_raised(monkeypatch):
    from ethan.tools.builtin.mubu import MubuListDocsTool

    monkeypatch.setattr(api, "_secret_env", lambda name: "")
    out = await MubuListDocsTool().run()  # 没凭据
    assert out.startswith("✗")
    assert "MUBU_PHONE" in out


@pytest.mark.anyio
async def test_tool_delete_requires_consent():
    from ethan.tools.builtin.mubu import MubuDeleteTool

    assert MubuDeleteTool().consent_always(id="x", kind="doc") is True


def test_all_tools_are_no_compress():
    from ethan.tools.builtin.mubu import MUBU_TOOLS

    names = set()
    for cls in MUBU_TOOLS:
        assert cls.no_compress is True, cls.__name__
        names.add(cls.name)
    assert "mubu_get_doc" in names
    assert "mubu_login" not in names  # 账号密码不该经模型的手


@pytest.mark.anyio
async def test_tool_get_doc_raw_keeps_node_ids(creds, monkeypatch):
    from ethan.tools.builtin.mubu import MubuGetDocTool

    definition = {"nodes": [{"id": "n1", "text": "<p>内容</p>", "children": []}]}
    _mock_urlopen(monkeypatch, {
        "code": 0,
        "data": {"name": "标题", "definition": json.dumps(definition), "baseVersion": 9},
    })
    out = await MubuGetDocTool().run("doc-1", raw=True)
    payload = json.loads(out)
    assert payload["base_version"] == 9
    assert payload["nodes"][0]["id"] == "n1"
    # raw 保留原始 HTML，不转纯文本
    assert payload["nodes"][0]["text"] == "<p>内容</p>"


def test_code_2_without_auth_keyword_still_auth_error(creds, monkeypatch):
    """code=2 是幕布统一的登录态失效码，文案里没 token/login 也该按鉴权失败处理。"""
    _mock_urlopen(monkeypatch, {"code": 2, "msg": "会话已失效"})
    with pytest.raises(api.MubuAuthError, match="mubu.json"):
        api.api_post("/v3/api/list/get")


def test_business_error_not_affected_by_code_2_fix(creds, monkeypatch):
    _mock_urlopen(monkeypatch, {"code": 5, "msg": "Params invalid"})
    with pytest.raises(api.MubuApiError):
        api.api_post("/v3/api/list/get")


@pytest.mark.anyio
async def test_tool_calls_do_not_block_event_loop(creds, monkeypatch):
    """接口层是同步 urllib，工具层必须包 to_thread，否则慢网络会堵住整个服务。"""
    import threading

    from ethan.tools.builtin.mubu import MubuListDocsTool

    main_thread = threading.current_thread()
    seen: list[str] = []

    def fake(req, timeout=None):
        seen.append(threading.current_thread().name)
        return _FakeResp({"code": 0, "data": {"docs": [{"id": "d1", "name": "x"}]}})

    monkeypatch.setattr(api.urllib.request, "urlopen", fake)
    await MubuListDocsTool().run()
    assert seen and all(t != main_thread.name for t in seen), seen
