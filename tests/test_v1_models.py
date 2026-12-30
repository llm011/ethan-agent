"""OpenAI model discovery goes through the real router and API-key scope."""
from hashlib import sha256
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from fastapi.testclient import TestClient
from openai import OpenAI

from ethan.core import users
from ethan.core.config import Config, ModelEntry, ProviderConfig
from ethan.core.config_parts.models import NetworkConfig, TaskReviewKey
from ethan.interface.api import app
from ethan.interface.routers import completions, task_review
from ethan.providers import manager


@pytest.fixture
def discovery(monkeypatch):
    config = Config(
        providers={key: ProviderConfig() for key in ("test-provider", "other-test-provider")},
        models=[
            ModelEntry(id="example-second", provider="test-provider", alias=["short"]),
            ModelEntry(id="example-first", provider="other-test-provider"),
        ],
        network=NetworkConfig(task_review_keys=[TaskReviewKey(
            scope="work", sha256=sha256(b"fixture-task-review-key").hexdigest(),
        )]),
    )
    user_store = users.UserStore([
        users.UserConfig(id="example-profile", api_keys=["fixture-profile-key"]),
    ])
    user_store.set_default_tokens(web_token="fixture-web-token", api_keys=["fixture-general-key"])
    monkeypatch.setattr(users, "get_user_store", lambda: user_store)
    monkeypatch.setattr(completions, "get_config", lambda: config)
    monkeypatch.setattr(task_review, "get_config", lambda: config)
    legacy = AsyncMock(side_effect=lambda key: key == "fixture-legacy-key")
    monkeypatch.setattr(app.state, "api_key_store", SimpleNamespace(verify=legacy), raising=False)
    # Not a TestClient context manager: the real routing table is exercised without running lifespan.
    return TestClient(app), config, legacy


@pytest.mark.parametrize("key", ["fixture-general-key", "fixture-profile-key", "fixture-legacy-key"])
def test_v1_models_lists_only_configured_model_ids(discovery, key):
    client, _, legacy = discovery
    response = client.get("/v1/models", headers={"Authorization": f"Bearer {key}"})
    assert response.status_code == 200
    assert response.json() == {"object": "list", "data": [
        {"id": "example-second", "object": "model", "created": 0, "owned_by": "test-provider"},
        {"id": "example-first", "object": "model", "created": 0, "owned_by": "other-test-provider"},
    ]}
    if key == "fixture-legacy-key":
        legacy.assert_awaited_once_with(key)
    else:
        legacy.assert_not_awaited()


@pytest.mark.parametrize("key", [None, "fixture-unknown-key", "fixture-web-token", "fixture-task-review-key"])
def test_v1_models_rejects_non_completions_credentials(discovery, key):
    client, _, _ = discovery
    headers = {"Authorization": f"Bearer {key}"} if key else {}
    assert client.get("/v1/models", headers=headers).status_code == 401
    if key == "fixture-task-review-key":
        # Bad JSON proves this key passed the dedicated scope check, without doing any review work.
        response = client.post("/v1/task-review", headers=headers, content="{")
        assert response.status_code == 400
        assert response.json()["error"] == "bad_json"


def test_v1_models_handles_empty_config(discovery):
    client, config, _ = discovery
    config.models = []
    response = client.get("/v1/models", headers={"Authorization": "Bearer fixture-general-key"})
    assert response.status_code == 200
    assert response.json() == {"object": "list", "data": []}


def test_discovered_ids_round_trip_through_completions(discovery, monkeypatch):
    client, config, legacy = discovery
    config.models = [
        ModelEntry(id="shared", provider="test-provider"),
        ModelEntry(id="shared", provider="other-test-provider"),
        ModelEntry(id="alias-holder", provider="test-provider", alias=["shadowed", "cross-shadow"]),
        ModelEntry(id="shadowed", provider="test-provider"),  # Both spellings hit the earlier alias.
        ModelEntry(id="cross-shadow", provider="other-test-provider"),
        ModelEntry(id="namespace/item", provider="test-provider"),
        ModelEntry(id="item", provider="namespace"),  # Steals the unqualified slash ID above.
        ModelEntry(id="unavailable", provider="missing-provider"),
        ModelEntry(id="unavailable", provider="test-provider"),  # Bare ID hits the missing provider.
        ModelEntry(id="1", provider="other-test-provider"),  # Bare ID selects the first row by index.
        ModelEntry(id="²", provider="test-provider"),  # isdigit() is true but int() rejects it.
        ModelEntry(id="", provider="test-provider"),  # Not a usable model ID.
        ModelEntry(id="shared", provider="test-provider"),  # Same target is returned only once.
    ]
    config.providers["namespace"] = ProviderConfig()
    monkeypatch.setattr(manager, "get_config", lambda: config)
    build = Mock(side_effect=lambda key, model, *args, **kwargs: SimpleNamespace(model=model, key=key))
    monkeypatch.setattr(manager, "_build_single_provider", build)
    resolved_users = []

    class FakeAgent:
        def __init__(self, model, *, channel, user_id):
            assert channel == "api"
            resolved_users.append(user_id)
            self._provider = manager.create_provider(model)
            self.usage = SimpleNamespace(input_tokens=1, output_tokens=1, cache_tokens=0)

        async def stream_chat(self, messages):
            yield f"{self._provider.key}:{self._provider.model}"

    monkeypatch.setattr(completions, "create_agent", FakeAgent)
    store = SimpleNamespace(
        create_with_id=AsyncMock(), update_title=AsyncMock(), save_message=AsyncMock(),
        load=AsyncMock(return_value=None), touch=AsyncMock(),
    )
    monkeypatch.setattr(completions, "get_session_store", AsyncMock(return_value=store))
    monkeypatch.setattr(completions, "_maybe_regen_title", AsyncMock(return_value=None))
    expected = [
        ("shared", "test-provider", "shared"),
        ("other-test-provider/shared", "other-test-provider", "shared"),
        ("alias-holder", "test-provider", "alias-holder"),
        ("other-test-provider/cross-shadow", "other-test-provider", "cross-shadow"),
        ("test-provider/namespace/item", "test-provider", "namespace/item"),
        ("item", "namespace", "item"),
        ("test-provider/unavailable", "test-provider", "unavailable"),
        ("other-test-provider/1", "other-test-provider", "1"),
        ("test-provider/²", "test-provider", "²"),
    ]
    with OpenAI(api_key="fixture-profile-key", base_url="http://testserver/v1", http_client=client) as sdk:
        models = list(sdk.models.list())
        assert not build.called and not store.create_with_id.called
        assert [(model.id, model.owned_by) for model in models] == [(item[0], item[1]) for item in expected]
        for model, (_, provider, upstream_id) in zip(models, expected, strict=True):
            response = sdk.chat.completions.create(model=model.id, messages=[{"role": "user", "content": "hi"}])
            assert response.choices[0].message.content == f"{provider}:{upstream_id}"
        # Discovery does not become a completions allowlist: an unlisted alias still works.
        alias = sdk.chat.completions.create(model="cross-shadow", messages=[{"role": "user", "content": "hi"}])
        assert alias.choices[0].message.content == "test-provider:alias-holder"
    assert resolved_users == ["example-profile"] * (len(expected) + 1)
    legacy.assert_not_awaited()
