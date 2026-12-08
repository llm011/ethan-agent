import asyncio

from ethan.core.run_checkpoint import RunCheckpointRecorder
from ethan.providers.base import Message, ToolCall
from ethan.tools.base import ToolResult
from ethan.tools.builtin.file import FileWriteTool
from ethan.tools.registry import ToolExecutor, ToolRegistry


def test_uncached_receipt_and_errors(tmp_path):
    async def run():
        p = tmp_path / "a"
        registry = ToolRegistry()
        registry.register(FileWriteTool())
        executor = ToolExecutor(registry)
        call = ToolCall(id="1", name="file_write", arguments={"path": str(p), "content": "x", "append": True})
        first = (await executor.execute([call]))[0]
        second = (await executor.execute([call]))[0]
        assert p.read_text() == "xx"
        assert first.receipt["verified"] and second.receipt["verified"]
        bad = ToolCall(id="2", name="file_write", arguments={"path": str(p), "content": "y", "expected_sha256": "missing"})
        result = (await executor.execute([bad]))[0]
        assert result.is_error and result.receipt["status"] == "rejected"
    asyncio.run(run())


def test_preview_not_artifact_verified_is(tmp_path):
    class Store:
        async def persist_run_checkpoint(self, *args):
            pass
    async def run():
        recorder = RunCheckpointRecorder(Store(), "s", 1, [Message("user", "write")])
        call = {"id": "c", "name": "file_write", "arguments": {"path": str(tmp_path / "a")}}
        for status in ["preview", "verified"]:
            evidence = {"status": status, "verified": status == "verified", "executed": status == "verified"}
            await recorder({"kind": "finished", "tool_call": call,
                            "result": ToolResult("c", "result"), "receipt": evidence})
            assert recorder.state["completed_steps"][0]["state"] == status
            assert recorder.state["artifacts"] == ([str(tmp_path / "a")] if status == "verified" else [])
    asyncio.run(run())
