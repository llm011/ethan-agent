"""Markdown 输出格式约束必须真的注入 system prompt。

背景是用户实测的两个现象，都不是前端 bug：

1. **表格渲染不出来**：模型输出
   `| 顺序 岗位 链接|---|--|--|| 1 Java... | http://... |`
   ——表头单元格没用 `|` 隔开、没有独立的分隔行、多行粘成一行。
   用 remark-parse + remark-gfm 实测这类文本解析结果是三个普通段落，
   根本没有 table 节点，所以前端「渲染不出来」是必然的。
2. **链接里的斜杠丢失**：工具结果里的 URL 是完整的
   `https://jobs.bytedance.com/experienced/position/<id>/detail`，
   但模型在正文里凭记忆重打，写成 `/experiencedposition<id>/detail`（两处 `/` 都没了），
   用户点开 404；用户指出后模型重发仍然错，因为每次都是重新手打。

这两条只能靠 prompt 约束（模型侧行为），所以这里钉住约束本身存在、且在真实 prompt 里。
"""
from __future__ import annotations

import asyncio

from ethan.core.system_prompt import _markdown_format_protocol


def test_markdown_format_protocol_has_table_shape():
    """必须给出合法表格的最小形态，含分隔行。"""
    text = _markdown_format_protocol()
    assert "| 列1 | 列2 |" in text
    assert "| --- | --- |" in text
    assert "分隔行" in text
    assert "缺分隔行" in text


def test_markdown_format_protocol_demands_verbatim_url_copy():
    """必须明确要求 URL 逐字复制，并给出斜杠丢失这个具体反例。"""
    text = _markdown_format_protocol()
    assert "逐字复制" in text
    assert "experienced/position" in text, "反例要写对，否则模型会照抄错的形态"
    assert "experiencedposition" in text, "反例要写对，否则模型会照抄错的形态"
    assert "<url_fidelity>" in text
    assert "<markdown_format>" in text


def test_protocol_blocks_reach_real_system_prompt():
    """不能只定义了函数却没接进 prompt——历史上出现过「模块写了但没接线」。"""
    from ethan.interface.routers.settings import system_prompt_preview

    prompt = asyncio.run(system_prompt_preview())["system_prompt"]
    assert prompt.count("<markdown_format>") == 1
    assert prompt.count("<url_fidelity>") == 1
    # 每个块只应出现一次（重复会被 test_prompt_budget 的重复块检查抓到）
    assert prompt.count("</markdown_format>") == 1
    assert prompt.count("</url_fidelity>") == 1
