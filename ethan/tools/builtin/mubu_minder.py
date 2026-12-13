"""幕布思维导图（脑图）图片导出 —— 无头 Chrome + CDP 驱动真实的幕布编辑器。

幕布**没有**服务端的「导图图片」接口：导图是前端 minder 组件在浏览器里渲染的
（bundle 里 `generateMinderImage` / `generateMinderSvg` / `generateMinderPngFromSvg`）。
所以这里不是「自己画一张组织图」，而是打开真实的幕布网页编辑器、走它自己的渲染管线出图 ——
跟你手动点「导出图片」拿到的是同一张图，主题配色也是幕布自己的主题。

链路（全部在网页版 bundle 上实证过）：

1. 起 headless Chrome，注入登录态（cookie ``Jwt-Token`` / ``jwt-token`` + localStorage ``jwtToken``）
2. 打开 ``https://mubu.com/app/edit/home/{doc_id}``（必须带 ``/home/``，否则 docId 会被当成 tab）
3. 从 React fiber 里捞 redux store，``dispatch(setViewType('MINDMAP'))`` 切到思维导图
4. 拿 ``store.getState().doc.minder``，**直接改 model** 换主题（``model.setColorScheme``）——
   刻意不走 ``minder.getService('Command').execute('setColorScheme', ...)``：Command 那条路会
   产生协同 action 并把主题同步回幕布服务端，等于改了你的文档；直接改 model 只影响本次渲染。
5. 调 bundle 里的 ``generateMinderImage`` 拿 PNG data URI
6. finally：恢复原 colorScheme + dispatch 回原 viewType 等同步落地，关 Chrome、删临时 profile

viewType 必须走 redux dispatch（会同步到服务端），所以第 6 步的恢复是硬要求；
临时 profile 用完即删，不会碰你本机正在跑的幕布桌面端登录态。
"""
from __future__ import annotations

import base64
import json
import logging
import os
import shutil
import socket
import subprocess
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

import websocket  # websocket-client

from ethan.tools.builtin import mubu_api as api

logger = logging.getLogger(__name__)


class MubuMinderError(Exception):
    """脑图导出失败（环境缺 Chrome、页面没起来、文档太大……）。"""


# ── Chrome 发现 ──

_CHROME_CANDIDATES = (
    "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
    "/Applications/Google Chrome Canary.app/Contents/MacOS/Google Chrome Canary",
    "/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge",
    "/Applications/Chromium.app/Contents/MacOS/Chromium",
    "/Applications/Brave Browser.app/Contents/MacOS/Brave Browser",
    r"C:\Program Files\Google\Chrome\Application\chrome.exe",
    r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
    "/usr/bin/google-chrome",
    "/usr/bin/chromium",
    "/usr/bin/chromium-browser",
)


def find_chrome() -> str:
    """找可用的 Chrome/Chromium。``CHROME_PATH`` 环境变量优先（可指向任意 Chromium 内核浏览器）。"""
    override = (os.environ.get("CHROME_PATH") or "").strip()
    if override:
        if Path(override).exists():
            return override
        raise MubuMinderError(f"CHROME_PATH 指向的浏览器不存在：{override}")
    for path in _CHROME_CANDIDATES:
        if Path(path).exists():
            return path
    for name in ("google-chrome", "chromium", "chromium-browser", "chrome"):
        found = shutil.which(name)
        if found:
            return found
    raise MubuMinderError(
        "本机找不到 Chrome/Chromium，没法用幕布自己的渲染管线导出脑图。"
        "装一个 Chrome，或用环境变量 CHROME_PATH 指定浏览器可执行文件路径。"
    )


# ── 主题 ──

# 幕布主题表里的 handleKey（网页版 bundle 模块 14200）。传中文名时按这张表换 handleKey；
# 表外的值原样透传，幕布自己会 fallback 到默认配色，不会报错。
DEFAULT_THEME = "脉搏"
_THEME_HANDLE_KEYS = {
    "脉搏": "脉搏-C1",
    "纯境": "纯境-C1",
}


def resolve_theme(theme: str = "") -> str:
    """中文主题名 → 幕布 handleKey。空值回落到默认的「脉搏」。"""
    name = (theme or "").strip() or DEFAULT_THEME
    return _THEME_HANDLE_KEYS.get(name, name)


# ── CDP ──

_PAGE_LOAD_TIMEOUT = 60.0
_MINDER_READY_TIMEOUT = 30.0
_STATE_TIMEOUT = 15.0
# 恢复 viewType 后要留时间让协同同步落地，否则服务端还停在我们切过的 MINDMAP 上。
_RESTORE_SETTLE = 8.0
_WS_TIMEOUT = 180


class _Cdp:
    """一个极简的同步 CDP 客户端（只做本模块需要的 evaluate / navigate / cookie）。"""

    def __init__(self, port: int, profile: str) -> None:
        self.port = port
        self.profile = profile
        self.proc = subprocess.Popen(
            [
                find_chrome(),
                "--headless=new",
                f"--remote-debugging-port={port}",
                f"--user-data-dir={profile}",
                "--no-first-run",
                "--no-default-browser-check",
                "--disable-gpu",
                "--window-size=1600,1000",
                "about:blank",
            ],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        self.ws: Any = None
        self._id = 0
        try:
            self._attach()
        except Exception:
            self.close()
            raise

    def _http(self, path: str) -> Any:
        with urllib.request.urlopen(f"http://127.0.0.1:{self.port}{path}", timeout=10) as resp:
            return json.loads(resp.read())

    def _attach(self) -> None:
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:
            try:
                self._http("/json/version")
                break
            except (urllib.error.URLError, OSError, json.JSONDecodeError):
                time.sleep(0.3)
        else:
            raise MubuMinderError("Chrome 起来了但调试端口连不上（30s），换 CHROME_PATH 试试。")
        pages = [t for t in self._http("/json/list") if t.get("type") == "page"]
        if not pages:
            raise MubuMinderError("Chrome 没有可用的页面 target。")
        self.ws = websocket.create_connection(pages[0]["webSocketDebuggerUrl"], timeout=_WS_TIMEOUT)
        for method in ("Page.enable", "Network.enable", "Runtime.enable"):
            self.cmd(method)

    def cmd(self, method: str, **params: Any) -> dict[str, Any]:
        """发一条 CDP 命令并等它的响应（事件消息直接丢弃）。"""
        if self.ws is None:
            raise MubuMinderError("CDP 连接已关闭。")
        self._id += 1
        mid = self._id
        self.ws.send(json.dumps({"id": mid, "method": method, "params": params}))
        while True:
            msg = json.loads(self.ws.recv())
            if msg.get("id") != mid:
                continue
            if msg.get("error"):
                raise MubuMinderError(f"CDP {method} 失败：{msg['error'].get('message', msg['error'])}")
            return msg.get("result", {})

    def evaluate(self, expression: str, await_promise: bool = False) -> Any:
        """执行 JS 并取返回值；JS 抛异常时抛 MubuMinderError（带前 300 字异常文本）。"""
        raw = self.cmd(
            "Runtime.evaluate",
            expression=expression,
            returnByValue=True,
            awaitPromise=await_promise,
        )
        if "exceptionDetails" in raw:
            detail = raw["exceptionDetails"]
            text = json.dumps(detail.get("exception") or detail, ensure_ascii=False)[:300]
            raise MubuMinderError(f"页面脚本执行失败：{text}")
        return raw.get("result", {}).get("value")

    def wait_for(self, expression: str, timeout: float, what: str) -> Any:
        """轮询直到表达式返回真值；超时抛错。"""
        deadline = time.monotonic() + timeout
        last: Any = None
        while time.monotonic() < deadline:
            try:
                last = self.evaluate(expression)
            except MubuMinderError:
                last = None
            if last not in (None, "", False, 0):
                return last
            time.sleep(0.5)
        raise MubuMinderError(f"等{what}超时（{timeout:.0f}s），最后状态：{last!r}")

    def close(self) -> None:
        if self.ws is not None:
            try:
                self.ws.close()
            except Exception:  # noqa: BLE001 - 关不上也不该盖掉真正的错误
                pass
            self.ws = None
        if self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                self.proc.kill()
                self.proc.wait(timeout=10)


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


# ── 页面脚本（全部实证可用）──

# rspack 的 chunk 数组：push 一个空 chunk 就能拿到 require 函数（__req.m 是模块工厂表）。
_JS_REQUIRE = """
window.__req = null;
(window.rspackChunkweb_app = window.rspackChunkweb_app || []).push(
  [[Math.random()], {}, r => { window.__req = r; }]
);
1
"""

# redux store 挂在 react-redux Provider 的 props.store 上 —— 只查 memoizedProps.value 是找不到的。
_JS_FIND_STORE = """
(() => {
  const els = [...document.querySelectorAll('*')].slice(0, 3000);
  for (const el of els) {
    const fk = Object.keys(el).find(k => k.startsWith('__reactFiber$'));
    if (!fk) continue;
    let f = el[fk], up = 0;
    while (f && up < 80) {
      const p = f.memoizedProps;
      if (p) {
        for (const key of ['store', 'value']) {
          const v = p[key];
          if (v && typeof v === 'object' && typeof v.dispatch === 'function' && typeof v.getState === 'function') {
            window.__store = v;
            return 'ok';
          }
          if (v && typeof v === 'object' && v.store && typeof v.store.dispatch === 'function') {
            window.__store = v.store;
            return 'ok';
          }
        }
      }
      f = f.return; up++;
    }
  }
  return '';
})()
"""

_JS_STATE = """
(() => {
  const doc = window.__store.getState().doc || {};
  return JSON.stringify({viewType: doc.viewType || '', minder: !!(doc.minder && doc.minder.getCentralBranchView)});
})()
"""

_JS_MINDER_READY = """
(() => {
  const m = window.__store.getState().doc.minder;
  if (m && typeof m.getCentralBranchView === 'function') { window.__minder = m; return 'ready'; }
  return '';
})()
"""

_JS_ORIG_COLOR = """
(() => {
  const model = window.__minder.getModel();
  window.__origCs = model.colorScheme || '';
  return JSON.stringify({colorScheme: window.__origCs});
})()
"""

_JS_SET_THEME = """
(() => {
  // 直接改 model，不经 Command —— 不产生协同 action，主题不会同步回幕布服务端。
  window.__minder.getModel().setColorScheme(%s);
  return window.__minder.getModel().colorScheme || '';
})()
"""

_JS_GENERATE = """
(async () => {
  const { generateMinderImage } = window.__req('70659');
  const res = await generateMinderImage(window.__minder, %s);
  window.__png = (res && res.result) || '';
  return JSON.stringify({code: res && res.code, message: (res && (res.message || res.msg)) || '', len: window.__png.length});
})()
"""

_JS_READ_PNG = "window.__png || ''"

_JS_RESTORE_THEME = "window.__minder.getModel().setColorScheme(window.__origCs || ''); 1"

_JS_RESTORE_VIEW = "window.__store.dispatch(window.__req('98685').A.setViewType(%s)); 1"

_JS_CLICK_TEXT = """
(() => {
  const want = %s;
  const vis = e => {
    const r = e.getBoundingClientRect();
    const cs = getComputedStyle(e);
    return r.width > 0 && r.height > 0 && cs.visibility !== 'hidden' && cs.display !== 'none' && cs.opacity !== '0';
  };
  const els = [...document.querySelectorAll('div,span,h4,button,a,li,p')].filter(
    e => (e.textContent || '').trim() === want && vis(e)
  );
  const el = els[0];
  if (!el) return '';
  const r = el.getBoundingClientRect();
  return JSON.stringify({x: r.x + r.width / 2, y: r.y + r.height / 2});
})()
"""


def _dismiss_guides(cdp: _Cdp) -> None:
    """关掉「全新格式刷」之类的新手引导弹窗（点文本「知道了」），最多 3 次。"""
    for _ in range(3):
        raw = cdp.evaluate(_JS_CLICK_TEXT % json.dumps("知道了", ensure_ascii=False))
        if not raw:
            return
        try:
            pos = json.loads(raw)
        except json.JSONDecodeError:
            return
        for kind in ("mousePressed", "mouseReleased"):
            cdp.cmd("Input.dispatchMouseEvent", type=kind, x=pos["x"], y=pos["y"], button="left", clickCount=1)
        time.sleep(0.8)


def _inject_login(cdp: _Cdp, token: str) -> None:
    for name in ("Jwt-Token", "jwt-token"):
        cdp.cmd("Network.setCookie", name=name, value=token, domain=".mubu.com", path="/", secure=True)
    cdp.cmd(
        "Page.addScriptToEvaluateOnNewDocument",
        source=f"try{{localStorage.setItem('jwtToken',{json.dumps(token)})}}catch(e){{}}",
    )


def _read_state(cdp: _Cdp) -> dict[str, Any]:
    """读 ``doc.viewType``；读不到就再等等，**不猜**它是 OUTLINE 还是 MINDMAP。

    猜错了恢复时会把文档写成另一种视图，而 viewType 是会同步到幕布服务端的。
    """
    deadline = time.monotonic() + _STATE_TIMEOUT
    while time.monotonic() < deadline:
        try:
            state = json.loads(str(cdp.evaluate(_JS_STATE) or "{}"))
        except (json.JSONDecodeError, MubuMinderError):
            state = {}
        if state.get("viewType"):
            return state
        time.sleep(0.5)
    raise MubuMinderError(
        "读不到文档的视图类型（页面可能还没加载完），为免把文档改成别的视图，这次先不导出了。"
    )


def _write_png(data_uri: str, doc_id: str, output_dir: str = "") -> Path:
    if not data_uri.startswith("data:image"):
        raise MubuMinderError("幕布没返回图片数据。")
    raw = base64.b64decode(data_uri.split(",", 1)[1])
    out_dir = Path(output_dir).expanduser() if output_dir else Path(tempfile.mkdtemp(prefix="mubu-minder-"))
    out_dir.mkdir(parents=True, exist_ok=True)
    path = out_dir / f"mubu-minder-{doc_id}-{int(time.time())}.png"
    path.write_bytes(raw)
    return path


def export_minder_image(
    doc_id: str,
    theme: str = DEFAULT_THEME,
    watermark: bool = False,
    output_dir: str = "",
) -> dict[str, Any]:
    """把幕布文档导出成**思维导图** PNG，返回 ``{"path", "theme", "title", "width", "height"}``。

    用的是幕布自己的 minder 渲染管线（网页版 bundle 的 ``generateMinderImage``），
    不是本机另画的图。theme 传中文名（默认「脉搏」）或幕布主题 handleKey。

    会在幕布服务端留下一条 viewType 变更（切脑图 → 导出后恢复），主题**不会**被改动。
    """
    doc_id = (doc_id or "").strip()
    if not doc_id:
        raise MubuMinderError("doc_id 不能为空。")
    handle_key = resolve_theme(theme)
    token = api.get_token()
    title = ""
    orig_view_type = ""
    restored = False

    profile = tempfile.mkdtemp(prefix="mubu-chrome-")
    cdp: _Cdp | None = None
    try:
        cdp = _Cdp(_free_port(), profile)
        _inject_login(cdp, token)
        cdp.cmd("Page.navigate", url=f"https://mubu.com/app/edit/home/{doc_id}")
        cdp.wait_for("document.readyState === 'complete'", _PAGE_LOAD_TIMEOUT, "文档页面加载")
        # token 失效时幕布会跳登录页；这时候继续跑只会拿到一个空壳页面。
        if "/login" in str(cdp.evaluate("location.pathname") or ""):
            raise MubuMinderError("幕布登录态已失效，先重新登录（mubu_whoami 会提示）。")

        cdp.evaluate(_JS_REQUIRE)
        cdp.wait_for(_JS_FIND_STORE, _PAGE_LOAD_TIMEOUT, "编辑器初始化")
        _dismiss_guides(cdp)

        state = _read_state(cdp)
        orig_view_type = str(state.get("viewType") or "")
        title = str(cdp.evaluate("document.title || ''") or "")

        if orig_view_type != "MINDMAP":
            cdp.evaluate(
                "window.__store.dispatch(window.__req('98685').A.setViewType('MINDMAP')); 1"
            )
        cdp.wait_for(_JS_MINDER_READY, _MINDER_READY_TIMEOUT, "思维导图渲染")
        cdp.evaluate(_JS_ORIG_COLOR)
        cdp.evaluate(_JS_SET_THEME % json.dumps(handle_key, ensure_ascii=False))
        time.sleep(2.0)  # 主题要重渲染一次，直接出图会拿到旧配色

        options = json.dumps(
            {"userName": "", "showWatermark": bool(watermark), "showMask": False},
            ensure_ascii=False,
        )
        meta = json.loads(str(cdp.evaluate(_JS_GENERATE % options, await_promise=True) or "{}"))
        data_uri = str(cdp.evaluate(_JS_READ_PNG) or "")
        if not data_uri.startswith("data:image"):
            raise MubuMinderError(
                f"幕布没导出图片（code={meta.get('code')} {meta.get('message')}）。"
                "文档太大时幕布会拒绝出图，可以先只导出部分内容。"
            )
        path = _write_png(data_uri, doc_id, output_dir)
    finally:
        if cdp is not None:
            restored = _restore(cdp, orig_view_type)
            cdp.close()
        shutil.rmtree(profile, ignore_errors=True)

    size = _png_size(path)
    return {
        "path": str(path),
        "theme": handle_key,
        "title": title,
        "width": size[0],
        "height": size[1],
        "restored": restored,
    }


def _restore(cdp: _Cdp, orig_view_type: str) -> bool:
    """把主题和视图类型还原。主题是本地改动，失败无所谓；viewType 会同步到服务端，必须还原。

    两段各 try 各的：主题那句在 ``window.__minder`` 还没赋值时会抛（比如等脑图渲染超时），
    这时候视图还原绝不能被它挡住 —— 恰恰是那种情况我们已经 dispatch 过 MINDMAP 了。
    """
    try:
        cdp.evaluate(_JS_RESTORE_THEME)
    except Exception as e:  # noqa: BLE001 - 主题只影响本次渲染，页关掉就没了
        logger.warning("幕布脑图导出后恢复主题失败（不影响文档）：%s", e)
    if not orig_view_type or orig_view_type == "MINDMAP":
        return True  # 没动过视图，不用还原
    try:
        cdp.evaluate(_JS_RESTORE_VIEW % json.dumps(orig_view_type))
        time.sleep(_RESTORE_SETTLE)
        return True
    except Exception as e:  # noqa: BLE001 - 恢复失败要报出来，但不能盖掉已经导出的图
        logger.warning("幕布脑图导出后恢复视图失败：%s", e)
        return False


def _png_size(path: Path) -> tuple[int, int]:
    """从 PNG IHDR 读尺寸（不引入 Pillow）。"""
    try:
        head = path.read_bytes()[:24]
        if len(head) >= 24 and head[:8] == b"\x89PNG\r\n\x1a\n":
            return int.from_bytes(head[16:20], "big"), int.from_bytes(head[20:24], "big")
    except OSError:
        pass
    return 0, 0
