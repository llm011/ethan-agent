"""DSML tag spacing regression: parsing only; never execute the shell command."""
import pytest
from test_stream_invoke_toolcall import (
    FakeStream,
    _chunk,
    _collect,
    _make_provider,
    _usage_chunk,
)

from ethan.providers._text_toolcalls import parse_dsml_tool_calls

COMMAND = (
    "cp ~/.ethan/db/memory.db ~/.ethan/db/memory.db.bak-$(date +%Y%m%d_%H%M)"
    " && ls -la ~/.ethan/db/memory.db.bak-* | tail -2"
)
MARKUP = (
    '<｜｜DSML｜｜ calls> <｜｜DSML｜｜ invoke name="shell"> '
    '<｜｜DSML｜｜ parameter name="command" string="true">'
    + COMMAND + '</｜｜DSML｜｜ parameter> '
    '<｜｜DSML｜｜ parameter name="intent" string="true">备份记忆库'
    '</｜｜DSML｜｜ parameter> </｜｜DSML｜｜ invoke> </｜｜DSML｜｜ calls>'
)


@pytest.mark.parametrize("spacing", ["", " ", "\t", "\n"])
@pytest.mark.parametrize("separator", ["｜", "|"])
def test_dsml_tag_spacing(spacing, separator):
    text = MARKUP.replace("｜｜ ", "｜｜" + spacing).replace("｜", separator)
    calls = parse_dsml_tool_calls(text)
    assert len(calls) == 1
    assert calls[0].name == "shell"
    assert calls[0].arguments == {"command": COMMAND, "intent": "备份记忆库"}


@pytest.mark.parametrize("piece_size", [1, 7, 17, 1000])
def test_spaced_dsml_stream_does_not_leak(piece_size):
    events = [_chunk("先备份记忆库。\n")]
    events += [_chunk(MARKUP[i:i + piece_size]) for i in range(0, len(MARKUP), piece_size)]
    events += [_chunk(finish_reason="stop"), _usage_chunk()]
    chunks = _collect(_make_provider([FakeStream(events)]))
    assert "".join(c.content for c in chunks).strip() == "先备份记忆库。"
    calls = [c for c in chunks if c.is_final][-1].tool_calls
    assert len(calls) == 1
    assert calls[0].name == "shell"
    assert calls[0].arguments == {"command": COMMAND, "intent": "备份记忆库"}
