"""No setting is stored that makes the settings unreadable (#964)."""

from __future__ import annotations

import json

import pytest
from fastapi.testclient import TestClient

from openkb.api import create_app
from openkb.api_models import GlobalConfigPatchRequest, KbConfigPatchRequest, _KbConfigWritable

HALF = "\ud800"
CONFIG, KB_CONFIG = "/api/v1/config", "/api/v1/kb/config"


@pytest.fixture
def client(tmp_path, monkeypatch) -> TestClient:
    monkeypatch.chdir(tmp_path)
    for name in ("OPENKB_API_TOKEN", "OPENKB_KB_ROOT"):
        monkeypatch.delenv(name, raising=False)
    client = TestClient(create_app(), base_url="http://localhost", raise_server_exceptions=False)
    assert client.post("/api/v1/init", json={"kb": "k"}).status_code == 200
    return client


def _changes(model: type) -> list[dict]:
    """The odd value in every field of the request, alone and in a list."""
    inner = [{"config": {name: v}} for name in _KbConfigWritable.model_fields for v in _odd()]
    fields = set(model.model_fields) - {"kb", "config"}
    return inner + [{name: value} for name in sorted(fields) for value in _odd()]


def _odd() -> list:
    return [HALF, f"/{HALF}", [HALF], ["person", f"a{HALF}"]]


@pytest.mark.parametrize(
    ("path", "model", "extra"),
    [(CONFIG, GlobalConfigPatchRequest, {}), (KB_CONFIG, KbConfigPatchRequest, {"kb": "k"})],
)
def test_every_field_of_both_routes_refuses_it(client, path, model, extra):
    for change in _changes(model):
        body = json.dumps({**extra, **change})
        answer = client.patch(path, content=body, headers={"Content-Type": "application/json"})
        assert answer.status_code in (400, 422), (change, answer.text)
        assert "valid dictionary" not in answer.text, "the body was not read as JSON"
        for read in (CONFIG, KB_CONFIG):
            assert client.get(read, params={"kb": "k"}).status_code == 200, change


def test_ordinary_entity_types_are_stored(client):
    types = ["person", "місто"]
    answer = client.patch(CONFIG, json={"config": {"entity_types": types}})
    assert answer.status_code == 200
    assert set(types) <= set(client.get(KB_CONFIG, params={"kb": "k"}).json()["entity_types"])
