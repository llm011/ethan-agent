"""终态 wire/checkpoint 清理：压缩大字段、保留续跑与 schedule 依赖的不变量。

不变式：
- 保存路径不变：终态保存时仍保留完整图片 payload（见 test_checkpoint_image_payloads）
- 事后清理：所有 message_wire_transcripts 的 base64 图片 → omitted 引用，path 图片保留
- 终态（completed/stopped）检查点只留 open_questions（及 phase/compacted）；
  没有未解决 open_questions 时 run_checkpoints 行删除、messages.run_checkpoint 清空
- 未定稿（interrupted/running/waiting）检查点保留全部字段与 transcript，仅剥离图片载荷
- 幂等，且 load_wire_transcripts/restore_wire/load_run_checkpoint 仍可读
"""

from __future__ import annotations

import asyncio
import json
import sqlite3

from ethan.memory.session import SessionStore
from ethan.providers.base import Message, ToolCall

SCREENSHOT = "A" * 20000


async def _mk(
    store,
    session_id: str,
    status: str,
    *,
    wire: bool = True,
    open_questions: list | None = None,
    legacy_checkpoint: bool = True,
    with_wire_table: bool = True,
):
    await store.create_with_id(session_id, model="m", source="web", mode="")
    msg = Message("assistant", "done", status=status)
    if wire:
        msg._wire_transcript = [
            Message("assistant", "", tool_calls=[ToolCall("call-1", "computer_use", {})]),
            Message(
                "tool", "Screenshot taken.", tool_call_id="call-1",
                images=[
                    {"data": SCREENSHOT, "media_type": "image/png"},
                    {"path": "s/1.png", "media_type": "image/png"},
                ],
            ),
        ]
    row = await store.save_message(session_id, msg)
    state = {
        "version": 2,
        "goal": "g",
        "iteration": 3,
        "phase": "interrupted" if status != "completed" else "completed",
        "completed_steps": ["a"],
        "todos": [{"text": "t"}],
        "artifacts": [],
        "inflight": [{"tool": "x"}],
        "transcript": [
            {"role": "assistant", "content": "hi"},
            {
                "role": "tool", "content": "shot", "tool_call_id": "call-1",
                "images": [
                    {"data": SCREENSHOT, "media_type": "image/png"},
                    {"path": "s/1.png", "media_type": "image/png"},
                ],
            },
        ],
        "open_questions": open_questions or [],
    }
    await store.persist_run_checkpoint(session_id, row, state)
    if legacy_checkpoint:
        await store.save_run_checkpoint(row, state)
    if not with_wire_table:
        await store._db.execute(
            "DELETE FROM message_wire_transcripts WHERE message_id=?", (row,)
        )
        await store._db.commit()
    return row


async def _run(work, tmp_path):
    store = SessionStore(tmp_path / "s.db")
    await store.init()
    try:
        return await work(store)
    finally:
        await store.close()


def test_cleanup_strips_terminal_and_pending(tmp_path):
    async def work(store):
        done = await _mk(store, "done", "completed",
                         open_questions=[{"question": "q1", "resolved": False}])
        empty_done = await _mk(store, "empty-done", "completed")
        waiting = await _mk(
            store, "waiting", "interrupted",
            open_questions=[{"question": "q2", "resolved": False}],
        )
        running = await _mk(store, "running", "running")

        stats = await store.cleanup_terminal_runs()
        assert stats["changed"] is True
        db = store._db_path
        with sqlite3.connect(db) as conn:
            # 所有 wire：data → omitted，path 保留，其余字段结构不变
            for mid in (done, empty_done, waiting, running):
                raw = conn.execute(
                    "SELECT state FROM message_wire_transcripts WHERE message_id=?",
                    (mid,),
                ).fetchone()[0]
                assert SCREENSHOT not in raw
                state = json.loads(raw)
                images = state["transcript"][1]["images"]
                assert images[0]["omitted"] is True
                assert images[0]["media_type"] == "image/png"
                assert images[0]["base64_chars"] == len(SCREENSHOT)
                assert images[1] == {"path": "s/1.png", "media_type": "image/png"}
                assert state["transcript"][0]["role"] == "assistant"
                assert state["transcript"][1]["tool_call_id"] == "call-1"

            # 终态带 open_questions：只留精简字段
            rc = json.loads(conn.execute(
                "SELECT state FROM run_checkpoints WHERE message_id=?", (done,)
            ).fetchone()[0])
            assert rc["compacted"] is True
            assert rc["open_questions"] == [{"question": "q1", "resolved": False}]
            assert "transcript" not in rc and "todos" not in rc
            legacy = conn.execute(
                "SELECT run_checkpoint FROM messages WHERE id=?", (done,)
            ).fetchone()[0]
            assert json.loads(legacy)["open_questions"] == [
                {"question": "q1", "resolved": False}
            ]
            assert SCREENSHOT not in legacy

            # 终态无 open_questions：行删除、列清空
            assert conn.execute(
                "SELECT COUNT(*) FROM run_checkpoints WHERE message_id=?", (empty_done,)
            ).fetchone()[0] == 0
            assert conn.execute(
                "SELECT run_checkpoint FROM messages WHERE id=?", (empty_done,)
            ).fetchone()[0] == ""

            # 未定稿：完整结构保留，仅图片变引用
            for mid in (waiting, running):
                rc = json.loads(conn.execute(
                    "SELECT state FROM run_checkpoints WHERE message_id=?", (mid,)
                ).fetchone()[0])
                assert rc["goal"] == "g" and rc["iteration"] == 3
                assert rc["completed_steps"] == ["a"]
                assert rc["todos"] == [{"text": "t"}]
                assert rc["inflight"] == [{"tool": "x"}]
                if mid == waiting:
                    assert rc["open_questions"] == [
                        {"question": "q2", "resolved": False}
                    ]
                else:
                    assert rc["open_questions"] == []
                assert SCREENSHOT not in json.dumps(rc)
                assert rc["transcript"][1]["images"][0]["omitted"] is True
                assert rc["transcript"][1]["images"][1]["path"] == "s/1.png"
                legacy = conn.execute(
                    "SELECT run_checkpoint FROM messages WHERE id=?", (mid,)
                ).fetchone()[0]
                assert json.loads(legacy)["goal"] == "g"
                assert SCREENSHOT not in legacy

        # 读取路径仍可用
        restored = await store.load_wire_transcripts("done")
        assert restored[done][1].images == [
            {"path": "s/1.png", "media_type": "image/png"}
        ]
        ckpt = await store.load_run_checkpoint(done)
        assert ckpt["open_questions"] == [{"question": "q1", "resolved": False}]
        pending = await store.load_run_checkpoint(waiting)
        assert pending["transcript"][1]["images"][0]["omitted"] is True

        # 幂等
        stats2 = await store.cleanup_terminal_runs()
        assert stats2["changed"] is False

    asyncio.run(_run(work, tmp_path))


def test_cleanup_terminal_without_wire_keeps_transcript_and_strips_images(tmp_path):
    """没有 wire 行的终态消息：保留 transcript 供回退，只剥离图片载荷。"""

    async def work(store):
        mid = await _mk(store, "legacy", "completed", with_wire_table=False)
        stats = await store.cleanup_terminal_runs()
        assert stats["checkpoint_images"] >= 2
        with sqlite3.connect(store._db_path) as conn:
            rc = json.loads(conn.execute(
                "SELECT state FROM run_checkpoints WHERE message_id=?", (mid,)
            ).fetchone()[0])
            assert "transcript" in rc
            assert SCREENSHOT not in json.dumps(rc)
            assert rc["transcript"][1]["images"][0]["omitted"] is True
            assert rc["transcript"][1]["images"][1]["path"] == "s/1.png"
            assert rc["goal"] == "g"

    asyncio.run(_run(work, tmp_path))


def test_cleanup_open_questions_only_reach_schedule_consumer(tmp_path):
    """schedule.py 读取 load_run_checkpoint(mid).open_questions，清理后仍能取到。"""

    async def work(store):
        mid = await _mk(
            store, "sched", "completed",
            open_questions=[
                {"question": "still", "resolved": False},
                {"question": "done", "resolved": True},
            ],
        )
        await store.cleanup_terminal_runs()
        ckpt = await store.load_run_checkpoint(mid)
        gaps = [g for g in ckpt["open_questions"] if not g.get("resolved")]
        assert [g["question"] for g in gaps] == ["still"]

    asyncio.run(_run(work, tmp_path))


def test_cleanup_noop_on_empty_store(tmp_path):
    async def work(store):
        stats = await store.cleanup_terminal_runs()
        assert stats["changed"] is False

    asyncio.run(_run(work, tmp_path))


def test_cleanup_leaves_plain_tables_untouched(tmp_path):
    """无 data 的 wire/checkpoint 不被重写。"""

    async def work(store):
        await store.create_with_id("plain", model="m", source="web", mode="")
        msg = Message("assistant", "done", status="completed")
        msg._wire_transcript = [
            Message("assistant", "yo"),
            Message("tool", "ok", tool_call_id="call-1",
                    images=[{"path": "s/1.png", "media_type": "image/png"}]),
        ]
        row = await store.save_message("plain", msg)
        state = {"version": 2, "phase": "completed", "transcript": [
            {"role": "assistant", "content": "yo", "images": []},
        ], "open_questions": []}
        await store.persist_run_checkpoint("plain", row, state)
        await store.save_run_checkpoint(row, state)
        with sqlite3.connect(store._db_path) as conn:
            before = conn.execute(
                "SELECT state FROM message_wire_transcripts WHERE message_id=?", (row,)
            ).fetchone()[0]
        await store.cleanup_terminal_runs()
        with sqlite3.connect(store._db_path) as conn:
            after = conn.execute(
                "SELECT state FROM message_wire_transcripts WHERE message_id=?", (row,)
            ).fetchone()[0]
        assert after == before

    asyncio.run(_run(work, tmp_path))
