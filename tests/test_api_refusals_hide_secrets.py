"""A refused request must not get its key back in the answer (#964)."""

from __future__ import annotations

import json

import pytest
from fastapi.testclient import TestClient

from openkb.api import create_app

KEY = "sk-private-0123456789"
LOGIN = "https://me:pw-private@example.invalid/v1"
SECRETS = {
    "api_key": KEY,
    "openai_api_base": LOGIN,
    "endpoint_url": LOGIN,
    "secret_access_key": KEY,
    "refresh_token": KEY,
    "password": KEY,
}


@pytest.fixture
def client(tmp_path, monkeypatch) -> TestClient:
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("OPENKB_API_TOKEN", raising=False)
    return TestClient(create_app(), base_url="http://localhost", raise_server_exceptions=False)


def _routes() -> list[tuple[str, str, list[str]]]:
    """Method, path and field names of every route that takes a JSON body."""
    spec = create_app().openapi()
    found = []
    for path, methods in spec["paths"].items():
        for method, operation in methods.items():
            content = operation.get("requestBody", {}).get("content", {})
            schema = content.get("application/json", {}).get("schema")
            if schema:
                schema = spec["components"]["schemas"][schema["$ref"].rsplit("/", 1)[-1]]
                found.append((method.upper(), path, list(schema["properties"])))
    return found


def _bodies(fields: list[str]) -> dict[str, object]:
    return {
        "a list as secret": {"kb": "k", **{name: [value] for name, value in SECRETS.items()}},
        "an object as secret": {"kb": "k", **{name: {"v": v} for name, v in SECRETS.items()}},
        "no other field": SECRETS,
        "a list as body": [SECRETS, KEY],
        "a text as body": KEY,
        "in every other field": {**SECRETS, **{f: SECRETS for f in fields if f not in SECRETS}},
        "deep in every other field": {f: [{"a": [SECRETS]}] for f in fields if f not in SECRETS},
    }


def test_no_route_repeats_a_secret(client):
    routes = _routes()
    assert {"/api/v1/init", "/api/v1/config", "/api/v1/connectors"} <= {r[1] for r in routes}
    refused, repeated = 0, []
    for method, path, fields in routes:
        for name, body in _bodies(fields).items():
            for content_type in ("application/json", "text/plain"):
                headers = {"Content-Type": content_type}
                answer = client.request(method, path, content=json.dumps(body), headers=headers)
                refused += answer.status_code == 422
                # An accepted change answers with the settings, the address among them.
                if answer.status_code >= 400 and "private" in answer.text:
                    repeated.append((method, path, name, content_type))
    assert refused > 200
    assert repeated == []


@pytest.mark.parametrize("value", [[KEY], {"a": KEY}, 5])
def test_the_refusal_still_names_the_field(client, value):
    answer = client.post("/api/v1/init", json={"kb": "k", "api_key": value})
    assert answer.status_code == 422
    (error,) = answer.json()["detail"]
    assert (error["loc"], error["type"]) == (["body", "api_key"], "string_type")
    assert error["msg"] and "input" not in error


def test_no_refusal_repeats_even_a_short_value(client):
    """The password of a gateway, or a PIN sent as a number, can be short (#968)."""
    for value in (4711, 1.5, True, None):
        (error,) = client.post("/api/v1/init", json={"kb": value}).json()["detail"]
        assert error["loc"] == ["body", "kb"] and "input" not in error
    body = {"kb": "k", "doc_name": "d", "stream": "Pw9!short"}
    answer = client.post("/api/v1/recompile", json=body)
    (error,) = answer.json()["detail"]
    assert (error["loc"], error["type"]) == (["body", "stream"], "bool_parsing")
    assert "Pw9" not in answer.text


def test_a_value_with_many_levels(client):
    body = '{"kb": ' + "[" * 900 + "]" * 900 + "}"
    answer = client.post("/api/v1/init", content=body, headers={"Content-Type": "application/json"})
    assert answer.status_code == 422
    assert "input" not in answer.json()["detail"][0]
