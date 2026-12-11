"""setup 交互式 TUI 控件：箭头选择器与配置字段编辑器。

从 commands/setup.py 抽出的纯交互控件，只依赖 rich console 与 prompt_toolkit，
不反向依赖 setup 的菜单/安装逻辑，避免循环导入。
"""
from __future__ import annotations

from rich.console import Console

console = Console()


def _arrow_select(title: str, options: list[tuple[str, str]]) -> str | None:
    """箭头上下选择、回车确认的交互选择器。

    options: [(label, value), ...]
    返回选中的 value，Esc/q 返回 None。
    """
    import os

    os.system("clear" if os.name != "nt" else "cls")

    from prompt_toolkit.application import Application
    from prompt_toolkit.formatted_text import FormattedText
    from prompt_toolkit.key_binding import KeyBindings
    from prompt_toolkit.layout import HSplit, Layout, Window
    from prompt_toolkit.layout.controls import FormattedTextControl
    from prompt_toolkit.styles import Style

    sel = [0]
    result: list[str | None] = [None]

    kb = KeyBindings()

    @kb.add("up")
    @kb.add("k")
    def _up(event):
        sel[0] = (sel[0] - 1) % len(options)

    @kb.add("down")
    @kb.add("j")
    def _down(event):
        sel[0] = (sel[0] + 1) % len(options)

    @kb.add("enter")
    def _enter(event):
        result[0] = options[sel[0]][1]
        event.app.exit()

    @kb.add("escape")
    @kb.add("q")
    def _quit(event):
        result[0] = None
        event.app.exit()

    style = Style.from_dict({
        "title": "bold cyan",
        "arrow": "bold cyan",
        "selected": "bold",
        "dim": "dim",
    })

    def _get_text():
        lines: list[tuple[str, str]] = []
        lines.append(("class:title", f"  {title}\n"))
        lines.append(("", "\n"))
        for i, (label, _) in enumerate(options):
            if i == sel[0]:
                lines.append(("class:arrow", "  ❯ "))
                lines.append(("class:selected", f"{label}\n"))
            else:
                lines.append(("", "    "))
                lines.append(("class:dim", f"{label}\n"))
            lines.append(("", "\n"))  # 选项间空一行
        lines.append(("class:dim", "  ↑/↓ 选择  Enter 确认  Esc 返回"))
        return FormattedText(lines)

    layout = Layout(HSplit([
        Window(content=FormattedTextControl(_get_text), wrap_lines=True),
    ]))

    app_pt = Application(layout=layout, key_bindings=kb, style=style, full_screen=False)
    app_pt.run()
    return result[0]



def _format_value(val, kind: str) -> str:
    """格式化配置值用于显示。"""
    if val is None:
        return "(空)"
    if kind == "bool":
        return "开" if val else "关"
    return str(val)


def _edit_field(field, cur_val, config):
    """根据字段类型选择合适的编辑方式。返回新值或 None（取消）。"""
    if field.kind == "bool":
        return _toggle_bool(field, cur_val)
    elif field.kind == "choice":
        return _select_choice(field, cur_val)
    else:
        return _input_value(field, cur_val)


def _toggle_bool(field, cur_val: bool):
    """bool 类型：左右箭头切换。"""
    import os

    from prompt_toolkit.application import Application
    from prompt_toolkit.formatted_text import FormattedText
    from prompt_toolkit.key_binding import KeyBindings
    from prompt_toolkit.layout import HSplit, Layout, Window
    from prompt_toolkit.layout.controls import FormattedTextControl
    from prompt_toolkit.styles import Style

    os.system("clear" if os.name != "nt" else "cls")

    val = [bool(cur_val)]
    result = [None]

    kb = KeyBindings()

    @kb.add("left")
    @kb.add("right")
    @kb.add("h")
    @kb.add("l")
    def _toggle(event):
        val[0] = not val[0]

    @kb.add("enter")
    def _confirm(event):
        result[0] = val[0]
        event.app.exit()

    @kb.add("escape")
    @kb.add("q")
    def _cancel(event):
        event.app.exit()

    style = Style.from_dict({
        "title": "bold cyan", "on": "green bold", "off": "dim", "hint": "dim",
    })

    def _render():
        lines = [
            ("class:title", f"  {field.label}\n"),
            ("", "\n"),
            ("", "  "),
        ]
        if val[0]:
            lines.append(("class:on", "  ● 开  "))
            lines.append(("class:off", "  ○ 关  "))
        else:
            lines.append(("class:off", "  ○ 开  "))
            lines.append(("class:on", "  ● 关  "))
        lines.append(("", "\n\n"))
        lines.append(("class:hint", "  ←/→ 切换  Enter 确认  Esc 取消"))
        return FormattedText(lines)

    layout = Layout(HSplit([Window(content=FormattedTextControl(_render), wrap_lines=True)]))
    Application(layout=layout, key_bindings=kb, style=style, full_screen=False).run()
    return result[0]


def _select_choice(field, cur_val):
    """choice 类型：如果选项 ≤ 3 个用左右切换，否则用上下选择。"""
    choices = field.choices
    if not choices:
        return None

    if len(choices) <= 3:
        return _cycle_choice(field, cur_val, choices)
    else:
        options = [(c, c) for c in choices]
        selected = _arrow_select(field.label, options)
        return selected


def _cycle_choice(field, cur_val, choices: list[str]):
    """≤3 个选项用左右箭头循环切换。"""
    import os

    from prompt_toolkit.application import Application
    from prompt_toolkit.formatted_text import FormattedText
    from prompt_toolkit.key_binding import KeyBindings
    from prompt_toolkit.layout import HSplit, Layout, Window
    from prompt_toolkit.layout.controls import FormattedTextControl
    from prompt_toolkit.styles import Style

    os.system("clear" if os.name != "nt" else "cls")

    idx = [choices.index(cur_val) if cur_val in choices else 0]
    result = [None]

    kb = KeyBindings()

    @kb.add("left")
    @kb.add("h")
    def _prev(event):
        idx[0] = (idx[0] - 1) % len(choices)

    @kb.add("right")
    @kb.add("l")
    def _next(event):
        idx[0] = (idx[0] + 1) % len(choices)

    @kb.add("enter")
    def _confirm(event):
        result[0] = choices[idx[0]]
        event.app.exit()

    @kb.add("escape")
    @kb.add("q")
    def _cancel(event):
        event.app.exit()

    style = Style.from_dict({
        "title": "bold cyan", "active": "bold green", "inactive": "dim", "hint": "dim",
    })

    def _render():
        lines = [
            ("class:title", f"  {field.label}\n"),
            ("", "\n"),
            ("", "  "),
        ]
        for i, c in enumerate(choices):
            if i == idx[0]:
                lines.append(("class:active", f"  ● {c}  "))
            else:
                lines.append(("class:inactive", f"  ○ {c}  "))
        lines.append(("", "\n\n"))
        lines.append(("class:hint", "  ←/→ 切换  Enter 确认  Esc 取消"))
        return FormattedText(lines)

    layout = Layout(HSplit([Window(content=FormattedTextControl(_render), wrap_lines=True)]))
    Application(layout=layout, key_bindings=kb, style=style, full_screen=False).run()
    return result[0]


def _input_value(field, cur_val):
    """str/int 类型：进入文本输入。"""
    import os

    from prompt_toolkit import prompt as pt_prompt

    os.system("clear" if os.name != "nt" else "cls")

    console.print(f"  [bold cyan]{field.label}[/bold cyan]")
    if field.desc:
        console.print(f"  [dim]{field.desc}[/dim]")
    console.print(f"  [dim]当前值: {cur_val if cur_val is not None else '(空)'}[/dim]")
    console.print()

    try:
        raw = pt_prompt("  新值 (留空取消): ", default=str(cur_val) if cur_val is not None else "")
    except (EOFError, KeyboardInterrupt):
        return None

    raw = raw.strip()
    if not raw or raw == str(cur_val):
        return None

    # 类型转换
    from ethan.core.config_schema import coerce
    try:
        return coerce(field, raw)
    except ValueError as e:
        console.print(f"  [red]{e}[/red]")
        return None
