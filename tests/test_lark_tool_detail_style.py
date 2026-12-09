"""外层布局不变，展开工具明细恢复两行旧样式。"""
import pytest

from ethan.interface.channels.lark.progress import ProgressCard, _Call, _safe


@pytest.mark.parametrize("name,display", [
    ("shell", "💻 terminal"), ("web_fetch", "🌐 web\\_fetch"),
    ("knowledge_search", "🧠 knowledge\\_search"),
])
def test_compact_tool_details(name, display):
    call = _Call(name, "command=curl example", "探文章可访问性", 0, state="done", result="302", ended=27.9)
    element = ProgressCard("chat")._call_element(call, 100)
    content = element["content"]
    assert element["tag"] == "markdown"
    assert content.startswith(f"**{display}** · *探文章可访问性* \\(command=curl example\\)")
    assert content.endswith("  \n*✓ 27.9s · 302*")
    assert content.count("\n") == 1
    assert all(label not in content for label in ["目的：", "参数：", "结果："])


@pytest.mark.parametrize("state,label", [("running", "进行中"), ("cancelled", "已取消"), ("interrupted", "已中断"), ("error", "✗")])
def test_status_and_milliseconds(state, label):
    call = _Call("shell", "", "", 0, state=state, result="", ended=.25 if state != "running" else None)
    content = ProgressCard("chat")._call_element(call, .25)["content"]
    assert label in content and "250ms" in content


def test_dynamic_content_sanitized_and_escaped():
    call = _Call("shell", _safe("token=SECRET " + "a" * 100), _safe("<at id=all>**fake**"), 0,
                 state="done", result=_safe("Authorization: Bearer OTHER\nline2", result=True), ended=1)
    content = ProgressCard("chat")._call_element(call, 3)["content"]
    assert "SECRET" not in content and "OTHER" not in content
    assert "<at" not in content and "**fake**" not in content
    assert "OTHER" not in content and " line2" in content
    assert "…" in content
    assert content.count("\n") == 1
