"""A key sent in a place not meant for one never comes back (#968)."""

from __future__ import annotations

import importlib
import json
import logging
import pkgutil
import re
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from pydantic import BaseModel, SecretStr

import openkb
from openkb.api import create_app
from openkb.api_unwritable import MAX_SHOWN, holds_secret

MARKER = "sk-0MARKER0123456789"  # 20 characters, as the shortest key in use
JSON = {"Content-Type": "application/json"}


@pytest.fixture
def client(tmp_path, monkeypatch) -> TestClient:
    monkeypatch.chdir(tmp_path)
    for name in ("OPENKB_API_TOKEN", "OPENKB_KB_ROOT"):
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
                        continue  # a valid value there; a name in it may be repeated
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


# Fields of requests that take text and hold no secret. A new field is not in this list, so
# the test below fails until somebody decides: add it here, or let ``holds_secret`` know it.
NO_SECRET = {
    *("kb", "kb_root", "path", "name", "confirm_name", "doc_name", "identifier", "hash"),
    *("model", "question", "message", "intent", "content", "version", "session_id", "stream"),
    *("provider", "bucket", "region", "prefix", "folder"),
}


def test_every_field_that_takes_text_is_a_known_one():
    undecided = set()
    for _method, _path, fields, parameters, _kind in _operations():
        every = {**fields, **{p["name"]: p["schema"] for p in parameters}}
        undecided |= {n for n, s in every.items() if _takes_text(s) and not holds_secret(n)}
    assert sorted(undecided - NO_SECRET) == []
    assert sorted(NO_SECRET - undecided) == [], "no longer a field"


def _models(base: type = BaseModel) -> list[type[BaseModel]]:
    for module in pkgutil.iter_modules(openkb.__path__, "openkb."):
        if module.name.startswith("openkb.api"):
            importlib.import_module(module.name)
    found, todo = [], [base]
    while todo:
        for model in todo.pop().__subclasses__():
            todo.append(model)
            if model.__module__.startswith("openkb."):
                found.append(model)
    return found


def test_every_secret_field_is_known_to_the_rule():
    names = {
        name
        for model in _models()
        for name, field in model.model_fields.items()
        if "SecretStr" in repr(field.annotation)
    }
    assert "api_key" in names
    assert [name for name in names if not holds_secret(name)] == []


def test_every_key_is_a_secret_field():
    """Plain text would put the key into the printed form of the request."""
    plain = [
        (model.__name__, name)
        for model in _models()
        if model.__name__.endswith("Request")
        for name, field in model.model_fields.items()
        if holds_secret(name) and "SecretStr" not in repr(field.annotation)
    ]
    # Addresses: shown in the settings, but never repeated in a refusal.
    assert {name for _model, name in plain} <= {"openai_api_base", "endpoint_url"}
    assert SecretStr("x") and "x" not in repr(SecretStr("x"))


def test_every_secret_of_the_documentation_is_known_to_the_rule():
    text = (Path(__file__).parent.parent / ".env.example").read_text(encoding="utf-8")
    names = set(re.findall(r"^#? ?([A-Z][A-Z0-9_]+)=", text, re.MULTILINE))
    ordinary = {"OPENKB_KB_ROOT", "OPENKB_GDRIVE_CLIENT_ID", "OPENKB_ONEDRIVE_CLIENT_ID"}
    assert {"LLM_API_KEY", "OPENKB_API_TOKEN", "OPENKB_S3_SECRET_ACCESS_KEY"} <= names
    assert {name for name in names if not holds_secret(name)} == ordinary


@pytest.mark.parametrize(
    "name", ["passphrase", "pwd", "cookie", "dsn", "jwt", "password", "bearer", "login"]
)
def test_likely_names_of_new_secrets_are_known(name):
    assert holds_secret(name)


def test_the_limit_is_below_the_shortest_key():
    assert MAX_SHOWN < len(MARKER) == 20
