"""A key sent in a place not meant for one never comes back (#968)."""

from __future__ import annotations

import json
import logging
import os
import re

import pytest
from fastapi.testclient import TestClient

from openkb.api import create_app
from openkb.api_values import MAX_SHOWN, shown

MARKER = "sk-0MARKER0123456789"  # 20 characters, as the access key id of AWS
JSON = {"Content-Type": "application/json"}


@pytest.fixture
def client(tmp_path, monkeypatch) -> TestClient:
    monkeypatch.chdir(tmp_path)
    # Without a key no route reaches a provider.
    keys = [name for name in os.environ if name.endswith("_API_KEY")]
    for name in ("OPENKB_API_TOKEN", "OPENKB_KB_ROOT", *keys):
        monkeypatch.delenv(name, raising=False)
    return TestClient(create_app(), base_url="http://localhost", raise_server_exceptions=False)


def _operations() -> list[tuple[str, str, dict[str, dict], list[dict], str | None]]:
    """Method, path, fields of the body, parameters and body type of every route."""
    spec = create_app().openapi()
    found = []
    for path, methods in spec["paths"].items():
        for method, operation in methods.items():
            content = operation.get("requestBody", {}).get("content", {})
            kind = next(iter(content), None)
            fields: dict[str, dict] = {}
            if kind:
                ref = content[kind]["schema"]["$ref"].rsplit("/", 1)[-1]
                fields = spec["components"]["schemas"][ref]["properties"]
            found.append((method.upper(), path, fields, operation.get("parameters", []), kind))
    return found


def _wrong_values() -> list[object]:
    return [
        [{"name": "api_key", "value": MARKER}],
        {"passphrase": MARKER},
        {MARKER: 1},
        [[MARKER]],
        json.dumps({"passphrase": MARKER}),
    ]


@pytest.mark.parametrize(
    "body",
    [
        {"kb": [{"name": "api_key", "value": MARKER}]},
        {"kb": {"passphrase": MARKER}},
        {"config": json.dumps({"api_key": MARKER})},
        {"config": {MARKER: 1}},
        {"config": {"model": {"value": MARKER}, "entity_types": MARKER}},
    ],
)
def test_the_known_bodies(client, body):
    path = "/api/v1/config" if "config" in body else "/api/v1/init"
    answer = client.request("PATCH" if "config" in body else "POST", path, json=body)
    assert answer.status_code in (400, 422)
    assert MARKER not in answer.text


def test_no_route_repeats_it_in_an_answer_or_a_log_line(client, caplog):
    caplog.set_level(logging.DEBUG)
    statuses: list[int] = []
    repeated = []

    def send(place: str, method: str, path: str, **request) -> None:
        caplog.clear()
        answer = client.request(method, path, **request)
        statuses.append(answer.status_code)
        if "0MARKER" in answer.text:
            repeated.append((method, path, place, "answer", answer.status_code))
        # The test client logs its own request line; that is not the server.
        lines = [r.getMessage() for r in caplog.records if not r.name.startswith("http")]
        if any("0MARKER" in line for line in lines):
            repeated.append((method, path, place, "log"))

    operations = _operations()
    assert len(operations) > 30
    for method, path, fields, parameters, kind in operations:
        path = re.sub(r"\{.*?\}", "none", path)
        if kind == "application/json":
            for value in _wrong_values():
                send("body", method, path, content=json.dumps(value), headers=JSON)
                send("not JSON", method, path, content=json.dumps(value))
                known = {"kb": "none"} if "kb" in fields else {}
                send("unknown field", method, path, json={**known, "more": value, MARKER: value})
                for name, schema in fields.items():
                    if isinstance(value, str) and _takes_text(schema):
                        continue  # valid there: see the next test
                    send(name, method, path, json={**known, name: value})
            send("broken JSON", method, path, content=f'{{"kb": "{MARKER}', headers=JSON)
        elif kind:
            for name, schema in fields.items():
                if not _takes_text(schema):
                    send(name, method, path, data={"kb": "none", name: MARKER})
            send("unknown field", method, path, data={"kb": "none", "more": MARKER})
            send("wrong type", method, path, json={"kb": MARKER})
        query = {p["name"]: "none" for p in parameters if p["in"] == "query" and p.get("required")}
        send("unknown parameter", method, path, params={"more": MARKER}, headers=JSON)
        for parameter in parameters:
            if parameter["in"] == "query" and not _takes_text(parameter["schema"]):
                query_with = {**query, parameter["name"]: MARKER}
                send(parameter["name"], method, path, params=query_with)
    assert repeated == []
    assert statuses.count(422) > 200


def _takes_text(schema: dict) -> bool:
    if "enum" in schema or "const" in schema:
        return False
    return schema.get("type") == "string" or any(map(_takes_text, schema.get("anyOf", [])))


TEXTS = {
    "long": "sk-0MARKER" + "x" * 98,  # longer than a model may be
    "short": MARKER,
    "line break": "sk-0MARKER01234567\nx",
    "half a character": "sk-0MARKER01234567\ud800",
    "path": "concepts/sk-0MARKER0123456789",
}
# Answers of 200 that hold what was stored.
STORED = {
    ("PATCH", "/api/v1/config", "openai_api_base"),
    ("PATCH", "/api/v1/kb/config", "openai_api_base"),
}


def test_no_refusal_repeats_a_long_text_from_a_field_for_text(client):
    """Every field that takes text, in a knowledge base that exists and with valid other values."""
    assert client.post("/api/v1/init", json={"kb": "k"}).status_code == 200
    statuses: list[int] = []
    repeated = []

    def check(answer, method: str, path: str, name: str, kind: str) -> None:
        statuses.append(answer.status_code)
        if "0MARKER" in answer.text and (method, path, name) not in STORED:
            repeated.append((method, path, name, kind, answer.status_code, answer.text[:200]))

    for method, path, fields, parameters, body_type in _operations():
        url = re.sub(r"\{.*?\}", "none", path)
        texts = {name for name, schema in fields.items() if _takes_text(schema)}
        others = {name: "none" for name in texts} | {"kb": "k"}
        others |= {"stream": False} if "stream" in fields else {}
        query = {p["name"]: "none" for p in parameters if p["in"] == "query" and p.get("required")}
        query |= {"kb": "k"} if "kb" in query else {}
        for kind, text in TEXTS.items():
            for name in texts if body_type == "application/json" else ():
                body = json.dumps({**others, name: text})
                check(
                    client.request(method, url, content=body, headers=JSON),
                    method,
                    path,
                    name,
                    kind,
                )
            for parameter in parameters:
                if parameter["in"] == "query" and _takes_text(parameter["schema"]):
                    asked = {**query, parameter["name"]: text.replace("\ud800", "")}
                    name = parameter["name"]
                    check(client.request(method, url, params=asked), method, path, name, kind)
            if "{" in path:
                url_with = re.sub(r"\{.*?\}", "sk-0MARKER0123456789", path)
                check(client.request(method, url_with, params=query), method, path, "in path", kind)
    assert repeated == []
    assert {400, 404} <= set(statuses)


def test_init_words_a_refused_model_as_the_settings_do(client):
    for text in TEXTS["long"], TEXTS["line break"], TEXTS["half a character"]:
        body = json.dumps({"kb": "a", "model": text})
        answer = client.post("/api/v1/init", content=body, headers=JSON)
        change = json.dumps({"config": {"model": text}})
        expected = client.patch("/api/v1/config", content=change, headers=JSON)
        assert (answer.status_code, answer.json()) == (400, expected.json())
        assert answer.json()["detail"].startswith("Invalid value for config field 'model': ")


def test_an_upload_and_a_name_that_is_taken(client):
    files = {"files": ("a." + MARKER, b"x")}
    long = "sk-0MARKER0123456789"
    assert client.post("/api/v1/init", json={"kb": long}).status_code == 200
    again = client.post("/api/v1/init", json={"kb": long})
    upload = client.post("/api/v1/add", data={"kb": long, "stream": "false"}, files=files)
    for answer in (again, upload):
        assert answer.status_code == 400
        assert "0marker" not in answer.text.lower()


def test_short_names_are_shown_in_full(client):
    answer = client.post("/api/v1/list", json={"kb": "no-such-name"})
    assert answer.json()["detail"] == "Not a knowledge base: no-such-name"
    assert shown("a" * MAX_SHOWN) == "a" * MAX_SHOWN
    assert shown("concepts/attention-is") == "concepts… (21 characters)"


# Fields of requests that take text and hold no key. A new one is not in this list, so the
# test below fails until somebody decides: a ``SecretStr``, or a line here.
NO_SECRET = {
    *("kb", "kb_root", "path", "name", "confirm_name", "doc_name", "identifier", "hash"),
    *("model", "question", "message", "intent", "content", "version", "session_id", "stream"),
    *("provider", "bucket", "region", "prefix", "folder", "entry_id", "lang"),
    *("openai_api_base", "endpoint_url"),  # addresses; the settings show them
}


def test_every_field_that_takes_text_is_a_known_one():
    text, secret = set(), set()
    for _method, _path, fields, parameters, _kind in _operations():
        for name, schema in {**fields, **{p["name"]: p["schema"] for p in parameters}}.items():
            if _takes_text(schema):
                (secret if '"password"' in json.dumps(schema) else text).add(name)
    assert sorted(text - NO_SECRET) == []
    assert sorted(NO_SECRET - text) == [], "no longer a field"
    assert secret == {"api_key"}
