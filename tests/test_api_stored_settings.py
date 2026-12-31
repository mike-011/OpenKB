"""No setting is stored that makes the settings unreadable (#964)."""

from __future__ import annotations

import json

import litellm
import pytest
import yaml
from fastapi.testclient import TestClient

from openkb.api import create_app
from openkb.api_models import GlobalConfigPatchRequest, KbConfigPatchRequest, _KbConfigWritable
from openkb.config import kb_root_dir, resolve_credential_bundle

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


@pytest.mark.parametrize(
    ("config", "setting", "ignored", "shown"),
    [
        ({}, None, False, "http://saved.example.com/v1"),
        (
            {
                "gateway_api_base": "http://gateway.example.com/v1",
                "litellm": {"api_base": "http://block.example.com/v1"},
            },
            "gateway_api_base",
            False,
            "http://gateway.example.com/v1",
        ),
        (
            {"litellm": {"api_base": "http://block.example.com/v1"}},
            "litellm: api_base",
            False,
            "http://block.example.com/v1",
        ),
        (
            {"model": "replicate/x", "litellm": {"api_base": "http://block.example.com/v1"}},
            None,
            True,
            "http://saved.example.com/v1",
        ),
    ],
    ids=["no override", "gateway wins", "litellm block", "fixed host ignores block"],
)
def test_the_settings_name_the_address_in_force(
    client, monkeypatch, config, setting, ignored, shown
):
    for name in ("OPENAI_API_BASE", "OLLAMA_API_BASE", "AWS_BEDROCK_RUNTIME_ENDPOINT"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(
        litellm.LiteLLMProxyChatConfig, "should_use_litellm_proxy_by_default", lambda: False
    )
    kb = kb_root_dir() / "k"
    path = kb / ".openkb" / "config.yaml"
    stored = yaml.safe_load(path.read_text(encoding="utf-8"))
    path.write_text(yaml.safe_dump({**stored, "model": "openai/x", **config}), encoding="utf-8")
    assert (
        client.patch(
            KB_CONFIG,
            json={
                "kb": "k",
                "api_key": "fake-key",
                "openai_api_base": "http://saved.example.com/v1",
            },
        ).status_code
        == 200
    )
    answer = client.get(KB_CONFIG, params={"kb": "k"})
    assert answer.status_code == 200, answer.text
    data = answer.json()
    assert (data.get("api_base_setting"), data.get("api_base_block_ignored")) == (setting, ignored)
    assert data["openai_api_base"] == shown


@pytest.mark.parametrize(
    ("address", "shown"),
    [
        ("http://me:s3cret@llm.example.com/v1", "http://***@llm.example.com/v1"),
        ("http://me:s3/c?r#et@llm.example.com/v1", "http://***"),
        ("http://me:p@s3cret@llm.example.com/v1", "http://***@llm.example.com/v1"),
        (
            "http://llm.example.com/v1?user=ron&key=s3cret",
            "http://llm.example.com/v1?user=***&key=***",
        ),
        (
            "http://llm.example.com/v1?user=ron@noname099.xyz&key=s3cret",
            "http://***",
        ),
        ("http://llm.example.com/v1?key=s3@cret", "http://***"),
        (
            "http://me:s3cret@llm.example.com/v1?key=s3@cret",
            "http://***",
        ),
        ("http://llm.example.com/v1/@s3cret/x", "http://***"),
        ("http://llm.example.com/v1?s3NyZXQ==", "http://llm.example.com/v1?***"),
        ("me:s3cret@llm.example.com/v1", "***"),
        ("s3cret\uff20llm.example.com/v1", "***"),
        ("http://me:s3cret\uff20llm.example.com/v1", "http://***@llm.example.com/v1"),
        ("http://llm.example.com:8080/v1", "http://llm.example.com:8080/v1"),
        ("http://[::1]:8080/v1?key=s3cret&s3cret", "http://[::1]:8080/v1?key=***&***"),
        ("http://llm.example.com/v1#s3cret", "http://llm.example.com/v1?***"),
        ("http://користувач:s3cret@llm.example.com/v1", "http://***@llm.example.com/v1"),
    ],
)
def test_a_login_in_the_address_of_the_block_is_hidden(client, monkeypatch, address, shown):
    """The requests still get it (#1133)."""
    for name in ("OPENAI_API_BASE", "OLLAMA_API_BASE", "AWS_BEDROCK_RUNTIME_ENDPOINT"):
        monkeypatch.delenv(name, raising=False)
    kb = kb_root_dir() / "k"
    path = kb / ".openkb" / "config.yaml"
    stored = yaml.safe_load(path.read_text(encoding="utf-8"))
    config = {**stored, "model": "openai/x", "litellm": {"api_base": address}}
    path.write_text(yaml.safe_dump(config), encoding="utf-8")

    read = client.get(KB_CONFIG, params={"kb": "k"})
    changed = client.patch(KB_CONFIG, json={"kb": "k", "config": {"language": "uk"}})

    for answer in (read, changed):
        assert answer.status_code == 200, answer.text
        assert answer.json()["openai_api_base"] == shown
        assert "s3" not in answer.text
    assert resolve_credential_bundle(kb).base_url == address
