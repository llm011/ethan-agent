"""plugin 子命令组：管理工具插件（搜索后端、语义路由等可插拔组件）。

命令：
  ethan plugin list                    列出所有可用插件及安装/启用状态
  ethan plugin add <name>              添加/安装插件（含预设技能与可选依赖）
  ethan plugin remove <name>           移除/禁用配置型插件
"""
from __future__ import annotations

import shutil
import subprocess

import typer
from rich.console import Console
from rich.table import Table

from ethan.core.config import get_config, save_config

# dida 插件依赖的 npm 包名
_DIDA_NPM_PKG = "@suibiji/dida-cli"

console = Console()
app = typer.Typer(help="管理工具插件（搜索后端等可插拔组件）", invoke_without_command=True)


# ── 插件注册表 ─────────────────────────────────────────────────────────────────
# 每个插件定义：name, description, config_fields（需要用户输入的字段）, config_path（写入 config 的位置）

class _PluginField:
    """插件需要用户输入的单个配置字段。"""
    def __init__(self, key: str, label: str, secret: bool = False, default: str = "", hint: str = "", boolean: bool = False):
        self.key = key
        self.label = label
        self.secret = secret      # True 则输入时隐藏（如 API key）
        self.default = default
        self.hint = hint          # 输入提示
        self.boolean = boolean    # True 则用 yes/no 交互，写入真正的 bool（而非字符串）

class _PluginDef:
    """插件定义。"""
    def __init__(self, name: str, description: str, fields: list[_PluginField], config_path: str, label: str = ""):
        self.name = name
        self.description = description
        self.fields = fields
        self.config_path = config_path  # 点分路径前缀，如 "tools.web_search"
        self.label = label or name      # 插件页卡片标题；空则用 name


PLUGIN_REGISTRY: dict[str, _PluginDef] = {
    "dida": _PluginDef(
        name="dida",
        description="滴答清单（DIDi）CLI 插件 — 管理任务/清单（启用时自动安装 dida-cli）",
        fields=[
            _PluginField(
                "enabled", "启用滴答清单插件",
                boolean=True,
                default="true",
                hint="docker 场景可用环境变量 DIDA_ENABLED=true 自动启用，无需手动 install",
            ),
        ],
        config_path="tools.dida",
        # 卡片标题用中文名：插件页上显示「dida」用户认不出是滴答清单
        label="滴答清单",
    ),
    "tavily": _PluginDef(
        name="tavily",
        description="Tavily AI 搜索引擎（需要 API Key，https://tavily.com 免费注册）",
        fields=[
            _PluginField("api_key", "Tavily API Key", secret=True, hint="tvly-xxxxx"),
        ],
        config_path="tools.web_search",
    ),
    "searxng": _PluginDef(
        name="searxng",
        description="SearXNG 自建搜索实例（需要 base_url，通常是 Docker 部署）",
        fields=[
            _PluginField("base_url", "SearXNG Base URL", hint="http://localhost:8888"),
        ],
        config_path="tools.web_search",
    ),
    "mubu-internal": _PluginDef(
        name="mubu-internal",
        label="幕布",
        description=(
            "幕布（mubu.com）大纲文档 — 读写/搜索你的幕布文档。"
            "走幕布内部接口，普通会员即可用（官方 MCP 需要领航员会员）。"
        ),
        fields=[
            _PluginField(
                "enabled", "启用幕布插件",
                boolean=True,
                default="true",
                hint=(
                    "账号密码不要填在这里：写进 ~/.ethan/.secrets/mubu.env 的 "
                    "MUBU_PHONE=... 和 MUBU_PASSWORD=...（或同名环境变量），"
                    "首次调用工具时用它换 JWT 并落 ~/.ethan/.secrets/mubu.json。"
                    "加密文档不可读，加密文件夹与今日速记文件夹不出现在目录列表。"
                ),
            ),
        ],
        config_path="tools.mubu",
    ),
    "flomo": _PluginDef(
        name="flomo",
        description=(
            "flomo 浮墨笔记官方 MCP — 搜索/读取/写入笔记、标签树与批量改名（需 flomo PRO/MAX 个人 Token）。"
            "与 flomo skill 并存：日常读写与标签整理优先用 flomo_* 工具；"
            "要一次拿全量笔记时仍可走 skill 的 flomo.py（私有 API）"
        ),
        fields=[
            _PluginField(
                "enabled", "启用 flomo 插件",
                boolean=True,
                default="true",
                hint=(
                    "Token 不要填在这里：写进 ~/.ethan/.secrets/flomo-mcp.env 的 "
                    "FLOMO_MCP_TOKEN=...（或同名环境变量）。flomo 网页版 设置 → MCP / API "
                    "→ 添加其他应用 → Token 连接 里创建。"
                ),
            ),
        ],
        config_path="tools.flomo",
    ),
    "github": _PluginDef(
        name="github",
        label="GitHub",
        description=(
            "GitHub 通知/PR/失败 Actions 集成 — 复用本机已登录的 gh CLI，不在 Ethan 里保存 token。"
        ),
        fields=[
            _PluginField(
                "enabled", "启用 GitHub 集成",
                boolean=True,
                default="true",
                hint="需要本机已安装 gh 并执行过 gh auth login。",
            ),
            _PluginField(
                "mute_repos", "静音仓库",
                hint="owner/name，逗号分隔；这些仓库的通知与失败 CI 不展示也不归档。",
            ),
            _PluginField(
                "ci_scope", "失败 CI 默认范围",
                default="mine",
                hint="all=全部 / mine=我触发的或关联 PR（默认） / off=关闭",
            ),
        ],
        config_path="tools.github",
    ),
}


# ── 命令实现 ────────────────────────────────────────────────────────────────────

@app.callback(invoke_without_command=True)
def _default(ctx: typer.Context) -> None:
    if ctx.invoked_subcommand is None:
        console.print(ctx.get_help())
        raise typer.Exit()


@app.command("list")
def list_plugins() -> None:
    """列出所有可用插件及启用状态。"""
    config = get_config()
    table = Table(title="可用插件", show_lines=True)
    table.add_column("名称", style="cyan")
    table.add_column("说明")
    table.add_column("状态", style="green")

    # 配置型插件
    for name, plugin in PLUGIN_REGISTRY.items():
        enabled = _is_enabled(config, plugin)
        status = "[green]已启用[/green]" if enabled else "[dim]未配置[/dim]"
        table.add_row(name, plugin.description, status)

    # 预设插件（setup.py 中定义）
    from ethan.interface.commands.setup import PRESET_PLUGINS, _check_plugin_installed
    for p in PRESET_PLUGINS:
        if p["name"] in PLUGIN_REGISTRY:
            continue  # 避免重复
        installed = _check_plugin_installed(p)
        if p.get("install_type") == "lark_channel" and installed:
            from ethan.core.config import get_config as _gc

            stopped = _gc().lark.enabled is False
            status = "[yellow]已停用[/yellow]" if stopped else "[green]已启用[/green]"
        else:
            status = "[green]已安装[/green]" if installed else "[dim]未安装[/dim]"
        table.add_row(p["name"], p["description"], status)

    # duckduckgo 作为内置兜底
    table.add_row("duckduckgo", "DuckDuckGo 搜索（内置，零配置兜底）", "[green]始终可用[/green]")
    console.print(table)


@app.command("add")
def add_plugin(
    name: str = typer.Argument(..., help="插件名称，如 tavily / searxng / computer-use"),
) -> None:
    """添加/安装插件（配置型交互式填写；预设型复用 ethan setup 的安装逻辑）。"""
    # 先查配置型插件注册表
    plugin = PLUGIN_REGISTRY.get(name)
    if plugin:
        _add_config_plugin(plugin)
        return

    # 再查预设插件列表（setup.py 中定义的 optional_dep / skill / builtin_skill）
    from ethan.interface.commands.setup import PRESET_PLUGINS, _do_install
    preset = next((p for p in PRESET_PLUGINS if p["name"] == name), None)
    if preset:
        from ethan.core.config import get_config
        get_config()  # 确保初始化
        console.print(f"\n[bold]安装预设插件: {preset.get('label', name)} ({name})[/bold]")
        console.print(f"  {preset['description']}\n")
        _do_install(preset)
        return

    console.print(f"[red]未知插件: {name}[/red]")
    all_names = list(PLUGIN_REGISTRY.keys()) + [p["name"] for p in PRESET_PLUGINS]
    console.print(f"可用插件: {', '.join(all_names)}")
    raise typer.Exit(1)


def _add_config_plugin(plugin: _PluginDef) -> None:
    """配置型插件的交互式安装。"""
    console.print(f"\n[bold]配置插件: {plugin.name}[/bold]")
    console.print(f"  {plugin.description}\n")

    # 交互式收集配置
    values: dict[str, str] = {}
    for field in plugin.fields:
        if field.boolean:
            default_on = str(field.default or "").lower() in ("1", "true", "yes", "on")
            values[field.key] = str(typer.confirm(f"  {field.label}？", default=default_on)).lower()
            continue
        if field.secret:
            value = typer.prompt(f"  {field.label}", hide_input=True, default=field.default or "")
        else:
            value = typer.prompt(f"  {field.label}", default=field.default or "")
        if not value.strip():
            console.print(f"[yellow]跳过: {field.label} 未填写[/yellow]")
            raise typer.Exit(1)
        values[field.key] = value.strip()

    # 写入 config
    config = get_config()
    _apply_plugin_config(config, plugin, values)
    save_config(config)

    # dida 插件启用时自动安装 CLI，避免功能不可用
    if plugin.name == "dida" and values.get("enabled", "").lower() in ("1", "true", "yes", "on"):
        _install_dida_cli()

    console.print(f"\n[green]✓ 插件 {plugin.name} 配置已写入。[/green]")
    console.print("[yellow]⚠ 需要重启 server 生效：ethan server restart[/yellow]")


@app.command("remove")
def remove_plugin(
    name: str = typer.Argument(..., help="要移除的插件名称"),
) -> None:
    """移除/禁用插件（清除其配置）。"""
    plugin = PLUGIN_REGISTRY.get(name)
    if not plugin:
        console.print(f"[red]未知插件: {name}[/red]")
        raise typer.Exit(1)

    config = get_config()
    if not _is_enabled(config, plugin):
        console.print(f"[dim]插件 {name} 当前未启用，无需移除。[/dim]")
        raise typer.Exit()

    # 清除配置
    _clear_plugin_config(config, plugin)
    save_config(config)

    console.print(f"[green]✓ 插件 {name} 已移除。[/green]")
    console.print("[yellow]⚠ 需要重启 server 生效：ethan server restart[/yellow]")


# ── 辅助函数 ────────────────────────────────────────────────────────────────────

def _is_enabled(config, plugin: _PluginDef) -> bool:
    """检测插件是否已启用（配置字段有值）。"""
    obj = _resolve_config_obj(config, plugin.config_path)
    if obj is None:
        return False
    # 有显式 enabled 开关的插件以开关为准：否则带非空默认值的附加字段
    # （如 github 的 ci_scope="mine"）会让插件在关闭状态下也显示为已启用。
    if any(f.key == "enabled" and f.boolean for f in plugin.fields):
        return bool(getattr(obj, "enabled", False))
    for field in plugin.fields:
        if getattr(obj, field.key, ""):
            return True
    return False


def _apply_plugin_config(config, plugin: _PluginDef, values: dict[str, str]) -> None:
    """将用户输入写入 config 对象。"""
    obj = _resolve_config_obj(config, plugin.config_path)
    if obj is None:
        return
    for key, val in values.items():
        if not hasattr(obj, key):
            continue
        field = next((f for f in plugin.fields if f.key == key), None)
        if field is not None and field.boolean:
            # boolean 字段：把 "true"/"false" 字符串转成真正的 bool，避免 pydantic 不校验直接落字符串
            setattr(obj, key, val.lower() in ("1", "true", "yes", "on"))
        else:
            setattr(obj, key, val)


def _clear_plugin_config(config, plugin: _PluginDef) -> None:
    """清除插件配置字段。"""
    obj = _resolve_config_obj(config, plugin.config_path)
    if obj is None:
        return
    for field in plugin.fields:
        if not hasattr(obj, field.key):
            continue
        if field.boolean:
            # boolean 字段清空时置 False；若置空字符串 ""，重载 config 时
            # pydantic 走 bool_parsing 校验会直接 ValidationError，导致整个配置加载崩溃。
            setattr(obj, field.key, False)
        else:
            # 清空后回到插件字段声明里的默认值（如 github 的 ci_scope="mine"），
            # 避免写入 "" 让 Literal 字段在下次加载时校验失败。
            setattr(obj, field.key, field.default or "")


def _resolve_config_obj(config, path: str):
    """按点分路径解析到 config 子对象。如 "tools.web_search" → config.tools.web_search"""
    obj = config
    for part in path.split("."):
        obj = getattr(obj, part, None)
        if obj is None:
            return None
    return obj


def _install_dida_cli(on_log=None) -> bool:
    """确保 dida-cli 已安装；缺失时自动 npm install -g。返回是否可用。"""
    def emit(line: str) -> None:
        if on_log is None:
            return
        try:
            on_log(line)
        except Exception:  # noqa: BLE001
            pass

    if shutil.which("dida"):
        emit("dida-cli 已安装")
        console.print("[green]✓ dida-cli 已安装。[/green]")
        return True
    if not shutil.which("npm"):
        emit("未找到 npm，无法自动安装 dida-cli")
        console.print("[red]未找到 npm，无法自动安装 dida-cli。[/red]")
        console.print("  可手动安装：npm install -g @suibiji/dida-cli")
        return False
    emit(f"正在安装 dida-cli（npm install -g {_DIDA_NPM_PKG}）…")
    console.print("[yellow]未检测到 dida-cli，正在自动安装（npm install -g @suibiji/dida-cli）...[/yellow]")
    import threading

    try:
        proc = subprocess.Popen(
            ["npm", "install", "-g", _DIDA_NPM_PKG],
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
                    emit(line)

        reader = threading.Thread(target=_reader, daemon=True)
        reader.start()
        try:
            proc.wait(timeout=300)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=5)
            emit("dida-cli 安装超时")
            console.print("[red]dida-cli 安装超时（300s）[/red]")
            return False
        reader.join(timeout=5)
        output = "\n".join(lines)
    except Exception as e:  # noqa: BLE001
        emit(f"dida-cli 安装失败：{e}")
        console.print(f"[red]dida-cli 安装失败：{e}[/red]")
        return False
    if proc.returncode != 0:
        tail = output.strip()[-400:]
        emit(f"dida-cli 安装失败：{tail}" if tail else "dida-cli 安装失败")
        console.print(f"[red]dida-cli 安装失败：\n{tail}[/red]")
        return False
    if shutil.which("dida"):
        emit("dida-cli 安装成功")
        console.print("[green]✓ dida-cli 安装成功。[/green]")
        return True
    emit("dida-cli 已安装但未在 PATH 中")
    console.print("[yellow]dida-cli 已安装但未在 PATH 中，请确认 npm 全局 bin 目录已加入 PATH。[/yellow]")
    return False
