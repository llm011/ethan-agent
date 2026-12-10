"""Exact per-round wire message persistence and protocol-safe replay."""
from dataclasses import asdict

from ethan.providers.base import Message, ToolCall


def wire_message(message: Message) -> dict:
    return {
        "role": message.role, "content": message.content,
        "reasoning": message.reasoning or "",
        "tool_calls": [asdict(call) for call in message.tool_calls],
        "tool_call_id": message.tool_call_id,
        "images": message.images or [], "files": message.files,
    }


def image_reference(image) -> dict:
    """Durable stand-in for an image payload: keeps shape and size, drops base64."""
    if not isinstance(image, dict):
        return {"omitted": True}
    reference = {"omitted": True, "media_type": image.get("media_type", "")}
    data = image.get("data")
    if isinstance(data, str):
        reference["base64_chars"] = len(data)
    return reference


def checkpoint_wire_message(message) -> dict:
    """Wire shape for run checkpoints: image payloads become references.

    A checkpoint is rewritten in full on every tool event, so one base64
    screenshot in the transcript multiplies into hundreds of megabytes of
    SQLite writes on a large sessions.db. The write lock is database-wide in
    DELETE journal mode, so those writes starve every other writer until
    in-flight runs die on "database is locked" and their placeholder rows stay
    `running` forever. Structure (roles, tool calls, results, pairing) is kept;
    only the payload is dropped, and restore_wire() skips references.
    """
    wire = wire_message(message) if isinstance(message, Message) else dict(message)
    wire["images"] = [image_reference(image) for image in wire.get("images") or []]
    return wire


def _restorable_images(images) -> list:
    """Drop only checkpoint references; every other image shape replays untouched.

    Path-format entries ({"path", "media_type"} from _persist_images_to_disk)
    carry no `data` and are resolved later by _resolve_images_for_llm, so they
    must survive restore_wire().
    """
    return [img for img in (images or []) if not (isinstance(img, dict) and img.get("omitted"))]


def restore_wire(messages: list[dict]) -> list[Message]:
    return [Message(
        role=m["role"], content=m.get("content", ""), reasoning=m.get("reasoning") or None,
        tool_calls=[ToolCall(**c) for c in m.get("tool_calls", [])],
        tool_call_id=m.get("tool_call_id"), images=_restorable_images(m.get("images")),
        files=m.get("files"),
    ) for m in messages]


def complete_wire(messages: list[dict]) -> list[dict]:
    """Only return protocol-valid rounds, never invented results for uncertain calls."""
    result = []
    index = 0
    while index < len(messages):
        message = messages[index]
        calls = message.get("tool_calls") or []
        if message.get("role") == "assistant" and calls:
            ids = {c["id"] for c in calls}
            tools = []
            pos = index + 1
            while pos < len(messages) and messages[pos].get("role") == "tool":
                tools.append(messages[pos])
                pos += 1
            if {m.get("tool_call_id") for m in tools} == ids and len(tools) == len(ids):
                result.extend([message, *tools])
            index = pos
        else:
            if message.get("role") != "tool":
                result.append(message)
            index += 1
    return result
