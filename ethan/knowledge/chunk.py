"""Paragraph-preserving Markdown chunks; no vault writes or model downloads."""
import re
from collections import Counter
from dataclasses import dataclass
from typing import Callable


@dataclass(frozen=True)
class Chunk:
    ordinal: int
    paragraph: int
    section: tuple[str, ...]
    text: str
    embedding_text: str


def keywords(text: str) -> Counter[str]:
    """Latin words and Chinese bigrams (single characters remain searchable)."""
    terms: list[str] = re.findall(r"[a-z0-9_]+", text.lower())
    for run in re.findall(r"[㐀-鿿]+", text):
        terms.extend(run[i:i + 2] for i in range(len(run) - 1))
        if len(run) == 1:
            terms.append(run)
    return Counter(terms)


def token_counter() -> Callable[[str], int]:
    """Use the untruncated BGE tokenizer, otherwise conservative UTF-8 bytes.

    Unlike the memory heuristic, this cannot underestimate a huge unspaced word.
    Returning body token counts reserves CLS/SEP separately in chunk_markdown.
    """
    from ethan.memory.embeddings import _resolve_tokenizer_path

    path = _resolve_tokenizer_path()
    if path is not None:
        try:
            from tokenizers import Tokenizer
            tok = Tokenizer.from_file(str(path))
            tok.no_truncation()
            return lambda text: len(tok.encode(text, add_special_tokens=False).ids)
        except (ImportError, OSError, ValueError):
            pass
    return lambda text: len(text.encode("utf-8"))


def _prefix(text: str, budget: int, count: Callable[[str], int]) -> str:
    low, high = 0, len(text)
    while low < high:
        middle = (low + high + 1) // 2
        if count(text[:middle]) <= budget:
            low = middle
        else:
            high = middle - 1
    # Verify: tokenizer counts need not be strictly monotonic at word boundaries.
    while low and count(text[:low]) > budget:
        low -= 1
    return text[:low]


def chunk_markdown(text: str, *, count_tokens: Callable[[str], int] | None = None,
                   max_tokens: int = 512) -> list[Chunk]:
    """One paragraph per chunk, splitting only oversized paragraphs.

    Heading ancestry and paragraph index survive splitting. Ordinals encode
    adjacency, including across headings. max_tokens includes two special tokens.
    count_tokens, when supplied, MUST count without truncation/special tokens.
    """
    if not 8 <= max_tokens <= 512:
        raise ValueError("max_tokens must be between 8 and 512")
    count = count_tokens or token_counter()
    budget = max_tokens - 2
    sections: list[str] = []
    paragraphs: list[tuple[tuple[str, ...], str]] = []
    pending: list[str] = []
    fence: str | None = None

    def flush() -> None:
        if pending:
            paragraphs.append((tuple(sections), "\n".join(pending).strip()))
            pending.clear()

    for line in text.splitlines():
        marker = re.match(r"^\s{0,3}(`{3,}|~{3,})", line)
        if marker:
            value = marker.group(1)
            if fence is None:
                fence = value
            elif value[0] == fence[0] and len(value) >= len(fence):
                fence = None
            pending.append(line)
            continue
        heading = re.match(r"^\s{0,3}(#{1,6})\s+(.+?)\s*#*\s*$", line)
        if heading and fence is None:
            flush()
            level = len(heading.group(1))
            sections = sections[:level - 1]
            sections.append(heading.group(2))
        elif not line.strip() and fence is None:
            flush()
        else:
            pending.append(line)
    flush()
    chunks: list[Chunk] = []
    for paragraph, (section, body) in enumerate(paragraphs):
        heading = _prefix(" > ".join(section), max(1, budget // 4), count)
        prefix = heading + "\n\n" if heading else ""
        while body:
            piece = _prefix(body, budget - count(prefix), count)
            while piece and count(prefix + piece) > budget:
                piece = piece[:-1]
            if not piece:
                raise ValueError("token counter cannot fit one character in a chunk")
            chunks.append(Chunk(len(chunks), paragraph, section, piece, prefix + piece))
            body = body[len(piece):]
    return chunks
