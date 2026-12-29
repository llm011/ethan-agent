"""Only synthetic in-process HTTP, raster fixtures, and native inbox state."""
import asyncio
import base64
import io
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest
from fastapi import FastAPI, HTTPException, Request
from PIL import Image

from ethan.core.agent_loop import _injection_event
from ethan.core.agent_loop_state import LoopState
from ethan.core.run_manager import ChatRun
from ethan.core.supplement_images import validate_images
from ethan.core.wire_transcript import checkpoint_wire_message, restore_wire
from ethan.interface.routers import chat, supplement_images
from ethan.interface.routers.deps import verify_token
from ethan.providers.base import Message


def raster(size=(12, 8), fmt="PNG"):
    data = io.BytesIO()
    Image.new("RGB", size, "teal").save(data, fmt)
    return {"data": base64.b64encode(data.getvalue()).decode(), "media_type": f"image/{fmt.lower()}"}


@pytest.fixture
def endpoint(monkeypatch):
    run = ChatRun("synthetic", user_id="owner", supplement_capability="synthetic-capability")
    other = ChatRun("other", user_id="owner", supplement_capability="synthetic-capability")
    external = ChatRun("external", user_id="owner")
    runs = {r.session_id: r for r in (run, other, external)}
    manager = SimpleNamespace(get=lambda session_id, user_id: (
        runs[session_id] if session_id in runs and runs[session_id].user_id == user_id else None
    ))
    monkeypatch.setattr(chat.RunManager, "instance", lambda: manager)
    store = SimpleNamespace(save_pending_injected=AsyncMock())
    monkeypatch.setattr(chat, "get_session_store", AsyncMock(return_value=store))
    app = FastAPI()
    app.include_router(chat.router)

    async def synthetic_auth(request: Request):
        token = request.headers.get("Authorization")
        if token not in {"Bearer synthetic-owner", "Bearer synthetic-other"}:
            raise HTTPException(401)
        return "owner" if token.endswith("owner") else "other"

    app.dependency_overrides[verify_token] = synthetic_auth
    transport = httpx.ASGITransport(app=app)
    async def assign_test_submission(request):
        if request.method == "POST" and request.url.path.endswith("/inject-images"):
            if "X-Supplement-Submission" not in request.headers:
                assign_test_submission.count += 1
                request.headers["X-Supplement-Submission"] = f"synthetic-unique-{assign_test_submission.count}"

    assign_test_submission.count = 0
    client = httpx.AsyncClient(transport=transport, event_hooks={"request": [assign_test_submission]}, base_url="http://synthetic.test", headers={"Authorization": "Bearer synthetic-owner", "X-Supplement-Capability": "synthetic-capability"})
    return client, run, other, external, runs, store


def image_endpoint(run):
    return f"/chat/{run.session_id}/runs/{run.run_id}/inject-images"


def test_text_and_images_consume_only_in_current_run_and_never_checkpoint(endpoint):
    client, run, _, _, _, store = endpoint
    fixture = raster()

    async def scenario():
        async with client:
            just_image = await client.post(image_endpoint(run), json={"images": [fixture]})
            plain = await client.post("/chat/synthetic/inject", json={"content": "  synthetic text "})
            mixed = await client.post(image_endpoint(run), json={"content": "synthetic caption", "images": [fixture]})
            assert [res.status_code for res in (just_image, plain, mixed)] == [200, 200, 200]
            image_id, mixed_id = (res.json()["id"] for res in (just_image, mixed))
            url = f"{image_endpoint(run)}/{image_id}/0"
            response = await client.get(url)
            assert response.content == base64.b64decode(fixture["data"])
            assert response.headers["cache-control"] == "private, no-store"
            assert response.headers["x-content-type-options"] == "nosniff"
            assert store.save_pending_injected.await_count == 1
            assert store.save_pending_injected.await_args.args[1] == [{"id": plain.json()["id"], "content": "synthetic text"}]
            assert fixture["data"] not in json.dumps(run.events)
            drained = run.drain_injected()
            assert run.drain_injected() == []
            event = _injection_event(drained)
            assert event.messages == ["synthetic text"] and event.ids == [image_id, mixed_id]
            state = LoopState([Message("user", "synthetic original")], "", [], 3, None, 1)
            state.append_injection(drained)
            assert "synthetic caption" not in state.working[-1].content
            assert not state.working[-1].images
            assert [item["assets"][0].model_payload()["data"] for item in state.private_injections] == [fixture["data"]] * 2
            assert "synthetic caption" not in json.dumps(run.events)
            wire = [checkpoint_wire_message(msg) for msg in state.wire_transcript]
            assert "synthetic caption" not in json.dumps(wire)
            assert not any(msg.images for msg in restore_wire(wire))
            assert (await client.get(url)).status_code == 404

    asyncio.run(scenario())


def test_auth_session_run_replacement_delete_and_finish(endpoint):
    client, run, other, external, runs, _ = endpoint

    async def scenario():
        async with client:
            data = {"images": [raster()]}
            assert (await client.post(image_endpoint(external), json=data)).status_code == 409
            submit = await client.post(image_endpoint(run), json=data)
            inj_id = submit.json()["id"]
            url = f"{image_endpoint(run)}/{inj_id}/0"
            assert (await client.get(url, headers={"Authorization": "Bearer synthetic-other"})).status_code == 409
            assert (await client.get(url, headers={"Authorization": ""})).status_code == 401
            assert (await client.get(f"{image_endpoint(other)}/{inj_id}/0")).status_code == 404
            assert (await client.post(image_endpoint(run), json=data, headers={"Authorization": "Bearer synthetic-other"})).status_code == 409
            assert (await client.delete(f"{image_endpoint(run)}/{inj_id}")).status_code == 200
            assert (await client.get(url)).status_code == 404
            run.finalizing = True
            assert (await client.post(image_endpoint(run), json=data)).status_code == 409
            run.finalizing = False
            active = await client.post(image_endpoint(run), json=data)
            active_url = f"{image_endpoint(run)}/{active.json()['id']}/0"
            run.finish()
            assert not run.supplement_image_assets and not run.injected_messages
            assert (await client.get(active_url)).status_code == 409
            replay = await client.get('/chat/synthetic/stream', params={'run_id': run.run_id})
            assert replay.status_code == 200
            assert active.json()['id'] not in replay.text
            assert 'injected_added' not in replay.text
            runs[run.session_id] = ChatRun(run.session_id, user_id=run.user_id, supplement_capability="synthetic-capability")
            assert (await client.post(image_endpoint(run), json=data)).status_code == 409
            assert (await client.get(active_url)).status_code == 409

    asyncio.run(scenario())


@pytest.mark.parametrize("payload", [[], [raster()] * 5, [{"media_type": "image/svg+xml", "data": "PHN2Zz4="}],
    [{"media_type": "image/png", "data": "invalid!"}], [{**raster(), "media_type": "image/jpeg"}],
    [raster((4100, 4100))], [raster((1, 8001))], [raster((3000, 3000))] * 2,
    [{"media_type": "image/png", "data": "A" * (14 * 1024 * 1024)}]])
def test_validation_rejects_type_bytes_count_and_pixels(payload):
    with pytest.raises(ValueError):
        validate_images(payload)


def test_body_cap_and_recheck_after_validation(endpoint, monkeypatch):
    client, run, _, _, runs, _ = endpoint

    async def scenario():
        async with client:
            async def chunks():
                yield b"x" * (supplement_images.MAX_BODY - 1)
                yield b"yy"

            assert (await client.post(image_endpoint(run), content=chunks())).status_code == 413
            original = supplement_images.validate_images

            async def replace_run(function, value):
                result = original(value)
                runs[run.session_id] = ChatRun(run.session_id, user_id=run.user_id, supplement_capability="synthetic-capability")
                return result

            monkeypatch.setattr(supplement_images.asyncio, "to_thread", replace_run)
            stale = await client.post(image_endpoint(run), json={"images": [raster()]})
            assert stale.status_code == 409
            assert not run.injected_messages and not runs[run.session_id].injected_messages

    asyncio.run(scenario())


def test_ack_loss_never_requeues_a_consumed_submission(endpoint):
    client, run, _, _, _, _ = endpoint

    async def scenario():
        async with client:
            data = {"images": [raster()], "content": "synthetic private caption"}
            h = {"X-Supplement-Submission": "synthetic-action-123"}
            first, retry = await asyncio.gather(*(client.post(image_endpoint(run), json=data, headers=h) for _ in range(2)))
            accepted = [r for r in (first, retry) if r.status_code == 200]
            assert accepted
            assert len(run.drain_injected()) == 1
            answer = await client.post(image_endpoint(run), json=data, headers=h)
            assert answer.status_code == 200 and answer.json()["id"] == accepted[0].json()["id"]
            assert not run.drain_injected()
            assert (await client.post(image_endpoint(run), json={**data, "content": "another synthetic caption"}, headers=h)).status_code == 409
            run.finish()
            assert not run.supplement_submissions
    asyncio.run(scenario())
