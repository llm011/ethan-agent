"""OpenAI model discovery goes through the real router and API-key scope."""
from hashlib import sha256
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from fastapi.testclient import TestClient
from openai import OpenAI

from ethan.core import users
from ethan.core.config import Config, ModelEntry
from ethan.core.config_parts.models import NetworkConfig, TaskReviewKey
from ethan.interface.api import app
from ethan.interface.routers import completions


@pytest.fixture
def discovery(monkeypatch):
    config = Config(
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


def test_v1_models_handles_empty_config(discovery):
    client, config, _ = discovery
    config.models = []
    response = client.get("/v1/models", headers={"Authorization": "Bearer fixture-general-key"})
    assert response.status_code == 200
    assert response.json() == {"object": "list", "data": []}


def test_openai_sdk_can_discover_models(discovery):
    client, _, _ = discovery
    with OpenAI(api_key="fixture-general-key", base_url="http://testserver/v1", http_client=client) as sdk:
        assert [model.id for model in sdk.models.list()] == ["example-second", "example-first"]
