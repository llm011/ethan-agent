import asyncio

import pytest
from starlette.requests import Request

from ethan.core.run_recovery import RunRecoveryQueue
from ethan.interface.routers import resume
from ethan.memory.session import SessionStore
from ethan.providers.base import Message


@pytest.mark.parametrize("failure", [RuntimeError("blob unavailable"), asyncio.CancelledError()])
def test_resume_preparation_failure_releases_claim(monkeypatch, tmp_path, failure):
    async def run():
        path = tmp_path / "sessions.db"
        store = SessionStore(path)
        await store.init()
        await store.create_with_id("s", "model")
        mid = await store.save_message("s", Message("assistant", "partial", status="interrupted"))
        await store.save_run_checkpoint(mid, {"inflight": []})
        async def get_store():
            return store
        async def fail_blob(row):
            raise failure
        monkeypatch.setattr(resume, "get_session_store", get_store)
        monkeypatch.setattr(store, "load_intermediate_blob", fail_blob)
        request = Request({"type": "http", "client": ("127.0.0.1", 1), "headers": []})
        with pytest.raises(type(failure)):
            await resume.resume_from_message("s", mid, request, model=None, user_id="u")
        assert (await store.load("s")).messages[-1].status == "interrupted"
        row = await RunRecoveryQueue(path, "u").get(mid)
        assert row["status"] == "failed"
        assert row["lease_token"] == "" and row["attempts"] == 1
        await store.close()
    asyncio.run(run())
