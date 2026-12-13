"""幕布脑图导出（mubu_minder）单测 —— 全程用假 CDP，不起真 Chrome。"""
from __future__ import annotations

import base64
import json
from pathlib import Path
from typing import Any

import pytest

from ethan.tools.builtin import mubu_minder as mm


# ── 主题 ──

def test_resolve_theme_defaults_to_maibo():
    assert mm.resolve_theme("") == "脉搏-C1"
    assert mm.resolve_theme("   ") == "脉搏-C1"
    assert mm.DEFAULT_THEME == "脉搏"


def test_resolve_theme_maps_known_names_and_passes_through_handles():
    assert mm.resolve_theme("脉搏") == "脉搏-C1"
    assert mm.resolve_theme("纯境") == "纯境-C1"
    # 表外的值原样透传，幕布自己会 fallback，不该在这里拦
    assert mm.resolve_theme("自定义-C9") == "自定义-C9"


# ── Chrome 发现 ──

def test_find_chrome_prefers_env_override(monkeypatch, tmp_path):
    fake = tmp_path / "chrome"
    fake.write_text("#!/bin/sh\n")
    monkeypatch.setenv("CHROME_PATH", str(fake))
    assert mm.find_chrome() == str(fake)


def test_find_chrome_rejects_missing_override(monkeypatch, tmp_path):
    monkeypatch.setenv("CHROME_PATH", str(tmp_path / "nope"))
    with pytest.raises(mm.MubuMinderError, match="CHROME_PATH"):
        mm.find_chrome()


def test_find_chrome_reports_when_nothing_installed(monkeypatch):
    monkeypatch.delenv("CHROME_PATH", raising=False)
    monkeypatch.setattr(mm, "_CHROME_CANDIDATES", ())
    monkeypatch.setattr(mm.shutil, "which", lambda name: None)
    with pytest.raises(mm.MubuMinderError, match="找不到 Chrome"):
        mm.find_chrome()


# ── PNG ──

_PNG_HEAD = (
    b"\x89PNG\r\n\x1a\n"
    + b"\x00\x00\x00\rIHDR"
    + (2807).to_bytes(4, "big")
    + (1622).to_bytes(4, "big")
)


def test_png_size_reads_ihdr(tmp_path):
    p = tmp_path / "a.png"
    p.write_bytes(_PNG_HEAD + b"rest")
    assert mm._png_size(p) == (2807, 1622)


def test_png_size_of_non_png_is_zero(tmp_path):
    p = tmp_path / "a.png"
    p.write_bytes(b"not a png at all, really")
    assert mm._png_size(p) == (0, 0)


def test_write_png_decodes_data_uri(tmp_path):
    data = "data:image/png;base64," + base64.b64encode(_PNG_HEAD).decode()
    path = mm._write_png(data, "doc-1", str(tmp_path))
    assert path.read_bytes() == _PNG_HEAD
    assert path.suffix == ".png" and "doc-1" in path.name


def test_write_png_rejects_non_image():
    with pytest.raises(mm.MubuMinderError, match="没返回图片"):
        mm._write_png("boom", "doc-1", "")


# ── CDP 客户端 ──

class _FakeWs:
    """按脚本回放 CDP 响应；事件消息（无 id）不该被当成响应。"""

    def __init__(self, replies: list[Any]):
        self.sent: list[dict] = []
        self._replies = list(replies)

    def send(self, raw: str) -> None:
        self.sent.append(json.loads(raw))

    def recv(self) -> str:
        item = self._replies.pop(0)
        if isinstance(item, str):
            return item
        return json.dumps(item)

    def close(self) -> None:
        pass


def _cdp_with(replies: list[Any]) -> tuple[mm._Cdp, _FakeWs]:
    cdp = mm._Cdp.__new__(mm._Cdp)
    ws = _FakeWs(replies)
    cdp.ws = ws
    cdp._id = 0
    return cdp, ws


def test_cmd_skips_events_and_matches_by_id():
    cdp, ws = _cdp_with([
        {"method": "Page.loadEventFired", "params": {}},  # 事件，id 不匹配
        {"id": 1, "result": {"ok": True}},
    ])
    assert cdp.cmd("Runtime.enable") == {"ok": True}
    assert ws.sent[0]["method"] == "Runtime.enable"


def test_cmd_raises_on_cdp_error():
    cdp, _ = _cdp_with([{"id": 1, "error": {"message": "no such target"}}])
    with pytest.raises(mm.MubuMinderError, match="no such target"):
        cdp.cmd("Page.navigate", url="x")


def test_evaluate_returns_value_and_wraps_js_exceptions():
    cdp, _ = _cdp_with([{"id": 1, "result": {"result": {"value": 42}}}])
    assert cdp.evaluate("40 + 2") == 42

    cdp, _ = _cdp_with([
        {"id": 1, "result": {"exceptionDetails": {"exception": {"description": "TypeError: x"}}}},
    ])
    with pytest.raises(mm.MubuMinderError, match="TypeError"):
        cdp.evaluate("boom")


def test_evaluate_passes_await_promise():
    cdp, ws = _cdp_with([{"id": 1, "result": {"result": {"value": "done"}}}])
    cdp.evaluate("(async () => 'done')()", await_promise=True)
    assert ws.sent[0]["params"]["awaitPromise"] is True


def test_wait_for_returns_first_truthy_and_times_out():
    cdp, _ = _cdp_with([
        {"id": 1, "result": {"result": {"value": ""}}},
        {"id": 2, "result": {"result": {"value": "ready"}}},
    ])
    assert cdp.wait_for("x", 5, "渲染") == "ready"

    cdp, _ = _cdp_with([{"id": i, "result": {"result": {"value": ""}}} for i in range(1, 40)])
    with pytest.raises(mm.MubuMinderError, match="等渲染超时"):
        cdp.wait_for("x", 0.2, "渲染")


# ── 导出全流程（假 CDP）──

class _FakeCdp:
    """记录每一步，回放幕布页面该有的响应。"""

    instances: list["_FakeCdp"] = []

    def __init__(self, port: int, profile: str):
        self.port = port
        self.profile = profile
        self.cmds: list[tuple[str, dict]] = []
        self.js: list[str] = []
        self.view_type = "OUTLINE"
        self.png = "data:image/png;base64," + base64.b64encode(_PNG_HEAD).decode()
        self.closed = False
        _FakeCdp.instances.append(self)

    def cmd(self, method: str, **params: Any) -> dict:
        self.cmds.append((method, params))
        return {}

    def evaluate(self, expression: str, await_promise: bool = False) -> Any:
        self.js.append(expression)
        if "readyState" in expression:
            return True
        if "location.pathname" in expression:
            return "/app/edit/home/doc-1"
        if "document.title" in expression:
            return "be better - 幕布"
        if "rspackChunkweb_app" in expression:
            return 1
        if "__reactFiber$" in expression:
            return "ok"
        if "知道了" in expression:
            return ""  # 没有引导弹窗
        if expression == mm._JS_STATE:
            return json.dumps({"viewType": self.view_type, "minder": False})
        if expression == mm._JS_MINDER_READY:
            return "ready"
        if expression == mm._JS_ORIG_COLOR:
            return json.dumps({"colorScheme": "纯境-C1"})
        if expression == mm._JS_READ_PNG:
            return self.png
        if expression == mm._JS_GENERATE % json.dumps(
            {"userName": "", "showWatermark": False, "showMask": False}, ensure_ascii=False
        ):
            return json.dumps({"code": 4, "message": "", "len": len(self.png)})
        return 1

    def wait_for(self, expression: str, timeout: float, what: str) -> Any:
        return self.evaluate(expression)

    def close(self) -> None:
        self.closed = True


@pytest.fixture
def fake_cdp(monkeypatch):
    _FakeCdp.instances = []
    monkeypatch.setattr(mm, "_Cdp", _FakeCdp)
    monkeypatch.setattr(mm.api, "get_token", lambda: "tok-123")
    monkeypatch.setattr(mm.time, "sleep", lambda s: None)
    return _FakeCdp


def test_export_switches_to_mindmap_and_restores(fake_cdp, tmp_path):
    info = mm.export_minder_image("doc-1", "脉搏", output_dir=str(tmp_path))
    cdp = fake_cdp.instances[0]

    # 登录态：两个 cookie 变体 + localStorage 预置脚本
    cookies = [p for m, p in cdp.cmds if m == "Network.setCookie"]
    assert {c["name"] for c in cookies} == {"Jwt-Token", "jwt-token"}
    assert all(c["value"] == "tok-123" and c["domain"] == ".mubu.com" for c in cookies)
    nav = [p for m, p in cdp.cmds if m == "Page.navigate"][0]
    # 不带 /home/ 的话 docId 会被幕布当成 tab
    assert nav["url"] == "https://mubu.com/app/edit/home/doc-1"

    # 切脑图 + 换主题（主题走 model，不经 Command，所以不会同步回服务端）
    assert any("setViewType('MINDMAP')" in e for e in cdp.js)
    assert any("setColorScheme(\"脉搏-C1\")" in e for e in cdp.js)

    # 恢复：主题 + viewType 都得还原
    assert mm._JS_RESTORE_THEME in cdp.js
    assert any("setViewType(\"OUTLINE\")" in e for e in cdp.js)
    assert cdp.closed is True

    assert info["theme"] == "脉搏-C1"
    assert info["width"] == 2807 and info["height"] == 1622
    assert info["restored"] is True
    assert Path(info["path"]).read_bytes() == _PNG_HEAD
    assert not Path(cdp.profile).exists(), "临时 Chrome profile 要删干净"


def test_export_keeps_mindmap_view_when_doc_is_already_a_mindmap(fake_cdp, tmp_path):
    """文档本来就是脑图时不该多此一举地 dispatch 回去。"""
    original = _FakeCdp.evaluate

    def evaluate(self, expression: str, await_promise: bool = False) -> Any:
        if expression == mm._JS_STATE:
            return json.dumps({"viewType": "MINDMAP", "minder": True})
        return original(self, expression, await_promise)

    _FakeCdp.evaluate = evaluate  # type: ignore[method-assign]
    try:
        mm.export_minder_image("doc-1", output_dir=str(tmp_path))
    finally:
        _FakeCdp.evaluate = original  # type: ignore[method-assign]

    cdp = fake_cdp.instances[0]
    assert not any("setViewType('MINDMAP')" in e for e in cdp.js)
    assert not any("setViewType(\"MINDMAP\")" in e for e in cdp.js)
    assert mm._JS_RESTORE_THEME in cdp.js


def test_export_rejects_empty_doc_id(fake_cdp):
    with pytest.raises(mm.MubuMinderError, match="doc_id"):
        mm.export_minder_image("  ")


def test_export_reports_when_mubu_refuses_to_render(fake_cdp, tmp_path):
    """文档太大时幕布不返回图片，得把 code 带出来，而不是给一个空文件。"""
    original = _FakeCdp.evaluate

    def evaluate(self, expression: str, await_promise: bool = False) -> Any:
        if expression == mm._JS_READ_PNG:
            return ""
        if "generateMinderImage" in expression:
            return json.dumps({"code": 3, "message": "TOO_LARGE", "len": 0})
        return original(self, expression, await_promise)

    _FakeCdp.evaluate = evaluate  # type: ignore[method-assign]
    try:
        with pytest.raises(mm.MubuMinderError, match="TOO_LARGE"):
            mm.export_minder_image("doc-1", output_dir=str(tmp_path))
    finally:
        _FakeCdp.evaluate = original  # type: ignore[method-assign]
    assert fake_cdp.instances[0].closed is True, "失败也要关掉 Chrome"


def test_restore_keeps_going_when_theme_restore_throws(fake_cdp, tmp_path):
    """主题恢复失败（比如 minder 还没起来）不能挡住视图还原 —— 视图是会同步到服务端的。"""
    original = _FakeCdp.evaluate

    def evaluate(self, expression: str, await_promise: bool = False) -> Any:
        if expression == mm._JS_RESTORE_THEME:
            raise mm.MubuMinderError("页面脚本执行失败：window.__minder is not defined")
        return original(self, expression, await_promise)

    _FakeCdp.evaluate = evaluate  # type: ignore[method-assign]
    try:
        info = mm.export_minder_image("doc-1", output_dir=str(tmp_path))
    finally:
        _FakeCdp.evaluate = original  # type: ignore[method-assign]

    cdp = fake_cdp.instances[0]
    assert any("setViewType(\"OUTLINE\")" in e for e in cdp.js), "视图还是得还原回去"
    assert info["restored"] is True


def test_export_refuses_when_view_type_is_unknown(fake_cdp, tmp_path):
    """读不到 viewType 就不猜、也不动文档 —— 猜错会把人家的文档改成另一种视图。"""
    original = _FakeCdp.evaluate

    def evaluate(self, expression: str, await_promise: bool = False) -> Any:
        if expression == mm._JS_STATE:
            return json.dumps({"viewType": "", "minder": False})
        return original(self, expression, await_promise)

    _FakeCdp.evaluate = evaluate  # type: ignore[method-assign]
    saved_timeout = mm._STATE_TIMEOUT
    mm._STATE_TIMEOUT = 0.2  # 别真等 15s
    try:
        with pytest.raises(mm.MubuMinderError, match="视图类型"):
            mm.export_minder_image("doc-1", output_dir=str(tmp_path))
    finally:
        mm._STATE_TIMEOUT = saved_timeout
        _FakeCdp.evaluate = original  # type: ignore[method-assign]

    cdp = fake_cdp.instances[0]
    assert not any("setViewType" in e for e in cdp.js), "没读到视图类型就不该动它"
    assert cdp.closed is True


def test_export_stops_when_login_expired(fake_cdp, tmp_path):
    original = _FakeCdp.evaluate

    def evaluate(self, expression: str, await_promise: bool = False) -> Any:
        if "location.pathname" in expression:
            return "/login"
        return original(self, expression, await_promise)

    _FakeCdp.evaluate = evaluate  # type: ignore[method-assign]
    try:
        with pytest.raises(mm.MubuMinderError, match="登录态"):
            mm.export_minder_image("doc-1", output_dir=str(tmp_path))
    finally:
        _FakeCdp.evaluate = original  # type: ignore[method-assign]
