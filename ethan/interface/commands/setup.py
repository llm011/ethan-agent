"""setup 子命令：交互式引导安装 & 配置（设置、插件、渠道）。

命令：
  ethan setup                 打开交互式引导菜单（箭头上下选择，回车确认）
"""
from __future__ import annotations

import os

import typer
from rich.console import Console

# TUI 控件已抽到 setup_tui.py；这里用 ``import x as x`` 显式 re-export，保持
# ``setup._arrow_select`` 等历史访问路径与模块内调用不变。
from ethan.interface.commands.setup_tui import (
    _arrow_select as _arrow_select,
)
from ethan.interface.commands.setup_tui import (
    _cycle_choice as _cycle_choice,
)
from ethan.interface.commands.setup_tui import (
    _edit_field as _edit_field,
)
from ethan.interface.commands.setup_tui import (
    _format_value as _format_value,
)
from ethan.interface.commands.setup_tui import (
    _input_value as _input_value,
)
from ethan.interface.commands.setup_tui import (
    _select_choice as _select_choice,
)
from ethan.interface.commands.setup_tui import (
    _toggle_bool as _toggle_bool,
)

console = Console()
app = typer.Typer(help="交互式引导安装 & 配置", invoke_without_command=True)


def _is_in_docker() -> bool:
    """检测当前是否运行在 Docker 容器内。"""
    return os.path.exists("/.dockerenv")


def _is_bridge_reachable() -> bool:
    """检测 cua-bridge 是否可连通（Docker 容器内用）。

    尝试连接 CUA_BRIDGE_HOST:CUA_BRIDGE_PORT（默认 host.docker.internal:8000），
    连通即视为 computer-use 可用（bridge 背后是宿主机的 cua-driver）。
    """
    import socket

    host = os.environ.get("CUA_BRIDGE_HOST", "host.docker.internal")
    port = int(os.environ.get("CUA_BRIDGE_PORT", "8000"))
    try:
        with socket.create_connection((host, port), timeout=2):
            return True
    except OSError:
        return False


def _get_install_hint(plugin: dict) -> str:
    """获取插件的安装后提示（优先动态函数，其次静态字符串）。"""
    hint_func = plugin.get("post_install_hint_func")
    if hint_func:
        return hint_func()
    return plugin.get("post_install_hint", "")


def _computer_use_install_hint() -> str:
    """根据运行环境动态生成 computer-use 安装提示。

    - Docker 容器：cua-driver 依赖 macOS API，容器内装不了；需要宿主机装 cua-bridge
    - 宿主机原生：直接装 cua-driver，无需 bridge
    """
    if _is_in_docker():
        return (
            "当前运行在 Docker 容器内，cua-driver 依赖 macOS API 无法在容器中运行。\n"
            "请在 [宿主机] 上执行以下命令安装 cua-bridge（TCP→UDS 桥）：\n"
            "  curl -fsSL https://raw.githubusercontent.com/llm011/ethan-agent/main/deploy/cua-bridge/install.sh | bash\n"
            "\n"
            "bridge 会自动安装并启动 cua-driver + cua-bridge 服务，容器内设置 CUA_BRIDGE_HOST 即可使用。"
        )
    return (
        "还需安装 cua-driver 后台服务：\n"
        "  curl -fsSL https://raw.githubusercontent.com/trycua/cua/main/libs/cua-driver/scripts/install.sh | bash\n"
        "  cua-driver install   # 注册开机自启\n"
        "  cua-driver serve     # 或手动启动"
    )


# ── 插件注册表 ────────────────────────────────────────────────────────────────
PRESET_PLUGINS: list[dict] = [
    {
        "name": "legal-assistant",
        "label": "法律专家",
        "description": "案件研判、诉讼分析、合同审查",
        "install_type": "skill",
        "install_source": "legal",  # 内置别名，走 git clone
    },
    {
        "name": "companion-listen",
        "label": "陪伴倾听",
        "description": "心理咨询陪伴（苏念角色，情绪支持与心理画像）",
        "install_type": "builtin_skill",
        "install_source": "companion-listen",
    },
    {
        "name": "people-kb",
        "label": "名片知识库",
        "description": "被动感知对话里聊到的人（朋友/同事/家人），一人一档沉淀到知识库并召回",
        "install_type": "builtin_skill",
        "install_source": "people-kb",
    },
    {
        "name": "team-manager",
        "label": "团队管理",
        "description": "CR 分析 / 绩效汇总 / 任务委派 / 群消息扫描（基于名片知识库）",
        "install_type": "builtin_skill",
        "install_source": "team-manager",
    },
    {
        "name": "work-notes",
        "label": "项目与文档沉淀",
        "description": "项目进展 / 业务范围 / 文档收藏 / 工作沉淀整理",
        "install_type": "builtin_skill",
        "install_source": "work-notes",
    },
    {
        "name": "task-and-schedule-manager",
        "label": "任务与日程",
        "description": "统一任务路由（滴答清单/飞书任务/schedule）+ 定时任务 + 时间线引擎",
        "install_type": "builtin_skill",
        "install_source": "task-and-schedule-manager",
    },
    {
        "name": "tavily",
        "label": "AI 搜索",
        "description": "Tavily AI 搜索引擎（需 API Key）",
        "install_type": "plugin",
        "install_source": "tavily",
    },
    {
        "name": "searxng",
        "label": "自建搜索",
        "description": "SearXNG 自建搜索实例",
        "install_type": "plugin",
        "install_source": "searxng",
    },
    {
        "name": "computer-use",
        "label": "桌面自动化",
        "description": "截图/鼠标/键盘操控（基于 cua-driver）",
        "install_type": "optional_dep",
        "install_source": "computer",
        "pip_packages": ["cua-computer"],
        # 动态生成：Docker 环境提示装 cua-bridge，宿主机提示装 cua-driver
        "post_install_hint_func": _computer_use_install_hint,
    },
    {
        "name": "lark-channel",
        "label": "飞书渠道依赖",
        "description": "安装 lark-oapi + lark-cli 并同步已配置的飞书应用（无需重新填 app 凭证）",
        "install_type": "lark_channel",
        "install_source": "lark-channel",
    },
    {
        "name": "obsidian-cli",
        "label": "Obsidian CLI 增强",
        "description": "使用 Obsidian 官方 CLI 加速知识库搜索/标签管理（需 Obsidian v1.12+）",
        "install_type": "cli_tool",
        "install_source": "obsidian",
        "post_install_hint": "请在 Obsidian 中开启 CLI：Settings → General → Command line interface → Register",
        "install_steps": [
            "确保 Obsidian 版本 ≥ v1.12",
            "打开 Obsidian → Settings → General",
            "找到 'Command line interface' 选项",
            "点击 'Register' 注册到系统 PATH",
            "重新打开终端，运行 `obsidian --version` 验证",
        ],
        "config_hook": "knowledge_obsidian",
    },
    # 注：embedding-router 已内置（onnxruntime/tokenizers/numpy 已在 dependencies 里），
    # BGE 模型首次使用时自动下载，不再作为插件提供。
]


@app.callback(invoke_without_command=True)
def setup_main(ctx: typer.Context) -> None:
    """交互式引导菜单：设置、插件、渠道。"""
    if ctx.invoked_subcommand is not None:
        return

    import sys

    from ethan.core.config import CONFIG_DIR, get_config

    first_run = not (CONFIG_DIR / "config.yaml").exists()

    # 初始化（首次运行时创建目录、config、默认技能等）
    get_config()

    if first_run:
        console.print()
        console.print("[bold green]✓ 初始化完成[/bold green]")
        console.print()
        console.print(f"  数据目录  {CONFIG_DIR}")
        console.print(f"  配置文件  {CONFIG_DIR / 'config.yaml'}")
        console.print(f"  系统文件  {CONFIG_DIR / 'system/'}")
        console.print(f"  默认技能  {CONFIG_DIR / 'skills/'}")
        console.print()

    # 非交互环境（无 TTY：docker / CI / 管道）不打开交互菜单，仅做幂等初始化
    if not sys.stdin.isatty():
        return

    if first_run:
        console.print("[dim]运行 [bold]ethan setup[/bold] 可随时进入配置菜单。[/dim]")
    else:
        _run_interactive_menu()


# ── 第一层菜单 ────────────────────────────────────────────────────────────────

def _run_interactive_menu() -> None:
    """第一层菜单：设置 / 插件 / 渠道。循环直到 Esc 退出。"""
    options = [
        ("⚙️  设置 — 编辑核心配置（模型、代理、网络等）", "settings"),
        ("🧩 插件 — 安装/管理预设插件与技能", "plugins"),
        ("📡 渠道 — 配置消息渠道（飞书、微信等）", "channels"),
    ]

    while True:
        action = _arrow_select("Ethan Setup", options)
        if action is None:
            break
        elif action == "settings":
            _menu_settings()
        elif action == "plugins":
            _menu_plugins()
        elif action == "channels":
            _menu_channels()


# ── 设置 ──────────────────────────────────────────────────────────────────────

def _menu_settings() -> None:
    """设置子菜单：列出配置项，选择后进入对应编辑模式。"""
    from ethan.core.config import get_config, save_config
    from ethan.core.config_schema import EDITABLE_FIELDS, get_value

    config = get_config()
    changed = False

    while True:
        # 构造选项列表：标签 = 当前值
        options = []
        for f in EDITABLE_FIELDS:
            val = get_value(config, f.path)
            display_val = _format_value(val, f.kind)
            label = f"{f.label} = {display_val}"
            options.append((label, f.path))

        selected = _arrow_select("⚙️  设置", options)
        if selected is None:
            break

        # 找到对应字段
        field = next((f for f in EDITABLE_FIELDS if f.path == selected), None)
        if not field:
            continue

        cur_val = get_value(config, field.path)
        new_val = _edit_field(field, cur_val, config)
        if new_val is not None:
            from ethan.core.config_schema import set_value as _set
            _set(config, field.path, new_val)
            changed = True

    if changed:
        save_config(config)
        import os
        os.system("clear" if os.name != "nt" else "cls")
        console.print("[green]✓ 配置已保存[/green]")
        console.print()




# ── 插件 ──────────────────────────────────────────────────────────────────────

def _menu_plugins() -> None:
    """插件子菜单：列出预设插件，选择安装。"""
    installed_skills = _get_installed_skill_names()
    installed_plugins = _get_enabled_plugin_names()

    options = []
    for p in PRESET_PLUGINS:
        name = p["name"]
        if p["install_type"] == "optional_dep":
            installed = _is_optional_dep_installed(p)
        elif p["install_type"] == "skill":
            installed = name in installed_skills
        elif p["install_type"] == "lark_channel":
            installed = _check_plugin_installed(p)
        else:
            installed = name in installed_plugins
        mark = "✓" if installed else "✗"
        cn_label = p.get("label", name)
        label = f"{mark} {cn_label} ({name}) — {p['description']}"
        options.append((label, name))

    selected = _arrow_select("🧩 插件管理", options)
    if selected is None:
        _run_interactive_menu()
        return

    _install_plugin(selected)


def _install_plugin(name: str) -> None:
    """执行单个插件/技能安装，或对已安装的展示操作菜单。"""
    plugin = next((p for p in PRESET_PLUGINS if p["name"] == name), None)
    if not plugin:
        console.print(f"[red]未找到插件: {name}[/red]")
        return

    # 判断是否已安装
    installed = _check_plugin_installed(plugin)

    console.print()
    if installed:
        # 已安装 → 展示操作菜单
        options = [
            ("🔄 重新安装 / 升级", "reinstall"),
            ("ℹ️  查看信息", "info"),
        ]
        action = _arrow_select(f"{name} (已安装)", options)
        if action == "reinstall":
            _do_install(plugin)
        elif action == "info":
            console.print(f"[bold]{name}[/bold] — {plugin['description']}")
            console.print(f"[dim]类型: {plugin['install_type']}[/dim]")
            hint = _get_install_hint(plugin)
            if hint:
                console.print(f"[dim]{hint}[/dim]")
            console.print()
    else:
        _do_install(plugin)


def _emit(on_log, line: str) -> None:
    if on_log is None:
        return
    try:
        on_log(line)
    except Exception:  # noqa: BLE001 — 日志回调失败不影响安装
        pass


def _do_install(plugin: dict, on_log=None) -> None:
    """实际执行安装逻辑（on_log 可选，供 Web 端展示实时安装日志）。"""
    name = plugin["name"]
    _emit(on_log, f"开始安装插件: {name}（{plugin.get('install_type', '')}）")
    if plugin["install_type"] == "skill":
        console.print(f"[bold]安装技能: {name}[/bold]")
        console.print(f"[dim]{plugin['description']}[/dim]")
        console.print()
        _install_skill(plugin["install_source"], on_log=on_log)
    elif plugin["install_type"] == "builtin_skill":
        console.print(f"[bold]启用内置技能: {name}[/bold]")
        console.print(f"[dim]{plugin['description']}[/dim]")
        console.print()
        _install_builtin_skill(plugin, on_log=on_log)
    elif plugin["install_type"] == "optional_dep":
        console.print(f"[bold]安装可选依赖: {name}[/bold]")
        console.print(f"[dim]{plugin['description']}[/dim]")
        console.print()
        _install_optional_dep(plugin, on_log=on_log)
    elif plugin["install_type"] == "lark_channel":
        console.print(f"[bold]安装飞书渠道依赖: {name}[/bold]")
        console.print(f"[dim]{plugin['description']}[/dim]")
        console.print()
        _install_lark_channel_deps(on_log=on_log)
    elif plugin["install_type"] == "cli_tool":
        console.print(f"[bold]配置 CLI 工具: {name}[/bold]")
        console.print(f"[dim]{plugin['description']}[/dim]")
        console.print()
        _install_cli_tool(plugin, on_log=on_log)
    else:
        console.print(f"[bold]配置插件: {name}[/bold]")
        console.print(f"[dim]{plugin['description']}[/dim]")
        console.print()
        _install_config_plugin(plugin["install_source"], on_log=on_log)

    # post_install 钩子：主步骤装完后执行（如拉取模型）
    hook = plugin.get("post_install")
    if hook == "router_pull":
        _emit(on_log, "拉取模型列表")
        _post_install_router_pull()
    _emit(on_log, f"插件 {name} 安装完成")


def probe_external_dep(plugin: dict) -> tuple[bool, str]:
    """检查 optional_dep 插件依赖的外部命令是否可用。

    返回 (ok, 说明)。ok=False 时说明是「还差什么」，可直接显示给用户。
    规则由插件的 `external_dep` 字段声明：
      {"which": "cua-driver", "hint": "curl -fsSL ... | bash"}

    computer-use 特例：macOS 宿主机要 cua-driver，Docker 里要 cua-bridge 可连通。
    """
    import shutil

    name = plugin.get("name", "")
    if name == "computer-use":
        if _is_in_docker():
            return (_is_bridge_reachable(), "" if _is_bridge_reachable() else
                    "cua-bridge 不可连通（CUA_BRIDGE_HOST:CUA_BRIDGE_PORT）")
        if shutil.which("cua-driver") is None:
            return False, (
                "还需要安装 cua-driver 后台服务，否则桌面自动化无法真正工作：\n"
                "  curl -fsSL https://raw.githubusercontent.com/trycua/cua/main/libs/cua-driver/scripts/install.sh | bash\n"
                "  cua-driver install && cua-driver serve"
            )
        return True, ""

    dep = plugin.get("external_dep")
    if not dep:
        return True, ""
    binary = dep.get("which", "")
    if binary and shutil.which(binary) is None:
        hint = dep.get("hint", f"请先安装 {binary}")
        return False, hint
    return True, ""


def _check_plugin_installed(plugin: dict) -> bool:
    """统一检测插件是否已安装。

    optional_dep 不能只看 pip 包：装了 Python 库但缺外部守护进程仍是「不可用」，
    状态页会给出「差什么」的提示，而不是假装已安装。
    """
    name = plugin["name"]
    if plugin["install_type"] == "optional_dep":
        # Docker 容器内的 computer-use：检查 bridge 连通性而非 pip 包
        # （cua-computer 包依赖 macOS API，容器内不装；bridge 通即视为可用）
        if name == "computer-use" and _is_in_docker():
            return _is_bridge_reachable()
        deps_ok = _is_optional_dep_installed(plugin)
        if not deps_ok:
            return False
        # 外部守护进程/CLI 未就位 → 视为未安装（避免「启用成功但用不了」）
        external_ok, _reason = probe_external_dep(plugin)
        if not external_ok:
            return False
        # 嵌入路由类：依赖 + 模型文件都就位才算"已安装"
        if plugin.get("post_install") == "router_pull":
            try:
                from ethan.skills.router import model_present
                return deps_ok and model_present()
            except Exception:
                return deps_ok
        return deps_ok
    elif plugin["install_type"] == "lark_channel":
        return _is_lark_channel_ready()
    elif plugin["install_type"] == "cli_tool":
        import shutil
        return shutil.which(plugin["install_source"]) is not None
    elif plugin["install_type"] in ("skill", "builtin_skill"):
        return name in _get_installed_skill_names()
    else:
        return name in _get_enabled_plugin_names()


def _post_install_router_pull() -> None:
    """嵌入路由插件：依赖装完后拉取 BGE 模型（~24MB，首次）。"""
    try:
        from ethan.skills.router import ensure_model
    except Exception as e:
        console.print(f"[yellow]⚠ 无法导入路由模块（跳过模型拉取）：{e}[/yellow]")
        return
    console.print()
    console.print("[bold]拉取嵌入路由模型（~24MB，首次）…[/bold]")
    try:
        with console.status("[dim]下载 BGE 模型…[/dim]"):
            path = ensure_model(force=False)
    except Exception as e:  # 离线/网络失败等
        path = None
        console.print(f"[dim]拉取异常：{e}[/dim]")
    if path:
        console.print("[green]✓ 嵌入路由模型已就绪[/green]")
    else:
        console.print("[yellow]⚠ 模型自动拉取失败[/yellow]")
        console.print("  可稍后手动运行 [cyan]ethan router pull[/cyan] 重试（需联网）。")
    console.print()


def _install_cli_tool(plugin: dict, on_log=None) -> None:
    """CLI 工具类插件安装：检测可执行文件，引导用户开启。"""
    import shutil
    source = plugin["install_source"]  # e.g. "obsidian"
    cli_cmd = source  # CLI 命令名
    name = plugin["name"]

    if shutil.which(cli_cmd):
        _emit(on_log, f"检测到 {cli_cmd} CLI")
        console.print(f"[green]✓ {cli_cmd} CLI 已检测到[/green]")
        # 验证可用性
        import subprocess
        try:
            result = subprocess.run([cli_cmd, "--version"], capture_output=True, text=True, timeout=5)
            if result.returncode == 0:
                console.print(f"  版本: {result.stdout.strip()}")
        except Exception:
            pass
    else:
        _emit(on_log, f"未检测到 {cli_cmd} 命令，请在终端手动安装")
        console.print(f"[yellow]⚠ 未检测到 {cli_cmd} 命令[/yellow]")
        console.print()
        steps = plugin.get("install_steps")
        if steps:
            console.print("[bold]安装步骤：[/bold]")
            for i, step in enumerate(steps, 1):
                console.print(f"  {i}. {step}")
            console.print()
            console.print(f"[dim]安装后重新运行 [cyan]ethan plugin add {name}[/cyan] 验证。[/dim]")
        else:
            console.print(f"[dim]请参考 {cli_cmd} 官方文档完成安装。[/dim]")
        return

    # CLI 已就绪。若插件声明了 post-install 配置引导（如 obsidian-cli 需要切后端），
    # 走泛化的配置引导；否则只提示完成。
    config_hook = plugin.get("config_hook")
    if config_hook == "knowledge_obsidian":
        from ethan.core.config import get_config, save_config
        config = get_config()
        kb_cfg = config.tools.knowledge

        if kb_cfg.backend != "obsidian":
            console.print()
            console.print("[yellow]提示: 当前知识库后端不是 obsidian[/yellow]")
            switch = typer.confirm("是否将知识库后端切换为 obsidian？", default=True)
            if switch:
                from pathlib import Path
                vault_path = typer.prompt("Obsidian Vault 路径", default=str(Path.home() / "Documents/obsidian/work"))
                folder = typer.prompt("知识库子目录（\".\" 表示根目录）", default=".")
                kb_cfg.backend = "obsidian"
                kb_cfg.obsidian_vault_path = vault_path
                kb_cfg.obsidian_folder = folder
                save_config(config)
                console.print("[green]✓ 知识库已切换为 Obsidian 后端[/green]")

    hint = _get_install_hint(plugin)
    if hint:
        console.print(f"\n[cyan]💡 {hint}[/cyan]")
    console.print(f"\n[green]✓ {name} 插件配置完成！[/green]")


def _is_lark_channel_ready() -> bool:
    """飞书渠道依赖是否就绪：lark-oapi + lark-cli 都装好。"""
    from ethan.interface.channels.lark.deps import get_lark_deps_status
    s = get_lark_deps_status()
    return s.lark_oapi_installed and s.lark_cli_installed


def _install_lark_channel_deps(on_log=None) -> None:
    """安装飞书渠道依赖（lark-oapi + lark-cli + app sync）。

    从已保存的 config 读 app 凭证；若未配置则提示用户先跑渠道配置。
    """
    from ethan.core.config import get_config
    from ethan.interface.channels.lark.deps import ensure_lark_deps

    cfg = get_config()
    app_id = cfg.lark.app_id or ""
    app_secret = cfg.lark.app_secret or ""

    if not app_id or not app_secret:
        console.print("[yellow]⚠ 未检测到飞书应用配置（app_id / app_secret）[/yellow]")
        console.print("  先运行 [cyan]ethan channel add lark[/cyan] 配置应用凭证，")
        console.print("  或在 Web 端「渠道」页面填入后，再回来安装依赖。")
        console.print("  依赖仍会尝试安装（仅 lark-oapi + lark-cli），但无法自动 sync app。")
        console.print()

    status = ensure_lark_deps(
        app_id, app_secret,
        interactive=True,
        triggered_by="plugin",
    )
    _emit(
        on_log,
        "飞书渠道依赖安装完成"
        if status.lark_oapi_installed and status.lark_cli_installed
        else "飞书渠道依赖未全部就绪",
    )
    console.print()
    if status.lark_oapi_installed and status.lark_cli_installed and status.lark_cli_app_matches:
        console.print("[green]✓ 飞书渠道依赖全部就绪[/green]")
    elif status.lark_oapi_installed and status.lark_cli_installed:
        console.print("[green]✓ lark-oapi 与 lark-cli 已安装[/green]")
        if not app_id:
            console.print("[dim]app 未配置，跳过 sync。配好 app 后重跑本命令完成同步。[/dim]")
    else:
        console.print("[yellow]⚠ 部分依赖未就绪，详见上方输出[/yellow]")
        if status.last_error:
            console.print(f"[dim]{status.last_error}[/dim]")
    console.print()


def _install_skill(alias_or_source: str, on_log=None) -> None:
    """通过 install_skill 工具安装技能（支持 clone）。"""
    import asyncio

    from ethan.interface.commands.skill import SKILL_ALIASES
    from ethan.tools.builtin.install_skill import InstallSkillTool

    resolved = SKILL_ALIASES.get(alias_or_source.strip().lower(), alias_or_source)
    _emit(on_log, f"克隆并安装技能来源: {resolved}")
    console.print(f"[dim]来源: {resolved}[/dim]")

    with console.status(f"[dim]安装中: {resolved}…[/dim]"):
        result = asyncio.run(InstallSkillTool().run(source=resolved, name=""))
    console.print(result)
    _emit(on_log, result)
    console.print()


def _install_builtin_skill(plugin: dict, on_log=None) -> None:
    """启用内置技能：从 defaults/skills/ 复制到用户 skills 目录。"""
    import shutil
    from pathlib import Path

    from ethan.core.paths import user_skills_dir

    name = plugin["name"]
    src = Path(__file__).resolve().parents[2] / "defaults" / "skills" / name
    if not src.exists():
        console.print(f"[red]内置技能目录不存在: {src}[/red]")
        return

    dest = user_skills_dir() / name
    dest.parent.mkdir(parents=True, exist_ok=True)
    _emit(on_log, f"复制内置技能文件: {name}")

    if dest.exists():
        shutil.rmtree(dest)

    shutil.copytree(src, dest)

    # 用户重新启用：清掉删除意图，否则下次启动播种会跳过它
    from ethan.core.skill_state import clear_skill_tombstone
    clear_skill_tombstone(name)

    # 安装特有依赖（如果有）
    pip_packages = plugin.get("pip_packages", [])
    if pip_packages:
        _pip_install(pip_packages, on_log=on_log)

    console.print(f"[green]✓ 已启用内置技能: {name}[/green]")
    hint = _get_install_hint(plugin)
    if hint:
        console.print(f"[dim]{hint}[/dim]")
    console.print()


def _install_config_plugin(plugin_name: str, on_log=None) -> None:
    """通过 plugin add 流程安装配置型插件。"""
    from ethan.interface.commands.plugin import add_plugin

    _emit(on_log, f"配置插件: {plugin_name}")
    try:
        add_plugin(plugin_name)
    except SystemExit:
        pass
    console.print()


def _install_optional_dep(plugin: dict, on_log=None) -> None:
    """安装可选依赖型插件。"""
    # Docker 容器内安装 computer-use：cua-computer 包依赖 macOS API，容器内装了也没用。
    # 跳过 pip 安装，直接提示用户去宿主机装 cua-bridge。
    if plugin.get("name") == "computer-use" and _is_in_docker():
        _emit(on_log, "Docker 容器内跳过 pip 安装，需在宿主机安装 cua-driver")
        console.print("[yellow]当前运行在 Docker 容器内，跳过容器内 pip 安装。[/yellow]")
        console.print("[dim]cua-driver 依赖 macOS API，必须在宿主机上安装。[/dim]")
        console.print()
        hint = _computer_use_install_hint()
        console.print("[bold yellow]请在宿主机执行:[/bold yellow]")
        for line in hint.split("\n"):
            console.print(f"  {line}")
        console.print()
        return

    packages = plugin.get("pip_packages", [])
    if not packages:
        console.print("[red]无包可安装[/red]")
        return

    success = _pip_install(packages, on_log=on_log)
    if not success:
        return

    # 外部守护进程/CLI 探测：只装了 Python 包不算可用
    external_ok, reason = probe_external_dep(plugin)
    if not external_ok:
        _emit(on_log, f"外部依赖未就位: {reason.splitlines()[0] if reason else ''}")
        console.print()
        console.print("[bold yellow]⚠ 外部依赖未就位，插件暂不可用：[/bold yellow]")
        for line in reason.split("\n"):
            console.print(f"  {line}")
        console.print()

    # 后续操作提示（支持静态 hint 和动态 hint 函数）
    hint = _get_install_hint(plugin)
    if hint:
        console.print()
        console.print("[bold yellow]后续步骤:[/bold yellow]")
        for line in hint.split("\n"):
            console.print(f"  {line}")
    console.print()


def _pip_install(packages: list[str], on_log=None) -> bool:
    """安装 Python 包（优先 uv pip，回退 pip）。返回是否成功。"""
    import shutil
    import subprocess
    import sys

    pkg_str = " ".join(packages)
    _emit(on_log, f"安装 Python 包: {pkg_str}")
    console.print(f"[dim]安装 Python 包: {pkg_str}[/dim]")

    uv_bin = shutil.which("uv")
    if uv_bin:
        cmd = [uv_bin, "pip", "install", *packages]
    else:
        cmd = [sys.executable, "-m", "pip", "install", *packages]

    _emit(on_log, f"执行: {' '.join(cmd[:3])} {pkg_str}")
    try:
        with console.status(f"[dim]{' '.join(cmd[:3])} {pkg_str}…[/dim]"):
            # 大依赖（如 cua-computer 带原生轮子）慢网下可能超过 2 分钟；
            # 与前端 addPlugin 的 300s 超时对齐，避免后端先杀掉、前端却还在等。
            import threading

            proc = subprocess.Popen(
                cmd,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                bufsize=1,
            )
            lines: list[str] = []

            def _reader() -> None:
                stream = proc.stdout
                if stream is None:
                    return
                for raw in stream:
                    line = raw.rstrip("\r\n")
                    if line:
                        lines.append(line)
                        _emit(on_log, line)

            reader = threading.Thread(target=_reader, daemon=True)
            reader.start()
            try:
                returncode = proc.wait(timeout=300)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=5)
                raise
            reader.join(timeout=5)
            returncode = proc.returncode
            output = "\n".join(lines)
        if returncode == 0:
            _emit(on_log, f"{pkg_str} 安装成功")
            console.print(f"[green]✓ {pkg_str} 安装成功[/green]")
            return True
        else:
            tail = output.strip()[-400:]
            _emit(on_log, f"安装失败: {tail}" if tail else "安装失败")
            console.print(f"[red]安装失败:[/red] {tail}")
            return False
    except subprocess.TimeoutExpired:
        _emit(on_log, "安装超时（300s）")
        console.print("[red]安装超时（300s），可稍后在终端手动重试：" + f"{' '.join(cmd)}[/red]")
        return False


def _is_optional_dep_installed(plugin: dict) -> bool:
    """检查可选依赖的 Python 包是否已安装。"""
    import importlib.util

    packages = plugin.get("pip_packages", [])
    for pkg in packages:
        # cua-computer → 实际 import 名是 computer
        import_name = _pip_to_import(pkg)
        if importlib.util.find_spec(import_name) is None:
            return False
    return True


def _pip_to_import(pip_name: str) -> str:
    """将 pip 包名映射为 import 名（先剥离版本限定符如 >=1.18.0）。"""
    import re
    # 字符集含 [ ：剥离版本限定的同时，也切掉 extras 语法 package[extra]，
    # 避免 importlib.import_module("rich[markup]") 抛 ModuleNotFoundError。
    bare = re.split(r"[\[<>=!~ ]", pip_name.strip(), maxsplit=1)[0].strip()
    mapping = {
        "cua-computer": "computer",
    }
    return mapping.get(bare, bare.replace("-", "_"))


# ── 渠道 ──────────────────────────────────────────────────────────────────────

def _menu_channels() -> None:
    """渠道子菜单：列出可配置渠道。循环直到 Esc 返回。"""
    from ethan.core.config import get_config

    while True:
        config = get_config()
        lark_ok = bool(config.lark.app_id and config.lark.app_secret)
        wechat_ok = bool(config.wechat.enabled)

        options = [
            (f"{'✓' if lark_ok else '✗'} 飞书 (Lark) — {'已配置' if lark_ok else '未配置'}", "lark"),
            (f"{'✓' if wechat_ok else '✗'} 微信 (WeChat) — {'已启用' if wechat_ok else '未启用'}", "wechat"),
        ]

        selected = _arrow_select("📡 渠道配置", options)
        if selected is None:
            break

        if selected == "lark":
            _setup_lark()
        elif selected == "wechat":
            _setup_wechat()


def _setup_lark() -> None:
    """引导配置飞书 — 使用 setup 自有交互，支持 Esc 取消。"""
    import os

    from prompt_toolkit import prompt as pt_prompt

    from ethan.core.config import get_config, save_config

    os.system("clear" if os.name != "nt" else "cls")

    config = get_config()
    console.print("[bold cyan]📡 飞书（Lark）渠道配置[/bold cyan]")
    console.print()
    console.print("前置准备（在飞书开放平台 https://open.feishu.cn 创建企业自建应用）：")
    console.print("  1. [凭证与基础信息] → 获取 App ID 和 App Secret")
    console.print("  2. [事件与回调] → 选择 [长连接] 模式")
    console.print("  3. 订阅事件（[red]三项都要勾[/red]，否则启动会报 validation 错）：")
    console.print("       • im.message.receive_v1          — 接收消息（必选）")
    console.print("       • im.message.reaction.created_v1 — 消息被加表情（可选但建议）")
    console.print("       • card.action.trigger            — [red]交互卡片按钮回调[/red]（不勾则按钮点击无效、日志频繁报错）")
    console.print("  4. [权限管理] 开通：im:message 等")
    console.print("  5. lark-oapi 与 lark-cli 会在保存配置后自动安装")
    console.print()
    console.print("[dim]Ctrl+C 或留空回车可取消[/dim]")
    console.print()

    fields = [
        ("app_id", "App ID", True),
        ("app_secret", "App Secret", True),
        ("verification_token", "Verification Token", False),
        ("encrypt_key", "Encrypt Key", False),
    ]

    values = {}
    for key, label, required in fields:
        cur = getattr(config.lark, key, "") or ""
        hint = "(必填)" if required else "(可选，回车跳过)"
        try:
            val = pt_prompt(f"  {label} {hint}: ", default=cur)
        except (EOFError, KeyboardInterrupt):
            console.print("\n[dim]已取消[/dim]")
            return
        val = val.strip()
        if required and not val:
            console.print("[yellow]必填项为空，已取消[/yellow]")
            return
        values[key] = val

    # 保存
    for k, v in values.items():
        setattr(config.lark, k, v)
    # 重新填写凭证即视为启用飞书渠道
    config.lark.enabled = True
    save_config(config)
    console.print()
    console.print("[green]✓ 飞书配置已保存[/green]")

    # 统一调用 ensure_lark_deps：装 lark-oapi + 装 lark-cli + sync app
    from ethan.interface.channels.lark.deps import ensure_lark_deps
    console.print()
    console.print("[bold]依赖就绪检查与安装[/bold]")
    status = ensure_lark_deps(
        values.get("app_id", ""),
        values.get("app_secret", ""),
        interactive=True,
        triggered_by="setup",
    )
    console.print()
    if status.lark_oapi_installed and status.lark_cli_installed and status.lark_cli_app_matches:
        console.print("[green]✓ 飞书依赖全部就绪[/green]")
    else:
        console.print("[yellow]⚠ 部分依赖未就绪，详见上方输出[/yellow]")
        if status.last_error:
            console.print(f"[dim]{status.last_error}[/dim]")
    console.print("[dim]重启 ethan serve 后生效。[/dim]")
    console.print()
    try:
        pt_prompt("[dim]按 Enter 返回...[/dim]")
    except (EOFError, KeyboardInterrupt):
        pass


def _setup_wechat() -> None:
    """引导配置微信。"""
    import os

    from prompt_toolkit import prompt as pt_prompt

    os.system("clear" if os.name != "nt" else "cls")

    console.print("[bold cyan]📡 微信渠道配置[/bold cyan]")
    console.print()
    console.print("微信渠道通过 iLink 协议接入，请执行：")
    console.print("  [cyan]ethan wechat login[/cyan]")
    console.print()
    console.print("[dim]登录后再执行 `ethan wechat enable` 启用。[/dim]")
    console.print()
    try:
        pt_prompt("[dim]按 Enter 返回...[/dim]")
    except (EOFError, KeyboardInterrupt):
        pass


# ── 辅助函数 ──────────────────────────────────────────────────────────────────

def _get_installed_skill_names() -> set[str]:
    """获取已安装的用户 skill 名称集合（排除被 tombstone 的内置 skill）。"""
    from ethan.core.paths import user_skills_dir
    from ethan.core.skill_state import tombstoned_names
    skills_dir = user_skills_dir()
    if not skills_dir.exists():
        return set()
    tombstones = tombstoned_names(skills_dir)
    names = set()
    for p in skills_dir.iterdir():
        if p.is_dir() and (p / "SKILL.md").exists():
            names.add(p.name)
        elif p.suffix == ".md" and p.stem != "README":
            names.add(p.stem)
    return names - tombstones


def _get_enabled_plugin_names() -> set[str]:
    """获取已启用的 config 插件名称集合。"""
    from ethan.core.config import get_config
    from ethan.interface.commands.plugin import PLUGIN_REGISTRY, _is_enabled

    config = get_config()
    enabled = set()
    for name, plugin in PLUGIN_REGISTRY.items():
        if _is_enabled(config, plugin):
            enabled.add(name)
    return enabled
