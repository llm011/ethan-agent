"""锁住旧工具解析器的已有边界行为，迁移只适配输出格式。"""
from ethan.interface.channels.lark.render import _build_tool_elements


def test_legacy_intent_and_args_styles():
    rows = _build_tool_elements('**💻 terminal** · _探文章可访问性_ (command=curl example)\n✓ 27.9s · 302')
    assert rows[0] == [
        {"tag": "text", "text": "💻 terminal", "style": ["bold"]},
        {"tag": "text", "text": " · "},
        {"tag": "text", "text": "探文章可访问性", "style": ["italic"]},
        {"tag": "text", "text": " (command=curl example)"},
    ]
    assert rows[1] == [{"tag": "text", "text": "✓ 27.9s · 302", "style": ["italic"]}]


def test_legacy_error_newlines_and_backtick_trim():
    rows = _build_tool_elements('`✗ 200ms · error\\nsecond line`')
    assert rows == [[{"tag": "code_block", "language": "plain", "text": "✗ 200ms · error\nsecond line"}]]


def test_legacy_no_intent_and_complex_args_are_plain():
    rows = _build_tool_elements('**🌐 web_fetch** · url=https://example.com/a_(b)')
    assert rows[0] == [
        {"tag": "text", "text": "🌐 web_fetch", "style": ["bold"]},
        {"tag": "text", "text": " · url=https://example.com/a_(b)"},
    ]


def test_legacy_thinking_separator_empty_rows():
    rows = _build_tool_elements('🤔 thinking...\n---\n\n✓ 500ms')
    assert rows[0] == [{"tag": "text", "text": "🤔 thinking...", "style": ["italic"]}]
    assert rows[1] == [{"tag": "hr"}]
    assert rows[2] == [{"tag": "text", "text": ""}]
    assert rows[3] == [{"tag": "text", "text": "✓ 500ms", "style": ["italic"]}]
