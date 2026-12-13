"""幕布内建工具（内部 API）单测 —— 全程打桩，不打真实幕布接口。"""
from __future__ import annotations

import datetime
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

def test_append_node_uses_create_action(creds, monkeypatch):
    """写入必须用 create action；早期按参考实现发整棵树的 update，服务端不落盘。"""
    captured: list = []
    definition = {"nodes": [{"id": "n0", "text": "旧节点", "children": []}]}
    _mock_urlopen(monkeypatch, {
        "code": 0,
        "data": {"name": "D", "definition": json.dumps(definition), "baseVersion": 3},
    }, captured)
    version = api.append_node("doc-1", "新节点", note="备注")
    assert version == 3  # latestVersion 缺失时回落到 baseVersion

    body = json.loads(captured[1].data.decode("utf-8"))
    assert body["documentId"] == "doc-1"
    assert body["type"] == "CHANGE"
    assert body["version"] == 3
    assert body["memberId"] == "u-1"
    events = body["events"]
    assert len(events) == 1 and events[0]["name"] == "create"
    created = events[0]["created"]
    assert len(created) == 1
    assert created[0]["index"] == 1  # 顶层已有 1 个节点 → 追加到下标 1
    assert created[0]["parentId"] is None  # None = 挂根节点下
    assert created[0]["path"] == [1]
    node = created[0]["node"]
    assert node["text"] == "<p>新节点</p>"  # 服务端按 HTML 存
    assert node["note"] == "<p>备注</p>"
    assert node["taskStatus"] == 0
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
    created = json.loads(captured[1].data.decode("utf-8"))["events"][0]["created"]
    assert [c["node"]["text"] for c in created] == ["<p>子一</p>", "<p>子二</p>"]
    assert all(c["parentId"] == "n0" for c in created)
    # path = [父节点下标, 子节点下标]；父节点已有 0 个子节点 → 从 0 起
    assert [c["path"] for c in created] == [[0, 0], [0, 1]]
    assert [c["index"] for c in created] == [0, 1]


def test_append_children_appends_after_existing(creds, monkeypatch):
    captured: list = []
    definition = {"nodes": [{
        "id": "n0", "text": "父节点",
        "children": [{"id": "c0", "text": "已有", "children": []}],
    }]}
    _mock_urlopen(monkeypatch, {
        "code": 0,
        "data": {"name": "D", "definition": json.dumps(definition), "baseVersion": 1},
    }, captured)
    api.append_children("doc-1", "父节点", ["新的"])
    created = json.loads(captured[1].data.decode("utf-8"))["events"][0]["created"]
    assert created[0]["index"] == 1 and created[0]["path"] == [0, 1]


def test_append_children_creates_parent_when_missing(creds, monkeypatch):
    """找不到父节点时，末尾新建父节点，子节点各发一个 create 事件（与命中分支同构）。"""
    captured: list = []
    _mock_urlopen(monkeypatch, {
        "code": 0,
        "data": {"name": "D", "definition": json.dumps({"nodes": []}), "baseVersion": 1},
    }, captured)
    api.append_children("doc-1", "不存在的父", ["子一", "子二"])
    created = json.loads(captured[1].data.decode("utf-8"))["events"][0]["created"]
    # 父节点 + 每个子节点各一个事件；父节点不带 children 数组
    assert len(created) == 3
    assert created[0]["parentId"] is None and created[0]["path"] == [0]
    assert created[0]["node"]["text"] == "<p>不存在的父</p>"
    assert not created[0]["node"].get("children")
    parent_id = created[0]["node"]["id"]
    assert all(c["parentId"] == parent_id for c in created[1:])
    assert [c["path"] for c in created[1:]] == [[0, 0], [0, 1]]
    assert [c["node"]["text"] for c in created[1:]] == ["<p>子一</p>", "<p>子二</p>"]


def test_push_create_events_without_userid_raises(monkeypatch):
    api.save_credentials("tok", user_id="", user_name="")
    with pytest.raises(api.MubuAuthError):
        api._push_create_events("doc-1", [], 0)


# ── 删节点 ──

def test_delete_nodes_sends_id_and_node(creds, monkeypatch):
    """实测结论：`deleted` 的元素必须有 `node` 字段（哪怕只有 id），否则 code=5002。"""
    captured: list = []
    definition = {"nodes": [
        {"id": "n0", "text": "<p>keep</p>", "children": []},
        {"id": "n1", "text": "<p>target</p>", "children": []},
    ]}
    _mock_urlopen(monkeypatch, {
        "code": 0,
        "data": {"name": "D", "definition": json.dumps(definition), "baseVersion": 7},
    }, captured)
    info = api.delete_nodes("doc-1", ["n1"])
    assert info == {"deleted": 1, "missing": [], "duplicates": 0}

    body = json.loads(captured[1].data.decode("utf-8"))
    assert body["version"] == 7 and body["type"] == "CHANGE"
    events = body["events"]
    assert len(events) == 1 and events[0]["name"] == "delete"
    assert events[0]["deleted"] == [{"id": "n1", "node": {"id": "n1"}}]


def test_delete_nodes_batches_and_dedups(creds, monkeypatch):
    captured: list = []
    definition = {"nodes": [
        {"id": f"n{i}", "text": f"<p>{i}</p>", "children": []} for i in range(4)
    ]}
    _mock_urlopen(monkeypatch, {
        "code": 0,
        "data": {"name": "D", "definition": json.dumps(definition), "baseVersion": 1},
    }, captured)
    info = api.delete_nodes("doc-1", ["n1", "n2", "n1", "ghost"])
    assert info["deleted"] == 2
    assert info["missing"] == ["ghost"]
    assert info["duplicates"] == 1  # n1 传了两次
    deleted = json.loads(captured[1].data.decode("utf-8"))["events"][0]["deleted"]
    assert [d["id"] for d in deleted] == ["n1", "n2"]


def test_delete_nodes_nothing_found_makes_no_write(creds, monkeypatch):
    """全都找不到就不发写请求——否则版本号白涨一格。"""
    definition = {"nodes": [{"id": "n0", "text": "<p>keep</p>", "children": []}]}
    _mock_urlopen(monkeypatch, {
        "code": 0,
        "data": {"name": "D", "definition": json.dumps(definition), "baseVersion": 1},
    }, None)  # 不捕获 → 第二次请求会进 default 分支
    info = api.delete_nodes("doc-1", ["ghost"])
    assert info == {"deleted": 0, "missing": ["ghost"], "duplicates": 0}


def test_delete_nodes_rejects_empty(creds):
    with pytest.raises(api.MubuApiError):
        api.delete_nodes("doc-1", [])
    with pytest.raises(api.MubuApiError):
        api.delete_nodes("doc-1", ["", "  "])


def test_delete_nodes_without_userid_raises(monkeypatch):
    definition = {"nodes": [{"id": "n0", "text": "<p>x</p>", "children": []}]}
    _mock_urlopen(monkeypatch, {
        "code": 0,
        "data": {"name": "D", "definition": json.dumps(definition), "baseVersion": 1},
    }, None)
    api.save_credentials("tok", user_id="", user_name="")
    with pytest.raises(api.MubuAuthError):
        api.delete_nodes("doc-1", ["n0"])


# ── 列表 / 搜索 ──

def test_list_docs_flattens(creds, monkeypatch):
    """实测三个目录接口统一用 folders + documents，时间字段是毫秒 updateTime。"""
    _mock_urlopen(monkeypatch, {
        "code": 0,
        "data": {
            "folders": [{"id": "f1", "name": "文件夹", "updateTime": 1700000000000}],
            "documents": [{"id": "d1", "name": "文档", "updateTime": 1700000001000,
                           "folderId": "f1", "encrypted": 0}],
        },
    })
    items = api.list_docs()
    assert items[0]["type"] == "folder" and items[0]["id"] == "f1"
    assert items[1]["type"] == "doc" and items[1]["id"] == "d1"
    assert items[1]["updated_at"] == 1700000001000
    assert items[1]["folder_id"] == "f1"
    assert items[1]["encrypted"] is False


def test_list_docs_sends_folder_id(creds, monkeypatch):
    captured: list = []
    _mock_urlopen(monkeypatch, {"code": 0, "data": {}}, captured)
    api.list_docs("f9")
    assert json.loads(captured[0].data.decode("utf-8")) == {"folderId": "f9"}


def test_search_docs_uses_keywords_param(creds, monkeypatch):
    """实测参数名是 keywords（复数）；传 keyword 幕布回 code=1 system error。"""
    captured: list = []
    _mock_urlopen(monkeypatch, {
        "code": 0,
        "data": {"documents": [{"id": "d1", "name": "周报", "updateTime": 1700000000000}]},
    }, captured)
    items = api.search_docs("周报")
    assert json.loads(captured[0].data.decode("utf-8")) == {"keywords": "周报"}
    assert items[0]["id"] == "d1"
    assert items[0]["updated_at"] == 1700000000000


def test_recent_docs_sorts_by_update_time(creds, monkeypatch):
    """实测该接口不认 page/pageSize（page=1 和 2 返回相同全量），只能客户端排序截断。"""
    captured: list = []
    _mock_urlopen(monkeypatch, {"code": 0, "data": {
        "folders": [{"id": "f1", "name": "文件夹", "updateTime": 1}],
        "documents": [
            {"id": "old", "name": "旧", "updateTime": 1000},
            {"id": "new", "name": "新", "updateTime": 3000},
            {"id": "mid", "name": "中", "updateTime": 2000},
        ],
    }}, captured)
    items = api.recent_docs(limit=2)
    assert json.loads(captured[0].data.decode("utf-8")) == {}
    assert [i["id"] for i in items] == ["new", "mid"]  # 文件夹不参与、倒序、截断


def test_recent_docs_defaults_to_20(creds, monkeypatch):
    docs = [{"id": f"d{i}", "name": str(i), "updateTime": i} for i in range(30)]
    _mock_urlopen(monkeypatch, {"code": 0, "data": {"documents": docs}})
    assert len(api.recent_docs()) == 20


# ── 工具层 ──

@pytest.mark.anyio
async def test_tool_list_marks_encrypted_and_formats_time(creds, monkeypatch):
    from ethan.tools.builtin.mubu import MubuListDocsTool

    _mock_urlopen(monkeypatch, {
        "code": 0,
        "data": {"documents": [
            {"id": "d1", "name": "明文", "updateTime": 1700000000000},
            {"id": "d2", "name": "加密", "updateTime": 1700000000000, "encrypted": 1},
        ]},
    })
    out = await MubuListDocsTool().run()
    assert "id=d1" in out and "🔒" not in out.split("id=d1")[0]
    assert "加密 🔒" in out
    assert "(2023-11-15)" in out  # 毫秒时间戳转成了日期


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


@pytest.mark.anyio
async def test_tool_delete_nodes_requires_consent():
    from ethan.tools.builtin.mubu import MubuDeleteNodesTool

    assert MubuDeleteNodesTool().consent_always(doc_id="d", node_ids=["n"]) is True


@pytest.mark.anyio
async def test_tool_delete_nodes_reports_missing_and_duplicates(creds, monkeypatch):
    from ethan.tools.builtin.mubu import MubuDeleteNodesTool

    definition = {"nodes": [{"id": "n0", "text": "<p>keep</p>", "children": []}]}
    _mock_urlopen(monkeypatch, {
        "code": 0,
        "data": {"name": "D", "definition": json.dumps(definition), "baseVersion": 1},
    }, None)
    out = await MubuDeleteNodesTool().run(doc_id="doc-1", node_ids=["ghost", "ghost"])
    assert "没找到" in out and "ghost" in out
    assert "重复" in out


@pytest.mark.anyio
@pytest.mark.parametrize(
    "exc",
    [
        # 主路径：_unwrap 把业务码带在 code 上
        api.MubuApiError("幕布接口错误 code=5009：DUPLICATE_REQUEST", code=5009),
        # 兜底：只有文案、没有 code 时按关键字认
        api.MubuApiError("幕布接口错误 code=5009：DUPLICATE_REQUEST"),
    ],
)
async def test_tool_delete_nodes_explains_version_conflict(creds, monkeypatch, exc):
    """5009 DUPLICATE_REQUEST 是版本被别处改了，不该原样把报错丢给模型不明所以。"""
    from ethan.tools.builtin.mubu import MubuDeleteNodesTool

    def boom(*a, **k):
        raise exc

    monkeypatch.setattr(api, "delete_nodes", boom)
    out = await MubuDeleteNodesTool().run(doc_id="doc-1", node_ids=["n0"])
    assert out.startswith("✗")
    assert "版本冲突" in out and "再试一次" in out


def test_api_error_carries_business_code(monkeypatch):
    """_unwrap 要把幕布的 code 带进异常，别只留在文案里。"""
    with pytest.raises(api.MubuApiError) as ei:
        api._unwrap({"code": 5009, "msg": "DUPLICATE_REQUEST"}, "/x")
    assert ei.value.code == 5009

    with pytest.raises(api.MubuApiError) as ei:
        api._unwrap({"code": 7, "msg": "whatever"}, "/x")
    assert ei.value.code == 7 and "code=7" in str(ei.value)


# ── 缩进已有节点（服务端没有 move 事件，只能建副本 + 删原节点）──

def _mock_delete_script(monkeypatch, definition, *, fail_first_write=False):
    """按 URL 路由的桩：读文档 → definition；写事件 → 成功（可让第一次写撞 5009）。

    不按调用次数发 payload——indent_nodes 是先读、再 create、再读、再 delete，
    请求序列一变就会错位。capture 收集所有请求，供断言按 URL 自己挑。
    """
    captured: list = []

    def fake(req, timeout=None):
        captured.append(req)
        url = req.full_url
        if "/document/edit/get" in url:
            return _FakeResp({"code": 0, "data": {
                "name": "D", "definition": json.dumps(definition), "baseVersion": 7,
                "id": "doc-1"}})
        if "/colla/events" in url:
            writes = [r for r in captured if "/colla/events" in r.full_url]
            if fail_first_write and len(writes) == 1:
                return _FakeResp({"code": 5009, "msg": "DUPLICATE_REQUEST"})
            return _FakeResp({"code": 0, "data": {"latestVersion": 8}})
        return _FakeResp({"code": 0, "data": {}})

    monkeypatch.setattr(api.urllib.request, "urlopen", fake)
    return captured


def test_indent_nodes_creates_copy_then_deletes(creds, monkeypatch):
    definition = {"nodes": [
        {"id": "p1", "text": "<p>今天</p>", "children": [
            {"id": "m1", "text": "<p>上午</p>", "children": []},
            {"id": "x1", "text": "<p>9:00 起床</p>", "children": [
                {"id": "sub", "text": "<p>子项</p>", "children": []}]},
            {"id": "x2", "text": "<p>10:00 送英孚</p>", "children": []},
        ]},
    ]}
    captured = _mock_delete_script(monkeypatch, definition)
    info = api.indent_nodes("doc-1", ["x2", "x1"], "m1")  # 故意乱序传入
    assert info == {"moved": 2, "missing": [], "duplicates": 0}

    writes = [r for r in captured if "/colla/events" in r.full_url]
    create_body = json.loads(writes[0].data.decode("utf-8"))
    created = create_body["events"][0]["created"]
    # 按文档顺序（x1 在 x2 前）而不是调用顺序创建
    assert [c["node"]["text"] for c in created] == ["<p>9:00 起床</p>", "<p>10:00 送英孚</p>"]
    assert all(c["parentId"] == "m1" for c in created)
    assert [c["path"] for c in created] == [[0, 0, 0], [0, 0, 1]]
    assert [c["index"] for c in created] == [0, 1]
    # 文本/子节点保持，id 必须换新（同一个 id 建两遍会撞）
    assert created[0]["node"]["children"] == [
        {"id": "sub", "text": "<p>子项</p>", "children": []}]
    assert created[0]["node"]["id"] not in ("x1", "x2")

    delete_body = json.loads(writes[1].data.decode("utf-8"))
    assert delete_body["events"] == [{
        "name": "delete", "deleted": [{"id": "x1", "node": {"id": "x1"}},
                                      {"id": "x2", "node": {"id": "x2"}}]}]


def test_indent_nodes_reports_missing_and_skips_write(creds, monkeypatch):
    definition = {"nodes": [{"id": "p1", "text": "<p>父</p>", "children": []}]}
    captured = _mock_delete_script(monkeypatch, definition)
    info = api.indent_nodes("doc-1", ["ghost"], "p1")
    assert info == {"moved": 0, "missing": ["ghost"], "duplicates": 0}
    assert len(captured) == 1  # 只读了文档，没发写请求


def test_indent_nodes_rejects_missing_parent_and_self(creds, monkeypatch):
    definition = {"nodes": [{"id": "p1", "text": "<p>父</p>", "children": []}]}
    _mock_delete_script(monkeypatch, definition)
    with pytest.raises(api.MubuApiError):
        api.indent_nodes("doc-1", ["p1"], "")
    with pytest.raises(api.MubuApiError):
        api.indent_nodes("doc-1", ["p1"], "nope")
    with pytest.raises(api.MubuApiError):
        api.indent_nodes("doc-1", ["p1"], "p1")
    # 父节点混在「找不到」的 id 里也要拒：不能因为命中为空就当成功返回
    with pytest.raises(api.MubuApiError):
        api.indent_nodes("doc-1", ["ghost", "p1"], "p1")


def test_indent_nodes_dedups(creds, monkeypatch):
    definition = {"nodes": [
        {"id": "p1", "text": "<p>父</p>", "children": [
            {"id": "x1", "text": "<p>a</p>", "children": []}]},
    ]}
    _mock_delete_script(monkeypatch, definition)
    info = api.indent_nodes("doc-1", ["x1", "x1", " "], "p1")
    assert info["moved"] == 1 and info["duplicates"] == 1


def test_append_children_retries_on_version_conflict(creds, monkeypatch):
    """读和写之间文档被别处改（5009）：重读最新版本再写一次，而不是把冲突丢给模型。"""
    definition = {"nodes": [{"id": "n0", "text": "<p>父</p>", "children": []}]}
    captured = _mock_delete_script(monkeypatch, definition, fail_first_write=True)
    api.append_children("doc-1", "父", ["子"], parent_id="n0")
    write_versions = [json.loads(r.data.decode("utf-8"))["version"]
                      for r in captured if "/colla/events" in r.full_url]
    assert write_versions == [7, 7]  # 第一次带读到的版本；重读后仍是 7，再写一次


def test_is_version_conflict_matches_code_or_text():
    assert api._is_version_conflict(api.MubuApiError("x", code=5009))
    assert api._is_version_conflict(api.MubuApiError("幕布接口错误 code=5009：DUPLICATE_REQUEST"))
    assert not api._is_version_conflict(api.MubuApiError("x", code=5002))


@pytest.mark.anyio
async def test_tool_indent_nodes_requires_consent_and_formats():
    from ethan.tools.builtin.mubu import MubuIndentNodesTool

    tool = MubuIndentNodesTool()
    assert tool.consent_always(doc_id="d", node_ids=["n"], parent_id="p") is True


@pytest.mark.anyio
async def test_tool_indent_nodes_reports_missing(creds, monkeypatch):
    from ethan.tools.builtin.mubu import MubuIndentNodesTool

    monkeypatch.setattr(api, "indent_nodes", lambda *a, **k: {
        "moved": 1, "missing": ["ghost"], "duplicates": 0})
    out = await MubuIndentNodesTool().run(doc_id="d", node_ids=["x", "ghost"], parent_id="p")
    assert out.startswith("✓") and "1 个节点" in out and "ghost" in out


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


# ── 手机号脱敏 ──

def test_mask_phone_keeps_head_and_tail():
    from ethan.tools.builtin.mubu import _mask_phone

    assert _mask_phone("13812345678") == "138****5678"


@pytest.mark.parametrize("raw", ["", None, "  "])
def test_mask_phone_empty(raw):
    from ethan.tools.builtin.mubu import _mask_phone

    assert _mask_phone(raw) == "(未返回)"


@pytest.mark.parametrize("raw", ["12345", "138123456789", "+8613812345678", "138-1234-5678"])
def test_mask_phone_non_11_digits_is_fully_masked(raw):
    """非 11 位纯数字一律整串打星——按固定位置切会漏出明文。"""
    from ethan.tools.builtin.mubu import _mask_phone

    out = _mask_phone(raw)
    assert out == "*" * len(raw)
    assert not any(ch.isdigit() for ch in out)


def test_mask_phone_fullwidth_digits_are_fully_masked():
    """全角数字也是 11 位、isdigit() 也为 True，但必须整串打星。

    只判 isdigit() 会让 `１３８１２３４５６７８` 漏出前 3 后 4 的明文。
    """
    from ethan.tools.builtin.mubu import _mask_phone

    raw = "１３８１２３４５６７８"
    assert len(raw) == 11 and raw.isdigit()  # 前提：这就是会骗过 isdigit() 的输入
    out = _mask_phone(raw)
    assert out == "*" * len(raw)
    assert not any(ch.isdigit() for ch in out)


# ── 思维导图协议按「本轮实际广播的工具」生成 ──


class _FakeTool:
    def __init__(self, name):
        self.name = name


class _FakeRegistry:
    def __init__(self, names):
        self._tools = [_FakeTool(n) for n in names]

    def all(self):
        return self._tools


def test_mubu_tools_prefers_broadcast_list_over_registry():
    """fast 档只广播 4 个只读 mubu，registry 里却有 11 个——必须以广播表为准。"""
    from ethan.core.system_prompt import _mubu_tools

    registry = _FakeRegistry([
        "mubu_search_docs", "mubu_get_doc", "mubu_create_doc", "shell",
    ])
    broadcast = [_FakeTool("mubu_search_docs"), _FakeTool("shell")]
    assert _mubu_tools(registry, broadcast) == ["mubu_search_docs"]
    # 不传广播表（设置页预览等老调用方）退回 registry 全量
    assert _mubu_tools(registry) == ["mubu_create_doc", "mubu_get_doc", "mubu_search_docs"]


def test_mindmap_protocol_names_only_broadcast_tools():
    from ethan.core.system_prompt import _mindmap_protocol

    # 一个 mubu 都没广播 → 不注入
    assert _mindmap_protocol([]) == ""
    # fast 档：有读无写 → 教模型先用 find_tools 激活写工具，不点名不存在的工具
    fast = _mindmap_protocol(["mubu_search_docs", "mubu_get_doc", "mubu_read_daily_note"])
    assert "mubu_create_doc" in fast and "find_tools" in fast
    assert "写用" not in fast
    # full 档：写工具在上下文里 → 直接点名
    full = _mindmap_protocol([
        "mubu_search_docs", "mubu_create_doc", "mubu_append_children", "mubu_export",
        "mubu_daily_note", "mubu_read_daily_note",
    ])
    assert "写用" in full and "find_tools" not in full
    # 没有图片导出工具：两档都得如实说导不出，且不许拿 browser_* 去开幕布网页
    for text in (fast, full):
        assert "没有图片导出能力" in text
        assert "browser_*" in text
        assert "mubu_export_image" not in text
    # 文件导出同理：fast 档没广播 mubu_export，就只能教它 find_tools 激活，不能直接点名
    assert "能导出的只有" not in fast and "激活 `mubu_export`" in fast
    assert "能导出的只有" in full
    # 今日速记同理：fast 档只广播只读的 mubu_read_daily_note，写要靠 find_tools 激活
    assert "先调 `mubu_daily_note`" not in fast and "激活 `mubu_daily_note`" in fast
    # full 档直接点名写：mubu_daily_note 幂等，不用先读一遍探路（省一轮调用）
    assert "直接**调 `mubu_daily_note`" in full
    assert "不用先读一遍探路" in full
    assert "mubu_read_daily_note` 看当天有没有" not in full
    # 一个速记工具都没广播：只教它去激活，不点名调用
    assert "激活" in _mindmap_protocol(["mubu_search_docs"])
    assert "直接**调 `mubu_daily_note`" not in _mindmap_protocol(["mubu_search_docs"])


def test_every_mubu_tool_is_broadcast_in_full_path():
    """#577 的教训：只注册不广播 = 模型看不见，转头就用 browser_session 去开幕布网页。

    例外只有分享两个：分享链接对外可访问，而「非主人不许跑 side_effect 工具」的硬守卫
    只在飞书渠道装了，微信渠道全程没有守卫，广播出去等于群里谁都能把主人的文档公开。
    它们仍可用 find_tools 激活。
    """
    from ethan.core.config_parts.models import RoutingConfig
    from ethan.tools.builtin.mubu import MUBU_TOOLS

    not_broadcast_on_purpose = {"mubu_share", "mubu_unshare"}
    base = set(RoutingConfig().base_tools)
    missing = sorted(
        t.name for t in MUBU_TOOLS
        if t.name not in base and t.name not in not_broadcast_on_purpose
    )
    assert not missing, f"这些 mubu 工具注册了却没进 base_tools（模型看不见）：{missing}"
    assert not (not_broadcast_on_purpose & base), "分享工具不该进 base_tools（见上面注释）"


@pytest.mark.anyio
async def test_tool_whoami_masks_phone(monkeypatch):
    from ethan.tools.builtin import mubu as mubu_tools

    monkeypatch.setattr(mubu_tools.api, "whoami", lambda: {
        "name": "张三", "id": "u1", "phone": "13812345678",
    })
    out = await mubu_tools.MubuWhoamiTool().run()
    assert "138****5678" in out
    assert "13812345678" not in out


# ── 分享 ──

def test_create_share_link_uses_docid_and_builds_url(monkeypatch, creds):
    """字段名必须是 docId（传 id / documentId 幕布回 code=1 system error），URL 是 /doc/{shareId}。"""
    captured: list = []

    def fake(req, timeout=None):
        captured.append(req)
        if req.full_url.endswith("/v3/api/common/share_domain"):
            return _FakeResp({"code": 0, "data": {"domain": "share.imubu.com"}})
        return _FakeResp({"code": 0, "data": {
            "shareId": "2458MlCiVaP", "shareValidDays": 7, "shareExpireAt": 1797696000000, "shareSave": 0,
        }})

    monkeypatch.setattr(api.urllib.request, "urlopen", fake)
    info = api.create_share_link("doc-1")
    assert info["url"] == "https://share.imubu.com/doc/2458MlCiVaP"
    assert info["valid_days"] == 7
    assert info["allow_save"] is False
    link_body = json.loads(captured[0].data.decode("utf-8"))
    assert link_body == {"docId": "doc-1"}, "字段名必须是 docId"


def test_create_share_link_without_share_id_raises(monkeypatch, creds):
    _mock_urlopen(monkeypatch, {"code": 0, "data": {}})
    with pytest.raises(api.MubuApiError, match="shareId"):
        api.create_share_link("doc-1")


def test_close_share_link_posts_docid(monkeypatch, creds):
    captured: list = []
    _mock_urlopen(monkeypatch, {"code": 0, "data": {}}, captured)
    api.close_share_link("doc-1")
    assert captured[0].full_url.endswith("/v3/api/document/close_link")
    assert json.loads(captured[0].data.decode("utf-8")) == {"docId": "doc-1"}


# ── 导出 ──

_DEFINITION = {"nodes": [{"id": "n1", "text": "<p>root</p>", "children": []}], "structure": "tidyRight"}


def _mock_export(monkeypatch, *, definition=_DEFINITION, task=None, head_ok=True, error=""):
    """导出链路的桩：edit/get → export/v2 → HEAD 轮询。返回被 POST 到 export/v2 的 body。"""
    posted: dict = {}

    def fake(req, timeout=None):
        url = req if isinstance(req, str) else req.full_url
        if url.endswith("/v3/api/document/edit/get"):
            return _FakeResp({"code": 0, "data": {"name": "be better", "definition": json.dumps(definition)}})
        if url.endswith("/convert/export/v2"):
            posted.update(json.loads(req.data.decode("utf-8")))
            return _FakeResp({"code": 0, "data": task or {
                "taskId": "t-1", "path": "https://img.example/a.pdf",
                "errorPath": "https://img.example/a.error.json", "state": "accepted",
            }})
        if not isinstance(req, str) and req.get_method() == "HEAD":
            if not head_ok:
                raise api.urllib.error.URLError("not ready")
            return _FakeResp({"code": 0}, status=200)
        if url.endswith(".error.json"):
            return _FakeResp(error or {"code": ""})
        raise AssertionError(f"未预期的请求: {url}")

    monkeypatch.setattr(api.urllib.request, "urlopen", fake)
    return posted


def test_export_file_passes_definition_and_node_id(monkeypatch, creds):
    posted = _mock_export(monkeypatch)
    info = api.export_file("doc-1", "pdf", node_id="n1")
    assert info["url"] == "https://img.example/a.pdf"
    assert posted["type"] == "pdf"
    assert posted["nodeId"] == "n1"
    assert posted["title"] == "be better"
    assert posted["userId"] == "u-1"
    assert json.loads(posted["definition"]) == _DEFINITION


def test_export_file_rejects_unsupported_type_locally(monkeypatch, creds):
    """图片没有服务端接口，必须在本地就拒掉，别把 400 抛给用户。"""
    monkeypatch.setattr(api.urllib.request, "urlopen", lambda *a, **k: pytest.fail("不该发请求"))
    with pytest.raises(api.MubuApiError, match="不支持导出"):
        api.export_file("doc-1", "image")


def test_export_file_rejects_empty_document(monkeypatch, creds):
    _mock_export(monkeypatch, definition={"nodes": []})
    with pytest.raises(api.MubuApiError, match="空的"):
        api.export_file("doc-1", "pdf")


def test_export_file_surfaces_error_path(monkeypatch, creds):
    _mock_export(monkeypatch, head_ok=False, error={"code": "EXPORT_FAILED", "message": "渲染失败"})
    monkeypatch.setattr(api, "_EXPORT_TIMEOUT", 1.0)
    monkeypatch.setattr(api, "_EXPORT_POLL_INTERVAL", 0.01)
    with pytest.raises(api.MubuApiError):
        api.export_file("doc-1", "pdf")


def test_export_file_times_out(monkeypatch, creds):
    _mock_export(monkeypatch, head_ok=False)
    monkeypatch.setattr(api, "_EXPORT_TIMEOUT", 0.05)
    monkeypatch.setattr(api, "_EXPORT_POLL_INTERVAL", 0.01)
    with pytest.raises(api.MubuApiError, match="超时"):
        api.export_file("doc-1", "pdf")


def test_export_file_reuses_passed_definition(monkeypatch, creds):
    """调用方已经拉过文档（load_definition）时，export_file 不该再拉一次。"""
    posted = _mock_export(monkeypatch)
    monkeypatch.setattr(api, "load_definition", lambda doc_id: pytest.fail("不该再拉文档"))
    info = api.export_file("doc-1", "pdf", "n1", _DEFINITION, "be better")
    assert info["url"] == "https://img.example/a.pdf"
    assert posted["title"] == "be better"
    assert posted["nodeId"] == "n1"


# ── 节点查找 ──

def test_find_node_strips_html_and_searches_subtree():
    nodes = [
        {"id": "a", "text": "<p>root</p>", "children": [
            {"id": "b", "text": "<span>good to wife</span>", "children": [{"id": "c", "text": "<p>kid</p>"}]},
        ]},
        {"id": "d", "text": "<p>other</p>"},
    ]
    assert api.find_node(nodes, "good to wife")["id"] == "b"
    assert api.find_node(nodes, "kid")["id"] == "c"
    assert api.find_node(nodes, "root")["id"] == "a"
    assert api.find_node(nodes, "nope") is None
    # 首尾空白不影响匹配
    assert api.find_node(nodes, "  kid  ")["id"] == "c"


# ── 工具层 ──

@pytest.mark.anyio
async def test_tool_export_resolves_node_text(monkeypatch):
    from ethan.tools.builtin import mubu as mubu_tools

    seen: dict = {}
    definition = {"nodes": [{"id": "b", "text": "<span>good to wife</span>"}]}

    async def fake_call(fn, *args, **kwargs):
        if fn is mubu_tools.api.load_definition:
            return definition, "be better"
        if fn is mubu_tools.api.export_file:
            seen["args"] = args
            return {"url": "https://img.example/x.pdf", "file_type": "pdf", "title": "t"}
        raise AssertionError(fn)

    monkeypatch.setattr(mubu_tools, "_call", fake_call)
    out = await mubu_tools.MubuExportTool().run("doc-1", "pdf", "good to wife")
    # 文档只拉一次：definition / title 直接往下传，不再让 export_file 自己再拉一遍
    assert seen["args"] == ("doc-1", "pdf", "b", definition, "be better")
    assert "节点「good to wife」及子树" in out


@pytest.mark.anyio
async def test_tool_export_unknown_node_text(monkeypatch):
    from ethan.tools.builtin import mubu as mubu_tools

    async def fake_call(fn, *args, **kwargs):
        return {"nodes": [{"id": "b", "text": "<p>别的</p>"}]}, "t"

    monkeypatch.setattr(mubu_tools, "_call", fake_call)
    out = await mubu_tools.MubuExportTool().run("doc-1", "pdf", "不存在的节点")
    assert "没找到" in out


@pytest.mark.anyio
async def test_tool_export_node_without_id_refuses(monkeypatch):
    """节点没 id 时必须报错，不能悄悄退化成「导出整篇」。"""
    from ethan.tools.builtin import mubu as mubu_tools

    async def fake_call(fn, *args, **kwargs):
        if fn is mubu_tools.api.load_definition:
            return {"nodes": [{"text": "<p>没 id 的节点</p>"}]}, "t"
        raise AssertionError("不该走到导出")

    monkeypatch.setattr(mubu_tools, "_call", fake_call)
    out = await mubu_tools.MubuExportTool().run("doc-1", "pdf", "没 id 的节点")
    assert "没有 id" in out


@pytest.mark.anyio
async def test_tool_share_warns_about_public_link(monkeypatch):
    from ethan.tools.builtin import mubu as mubu_tools

    async def fake_call(fn, *args, **kwargs):
        return {"url": "https://share.imubu.com/doc/abc", "valid_days": 7, "allow_save": False}

    monkeypatch.setattr(mubu_tools, "_call", fake_call)
    out = await mubu_tools.MubuShareTool().run("doc-1")
    assert "都能看全文" in out
    assert "https://share.imubu.com/doc/abc" in out


def test_new_tools_are_registered_and_no_compress():
    """导出/分享返回 URL、路径、doc_id —— 模型要回填，必须 no_compress。"""
    from ethan.tools.builtin import mubu as mubu_tools

    names = {t.name for t in mubu_tools.MUBU_TOOLS}
    assert {"mubu_share", "mubu_unshare", "mubu_export"} <= names
    for tool in mubu_tools.MUBU_TOOLS:
        assert tool.no_compress is True, tool.name


def test_share_and_export_tools_are_side_effect():
    """分享/导出都会在幕布那边留下痕迹（公开链接 / 导出任务），必须标 side_effect，
    否则三方渠道非主人的守卫拦不住。"""
    from ethan.tools.builtin import mubu as mubu_tools

    for tool in (mubu_tools.MubuShareTool, mubu_tools.MubuUnshareTool,
                 mubu_tools.MubuExportTool):
        assert tool.side_effect is True, tool.name


# ── 今日速记（daily notes）──


def _mock_urlopen_seq(monkeypatch, payloads, capture: list | None = None):
    """按调用顺序依次吐不同响应（速记一次操作要连发读文档 + 写事件几次请求）。"""
    seq = list(payloads)

    def fake(req, timeout=None):
        if capture is not None:
            capture.append(req)
        return _FakeResp(seq.pop(0) if seq else {"code": 0, "data": {}})

    monkeypatch.setattr(api.urllib.request, "urlopen", fake)


def _dnode(text: str, date_ms: int, date_type: int, node_id: str = "n",
           children: list | None = None) -> dict:
    """构造一个带 dailyNoteDate 的节点（和 ensure_daily_note 写出去的形状一致）。"""
    return {
        "id": node_id,
        "text": f"<span>{text}</span>",
        "heading": 3 if date_type == api.DAILY_NOTE_TYPE_DAY else 2,
        "dailyNoteDate": date_ms,
        "dailyNoteDateType": date_type,
        "children": children or [],
    }


def _ms(year: int, month: int, day: int) -> int:
    return api._local_midnight_ms(datetime.datetime(year, month, day))


def _doc_payload(nodes: list, base_version: int = 0) -> dict:
    return {"code": 0, "data": {
        "name": "2026年", "definition": json.dumps({"nodes": nodes}),
        "baseVersion": base_version,
    }}


def test_api_get_sends_query_and_jwt(creds, monkeypatch):
    captured: list = []
    _mock_urlopen(monkeypatch, {"code": 0, "data": {"folderId": "f", "docs": []}}, captured)
    assert api.api_get("/v3/api/document/dailyNotes", {"action": 1}) == {"folderId": "f", "docs": []}
    req = captured[0]
    assert req.get_method() == "GET"
    assert req.full_url == "https://api2.mubu.com/v3/api/document/dailyNotes?action=1"
    assert {k.lower(): v for k, v in req.headers.items()}["jwt-token"] == "tok-123"


def test_list_daily_notes_is_read_only_by_default(creds, monkeypatch):
    """默认 action=1（只列）；action=0 会让幕布顺手把今天的节点建出来。"""
    captured: list = []
    _mock_urlopen(monkeypatch, {"code": 0, "data": {"folderId": "f1", "docs": [
        {"id": "d1", "name": "2026年", "updateTime": 123},
    ]}}, captured)
    info = api.list_daily_notes()
    assert info["folder_id"] == "f1"
    assert info["docs"] == [{"id": "d1", "name": "2026年", "updated_at": 123}]
    assert "action=1" in captured[0].full_url


def test_list_daily_notes_auto_create_uses_action_0(creds, monkeypatch):
    captured: list = []
    _mock_urlopen(monkeypatch, {"code": 0, "data": {}}, captured)
    api.list_daily_notes(auto_create=True)
    assert "action=0" in captured[0].full_url


def test_find_daily_doc_by_year(creds, monkeypatch):
    _mock_urlopen(monkeypatch, {"code": 0, "data": {"folderId": "f", "docs": [
        {"id": "d25", "name": "2025年"}, {"id": "d26", "name": "2026年"},
    ]}})
    assert api.find_daily_doc(2026)["id"] == "d26"
    assert api.find_daily_doc(2030) is None  # 幕布还没建那年的笔记


def test_daily_text_matches_mubu_format():
    """文案必须和幕布自己建的一模一样，否则软匹配认不出、会在同一天重复建节点。"""
    assert api.daily_month_text(datetime.datetime(2026, 12, 1)) == "12月"
    assert api.daily_date_text(datetime.datetime(2026, 12, 13)) == "12 月 13 日，周日"
    assert api.daily_date_text(datetime.datetime(2026, 12, 14)) == "12 月 14 日，周一"
    assert api.daily_date_text(datetime.datetime(2026, 12, 19)) == "12 月 19 日，周六"


def test_local_midnight_ms_ignores_time_of_day():
    """dailyNoteDate 认的是本地零点：带时分秒算出来的值幕布按日期节点找不到。"""
    assert _ms(2026, 12, 13) == api._local_midnight_ms(datetime.datetime(2026, 12, 13, 23, 59))
    assert _ms(2026, 12, 12) < _ms(2026, 12, 13)


def test_insert_index_keeps_dates_ascending():
    D = api.DAILY_NOTE_TYPE_DAY
    sib = [_dnode("a", 100, D), _dnode("b", 300, D)]
    assert api._insert_index(sib, 50) == 0
    assert api._insert_index(sib, 200) == 1
    assert api._insert_index(sib, 400) == 2
    assert api._insert_index([], 100) == 0
    # 普通节点（用户手写的）留在原位，新节点插到第一个日期节点之前
    assert api._insert_index([{"id": "x", "text": "手写"}, _dnode("b", 300, D)], 100) == 1


def test_find_daily_node_and_month_lookup():
    month = _dnode("12月", 1000, api.DAILY_NOTE_TYPE_MONTH, "m1",
                   [_dnode("12 月 13 日，周日", 2000, api.DAILY_NOTE_TYPE_DAY, "d1")])
    assert api.find_daily_node([month], 2000)["id"] == "d1"
    assert api.find_daily_node([month], 9999) is None
    assert api._find_month_node([month], 1000)["id"] == "m1"
    # 月节点只在根下找：深层同名节点会让 path 算错
    assert api._find_month_node(month["children"], 1000) is None


def test_ensure_daily_note_is_idempotent(creds, monkeypatch):
    """已存在就原样返回，一次写请求都不发。"""
    captured: list = []
    nodes = [_dnode("12月", _ms(2026, 12, 1), api.DAILY_NOTE_TYPE_MONTH, "m1",
                    [_dnode("12 月 13 日，周日", _ms(2026, 12, 13),
                            api.DAILY_NOTE_TYPE_DAY, "day1")])]
    _mock_urlopen_seq(monkeypatch, [_doc_payload(nodes, 5)], captured)
    out = api.ensure_daily_note("doc-1", datetime.date(2026, 12, 13))
    assert out == {"created": False, "date": "2026-12-13", "node_id": "day1", "version": 5}
    assert len(captured) == 1  # 只有读文档那一次


def test_ensure_daily_note_creates_month_then_day(creds, monkeypatch):
    """月节点和日节点必须分两批提交：塞同一批实测报 code=5007。"""
    captured: list = []
    _mock_urlopen_seq(monkeypatch, [
        _doc_payload([], 0),
        {"code": 0, "data": {"latestVersion": 1}},
        {"code": 0, "data": {"latestVersion": 2}},
    ], captured)
    out = api.ensure_daily_note("doc-1", datetime.date(2026, 12, 13),
                                children=["每日 checklist", "   ", "今天"])
    assert out["created"] is True and out["version"] == 2

    month_created = json.loads(captured[1].data.decode("utf-8"))["events"][0]["created"]
    assert len(month_created) == 1
    month_node = month_created[0]["node"]
    assert month_node["text"] == "<span>12月</span>"
    assert month_node["dailyNoteDateType"] == api.DAILY_NOTE_TYPE_MONTH
    assert month_node["heading"] == 2
    assert month_node["dailyNoteDate"] == _ms(2026, 12, 1)
    assert month_created[0]["path"] == [0] and month_created[0]["parentId"] is None

    day_body = json.loads(captured[2].data.decode("utf-8"))
    assert day_body["version"] == 1  # 用上一批返回的版本号
    day_created = day_body["events"][0]["created"]
    # 日节点必须挂在月节点下：直接挂根上幕布不认（isDailyDateNode 要求父节点是月节点）
    assert day_created[0]["parentId"] == month_node["id"]
    assert day_created[0]["path"] == [0, 0]
    day_node = day_created[0]["node"]
    assert day_node["text"] == "<span>12 月 13 日，周日</span>"
    assert day_node["dailyNoteDateType"] == api.DAILY_NOTE_TYPE_DAY
    assert day_node["heading"] == 3
    assert day_node["dailyNoteDate"] == _ms(2026, 12, 13)
    # 空白子节点被跳过，下标保持连续
    assert [c["node"]["text"] for c in day_created[1:]] == ["<p>每日 checklist</p>", "<p>今天</p>"]
    assert [c["path"] for c in day_created[1:]] == [[0, 0, 0], [0, 0, 1]]
    assert all(c["parentId"] == day_node["id"] for c in day_created[1:])


def test_ensure_daily_note_reuses_existing_month(creds, monkeypatch):
    """月节点已存在时只发一批，且日节点按日期升序插到已有日子之后。"""
    captured: list = []
    nodes = [_dnode("12月", _ms(2026, 12, 1), api.DAILY_NOTE_TYPE_MONTH, "m1",
                    [_dnode("12 月 5 日，周六", _ms(2026, 12, 5),
                            api.DAILY_NOTE_TYPE_DAY, "d5")])]
    _mock_urlopen_seq(monkeypatch, [
        _doc_payload(nodes, 3),
        {"code": 0, "data": {"latestVersion": 4}},
    ], captured)
    out = api.ensure_daily_note("doc-1", datetime.date(2026, 12, 13))
    assert out["created"] is True and out["version"] == 4
    assert len(captured) == 2  # 读 + 一批写
    created = json.loads(captured[1].data.decode("utf-8"))["events"][0]["created"]
    assert len(created) == 1
    assert created[0]["parentId"] == "m1"
    assert created[0]["index"] == 1 and created[0]["path"] == [0, 1]


def test_read_daily_note(creds, monkeypatch):
    nodes = [_dnode("12月", _ms(2026, 12, 1), api.DAILY_NOTE_TYPE_MONTH, "m1",
                    [_dnode("12 月 13 日，周日", _ms(2026, 12, 13),
                            api.DAILY_NOTE_TYPE_DAY, "day1",
                            [{"id": "c1", "text": "<p>今天</p>", "children": []}])])]
    _mock_urlopen(monkeypatch, _doc_payload(nodes, 1))
    info = api.read_daily_note("doc-1", datetime.date(2026, 12, 13))
    assert info["exists"] is True and info["node_id"] == "day1"
    assert "12 月 13 日，周日" in info["markdown"] and "今天" in info["markdown"]
    missing = api.read_daily_note("doc-1", datetime.date(2026, 12, 14))
    assert missing["exists"] is False and missing["markdown"] == ""


def test_daily_note_template_id(creds, monkeypatch):
    _mock_urlopen(monkeypatch, {"code": 0, "data": {
        "daily_note_template": {"template_id": "tpl-1"}}})
    assert api.daily_note_template_id() == "tpl-1"
    _mock_urlopen(monkeypatch, {"code": 0, "data": {}})
    assert api.daily_note_template_id() == ""


def test_daily_tools_registered_and_marked():
    from ethan.tools.builtin.mubu import (
        MUBU_TOOLS,
        MubuDailyNotesTool,
        MubuDailyNoteTool,
        MubuReadDailyNoteTool,
    )

    assert {"mubu_daily_notes", "mubu_read_daily_note", "mubu_daily_note"} <= {
        c.name for c in MUBU_TOOLS
    }
    assert MubuDailyNoteTool.side_effect is True  # 会往用户速记里建节点
    assert MubuDailyNotesTool.side_effect is False
    assert MubuReadDailyNoteTool.side_effect is False


def test_daily_tools_in_broadcast_lists():
    from ethan.core.config_parts.models import RoutingConfig

    routing = RoutingConfig()
    assert {"mubu_daily_notes", "mubu_read_daily_note", "mubu_daily_note"} <= set(routing.base_tools)
    assert "mubu_read_daily_note" in routing.fast_base_tools
    assert "mubu_daily_note" not in routing.fast_base_tools  # 写操作不进 fast 档


@pytest.mark.anyio
async def test_tool_daily_note_rejects_bad_date():
    from ethan.tools.builtin.mubu import MubuDailyNoteTool

    out = await MubuDailyNoteTool().run(date="2026/12/13")
    assert out.startswith("✗") and "YYYY-MM-DD" in out


@pytest.mark.anyio
async def test_tool_read_daily_note_auto_picks_year_doc(creds, monkeypatch):
    from ethan.tools.builtin.mubu import MubuReadDailyNoteTool

    captured: list = []
    nodes = [_dnode("12月", _ms(2026, 12, 1), api.DAILY_NOTE_TYPE_MONTH, "m1",
                    [_dnode("12 月 13 日，周日", _ms(2026, 12, 13),
                            api.DAILY_NOTE_TYPE_DAY, "day1")])]
    _mock_urlopen_seq(monkeypatch, [
        {"code": 0, "data": {"folderId": "f", "docs": [{"id": "d26", "name": "2026年"}]}},
        _doc_payload(nodes, 3),
    ], captured)
    out = await MubuReadDailyNoteTool().run(date="2026-12-13")
    assert "node_id=day1" in out and "12 月 13 日，周日" in out


@pytest.mark.anyio
async def test_tool_daily_note_reports_missing_year(creds, monkeypatch):
    from ethan.tools.builtin.mubu import MubuDailyNoteTool

    _mock_urlopen(monkeypatch, {"code": 0, "data": {"folderId": "f", "docs": []}})
    out = await MubuDailyNoteTool().run(date="2099-01-01")
    assert out.startswith("✗") and "2099年" in out


# ── append_children 按 id 定位（速记日节点在月节点下，按文本搜不到）──


def test_append_children_by_parent_id_nested(creds, monkeypatch):
    """日节点在月节点下面：按 id 整棵树找，path 必须带上真实层级。"""
    captured: list = []
    definition = {"nodes": [{
        "id": "m1", "text": "12月",
        "children": [{"id": "d1", "text": "12 月 13 日，周日",
                      "children": [{"id": "c0", "text": "已有", "children": []}]}],
    }]}
    _mock_urlopen(monkeypatch, {
        "code": 0,
        "data": {"name": "D", "definition": json.dumps(definition), "baseVersion": 1},
    }, captured)
    api.append_children("doc-1", "", ["新的一行"], parent_id="d1")
    created = json.loads(captured[1].data.decode("utf-8"))["events"][0]["created"]
    assert len(created) == 1
    assert created[0]["parentId"] == "d1"
    assert created[0]["index"] == 1 and created[0]["path"] == [0, 0, 1]
    assert created[0]["node"]["text"] == "<p>新的一行</p>"


def test_append_children_unknown_parent_id_raises(creds, monkeypatch):
    """id 找不到必须报错，不能退化成「在顶层新建一个父节点」——那会污染用户的速记。"""
    _mock_urlopen(monkeypatch, _doc_payload([], 1))
    with pytest.raises(api.MubuApiError, match="没有 id=nope 的节点"):
        api.append_children("doc-1", "", ["x"], parent_id="nope")


@pytest.mark.anyio
async def test_tool_append_children_requires_a_parent():
    from ethan.tools.builtin.mubu import MubuAppendChildrenTool

    out = await MubuAppendChildrenTool().run("doc-1", ["子"])
    assert out.startswith("✗") and "parent_id" in out


# ── review 反馈：重复日节点要报出来 / children 被丢弃要明说 / 缺年份提示别误导 ──


def test_read_daily_note_reports_duplicates(creds, monkeypatch):
    """同一天有两个日节点（手点过 / 残留）时只能读第一个，但必须报出来。"""
    day = _dnode("12 月 13 日，周日", _ms(2026, 12, 13), api.DAILY_NOTE_TYPE_DAY, "day1",
                 [{"id": "c1", "text": "<p>第一份</p>", "children": []}])
    dup = _dnode("12 月 13 日，周日", _ms(2026, 12, 13), api.DAILY_NOTE_TYPE_DAY, "day2",
                 [{"id": "c2", "text": "<p>第二份</p>", "children": []}])
    nodes = [_dnode("12月", _ms(2026, 12, 1), api.DAILY_NOTE_TYPE_MONTH, "m1", [day, dup])]
    _mock_urlopen(monkeypatch, _doc_payload(nodes, 1))
    info = api.read_daily_note("doc-1", datetime.date(2026, 12, 13))
    assert info["node_id"] == "day1" and info["duplicates"] == 1
    assert "第一份" in info["markdown"] and "第二份" not in info["markdown"]
    # 没有重复时必须是 0
    _mock_urlopen(monkeypatch, _doc_payload(
        [_dnode("12月", _ms(2026, 12, 1), api.DAILY_NOTE_TYPE_MONTH, "m1", [day])], 1))
    assert api.read_daily_note("doc-1", datetime.date(2026, 12, 13))["duplicates"] == 0


@pytest.mark.anyio
async def test_tool_read_daily_note_warns_on_duplicates(creds, monkeypatch):
    from ethan.tools.builtin.mubu import MubuReadDailyNoteTool

    day = _dnode("12 月 13 日，周日", _ms(2026, 12, 13), api.DAILY_NOTE_TYPE_DAY, "day1")
    dup = _dnode("12 月 13 日，周日", _ms(2026, 12, 13), api.DAILY_NOTE_TYPE_DAY, "day2")
    nodes = [_dnode("12月", _ms(2026, 12, 1), api.DAILY_NOTE_TYPE_MONTH, "m1", [day, dup])]
    _mock_urlopen(monkeypatch, _doc_payload(nodes, 1))
    out = await MubuReadDailyNoteTool().run(date="2026-12-13", doc_id="doc-1")
    assert "重复的日节点" in out


@pytest.mark.anyio
async def test_tool_daily_note_says_children_dropped(creds, monkeypatch):
    """幂等命中时 children 会被丢掉 —— 必须明说，否则模型以为模板已经写进去了。"""
    from ethan.tools.builtin.mubu import MubuDailyNoteTool

    day = _dnode("12 月 13 日，周日", _ms(2026, 12, 13), api.DAILY_NOTE_TYPE_DAY, "day1")
    nodes = [_dnode("12月", _ms(2026, 12, 1), api.DAILY_NOTE_TYPE_MONTH, "m1", [day])]
    _mock_urlopen(monkeypatch, _doc_payload(nodes, 1))
    out = await MubuDailyNoteTool().run(date="2026-12-13", doc_id="doc-1",
                                        children=["模板行"])
    assert "已存在" in out and "没有写入" in out and "mubu_append_tree" in out
    # 没传 children 就不必啰嗦
    out2 = await MubuDailyNoteTool().run(date="2026-12-13", doc_id="doc-1")
    assert "没有写入" not in out2


@pytest.mark.anyio
async def test_tool_daily_note_missing_year_points_to_list(creds, monkeypatch):
    """笔记被改名时「去点一次」没用 —— 提示得先让模型列一下。"""
    from ethan.tools.builtin.mubu import MubuDailyNoteTool

    _mock_urlopen(monkeypatch, {"code": 0, "data": {"folderId": "f", "docs": []}})
    out = await MubuDailyNoteTool().run(date="2099-01-01")
    assert "mubu_daily_notes" in out and "2099年" in out


# ── 一次性写入整棵子树（mubu_append_tree）──

def _tree_doc(monkeypatch, definition=None):
    """读文档返回固定 definition、写事件成功；返回 captured 供断言。"""
    definition = definition or {"nodes": [
        {"id": "p1", "text": "<p>今天</p>", "children": []}]}
    captured = _mock_delete_script(monkeypatch, definition)
    return captured


def _writes(captured):
    return [json.loads(r.data.decode("utf-8"))
            for r in captured if "/colla/events" in r.full_url]


def test_tree_to_nodes_nested_and_aliases():
    roots = api.tree_to_nodes([
        {"text": "上午", "children": [
            {"name": "9:00 起床"},           # name 当 text
            {"title": "10:00 送英孚", "done": True, "note": "记得带水"}],
         },
        "下午",                              # 裸字符串
    ])
    assert [r["text"] for r in roots] == ["上午", "下午"]
    assert [c["text"] for c in roots[0]["children"]] == ["9:00 起床", "10:00 送英孚"]
    assert roots[0]["children"][1]["done"] is True
    assert roots[0]["children"][1]["note"] == "记得带水"


def test_tree_to_nodes_markdown_indent():
    roots = api.tree_to_nodes("- 今天\n\t- 上午\n\t\t- 9:00 起床\n\t- 下午\n")
    assert roots[0]["text"] == "今天"
    assert roots[0]["children"][0]["text"] == "上午"
    assert roots[0]["children"][0]["children"][0]["text"] == "9:00 起床"
    assert roots[0]["children"][1]["text"] == "下午"


def test_tree_to_nodes_markdown_rejects_non_list_lines():
    with pytest.raises(api.MubuApiError):
        api.tree_to_nodes("上午\n  - 9:00 起床")


def test_tree_to_nodes_pointer_list_forward_refs():
    roots = api.tree_to_nodes([
        {"id": "b", "text": "9:00 起床", "parent": "a"},   # 先引用
        {"id": "a", "text": "上午", "parent": None},
    ])
    assert [r["text"] for r in roots] == ["上午"]
    assert roots[0]["children"][0]["text"] == "9:00 起床"


def test_tree_to_nodes_pointer_errors():
    with pytest.raises(api.MubuApiError):
        api.tree_to_nodes([{"id": "a", "parent": None}, {"id": "a", "parent": None}])
    with pytest.raises(api.MubuApiError):
        api.tree_to_nodes([{"id": "a", "text": "x", "parent": "ghost"}])
    with pytest.raises(api.MubuApiError):
        api.tree_to_nodes([{"id": "a", "text": "x", "parent": "a"}])
    with pytest.raises(api.MubuApiError):
        # 全是子节点 → 没有根（成环）
        api.tree_to_nodes([{"id": "a", "parent": "b"}, {"id": "b", "parent": "a"}])


def test_tree_to_nodes_rejects_blank_text():
    with pytest.raises(api.MubuApiError):
        api.tree_to_nodes([{"text": "  "}])


def test_append_tree_single_request_keeps_nesting(creds, monkeypatch):
    captured = _tree_doc(monkeypatch)
    info = api.append_tree("doc-1", [
        {"text": "上午", "children": [{"text": "9:00 起床"}, {"text": "10:00 送英孚"}]},
        {"text": "下午"},
    ], parent_id="p1")
    assert info["count"] == 4 and info["parent_id"] == "p1"
    writes = _writes(captured)
    assert len(writes) == 1                       # 一次请求写完整棵树
    created = writes[0]["events"][0]["created"]
    assert [c["parentId"] for c in created] == ["p1", created[0]["node"]["id"],
                                                created[0]["node"]["id"], "p1"]
    assert [c["node"]["text"] for c in created] == [
        "<p>上午</p>", "<p>9:00 起床</p>", "<p>10:00 送英孚</p>", "<p>下午</p>"]
    assert [c["index"] for c in created] == [0, 0, 1, 1]


def test_append_tree_retry_recomputes_offset_from_fresh_doc(creds, monkeypatch):
    """撞 5009 重试时要按**重读后的文档**重算父节点子节点数，不能沿用旧下标。

    场景：首次读时 p1 下 0 个子节点 → 下标从 0 起；写之前别处往 p1 下加了一条
    → 重读后是 1 个子节点，新节点下标必须从 1 起，否则会覆盖刚被加进来的那条。
    """
    doc_v7 = {"nodes": [{"id": "p1", "text": "<p>今天</p>", "children": []}]}
    doc_v8 = {"nodes": [{"id": "p1", "text": "<p>今天</p>", "children": [
        {"id": "other", "text": "<p>别处加的</p>", "children": []}]}]}
    captured: list = []
    docs = [doc_v7, doc_v8]
    writes: list = []

    def fake(req, timeout=None):
        captured.append(req)
        url = req.full_url
        if "/document/edit/get" in url:
            definition = docs[min(len(writes), 1)]   # 第一次读 v7，重试后读 v8
            return _FakeResp({"code": 0, "data": {
                "name": "D", "definition": json.dumps(definition),
                "baseVersion": 7 + len(writes), "id": "doc-1"}})
        if "/colla/events" in url:
            writes.append(json.loads(req.data.decode("utf-8")))
            if len(writes) == 1:
                return _FakeResp({"code": 5009, "msg": "DUPLICATE_REQUEST"})
            return _FakeResp({"code": 0, "data": {"latestVersion": 9}})
        return _FakeResp({"code": 0, "data": {}})

    monkeypatch.setattr(api.urllib.request, "urlopen", fake)
    info = api.append_tree("doc-1", [{"text": "上午"}], parent_id="p1")
    assert info["count"] == 1
    assert len(writes) == 2
    first = writes[0]["events"][0]["created"][0]
    retry = writes[1]["events"][0]["created"][0]
    assert first["index"] == 0          # 首次按空 children 算
    assert retry["index"] == 1          # 重试按重读后（已有 1 条）算
    assert retry["parentId"] == "p1"


def test_append_tree_parent_text_top_level_only(creds, monkeypatch):
    definition = {"nodes": [
        {"id": "p1", "text": "<p>今天</p>", "children": []},
        {"id": "p2", "text": "<p>今天</p>", "children": []}]}
    _tree_doc(monkeypatch, definition)
    with pytest.raises(api.MubuApiError, match="分不清"):
        api.append_tree("doc-1", [{"text": "x"}], parent_text="今天")


def test_append_tree_missing_parent_does_not_create(creds, monkeypatch):
    """tree 的语义是「写进已存在的节点」，找不到父节点就该报错，不在顶部新建。"""
    captured = _tree_doc(monkeypatch)
    with pytest.raises(api.MubuApiError, match="顶层"):
        api.append_tree("doc-1", [{"text": "x"}], parent_text="不存在")
    with pytest.raises(api.MubuApiError, match="tree 的顶层"):
        api.append_tree("doc-1", [{"text": "x"}], parent_id="ghost")
    assert _writes(captured) == []


def test_tree_to_nodes_two_space_indent():
    """模型写 Markdown 常用 2 空格缩进，也要认。"""
    roots = api.tree_to_nodes("- 上午\n  - 9:00 起床\n  - 10:00 送英孚")
    assert [c["text"] for c in roots[0]["children"]] == ["9:00 起床", "10:00 送英孚"]


def test_append_tree_requires_parent(creds, monkeypatch):
    _tree_doc(monkeypatch)
    with pytest.raises(api.MubuApiError, match="parent_id 或 parent_text"):
        api.append_tree("doc-1", [{"text": "x"}])


@pytest.mark.anyio
async def test_tool_append_tree_requires_consent_and_formats(creds, monkeypatch):
    from ethan.tools.builtin.mubu_tree import MubuAppendTreeTool

    tool = MubuAppendTreeTool()
    assert tool.consent_always(doc_id="d", tree=[{"text": "x"}], parent_id="p") is True
    assert "parent_id" in await tool.run(doc_id="d", tree=[{"text": "x"}])

    _tree_doc(monkeypatch)
    out = await tool.run(doc_id="d", tree=[{"text": "x"}], parent_id="p1")
    assert out.startswith("✓") and "1 个节点" in out and "一次请求" in out
