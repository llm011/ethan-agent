import asyncio
import json

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from starlette.requests import Request

from ethan.core.run_recovery import RunRecoveryQueue, is_confirmable_reason
from ethan.interface.routers import resume, run_recovery
from ethan.memory.session import SessionStore
from ethan.providers.base import Message


async def fixture_store(path):
    store = SessionStore(path)
    await store.init()
    await store.create_with_id("s", "original-model", mode="plan")
    await store.save_message("s", Message("user", "goal"))
    return store


async def target(store, status="interrupted", checkpoint=None):
    mid = await store.save_message("s", Message("assistant", "partial", status=status))
    if checkpoint is not False:
        await store.save_run_checkpoint(mid, checkpoint or {"version": 2, "inflight": []})
    return mid


def test_startup_only_captures_this_boot_and_persists(tmp_path):
    async def run():
        path = tmp_path / "sessions.db"
        store = await fixture_store(path)
        historical = await target(store)
        stale = await target(store, "running")
        queue = RunRecoveryQueue(path, "alice")
        rows = await queue.startup()
        assert [r["message_id"] for r in rows] == [stale]
        assert rows[0]["status"] == "waiting"
        assert rows[0]["model"] == "original-model"
        assert rows[0]["mode"] == "plan"
        assert await queue.get(historical) is None
        await store.close()
        again = RunRecoveryQueue(path, "alice")
        assert await again.startup() == []
        assert (await again.get(stale))["status"] == "waiting"
        assert await RunRecoveryQueue(path, "bob").list() == []
    asyncio.run(run())


@pytest.mark.parametrize("checkpoint,source,expected", [
    ({"inflight": []}, "web", "waiting"),
    ({"inflight": [{"name": "file_read"}]}, "web", "waiting"),
    ({"inflight": [{"name": "shell"}]}, "web", "needs_confirmation"),
    ({"inflight": [{"name": "browser"}]}, "web", "needs_confirmation"),
    ({"inflight": []}, "lark", "needs_confirmation"),
    ({"inflight": []}, "schedule", "cancelled"),
    ({"phase": "stopped"}, "web", "cancelled"),
])
def test_conservative_safety(tmp_path, checkpoint, source, expected):
    async def run():
        path = tmp_path / "sessions.db"
        store = await fixture_store(path)
        await store._db.execute("UPDATE sessions SET source=?", (source,))
        await store._db.commit()
        mid = await target(store, checkpoint=checkpoint)
        queue = RunRecoveryQueue(path, "alice")
        row = await queue.enqueue(mid)
        assert row["status"] == expected
        assert bool(await queue.claim(mid)) == (expected == "waiting")
        if source in {"lark", "schedule"}:
            assert await queue.claim(mid, confirmed=True) is None
        if source == "schedule":
            assert "定时任务" in row["last_error"]
        await store.close()
    asyncio.run(run())


def test_scheduled_sessions_never_auto_enqueue(tmp_path):
    async def run():
        path = tmp_path / "sessions.db"
        store = await fixture_store(path)
        # 标题带 [定时] 但 source 未标注：同样跳过自动恢复。
        await store._db.execute("UPDATE sessions SET source='web', title='[定时] 每分钟任务'")
        await store._db.commit()
        titled = await target(store, "running")
        queue = RunRecoveryQueue(path, "alice")
        assert await queue.startup() == []
        assert await queue.get(titled) is None
        # 有 schedule_message_attribution 归属的任何会话都不进入自动恢复队列。
        await store._db.execute("UPDATE sessions SET source='web', title='普通标题'")
        await store._db.commit()
        attributed = await target(store, "running")
        await store._db.execute(
            "CREATE TABLE IF NOT EXISTS schedule_message_attribution ("
            "message_id INTEGER PRIMARY KEY, session_id TEXT NOT NULL, "
            "job_id TEXT NOT NULL, user_id TEXT NOT NULL)")
        await store._db.execute(
            "INSERT INTO schedule_message_attribution(message_id,session_id,job_id,user_id) VALUES(?,?,?,?)",
            (attributed, "s", "job-1", "alice"))
        await store._db.commit()
        assert await queue.startup() == []
        assert await queue.get(attributed) is None
        await store.close()
    asyncio.run(run())


def test_claim_concurrency_retry_cancel_and_fencing(tmp_path):
    async def run():
        path = tmp_path / "sessions.db"
        store = await fixture_store(path)
        mid = await target(store)
        queue = RunRecoveryQueue(path, "alice")
        await queue.enqueue(mid)
        claims = await asyncio.gather(*[queue.claim(mid) for _ in range(8)])
        winners = [r for r in claims if r]
        assert len(winners) == 1
        first = winners[0]
        assert await queue.retry(mid, first["lease_token"], "preparation failed")
        assert (await queue.get(mid))["status"] == "failed"
        assert await queue.claim(mid) is None  # bounded backoff
        second = await queue.claim(mid, confirmed=True)
        assert second["attempts"] == 2
        assert not await queue.finish(mid, first["lease_token"])
        assert (await queue.cancel(mid))["status"] == "cancelled"
        assert not await queue.finish(mid, second["lease_token"])
        assert await queue.claim(mid, confirmed=True) is None
        await store.close()
    asyncio.run(run())


def test_unknown_expired_lease_and_new_turn_never_replay(tmp_path):
    async def run():
        path = tmp_path / "sessions.db"
        store = await fixture_store(path)
        mid = await target(store)
        queue = RunRecoveryQueue(path, "alice", lease_seconds=-1)
        await queue.enqueue(mid)
        assert await queue.claim(mid)
        assert (await queue.list())[0]["status"] == "needs_confirmation"
        assert await queue.claim(mid) is None
        await store.save_message("s", Message("user", "new goal"))
        assert await queue.claim(mid, confirmed=True) is None
        assert "后续消息" in (await queue.get(mid))["last_error"]
        await store.close()
    asyncio.run(run())


def test_missing_checkpoint_and_stopped_not_auto_queued(tmp_path):
    async def run():
        path = tmp_path / "sessions.db"
        store = await fixture_store(path)
        mid = await target(store, "running", checkpoint=False)
        queue = RunRecoveryQueue(path, "alice")
        assert await queue.startup() == []
        assert (await queue.enqueue(mid))["status"] == "needs_confirmation"
        assert await queue.claim(mid, confirmed=True) is None
        await store.close()
    asyncio.run(run())


def test_real_chat_adapter_mock_model_retains_source_model_and_safe_consent(tmp_path, monkeypatch):
    async def run():
        from starlette.responses import StreamingResponse

        from ethan.interface.routers import chat
        path = tmp_path / "sessions.db"
        store = await fixture_store(path)
        mid = await target(store)
        async def get_store():
            return store
        monkeypatch.setattr(resume, "get_session_store", get_store)
        async def mock_chat(req, request, user_id):
            assert req.session_id == "s" and req.model == "original-model"
            assert req.mode == "plan" and req.channel == "web"
            assert req.auto_consent is False and user_id == "alice"
            assert "禁止自动重放" in req.runtime_context
            # Target must remain interrupted until the actual continuation completes.
            assert (await store.load("s")).messages[-1].status == "interrupted"
            async def stream():
                yield 'data: {"done": true}\n\n'
            return StreamingResponse(stream())
        monkeypatch.setattr(chat, "chat", mock_chat)
        request = Request({"type": "http", "client": ("127.0.0.1", 1), "headers": []})
        response = await resume.resume_from_message("s", mid, request, model="override-ignored", user_id="alice", body=None)
        async for _ in response.body_iterator:
            pass
        queue = RunRecoveryQueue(path, "alice")
        assert (await queue.get(mid))["status"] == "completed"
        assert (await store.load("s")).messages[-1].status == "completed"
        assert isinstance(await resume.resume_from_message("s", mid, request, model=None, user_id="alice", body=None), dict)
        await store.close()
    asyncio.run(run())


def test_api_auth_owner_filter_and_concurrent_manual_claim(tmp_path, monkeypatch):
    async def setup():
        path = tmp_path / "sessions.db"
        store = await fixture_store(path)
        mid = await target(store)
        queue = RunRecoveryQueue(path, "alice")
        await queue.enqueue(mid)
        await store.close()
        return path, mid
    path, mid = asyncio.run(setup())
    async def get_queue(user_id):
        return RunRecoveryQueue(path, user_id)
    monkeypatch.setattr(run_recovery, "get_recovery_queue", get_queue)
    app = FastAPI()
    app.include_router(run_recovery.router, prefix="/api")
    with TestClient(app) as client:
        assert client.get("/api/runs/recovery").status_code == 401
    app.dependency_overrides[run_recovery.verify_token] = lambda: "bob"
    with TestClient(app) as client:
        assert client.get("/api/runs/recovery").json() == {"runs": []}
        assert client.post(f"/api/runs/recovery/{mid}/resume").status_code == 404
        assert client.post(f"/api/runs/recovery/{mid}/cancel").status_code == 404
    app.dependency_overrides[run_recovery.verify_token] = lambda: "alice"
    async def no_dispatch(row, request, user_id):
        pass
    monkeypatch.setattr(run_recovery, "execute_recovery", no_dispatch)
    with TestClient(app) as client:
        assert client.post(f"/api/runs/recovery/{mid}/resume").status_code == 202
        result = client.post(f"/api/runs/recovery/{mid}/resume").json()["run"]
        assert result["attempts"] == 1 and "lease_token" not in result
        assert client.post(f"/api/runs/recovery/{mid}/cancel").json()["run"]["status"] == "cancelled"


@pytest.mark.parametrize("event", [{"stopped": True}, {"cancelled": True}, {"done": True}])
def test_stopped_is_terminal_and_blocked_authorization_needs_confirmation(tmp_path, event):
    from ethan.core.run_recovery import RecoveryConsentProvider
    async def run():
        path = tmp_path / "sessions.db"
        store = await fixture_store(path)
        mid = await target(store)
        queue = RunRecoveryQueue(path, "alice")
        await queue.enqueue(mid)
        claim = await queue.claim(mid)
        consent = RecoveryConsentProvider("s")
        assert consent.policy_check("shell", False) is not None
        assert consent.policy_check("file_read", True) is not None
        assert consent.policy_check("file_read", False) is None
        assert not await consent.request("authorize", tool="shell")
        async def stream():
            yield "data: " + json.dumps(event) + "\n\n"
        async for _ in resume._track_resume(stream(), queue, claim, store, consent):
            pass
        row = await queue.get(mid)
        if event.get("done"):
            assert row["status"] == "needs_confirmation"
        else:
            assert row["status"] == "cancelled"
            assert (await store.load("s")).messages[-1].status == "stopped"
            assert await queue.claim(mid, confirmed=True) is None
        assert row["attempts"] == 1 and row["next_retry_at"] == 0
        await store.close()
    asyncio.run(run())


def test_post_reconciles_expired_lease_without_get(tmp_path, monkeypatch):
    path = tmp_path / "sessions.db"
    async def setup():
        store = await fixture_store(path)
        mid = await target(store)
        queue = RunRecoveryQueue(path, "alice", lease_seconds=-1)
        await queue.enqueue(mid)
        await queue.claim(mid)
        await store.close()
        return mid
    mid = asyncio.run(setup())
    async def get_queue(user_id):
        return RunRecoveryQueue(path, user_id)
    monkeypatch.setattr(run_recovery, "get_recovery_queue", get_queue)
    app = FastAPI()
    app.include_router(run_recovery.router, prefix="/api")
    app.dependency_overrides[run_recovery.verify_token] = lambda: "alice"
    with TestClient(app) as client:
        response = client.post(f"/api/runs/recovery/{mid}/resume")
        assert response.status_code == 409
        assert "租约已过期" in response.json()["detail"]
    assert asyncio.run(RunRecoveryQueue(path, "alice").get(mid))["status"] == "needs_confirmation"


def test_expired_lease_stays_non_confirmable_without_get(tmp_path):
    async def run():
        path = tmp_path / "sessions.db"
        store = await fixture_store(path)
        mid = await target(store)
        queue = RunRecoveryQueue(path, "alice", lease_seconds=-1)
        await queue.enqueue(mid)
        assert await queue.claim(mid)
        # A lease expiry is not an unknown-inflight confirmation: even an explicit
        # confirmed=true must not replay it before a GET/recheck has reconciled it.
        assert await queue.claim(mid, confirmed=True) is None
        # The first call only triggers recheck; the second is the one that used
        # to slip through confirmed=true on a lease-expired row.
        assert await queue.claim(mid, confirmed=True) is None
        row = (await queue.list())[0]
        assert row["status"] == "needs_confirmation"
        assert "租约已过期" in row["last_error"]
        assert not is_confirmable_reason(row["last_error"])
        await store.close()
    asyncio.run(run())


def test_expired_lease_rejects_confirmed_resume_after_get(tmp_path, monkeypatch):
    path = tmp_path / "sessions.db"
    async def setup():
        store = await fixture_store(path)
        mid = await target(store)
        queue = RunRecoveryQueue(path, "alice", lease_seconds=-1)
        await queue.enqueue(mid)
        await queue.claim(mid)
        await store.close()
        return mid
    mid = asyncio.run(setup())
    async def get_queue(user_id):
        return RunRecoveryQueue(path, user_id)
    monkeypatch.setattr(run_recovery, "get_recovery_queue", get_queue)
    app = FastAPI()
    app.include_router(run_recovery.router, prefix="/api")
    app.dependency_overrides[run_recovery.verify_token] = lambda: "alice"
    with TestClient(app) as client:
        run = client.get("/api/runs/recovery").json()["runs"][0]
        assert run["status"] == "needs_confirmation"
        assert run["confirmable"] is False
        response = client.post(f"/api/runs/recovery/{mid}/resume", json={"confirmed": True})
        assert response.status_code == 409
        assert "租约已过期" in response.json()["detail"]
    row = asyncio.run(RunRecoveryQueue(path, "alice").get(mid))
    assert row["status"] == "needs_confirmation" and row["attempts"] == 1


def test_manual_confirmation_never_replays_unknown_inflight(tmp_path):
    async def run():
        store = await fixture_store(tmp_path / "sessions.db")
        mid = await target(store, checkpoint={"inflight": [{"name": "shell", "id": "x"}]})
        queue = RunRecoveryQueue(store._db_path, "alice")
        await queue.enqueue(mid)
        assert await queue.claim(mid) is None
        claim = await queue.claim(mid, confirmed=True)
        assert claim and claim["status"] == "recovering"
        # Confirmation authorizes a recovery review, NOT shell execution.
        from ethan.core.run_recovery import RecoveryConsentProvider
        assert RecoveryConsentProvider("s").policy_check("shell", True)
        await store.close()
    asyncio.run(run())


def test_only_unknown_inflight_confirmation_is_confirmable(tmp_path):
    from ethan.core.run_recovery import is_confirmable_reason
    assert is_confirmable_reason("在途工具执行结果未知，可能已有副作用；请先核实，禁止自动重放")
    for reason in ("会话已有后续消息，旧目标不能自动续跑", "缺少有效运行检查点", "用户已停止本轮任务", "", None):
        assert not is_confirmable_reason(reason)

    async def run():
        path = tmp_path / "sessions.db"
        store = await fixture_store(path)
        await store.save_message("s", Message("user", "goal2"))
        mid = await target(store, checkpoint={"inflight": [{"name": "shell"}]})
        queue = RunRecoveryQueue(path, "alice")
        assert (await queue.enqueue(mid))["status"] == "needs_confirmation"
        await store.close()
    asyncio.run(run())


def test_api_marks_only_unknown_inflight_needs_confirmation_confirmable(tmp_path, monkeypatch):
    # Separate sessions keep each target the latest message in its own session.
    path = tmp_path / "sessions.db"
    async def setup2():
        store = await fixture_store(path)
        await store.create_with_id("t", "original-model", mode="plan")
        await store._db.execute("UPDATE sessions SET source='lark' WHERE id='s'")
        await store._db.commit()
        lark_mid = await target(store, checkpoint={"inflight": []})
        t_mid = await store.save_message("t", Message("assistant", "partial", status="interrupted"))
        await store.save_run_checkpoint(t_mid, {"version": 2, "inflight": [{"name": "shell"}]})
        queue = RunRecoveryQueue(path, "alice")
        await queue.enqueue(lark_mid)
        await queue.enqueue(t_mid)
        await store.close()
        return lark_mid, t_mid
    lark_mid, unknown_mid = asyncio.run(setup2())
    async def get_queue(user_id):
        return RunRecoveryQueue(path, user_id)
    monkeypatch.setattr(run_recovery, "get_recovery_queue", get_queue)
    app = FastAPI()
    app.include_router(run_recovery.router, prefix="/api")
    app.dependency_overrides[run_recovery.verify_token] = lambda: "alice"
    with TestClient(app) as client:
        runs = {r["message_id"]: r for r in client.get("/api/runs/recovery").json()["runs"]}
        assert runs[lark_mid]["status"] == "needs_confirmation"
        assert runs[lark_mid]["confirmable"] is False
        assert runs[unknown_mid]["status"] == "needs_confirmation"
        assert runs[unknown_mid]["confirmable"] is True
        # Non-confirmable rows cannot be confirmed over the API.
        assert client.post(f"/api/runs/recovery/{lark_mid}/resume", json={"confirmed": True}).status_code == 409
        # Cancelling a non-confirmable row is still allowed and makes it terminal.
        assert client.post(f"/api/runs/recovery/{lark_mid}/cancel").json()["run"]["status"] == "cancelled"


def test_poll_recheck_does_not_rewrite_unchanged_rows(tmp_path):
    async def run():
        path = tmp_path / "sessions.db"
        store = await fixture_store(path)
        await store._db.execute("UPDATE sessions SET source='lark'")
        await store._db.commit()
        mid = await target(store)
        queue = RunRecoveryQueue(path, "alice")
        row = await queue.enqueue(mid)
        assert row["status"] == "needs_confirmation"
        stamp = row["updated_at"]
        await asyncio.sleep(0.01)
        assert (await queue.list())[0]["updated_at"] == stamp
        assert (await queue.get(mid))["updated_at"] == stamp
        await store.close()
    asyncio.run(run())


def test_superseded_goal_becomes_terminal_cancelled(tmp_path):
    async def run():
        path = tmp_path / "sessions.db"
        store = await fixture_store(path)
        mid = await target(store)
        queue = RunRecoveryQueue(path, "alice")
        await queue.enqueue(mid)
        await store.save_message("s", Message("user", "new goal"))
        row = (await queue.list())[0]
        assert row["status"] == "cancelled"
        assert "后续消息" in row["last_error"]
        assert await queue.claim(mid, confirmed=True) is None
        await store.close()
    asyncio.run(run())


def test_manual_resume_of_stopped_target_is_conflict_not_fake_stream(tmp_path, monkeypatch):
    async def run():
        path = tmp_path / "sessions.db"
        store = await fixture_store(path)
        mid = await target(store, status="stopped")
        async def get_store():
            return store
        monkeypatch.setattr(resume, "get_session_store", get_store)
        request = Request({"type": "http", "client": ("127.0.0.1", 1), "headers": []})
        with pytest.raises(Exception) as exc:
            await resume.resume_from_message("s", mid, request, model=None, user_id="alice", body=None)
        assert getattr(exc.value, "status_code", None) == 409
        assert "停止" in str(getattr(exc.value, "detail", ""))
        await store.close()
    asyncio.run(run())






def test_manual_resume_uses_interactive_consent_but_worker_stays_readonly(tmp_path, monkeypatch):
    """手动点「继续执行」是用户在场：可带 auto_consent；自动恢复派发仍套只读闸门。"""
    async def scenario(sub, interactive, auto_consent, claim_provided):
        from starlette.responses import StreamingResponse

        from ethan.interface.routers import chat

        path = tmp_path / sub / "sessions.db"
        path.parent.mkdir(parents=True, exist_ok=True)
        store = await fixture_store(path)
        mid = await target(store)
        monkeypatch.setattr(resume, "get_session_store", lambda: _async(store))
        seen = {}

        async def mock_chat(req, request, user_id):
            seen["auto_consent"] = req.auto_consent
            seen["consent_var"] = resume.RECOVERY_CONSENT.get()
            async def stream():
                yield 'data: {"done": true}\n\n'
            return StreamingResponse(stream())

        monkeypatch.setattr(chat, "chat", mock_chat)
        request = Request({"type": "http", "client": ("127.0.0.1", 1), "headers": []})
        if claim_provided:
            queue = RunRecoveryQueue(path, "alice")
            await queue.enqueue(mid)
            claim = await queue.claim(mid)
            assert claim is not None
            await resume.prepare_resume("s", mid, request, "alice", claim=claim, interactive=interactive)
        else:
            await resume.resume_from_message(
                "s", mid, request, auto_consent=auto_consent, user_id="alice", body=None)
        await store.close()
        return seen

    async def _async(v):
        return v

    async def run():
        manual = await scenario("manual", True, True, False)
        assert manual["auto_consent"] is True
        assert manual["consent_var"] is None
        worker = await scenario("worker", False, False, True)
        assert worker["auto_consent"] is False
        assert isinstance(worker["consent_var"], resume.RecoveryConsentProvider)

    asyncio.run(run())


def test_dismiss_persists_and_ui_list_hides_terminal_rows(tmp_path):
    async def run():
        path = tmp_path / "sessions.db"
        store = await fixture_store(path)
        mid = await target(store)
        queue = RunRecoveryQueue(path, "alice")
        await queue.enqueue(mid)
        claim = await queue.claim(mid)
        assert claim
        # 完成它，形成终态行
        await queue.finish(mid, claim["lease_token"], "completed")
        # 默认列表（恢复器用）仍能看到
        assert len(await queue.list()) == 1
        # UI 列表：刚完成的终态行在 TTL 内仍展示
        assert len(await queue.list(ui_only=True)) == 1
        # 用户点关闭 → 持久标记，UI 列表不再返回；普通列表（恢复器）不受影响
        await queue.dismiss(mid)
        assert (await queue.list(ui_only=True)) == []
        assert len(await queue.list()) == 1
        await store.close()

    asyncio.run(run())
