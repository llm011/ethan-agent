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


def test_chat_bound_resume_route_resolves_names():
    """chat.py 用自己的 globals 重绑 resume_from_message：调用与注解里的名字都得在本模块可见。

    否则 HTTP 路由先在 prepare_resume 上 NameError，补上后又会在 FastAPI 构造 body
    参数的 TypeAdapter 时抛 PydanticUserError（class-not-fully-defined），都是 500。
    直接调 resume.resume_from_message 的测试走的是 resume.py 自己的 globals，覆盖不到。
    """
    from fastapi.dependencies.utils import get_dependant
    from ethan.interface.routers import chat

    assert chat.resume_from_message.__globals__ is chat.__dict__
    for name in ("prepare_resume", "ResumeConfirmation"):
        assert name in chat.resume_from_message.__globals__, name
    dependant = get_dependant(path="/chat/{session_id}/resume/{message_id}", call=chat.resume_from_message)
    assert [param.name for param in dependant.body_params] == ["body"]
