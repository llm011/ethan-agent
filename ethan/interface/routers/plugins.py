"""plugins 路由：插件列表/启用/禁用 + 服务重启。"""
from __future__ import annotations

import asyncio
import inspect
import os

from fastapi import APIRouter, Depends
from pydantic import BaseModel

from ethan.core import install_status
from ethan.core.config import get_config, reload_config, save_config

from .deps import verify_token

router = APIRouter()


def _reset_mcp_manager() -> None:
    """断开缓存的 MCP 连接，让插件开关对之后新建的 agent 立即生效。"""
    try:
        from ethan.tools.mcp_client import get_mcp_manager

        get_mcp_manager().disconnect_all()
    except Exception:  # noqa: BLE001 — 复位失败不该让开关本身报错
        pass
    # ToolRegistry 也是按 (toolset, channel, mode) 缓存的：只断 MCP 不清它，
    # 下一条消息仍会拿到旧的 registry（工具表里还挂着已停用的 mubu_*）。
    try:
        from ethan.core.agent_factory import invalidate_tool_cache

        invalidate_tool_cache()
    except Exception:  # noqa: BLE001
        pass


def _invalidate_tool_cache() -> None:
    """清 ToolRegistry 缓存：条件注册的工具（如 github_*）下一条消息生效。"""
    try:
        from ethan.core.agent_factory import invalidate_tool_cache

        invalidate_tool_cache()
    except Exception:  # noqa: BLE001 — 复位失败不该让开关本身报错
        pass


# ── 幕布 MCP ──────────────────────────────────────────────────────
# 不走通用 PLUGIN_REGISTRY：_PluginDef 的 config_path 是点分路径，tools.mcp 只
# 解析到 MCPConfig（没有 enabled 字段），_apply_plugin_config 靠 hasattr 静默
# 跳过，开了等于没开。mubu 的开关语义是「往 tools.mcp.servers 增删一条 server」，
# 所以在 add_plugin / remove_plugin 里特判（与 tavily/searxng 同风格），
# 真正逻辑在 mcp_oauth.set_enabled。


# ── 类型定义 ──────────────────────────────────────────────────────


class PluginFieldOut(BaseModel):
    key: str
    label: str
    secret: bool = False
    default: str = ""
    hint: str = ""
    boolean: bool = False


class PluginOut(BaseModel):
    name: str
    label: str
    description: str
    category: str  # "config" | "preset" | "builtin"
    status: str  # "enabled" | "disabled" | "not_installed" | "always"
    fields: list[PluginFieldOut] = []
    config_path: str = ""
    current_values: dict[str, str] = {}
    # 启用时将要发生什么（安装的 pip 包 / CLI / 技能等），供前端在等待期间展示
    install_hint: str = ""


class AddPluginRequest(BaseModel):
    values: dict[str, str] = {}


class PluginActionResponse(BaseModel):
    ok: bool
    message: str
    restart_required: bool = False
    # 装了但还差外部依赖时非空：前端应显著提示，而不是显示「已启用」
    warning: str = ""


class RestartResponse(BaseModel):
    ok: bool
    message: str


# ── 端点 ──────────────────────────────────────────────────────────


def _install_hint_text(preset: dict) -> str:
    """给前端的「启用时会做什么」一句话，让长安装不是黑屏等待。"""
    itype = preset.get("install_type", "")
    pkgs = preset.get("pip_packages") or []
    if itype == "optional_dep":
        if pkgs:
            return f"将安装 Python 依赖：{'、'.join(pkgs)}（可能需要几分钟）"
        return "将安装可选依赖"
    if itype == "lark_channel":
        return "将安装飞书渠道依赖（lark-oapi、lark-cli）"
    if itype == "cli_tool":
        src = preset.get("install_source", "")
        return f"将配置 CLI 工具：{src}" if src else "将配置 CLI 工具"
    if itype in ("skill", "builtin_skill"):
        return "将安装技能文件与依赖"
    return ""


@router.get("/plugins/install-status/{name}", dependencies=[Depends(verify_token)])
async def get_plugin_install_status(name: str):
    """读取某个插件的安装进度日志（进程内环形缓冲，不落盘）。"""
    return install_status.snapshot(name)


@router.get("/plugins", dependencies=[Depends(verify_token)])
async def list_plugins():
    """列出所有可用插件及状态。"""
    from ethan.interface.commands.plugin import PLUGIN_REGISTRY, _is_enabled, _resolve_config_obj
    from ethan.interface.commands.setup import PRESET_PLUGINS, _check_plugin_installed

    config = get_config()
    plugins: list[dict] = []

    for name, plugin in PLUGIN_REGISTRY.items():
        # 幕布不走通用卡片：它和「官方 MCP」是互斥的两条路，插件页只渲染一张
        # 「启用开关 + 左右二选一方式」的统一卡片（见 routers/mubu.py），在这里再列
        # 一张只会让用户面对两个都叫「幕布」的开关。开关本身仍可用
        # /plugins/mubu-internal 调。
        if name == "mubu-internal":
            continue
        enabled = _is_enabled(config, plugin)
        fields = [
            PluginFieldOut(
                key=f.key,
                label=f.label,
                secret=f.secret,
                default=f.default or "",
                hint=f.hint or "",
                boolean=f.boolean,
            )
            for f in plugin.fields
        ]
        current_values: dict[str, str] = {}
        obj = _resolve_config_obj(config, plugin.config_path)
        if obj:
            for f in plugin.fields:
                val = getattr(obj, f.key, "")
                if f.secret:
                    current_values[f.key] = "••••••" if val else ""
                else:
                    current_values[f.key] = str(val) if val else ""

        plugins.append(
            PluginOut(
                name=name,
                label=getattr(plugin, "label", "") or plugin.name,
                description=plugin.description,
                category="config",
                status="enabled" if enabled else "disabled",
                fields=fields,
                config_path=plugin.config_path,
                current_values=current_values,
            ).model_dump()
        )

    for p in PRESET_PLUGINS:
        if p["name"] in PLUGIN_REGISTRY:
            continue
        if p.get("install_type") == "plugin":
            continue
        installed = _check_plugin_installed(p)
        status = "enabled" if installed else "not_installed"
        # 飞书渠道：依赖装好但被显式停用（lark.enabled=false）时显示「已停用」
        if installed and p.get("install_type") == "lark_channel" and config.lark.enabled is False:
            status = "disabled"
        hint = _install_hint_text(p)
        if installed and p.get("install_type") == "lark_channel":
            hint = "将重新连接飞书渠道（保留本机依赖与凭证）"
        plugins.append(
            PluginOut(
                name=p["name"],
                label=p.get("label", p["name"]),
                description=p.get("description", ""),
                category="preset",
                status=status,
                install_hint=hint,
            ).model_dump()
        )

    plugins.append(
        PluginOut(
            name="duckduckgo",
            label="DuckDuckGo",
            description="DuckDuckGo 搜索（内置，零配置兜底）",
            category="builtin",
            status="always",
        ).model_dump()
    )

    # 幕布（内建接口 / 官方 MCP）不进这个列表：两条路互斥，插件页只有一张
    # 统一卡片（routers/mubu.py + components/settings/mcp-mubu-card.tsx）。

    return {"plugins": _sorted_for_display(plugins)}


# 插件页展示顺序：常用的排前面。前端另有一张「幕布」卡片插在 flomo 之后
# （见 web/desktop 的 plugins-tab.tsx，MUBU_ANCHOR）。
# 名单外的插件保持它们原来的相对顺序，排在这些后面。
_DISPLAY_ORDER = (
    "computer-use",               # 桌面自动化
    "obsidian-cli",               # Obsidian CLI 增强
    "flomo",
    # 「幕布」卡片由前端插在这里
    "github",
    "dida",                       # 滴答清单
    "task-and-schedule-manager",  # 任务与日程
    "searxng",
    "tavily",
)


def _sorted_for_display(plugins: list[dict]) -> list[dict]:
    """按 _DISPLAY_ORDER 稳定排序：名单内按名单顺序在前，其余保持原相对顺序在后。"""
    rank = {name: i for i, name in enumerate(_DISPLAY_ORDER)}
    return sorted(plugins, key=lambda p: rank.get(p["name"], len(_DISPLAY_ORDER)))


@router.post("/plugins/{name}", dependencies=[Depends(verify_token)])
async def add_plugin(name: str, req: AddPluginRequest) -> PluginActionResponse:
    """启用/安装插件。"""
    if name == "mubu":
        from ethan.interface.routers.mcp_oauth import set_enabled

        set_enabled(True)
        return PluginActionResponse(
            ok=True,
            message="幕布 MCP 已启用",
            restart_required=False,  # 连接与工具缓存都已就地复位，不需要重启
        )

    from ethan.interface.commands.plugin import (
        PLUGIN_REGISTRY,
        _apply_plugin_config,
        _install_dida_cli,
    )
    from ethan.interface.commands.setup import PRESET_PLUGINS, _do_install

    plugin = PLUGIN_REGISTRY.get(name)
    if plugin:
        config = get_config()
        values = req.values
        if not values:
            for f in plugin.fields:
                if f.boolean:
                    values[f.key] = "true"
        elif "enabled" not in values and any(
            f.key == "enabled" and f.boolean for f in plugin.fields
        ):
            # 配置弹窗只提交非 boolean 字段（如 github 的 mute_repos / ci_scope），
            # 不补上的话插件卡片会显示已配置但 enabled 仍是 False、工具不注册。
            values["enabled"] = "true"
        _apply_plugin_config(config, plugin, values)
        # tavily/searxng: 启用时自动切换 web_search.provider
        if name in ("tavily", "searxng"):
            ws = config.tools.web_search
            ws.provider = name
        save_config(config)
        if name == "dida" and values.get("enabled", "").lower() in ("1", "true", "yes", "on"):
            install_status.begin(name, "安装 dida-cli")

            def _run_dida() -> None:
                try:
                    _install_dida_cli(on_log=lambda line: install_status.log(name, line))
                    install_status.finish(name)
                except Exception as exc:  # noqa: BLE001
                    install_status.finish(name, str(exc))

            asyncio.get_running_loop().run_in_executor(None, _run_dida)
        if name == "mubu-internal":
            # 内建工具的开关改的是「注册哪些工具」，ToolRegistry 是按
            # (toolset, channel, mode) 缓存的，不清的话要等重启才生效。
            _reset_mcp_manager()
            return PluginActionResponse(
                ok=True, message=f"插件 {name} 已启用", restart_required=False
            )
        if name == "github":
            # 工具按 tools.github.enabled 条件注册；清 ToolRegistry 缓存即可
            # 下一条消息生效，不需要重启，也不必断开 MCP 连接。
            _invalidate_tool_cache()
            return PluginActionResponse(
                ok=True, message=f"插件 {name} 已启用", restart_required=False
            )
        if name == "flomo":
            # MCP 连接是缓存的：不断开的话开关要等重启才生效。
            _reset_mcp_manager()
            # Token 在 .secrets 里，插件页看不到；没放就启用的话工具一个都不会注册，
            # 只在日志里留一条 warning —— 这里把提示回给前端，插件卡片上直接显示。
            from ethan.tools.mcp_client import _flomo_token

            if not _flomo_token():
                return PluginActionResponse(
                    ok=True,
                    message=f"插件 {name} 已启用",
                    restart_required=True,
                    warning=(
                        "没找到 FLOMO_MCP_TOKEN，flomo 工具暂时不会注册。\n"
                        "请在 ~/.ethan/.secrets/flomo-mcp.env 里写一行 "
                        "FLOMO_MCP_TOKEN=<你的 token>（flomo 网页版 设置 → MCP / API "
                        "→ 添加其他应用 → Token 连接 里创建，只显示一次），"
                        "或设置同名环境变量，然后重启服务。"
                    ),
                )
        return PluginActionResponse(ok=True, message=f"插件 {name} 已启用", restart_required=True)

    preset = next((p for p in PRESET_PLUGINS if p["name"] == name), None)
    if preset:
        if preset.get("install_type") == "lark_channel":
            # 启用飞书渠道：保留本机依赖与凭证，只恢复长连接。
            from ethan.interface.commands.setup import _is_lark_channel_ready

            if not _is_lark_channel_ready():
                install_status.begin(name, "安装飞书渠道依赖")
                try:
                    await asyncio.to_thread(
                        _do_install, preset, on_log=lambda line: install_status.log(name, line)
                    )
                except Exception as e:  # noqa: BLE001
                    install_status.finish(name, str(e))
                    return PluginActionResponse(ok=False, message=f"安装失败: {e}", restart_required=False)
                install_status.finish(name)
            if not _is_lark_channel_ready():
                return PluginActionResponse(
                    ok=False,
                    message="飞书渠道依赖（lark-oapi / lark-cli）未就绪，未能启用",
                    restart_required=False,
                )
            config = get_config()
            config.lark.enabled = True
            save_config(config)
            reload_config()
            from ethan.interface import api as api_mod

            api_mod.reset_lark_ready_cache()
            if api_mod._lark_ready():
                from ethan.interface.channels.lark.events import start_lark_listener

                start_lark_listener()
                return PluginActionResponse(
                    ok=True,
                    message="飞书渠道已启用（已连接飞书）",
                    restart_required=False,
                )
            return PluginActionResponse(
                ok=True,
                message="飞书渠道已启用（未配置飞书应用凭证，配置后重启生效）",
                restart_required=False,
            )
        install_status.begin(name, "安装插件")
        try:
            params = inspect.signature(_do_install).parameters
            supports_log = "on_log" in params or any(
                p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values()
            )
        except (TypeError, ValueError):
            supports_log = False
        try:
            if supports_log:
                await asyncio.to_thread(
                    _do_install, preset, on_log=lambda line: install_status.log(name, line)
                )
            else:
                await asyncio.to_thread(_do_install, preset)
        except Exception as e:  # noqa: BLE001
            install_status.finish(name, str(e))
            return PluginActionResponse(ok=False, message=f"安装失败: {e}", restart_required=False)
        install_status.finish(name)
        warning = ""
        if preset.get("install_type") == "optional_dep":
            from ethan.interface.commands.setup import probe_external_dep
            ext_ok, reason = probe_external_dep(preset)
            if not ext_ok:
                warning = f"Python 包已装，但外部依赖未就位，暂不可用：\n{reason}"
        return PluginActionResponse(
            ok=True,
            message=f"插件 {name} 已安装",
            restart_required=True,
            warning=warning,
        )

    return PluginActionResponse(ok=False, message=f"未知插件: {name}", restart_required=False)


@router.delete("/plugins/{name}", dependencies=[Depends(verify_token)])
async def remove_plugin(name: str) -> PluginActionResponse:
    """禁用/移除插件。"""
    if name == "mubu":
        from ethan.interface.routers.mcp_oauth import set_enabled

        # 只关开关、不动授权：重新打开时不用再走一遍 OAuth。
        set_enabled(False)
        return PluginActionResponse(
            ok=True, message="幕布 MCP 已关闭", restart_required=False
        )

    from ethan.interface.commands.plugin import (
        PLUGIN_REGISTRY,
        _clear_plugin_config,
        _is_enabled,
    )

    plugin = PLUGIN_REGISTRY.get(name)
    if not plugin:
        from ethan.interface.commands.setup import PRESET_PLUGINS

        preset = next((p for p in PRESET_PLUGINS if p["name"] == name), None)
        if preset and preset.get("install_type") in {"skill", "builtin_skill"}:
            from ethan.interface.routers.skills import delete_skill

            try:
                await delete_skill(name, user_id="")
            except Exception as exc:
                from fastapi import HTTPException

                if isinstance(exc, HTTPException) and exc.status_code == 404:
                    return PluginActionResponse(ok=True, message=f"插件 {name} 当前未安装")
                return PluginActionResponse(ok=False, message=f"移除失败: {exc}")
            return PluginActionResponse(ok=True, message=f"插件 {name} 已移除", restart_required=True)
        if preset and preset.get("install_type") == "lark_channel":
            # 停用飞书渠道：只断开长连接并持久化 enabled=false，
            # 不删除 lark-oapi / lark-cli，也不清空 app_id / app_secret 等凭证。
            config = get_config()
            config.lark.enabled = False
            save_config(config)
            reload_config()
            from ethan.interface import api as api_mod

            api_mod.reset_lark_ready_cache()
            try:
                from ethan.interface.channels.lark.events import (
                    _wait_lark_listener_stopped,
                    stop_lark_listener,
                )

                stop_lark_listener()
                await _wait_lark_listener_stopped()
            except Exception:  # noqa: BLE001
                import logging

                logging.getLogger(__name__).warning(
                    "停用飞书渠道时停止事件监听失败，重启服务后生效", exc_info=True
                )
                return PluginActionResponse(
                    ok=True,
                    message="飞书渠道已停用（下次启动不再连接；当前连接将在重启后断开）",
                    restart_required=True,
                )
            return PluginActionResponse(
                ok=True,
                message="飞书渠道已停用（已断开与飞书的长连接，本机依赖与凭证保留）",
                restart_required=False,
            )
        if preset:
            return PluginActionResponse(ok=False, message=f"插件 {name} 不支持在此卸载，请使用对应安装工具管理")
        return PluginActionResponse(ok=False, message=f"未知插件: {name}", restart_required=False)

    config = get_config()
    if not _is_enabled(config, plugin):
        return PluginActionResponse(ok=True, message=f"插件 {name} 当前未启用", restart_required=False)

    _clear_plugin_config(config, plugin)
    # tavily/searxng: 移除时回退 web_search.provider 到 duckduckgo
    if name in ("tavily", "searxng"):
        ws = config.tools.web_search
        if ws.provider == name:
            ws.provider = "duckduckgo"
    save_config(config)
    if name == "mubu-internal":
        # 同上：清 ToolRegistry 缓存，让 mubu_* 工具立刻从下一轮对话消失。
        _reset_mcp_manager()
        return PluginActionResponse(
            ok=True, message=f"插件 {name} 已移除", restart_required=False
        )
    if name == "flomo":
        # 同上：断开缓存的 MCP 连接，让 flomo_* 工具立刻从新 agent 的工具表里消失。
        _reset_mcp_manager()
    if name == "github":
        _invalidate_tool_cache()
        return PluginActionResponse(
            ok=True, message=f"插件 {name} 已移除", restart_required=False
        )
    return PluginActionResponse(ok=True, message=f"插件 {name} 已移除", restart_required=True)


@router.post("/server/restart", dependencies=[Depends(verify_token)])
async def restart_server() -> RestartResponse:
    """重启服务进程（依赖 Docker restart policy 或 watchdog 自动拉起）。"""
    loop = asyncio.get_event_loop()
    loop.call_later(0.2, lambda: os._exit(0))
    return RestartResponse(ok=True, message="服务重启中...")
