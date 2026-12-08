import json
from pathlib import Path

import pytest

from ethan.tools.builtin.file import FileEditTool, FileWriteTool
from ethan.tools.file_execution import digest, execute_file_change


@pytest.mark.asyncio
async def test_preview_version_and_readback(tmp_path):
    p = tmp_path / "new" / "a.md"
    tool = FileWriteTool()
    plan = json.loads((await tool.run(str(p), "中文\r\n", preview=True)).content)
    assert plan["status"] == "preview"
    assert not p.parent.exists()
    result = json.loads((await tool.run(str(p), "中文\r\n", expected_sha256=plan["expected_sha256"])).content)
    assert result["verified"] and result["evidence"] == "exact_byte_readback"
    assert p.read_bytes() == "中文\r\n".encode()
    p.write_text("external")
    reject = json.loads((await tool.run(str(p), "bad", expected_sha256=result["after_sha256"])).content)
    assert reject["status"] == "rejected"
    assert p.read_text() == "external"


@pytest.mark.asyncio
async def test_edit_and_append_preserve_exact_bytes(tmp_path):
    p = tmp_path / "a.md"
    p.write_bytes(b"one\r\ntwo\r\n")
    plan = json.loads((await FileEditTool().run(str(p), old_string="two", new_string="three", preview=True)).content)
    assert p.read_bytes() == b"one\r\ntwo\r\n"
    result = json.loads((await FileEditTool().run(str(p), old_string="two", new_string="three", expected_sha256=plan["expected_sha256"])).content)
    assert result["verified"]
    result = json.loads((await FileWriteTool().run(str(p), "end", append=True)).content)
    assert result["verified"]
    assert p.read_bytes() == b"one\r\nthree\r\nend"


def test_stale_edit_rejected(tmp_path):
    p = tmp_path / "a"
    p.write_bytes(b"changed")
    result = json.loads(execute_file_change(p, "replacement", original_sha256=digest(b"old")))
    assert result["status"] == "rejected"
    assert p.read_bytes() == b"changed"


def test_readback_failure_not_verified(tmp_path, monkeypatch):
    p = tmp_path / "a"
    real = Path.read_bytes
    def fail_readback(self):
        if self == p and p.exists():
            raise OSError("readback denied")
        return real(self)
    monkeypatch.setattr(Path, "read_bytes", fail_readback)
    result = json.loads(execute_file_change(p, "written"))
    assert result["status"] == "unverified" and result["executed"]
    assert not result["verified"]


def test_append_write_failure_preserves_old_bytes(tmp_path, monkeypatch):
    p = tmp_path / "a"
    p.write_bytes(b"original")
    real = Path.open
    class FailingWriter:
        def __init__(self, file):
            self.file = file
        def __enter__(self):
            return self
        def __exit__(self, *args):
            self.file.close()
        def write(self, data):
            raise OSError("disk full")
    def failing(self, mode="r", *args, **kwargs):
        file = real(self, mode, *args, **kwargs)
        return FailingWriter(file) if self == p and mode == "ab" else file
    monkeypatch.setattr(Path, "open", failing)
    result = json.loads(execute_file_change(p, "new", append=True))
    assert result["status"] == "failed"
    assert p.read_bytes() == b"original"


@pytest.mark.asyncio
async def test_cancel_waiting_writer_never_overwrites_later_edit(tmp_path):
    import asyncio
    import threading

    from ethan.tools.file_execution import _LOCK

    p = tmp_path / "a"
    p.write_text("original")
    acquired = threading.Event()
    release = threading.Event()
    def hold_lock():
        with _LOCK:
            acquired.set()
            release.wait(5)
    holder = threading.Thread(target=hold_lock)
    holder.start()
    await asyncio.to_thread(acquired.wait)
    task = asyncio.create_task(FileWriteTool().run(str(p), "cancelled value"))
    try:
        await asyncio.sleep(0.03)
        task.cancel()
        await asyncio.sleep(0.03)
        assert not task.done()  # Caller waits until its worker has quiesced.
        p.write_text("user correction")
        release.set()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert p.read_text() == "user correction"
    finally:
        release.set()
        holder.join()


def test_readback_mismatch(tmp_path, monkeypatch):
    p = tmp_path / "a"
    real = Path.read_bytes
    def altered(self):
        if self == p and p.exists():
            return b"other writer"
        return real(self)
    monkeypatch.setattr(Path, "read_bytes", altered)
    result = json.loads(execute_file_change(p, "written"))
    assert result["status"] == "unverified"
    assert result["reason"] == "readback_mismatch"
