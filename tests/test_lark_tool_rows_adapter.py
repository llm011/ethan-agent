"""旧 post rows 是唯一样式决策源；Card adapter 只翻译格式。"""
import pytest

from ethan.interface.channels.lark import progress
from ethan.interface.channels.lark.progress import ProgressCard, _Call
from ethan.interface.channels.lark.render import _build_tool_elements, _tool_post_rows_to_card_elements
from ethan.interface.channels.lark.tool_trace import TOOL_DISPLAY, format_tool_trace

LEGACY_DISPLAY = {
    "shell": "💻 terminal", "rg_search": "🔍 search", "fd_find": "🔍 find",
    "file_read": "📖 read_file", "file_write": "✏️ write_file", "file_list": "📁 list_files",
    "web_search": "🔍 web_search", "web_fetch": "🌐 web_fetch",
    "knowledge_search": "🧠 knowledge_search", "knowledge_add": "💾 knowledge_add",
    "memory_write": "🧠 memory_write", "procedure_write": "📝 procedure_write",
    "profile_update": "👤 profile_update", "skill_create": "✨ skill_create",
    "skill_read": "📖 skill_read", "skill_list": "📋 skill_list",
    "schedule_create": "⏰ schedule_create", "schedule_list": "⏰ schedule_list",
    "schedule_remove": "⏰ schedule_remove", "progress_note": "📣 进展",
}


def test_complete_legacy_mapping():
    assert TOOL_DISPLAY == LEGACY_DISPLAY


@pytest.mark.parametrize("name,display", [*LEGACY_DISPLAY.items(), ("new_tool", "🔧 new_tool")])
def test_all_display_names_use_legacy_bold_rows(name, display):
    rows = _build_tool_elements(format_tool_trace(name, state="done"))
    assert rows[0][0]["style"] == ["bold"]
    content = _tool_post_rows_to_card_elements(rows, decode_literals=True)[0]["content"]
    assert content.startswith("**" + display.replace("_", "\\_") + "**")


@pytest.mark.parametrize("args,intent", [
    ("command=curl example", "check"), ("path=(nested)_file", "check_(a)_b"),
    ("path=(nested)_file", ""), ("", "intent_under_score"), ("", ""),
    ("thinking...", "thinking..."),
])
def test_format_protects_parser_delimiters(args, intent):
    rows = _build_tool_elements(format_tool_trace("shell", args, intent, state="done"))
    assert rows[0][0] == {"tag": "text", "text": "💻 terminal", "style": ["bold"]}
    assert len(rows) == 2
    card = _tool_post_rows_to_card_elements(rows, decode_literals=True)[0]["content"]
    escaped_args = args.replace("_", "\\_").replace("(", "\\(").replace(")", "\\)")
    escaped_intent = intent.replace("_", "\\_").replace("(", "\\(").replace(")", "\\)")
    if intent:
        assert f"*{escaped_intent}*" in card
    if args:
        assert escaped_args in card
    assert card.endswith("*✓ 0ms*")


@pytest.mark.parametrize("legacy", [
    "**💻 terminal** · _check_ (command=curl)\n✓ 42ms · ok",
    "**💻 terminal** · command=(nested)_file\n✓ 1.2s",
    "**🌐 web_fetch**\n✗ 2.0s · failed\\nline2\\nline3",
    "🤔 thinking...\n---\n**⏰ schedule_list**\n✓ 0ms",
])
def test_adapter_matches_original_rows_without_reparsing(legacy):
    rows = _build_tool_elements(legacy)
    elements = _tool_post_rows_to_card_elements(rows)
    assert sum(e["tag"] == "hr" for e in elements) == sum(r[0]["tag"] == "hr" for r in rows)
    content = "\n".join(e.get("content", "") for e in elements)
    for row in rows:
        for item in row:
            if item["tag"] == "hr":
                continue
            if item["tag"] == "code_block":
                assert "```plain\n" + item["text"] + "\n```" in content
            elif item.get("style") == ["italic"]:
                assert "*" + item["text"] + "*" in content
            elif item.get("style") == ["bold"]:
                assert "**" + item["text"].replace("_", "\\_") + "**" in content


def test_progress_consumes_original_parser_output(monkeypatch):
    original = _build_tool_elements
    seen = []

    def spy(text):
        rows = original(text)
        seen.append((text, rows))
        return rows

    monkeypatch.setattr(progress, "_build_tool_elements", spy)
    call = _Call("shell", "path=(a)_b", "read_file", 0, state="error",
                 result="failed\nsecond\nthird\n", ended=1.25)
    actual = ProgressCard("chat")._call_element(call, 3)
    assert len(seen) == 1
    assert seen[0][1][1] == [{"tag": "code_block", "language": "plain",
                             "text": "✗ 1.2s · failed\nsecond\nthird"}]
    assert actual == _tool_post_rows_to_card_elements(seen[0][1], decode_literals=True)[0]
    assert "```plain\n✗ 1.2s · failed\nsecond\nthird\n```" in actual["content"]


def test_adapter_obeys_rows_not_tool_or_result_prefix(monkeypatch):
    # Even a success event must render a code block if the parser returns one.
    rows = [[{"tag": "code_block", "language": "plain", "text": "arbitrary\nrow"}]]
    monkeypatch.setattr(progress, "_build_tool_elements", lambda _: rows)
    actual = ProgressCard("chat")._call_element(_Call("shell", "", "", 0, state="done"), 0)
    assert actual["content"] == "```plain\narbitrary\nrow\n```"


def test_backticks_cannot_close_adapter_fence():
    rows = [[{"tag": "code_block", "text": "failed\n```\n<at id=all>\n`````\nend"}]]
    content = _tool_post_rows_to_card_elements(rows)[0]["content"]
    assert content.startswith("``````plain\n") and content.endswith("\n``````")
    assert "\n```\n" in content and "\n`````\n" in content
    assert "<at" not in content


@pytest.mark.parametrize("state,limit", [("done", 80), ("error", 200)])
def test_legacy_result_limits_and_redaction_before_truncation(state, limit):
    text = format_tool_trace("shell", "token=SECRET " + "x" * 100, " ", state=state,
                             result_preview="Authorization: Bearer OTHER\n" + "r" * 300,
                             duration_ms=999)
    assert "SECRET" not in text and "OTHER" not in text
    rows = _build_tool_elements(text)
    result = rows[1][0]["text"]
    assert result.startswith(("✓" if state == "done" else "✗") + " 999ms · ")
    assert len(result.split(" · ", 1)[1]) == limit
    assert ("\n" in result) == (state == "error")
    assert rows[1][0].get("style") == (["italic"] if state == "done" else None)


def test_empty_preview_and_entity_round_trip():
    rows = _build_tool_elements(format_tool_trace("shell", "a(&#95;)_b", "a_(&)", state="done"))
    content = _tool_post_rows_to_card_elements(rows, decode_literals=True)[0]["content"]
    assert "&amp;\\#95;" in content
    assert "*a\\_\\(&amp;\\)*" in content
    assert content.endswith("*✓ 0ms*")
