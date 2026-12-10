"""Schedule label normalization shared by API, tools and persisted jobs."""
MAX_TAGS = 10
MAX_TAG_LENGTH = 32


def normalize_tags(tags: list[str] | None) -> list[str]:
    """Trim, omit blanks, deduplicate (case-sensitive); reject oversized input."""
    if tags is None:
        return []
    if not isinstance(tags, list) or any(not isinstance(tag, str) for tag in tags):
        raise ValueError("Tags must be an array of strings")
    result = []
    for raw in tags:
        tag = raw.strip()
        if not tag:
            continue
        if len(tag) > MAX_TAG_LENGTH:
            raise ValueError(f"Each tag must be at most {MAX_TAG_LENGTH} characters")
        if any(ord(char) < 32 or ord(char) == 127 for char in tag):
            raise ValueError("Tags must not contain control characters")
        if tag not in result:
            result.append(tag)
        if len(result) > MAX_TAGS:
            raise ValueError(f"At most {MAX_TAGS} tags are allowed")
    return result
