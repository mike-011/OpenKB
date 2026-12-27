"""Values of a request that an answer cannot repeat as they are (#945).

NaN, infinity and half of a surrogate pair pass the JSON reader of the server, but
an answer cannot hold them. The answer that named such a value became a 500.
"""

from __future__ import annotations

import json

import pytest
from fastapi.testclient import TestClient

from openkb.api import create_app

VALUES = {
    "half a character": (r'"\ud800"', r"\ud800"),
    "not a number": ("NaN", "nan"),
    "infinity": ("-Infinity", "-inf"),
    "inside a list": (r'["\ud800", NaN]', None),  # lists and objects are not repeated
    "inside an object": (r'{"\ud800": Infinity}', None),
}


@pytest.fixture
def client(tmp_path, monkeypatch) -> TestClient:
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("OPENKB_API_TOKEN", raising=False)
    return TestClient(create_app(), base_url="http://localhost", raise_server_exceptions=False)


def _send(client: TestClient, method: str, path: str, body: str):
    return client.request(method, path, content=body, headers={"Content-Type": "application/json"})


def _strict(text: str):
    def refuse(name: str):
        raise AssertionError(f"{name} is not JSON")

    return json.loads(text, parse_constant=refuse)


@pytest.mark.parametrize("sent, shown", VALUES.values(), ids=VALUES)
def test_init_names_the_refused_name(client, sent, shown):
    answer = _send(client, "POST", "/api/v1/init", f'{{"kb": {sent}}}')
    assert answer.status_code == 422, answer.text
    (error,) = _strict(answer.text)["detail"]
    assert error["loc"] == ["body", "kb"]
    assert error["msg"]
    assert error.get("input") == shown


def _routes_with_a_knowledge_base() -> list[tuple[str, str]]:
    spec = create_app().openapi()
    found = []
    for path, methods in spec["paths"].items():
        for method, operation in methods.items():
            content = operation.get("requestBody", {}).get("content", {})
            ref = content.get("application/json", {}).get("schema", {}).get("$ref", "")
            schema = spec["components"]["schemas"].get(ref.rsplit("/", 1)[-1], {})
            if "kb" in schema.get("properties", {}):
                found.append((method.upper(), path))
    return found


def test_every_route_that_takes_a_knowledge_base_refuses_with_a_reason(client):
    routes = _routes_with_a_knowledge_base()
    assert ("POST", "/api/v1/init") in routes and len(routes) > 15
    answers = {
        (path, sent): _send(client, method, path, f'{{"kb": {sent}}}').status_code
        for method, path in routes
        for sent, _shown in VALUES.values()
    }
    assert {key: code for key, code in answers.items() if code >= 500} == {}


def test_a_path_that_is_no_text_is_refused(client):
    answer = _send(client, "POST", "/api/v1/init", '{"kb": "k", "path": NaN}')
    assert answer.status_code == 422, answer.text


def test_a_refusal_after_the_check_can_name_the_value(client):
    assert _send(client, "POST", "/api/v1/init", '{"kb": "k"}').status_code == 200
    answer = _send(client, "POST", "/api/v1/recompile", r'{"kb": "k", "doc_name": "\ud800"}')
    assert answer.status_code == 404, answer.text
    assert r"\ud800" in _strict(answer.text)["detail"]


def test_an_ordinary_refusal_is_unchanged(client):
    answer = _send(client, "POST", "/api/v1/init", '{"kb": "Київ", "model": 5}')
    (error,) = answer.json()["detail"]
    assert (error["type"], error["input"]) == ("string_type", 5)
    assert _send(client, "GET", "/api/v1/nothing-here", "").status_code == 404
