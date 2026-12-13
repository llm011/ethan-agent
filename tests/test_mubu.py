"""幕布内建工具（内部 API）单测 —— 全程打桩，不打真实幕布接口。"""
from __future__ import annotations

import json
from pathlib import Path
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
    fast = _mindmap_protocol(["mubu_search_docs", "mubu_get_doc"])
    assert "mubu_create_doc" in fast and "find_tools" in fast
    assert "写用" not in fast
    # full 档：写工具在上下文里 → 直接点名
    full = _mindmap_protocol(["mubu_search_docs", "mubu_create_doc", "mubu_append_children"])
    assert "写用" in full and "find_tools" not in full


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


def test_export_image_requires_pdftoppm(monkeypatch, creds):
    """magick / convert 转 PDF 要 ghostscript，没 gs 必然失败 —— 没 pdftoppm 就直接报错。"""
    import shutil

    monkeypatch.setattr(shutil, "which", lambda name: None)
    monkeypatch.setattr(api, "export_file", lambda *a, **k: pytest.fail("不该先建导出任务"))
    with pytest.raises(api.MubuApiError, match="pdftoppm"):
        api.export_image("doc-1")


def test_export_image_outputs_one_png_per_page(monkeypatch, creds, tmp_path):
    """多页 PDF 必须按页各出一张 —— 加 -singlefile 会静默只剩首页。"""
    import shutil
    import subprocess

    src = tmp_path / "src.pdf"
    src.write_bytes(b"%PDF-1.4")

    monkeypatch.setattr(api, "export_file", lambda *a, **k: {"url": "u", "title": "t"})
    monkeypatch.setattr(api, "_download", lambda url, suffix="": str(src))
    monkeypatch.setattr(shutil, "which", lambda name: "/opt/homebrew/bin/pdftoppm")

    def fake_run(cmd, capture_output=False, timeout=None, check=False):
        prefix = Path(cmd[-1])
        # 故意乱序 + 两位数：验证按页号排，而不是按文件名字典序（-10 会排到 -2 前面）
        for n in (10, 1, 2):
            (prefix.parent / f"{prefix.name}-{n}.png").write_bytes(b"x")
        return subprocess.CompletedProcess(cmd, 0, b"", b"")

    monkeypatch.setattr(subprocess, "run", fake_run)
    info = api.export_image("doc-1")
    assert info["page_count"] == 3
    assert [Path(p).name for p in info["paths"]] == ["src-1.png", "src-2.png", "src-10.png"]
    assert info["path"] == info["paths"][0]
    assert not src.exists(), "源 PDF 用完要删"


def test_export_image_cleans_up_on_failure(monkeypatch, creds, tmp_path):
    """转换失败时别留一堆空临时目录。"""
    import shutil
    import subprocess

    src = tmp_path / "src.pdf"
    src.write_bytes(b"%PDF-1.4")
    made: list[Path] = []

    monkeypatch.setattr(api, "export_file", lambda *a, **k: {"url": "u", "title": "t"})
    monkeypatch.setattr(api, "_download", lambda url, suffix="": str(src))
    monkeypatch.setattr(shutil, "which", lambda name: "/opt/homebrew/bin/pdftoppm")

    def fake_run(cmd, capture_output=False, timeout=None, check=False):
        made.append(Path(cmd[-1]).parent)
        return subprocess.CompletedProcess(cmd, 1, b"", b"boom")

    monkeypatch.setattr(subprocess, "run", fake_run)
    with pytest.raises(api.MubuApiError, match="PDF 转 PNG 失败"):
        api.export_image("doc-1")
    assert made and not made[0].exists(), "失败后临时目录要清掉"
    assert not src.exists()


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
async def test_tool_export_image_lists_every_page(monkeypatch):
    from ethan.tools.builtin import mubu as mubu_tools

    async def fake_call(fn, *args, **kwargs):
        if fn is mubu_tools.api.load_definition:
            return {"nodes": []}, "t"
        if fn is mubu_tools.api.export_image:
            return {"paths": ["/tmp/a-1.png", "/tmp/a-2.png"], "path": "/tmp/a-1.png",
                    "page_count": 2, "url": "u", "title": "t"}
        raise AssertionError(fn)

    monkeypatch.setattr(mubu_tools, "_call", fake_call)
    out = await mubu_tools.MubuExportImageTool().run("doc-1")
    assert "共 2 页" in out
    assert "/tmp/a-1.png" in out and "/tmp/a-2.png" in out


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
    assert {"mubu_share", "mubu_unshare", "mubu_export", "mubu_export_image"} <= names
    for tool in mubu_tools.MUBU_TOOLS:
        assert tool.no_compress is True, tool.name


def test_share_and_export_tools_are_side_effect():
    """四个新工具都会在幕布那边留下痕迹（公开链接 / 导出任务），必须标 side_effect，
    否则三方渠道非主人的守卫拦不住。"""
    from ethan.tools.builtin import mubu as mubu_tools

    for tool in (mubu_tools.MubuShareTool, mubu_tools.MubuUnshareTool,
                 mubu_tools.MubuExportTool, mubu_tools.MubuExportImageTool):
        assert tool.side_effect is True, tool.name
