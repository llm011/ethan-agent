"""检查点只持久化图片引用，绝不持久化 base64 载荷。

检查点每个工具事件都会整份重写。带截图的一轮曾把 30 张 base64 截图（≈17MB）
写进 run_checkpoints.state 与 messages.run_checkpoint，每个事件一次；
sessions.db 是 DELETE journal 模式，写锁全库排他，于是其他写入全部
`database is locked`，在途运行被打死、占位行永远停在 running。
"""
import asyncio
import json
import sqlite3

from ethan.core.run_checkpoint import RunCheckpointRecorder
from ethan.memory.session import SessionStore
from ethan.providers._transform import to_openai_messages
from ethan.providers.base import Message, ToolCall

SCREENSHOT = "iVBORw0KGgo" + "A" * 580_000


def test_checkpoint_persists_image_references_not_payloads(tmp_path):
    async def run():
        store = SessionStore(tmp_path / "s.db")
        await store.init()
        try:
            session = await store.create("fake")
            row = await store.save_message(session.id, Message("assistant", "", status="running"))
            recorder = RunCheckpointRecorder(store, session.id, row, [Message("user", "采集微信信息")])
            wire = []
            for index in range(30):
                call = ToolCall(f"call-{index}", "computer_use", {"action": "screenshot"})
                wire.append(Message("assistant", "", tool_calls=[call]))
                await recorder({"kind": "prepared", "iter": index + 1, "messages": wire})
                result = Message("tool", "Screenshot taken.", tool_call_id=call.id,
                                 images=[{"data": SCREENSHOT, "media_type": "image/png"}])
                wire.append(result)
                await recorder({"kind": "finished", "iter": index + 1, "messages": wire,
                                "tool_call": call, "result": result})

            with sqlite3.connect(str(tmp_path / "s.db")) as db:
                state, legacy = db.execute(
                    "SELECT (SELECT state FROM run_checkpoints WHERE message_id=?), "
                    "run_checkpoint FROM messages WHERE id=?",
                    (row, row),
                ).fetchone()
            # 30 张截图 ≈ 17MB base64：落库内容必须只剩结构。
            for encoded in (state, legacy):
                assert len(encoded) < 200_000, len(encoded)
                assert "iVBORw0KGgo" not in encoded
            tool_images = [m["images"] for m in json.loads(state)["transcript"] if m["role"] == "tool"]
            assert len(tool_images) == 30
            assert all(
                images == [{"omitted": True, "media_type": "image/png", "base64_chars": len(SCREENSHOT)}]
                for images in tool_images
            )

            # 结构化事实与配对不受影响。
            checkpoint = await store.load_run_checkpoint(row)
            assert checkpoint["phase"] == "finished"
            assert checkpoint["inflight"] == []
            assert len(checkpoint["completed_steps"]) == 30
            restored = (await store.load_wire_transcripts(session.id))[row]
            assert [m.tool_call_id for m in restored if m.role == "tool"] == [
                f"call-{index}" for index in range(30)
            ]
            # 引用不能漏进恢复结果，否则 provider 转换会在 img["data"] 上炸。
            assert all(message.images == [] for message in restored)
            to_openai_messages(restored, True, True)
        finally:
            await store.close()

    asyncio.run(run())


def test_final_wire_transcript_still_keeps_image_payloads(tmp_path):
    """终态 wire 只写一次，不受检查点瘦身影响：已完成轮次的截图仍可回看。"""
    async def run():
        store = SessionStore(tmp_path / "s.db")
        await store.init()
        try:
            session = await store.create("fake")
            message = Message("assistant", "done")
            message._wire_transcript = [
                Message("assistant", "", tool_calls=[ToolCall("call-1", "computer_use", {})]),
                Message("tool", "Screenshot taken.", tool_call_id="call-1",
                        images=[{"data": SCREENSHOT, "media_type": "image/png"}]),
            ]
            row = await store.save_message(session.id, message)
            restored = (await store.load_wire_transcripts(session.id))[row]
            assert restored[1].images == [{"data": SCREENSHOT, "media_type": "image/png"}]
        finally:
            await store.close()

    asyncio.run(run())


def test_restore_keeps_path_format_images(tmp_path):
    """path 格式图片（_persist_images_to_disk 产出）没有 data，恢复时必须原样保留。"""
    async def run():
        store = SessionStore(tmp_path / "s.db")
        await store.init()
        try:
            session = await store.create("fake")
            message = Message("assistant", "done")
            message._wire_transcript = [
                Message("assistant", "", tool_calls=[ToolCall("call-1", "read", {})]),
                Message("tool", "ok", tool_call_id="call-1",
                        images=[{"path": "s/1.png", "media_type": "image/png"}]),
            ]
            row = await store.save_message(session.id, message)
            restored = (await store.load_wire_transcripts(session.id))[row]
            assert restored[1].images == [{"path": "s/1.png", "media_type": "image/png"}]
        finally:
            await store.close()

    asyncio.run(run())


def test_restore_wire_drops_only_checkpoint_references():
    from ethan.core.wire_transcript import restore_wire

    restored = restore_wire([{
        "role": "tool", "content": "x", "tool_call_id": "c",
        "images": [
            {"omitted": True, "media_type": "image/png", "base64_chars": 580_000},
            {"path": "s/1.png", "media_type": "image/png"},
            {"data": "AAAA", "media_type": "image/png"},
        ],
    }])
    assert restored[0].images == [
        {"path": "s/1.png", "media_type": "image/png"},
        {"data": "AAAA", "media_type": "image/png"},
    ]
