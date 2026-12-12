r"""设置页 Tab 列表一致性测试。

「加了 Tab 但页面打不开」是个反复出现的坑：Tab 定义分散在三处，漏一处就静默坏掉。

三处：
  1. `web/components/settings-view.tsx`  —— TabId 联合类型 + TAB_GROUPS（渲染入口）
  2. `web/app/(protected)/settings/[tab]/page.tsx` —— VALID_TABS（静态导出白名单）
  3. `desktop/src/App.tsx` 的 VALID_TABS —— 深链接合法性校验

第 2 处最阴：`output: "export"` 只会为 VALID_TABS 里列出的 tab 生成页面。
漏了不会编译报错，只是 /settings/<新tab> 没有产物——用户点进去 404 或被
打回默认页。实测踩到：加了「AI 内核」「语音」两个 Tab，忘了同步这一处，
用户点内核设置直接被跳回 chat。
"""
from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

WEB_VIEW = ROOT / "web/components/settings-view.tsx"
WEB_PAGE = ROOT / "web/app/(protected)/settings/[tab]/page.tsx"
DESKTOP_APP = ROOT / "desktop/src/App.tsx"


def _read(p: Path) -> str:
    assert p.exists(), f"找不到 {p}"
    return p.read_text(encoding="utf-8")


def _tabid_union() -> list[str]:
    """从 settings-view.tsx 的 `type TabId = "a" | "b" | ...` 提取全部 tab。"""
    src = _read(WEB_VIEW)
    m = re.search(r"type TabId\s*=\s*([^;]+);", src)
    assert m, "没找到 TabId 类型定义"
    return re.findall(r'"([a-z0-9-]+)"', m.group(1))


def _valid_tabs(path: Path) -> list[str]:
    src = _read(path)
    m = re.search(r"VALID_TABS\s*=\s*\[([^\]]+)\]", src)
    assert m, f"{path.name} 里没找到 VALID_TABS"
    return re.findall(r'"([a-z0-9-]+)"', m.group(1))


def test_web_static_export_covers_all_tabs():
    """静态导出白名单必须覆盖渲染层声明的全部 tab。

    这一条就是「点内核设置跳回 chat」的直接回归测试。
    """
    declared = set(_tabid_union())
    exported = set(_valid_tabs(WEB_PAGE))
    missing = sorted(declared - exported)
    assert not missing, (
        f"这些 Tab 在 settings-view.tsx 里声明了，但静态导出白名单没有——"
        f"访问 /settings/<tab> 会 404 或被打回默认页：{missing}"
    )


def test_desktop_deeplink_covers_all_tabs():
    """Desktop 的深链接白名单同样要覆盖全部 tab。"""
    declared = set(_tabid_union())
    valid = set(_valid_tabs(DESKTOP_APP))
    missing = sorted(declared - valid)
    assert not missing, (
        f"这些 Tab 在 settings-view.tsx 里声明了，但 desktop VALID_TABS 没有——"
        f"深链接会被替换成 general：{missing}"
    )


def test_kernel_and_voice_tabs_are_reachable():
    """本次新增的两个 Tab 显式断言一次（防止被上面的集合逻辑漏掉）。"""
    for tab in ("kernel", "voice"):
        assert tab in _tabid_union(), f"{tab} 不在 TabId 联合类型里"
        assert tab in _valid_tabs(WEB_PAGE), f"{tab} 不在 web 静态导出白名单里"
        assert tab in _valid_tabs(DESKTOP_APP), f"{tab} 不在 desktop 深链接白名单里"


def test_every_tab_id_has_a_render_branch():
    """每个 TabId 都要有对应的渲染分支，否则点进去是空白页。"""
    src = _read(WEB_VIEW)
    declared = set(_tabid_union())
    rendered = set(re.findall(r'activeTab\s*===\s*"([a-z0-9-]+)"', src))
    missing = sorted(declared - rendered)
    assert not missing, f"这些 Tab 没有渲染分支（点进去会空白）：{missing}"


# ── Web / Desktop 双端同步 ─────────────────────────────────────────
#
# 项目约定：任何新功能必须同时在 web 与 desktop 实现（见 CLAUDE.md）。这个坑
# 靠 review 盯不住，写成测试让它在 CI 里响。

WEB_CARD = ROOT / "web/components/settings/mcp-mubu-card.tsx"
DESKTOP_CARD = ROOT / "desktop/src/components/settings/mcp-mubu-card.tsx"
WEB_PLUGINS_TAB = ROOT / "web/components/settings/plugins-tab.tsx"
DESKTOP_PLUGINS_TAB = ROOT / "desktop/src/components/settings/plugins-tab.tsx"


def test_mubu_card_exists_on_both_ends():
    """幕布 MCP 卡片必须两端都有。"""
    assert WEB_CARD.exists(), "web 缺 components/settings/mcp-mubu-card.tsx"
    assert DESKTOP_CARD.exists(), "desktop 缺 components/settings/mcp-mubu-card.tsx"


def test_web_mubu_card_is_a_client_component():
    """Web 卡片用了 useState/useEffect，首行必须是 "use client"。

    漏了它 Next.js 会把组件当 Server Component 渲染，hook 直接报错。
    """
    first_line = _read(WEB_CARD).splitlines()[0].strip()
    assert first_line == '"use client";', f'web 卡片首行应为 "use client";，实际是 {first_line!r}'


def test_mubu_card_rendered_on_both_plugins_tabs():
    """两端插件页都要真的把卡片渲染出来（只建文件不 import 等于没做）。"""
    for path in (WEB_PLUGINS_TAB, DESKTOP_PLUGINS_TAB):
        src = _read(path)
        assert "MubuMcpCard" in src, f"{path} 里没有引用 MubuMcpCard"
        assert "<MubuMcpCard" in src, f"{path} 里没有渲染 <MubuMcpCard />"


def test_desktop_mubu_card_opens_auth_url_externally():
    """Desktop 的授权链接必须走 openUrl（系统浏览器）。

    桌面端 webview 里直接 window.open 幕布授权页会把 webview 顶走、用户无法返回，
    而且授权页通常还要先登录幕布。
    """
    src = _read(DESKTOP_CARD)
    assert "openUrl" in src, "desktop 卡片没有用 openUrl 外开授权页"
    assert "window.open" not in src, "desktop 卡片不该直接 window.open（会顶走 webview）"


def test_web_mubu_card_opens_auth_url_in_new_tab():
    """Web 端没有 openUrl，授权页用 window.open 新标签打开。"""
    src = _read(WEB_CARD)
    assert "window.open" in src, "web 卡片没有用 window.open 打开授权页"


def test_mubu_card_is_a_single_three_state_selector():
    """两张都叫「幕布」的卡片必须合成一张三选一。

    原来通用插件卡（内建接口）与专属卡（官方 MCP）并存，只有描述小字能区分，
    而两条路在 agent_factory 里互斥——用户看到两个开关却只能生效一个。
    """
    for path in (WEB_CARD, DESKTOP_CARD):
        src = _read(path)
        for value in ('"off"', '"internal"', '"mcp"'):
            assert value in src, f"{path} 缺 {value} 这个连接方式"
        assert 'type="radio"' in src, f"{path} 没做单选（两条路互斥，不能多选）"


def test_mubu_card_no_longer_uses_plugin_switch():
    """卡片不该再调 addPlugin/removePlugin——那条路绕开了互斥约束。"""
    for path in (WEB_CARD, DESKTOP_CARD):
        src = _read(path)
        assert "addPlugin" not in src and "removePlugin" not in src, (
            f"{path} 还在用通用插件开关；统一卡片应改调 /api/mubu/mode"
        )
        assert "setMubuMode" in src, f"{path} 没有调 setMubuMode"


def test_plugins_list_hides_generic_mubu_card():
    """通用插件列表不能再冒出第二张「幕布」卡片。"""
    src = _read(ROOT / "ethan/interface/routers/plugins.py")
    assert 'if name == "mubu-internal":' in src and "continue" in src, (
        "list_plugins 没有跳过 mubu-internal，插件页会同时出现两张幕布卡片"
    )
