"""Streaming text is delta data: never deduplicate by token content."""
import pytest

from ethan.core.stream_collector import StreamCollector
from ethan.providers.base import StreamChunk


@pytest.mark.parametrize("wrapped", [False, True])
@pytest.mark.parametrize("size", [1, 2, 7, 17, 200])
def test_chunk_boundaries_preserve_markdown_and_repeated_text(wrapped, size):
    text = ('一句话就是 **"喂饱大象，用金鱼来验收"**。\n\n'
            '- **大象**：上下文\n- **金鱼**：**只能看到文档**。\n- **你**：最终判断。\n\n'
            '1. **bootstrap**：README\n2. **drift report**：漂移\n\n'
            '`work/file.md`\n\n```python\nx = "哈哈哈哈"\n```\n'
            '| 项目 | 项目 |\n| --- | --- |\n| a | a |\n')
    collector = StreamCollector()
    emitted = []
    for offset in range(0, len(text), size):
        chunk = text[offset:offset + size]
        emitted.append(collector.feed(StreamChunk(content=chunk) if wrapped else chunk))
    assert ''.join(emitted) == text
    assert collector.full == text


def test_repeated_full_chunks_and_whitespace_are_legitimate():
    chunks = ['**', '大象', '**', '：', ' ', ' ', '哈哈', '哈哈', '\n', '\n', '好的，我来检查。', '好的，我来检查。']
    collector = StreamCollector()
    assert [collector.feed(chunk) for chunk in chunks] == chunks
    assert collector.full == ''.join(chunks)


def test_reasoning_delta_remains_separate():
    collector = StreamCollector()
    for _ in range(2):
        assert collector.feed(StreamChunk(content='**', reasoning='想')) == '**'
    assert collector.full == '****'
    assert collector.reasoning == '想想'
