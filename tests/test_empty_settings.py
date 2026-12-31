"""An empty setting is not set, and what reading refuses is never stored (#977)."""

from __future__ import annotations

import json
import logging

import pytest
import yaml
from click.testing import CliRunner
from fastapi.testclient import TestClient

from openkb import config
from openkb.api import create_app
from openkb.cli import cli
from openkb.config import load_config, resolve_effective_config, resolve_per_request_overrides
from openkb.connectors import store
from openkb.connectors.state import state_path
from openkb.connectors.store import load_bindings, unusable_bindings
from openkb.stored_settings import usable_settings

CONFIG, KB_CONFIG = "/api/v1/config", "/api/v1/kb/config"
LAYERED = {
    "model": "openai/own",
    "language": "uk",
    "pageindex_threshold": 77,
    "entity_types": ["animal", "other"],
}
EMPTY = ["", " null", " ~", ' ""', ' "  "']
NO_TYPES = [" []", ' [""]', ' [null, " "]']  # a list that names nothing
EMPTY_LAYERED = [
    *((key, empty) for key in LAYERED for empty in EMPTY),
    *(("entity_types", empty) for empty in NO_TYPES),
]
HALF, NULL = "a\ud800", "a\0b"


@pytest.fixture
def client(tmp_path, monkeypatch) -> TestClient:
    monkeypatch.chdir(tmp_path)
    for name in ("OPENKB_API_TOKEN", "OPENKB_KB_ROOT"):
        monkeypatch.delenv(name, raising=False)
    client = TestClient(create_app(), base_url="http://localhost", raise_server_exceptions=False)
    assert client.post("/api/v1/init", json={"kb": "k"}).status_code == 200
    _kb_file().write_text("", encoding="utf-8")
    return client


def _send(client, method: str, path: str, body: dict):
    """As ASCII, because the test client itself cannot write half of a character."""
    return client.request(
        method, path, content=json.dumps(body), headers={"Content-Type": "application/json"}
    )


def _kb_file():
    return config.kb_root_dir() / "k" / ".openkb" / "config.yaml"


def _read(client) -> tuple[dict, dict]:
    answers = client.get(CONFIG), client.get(KB_CONFIG, params={"kb": "k"})
    assert [answer.status_code for answer in answers] == [200, 200], [a.text for a in answers]
    return answers[0].json(), answers[1].json()


@pytest.mark.parametrize(
    ("key", "empty"), [*EMPTY_LAYERED, *(("kb_root", empty) for empty in EMPTY)]
)
def test_an_empty_global_setting_is_the_default(client, caplog, key, empty):
    before = _read(client)
    with config.GLOBAL_CONFIG_PATH.open("a", encoding="utf-8") as fh:
        fh.write(f"{key}:{empty}\n")
    caplog.set_level(logging.WARNING)
    assert _read(client) == before
    assert not [r for r in caplog.records if key in r.getMessage()]


@pytest.mark.parametrize(("key", "empty"), EMPTY_LAYERED)
def test_an_empty_setting_of_a_knowledge_base_is_inherited(client, caplog, key, empty):
    """Also the threshold: nothing is stored, so there is no choice that could be lost."""
    assert client.patch(CONFIG, json={"config": LAYERED}).status_code == 200
    _kb_file().write_text(f"{key}:{empty}\n", encoding="utf-8")
    caplog.set_level(logging.WARNING)
    _, own = _read(client)
    assert (own[key], own["sources"][key]) == (LAYERED[key], "global")
    assert load_config(_kb_file())[key] == config.DEFAULT_CONFIG[key]
    assert not [r for r in caplog.records if key in r.getMessage()]


@pytest.mark.parametrize("empty", EMPTY)
@pytest.mark.parametrize("key", ["known_kbs", "kb_aliases", "default_kb"])
def test_an_empty_list_of_knowledge_bases_takes_a_new_one(client, tmp_path, key, empty):
    data = yaml.safe_load(config.GLOBAL_CONFIG_PATH.read_text(encoding="utf-8"))
    data.pop(key)
    text = yaml.safe_dump(data) + f"{key}:{empty}\n"
    config.GLOBAL_CONFIG_PATH.write_text(text, encoding="utf-8")
    answer = client.post("/api/v1/init", json={"kb": "new", "path": str(tmp_path / "x")})
    assert answer.status_code == 200, answer.text
    assert "new" in [kb["name"] for kb in client.get("/api/v1/kbs").json()["knowledge_bases"]]


@pytest.mark.parametrize("empty", EMPTY)
def test_the_other_settings_of_a_knowledge_base(client, caplog, empty):
    keys = "auto_delete_added_files debug timeout concurrency context_length extra_headers"
    keys = f"{keys} litellm ollama gateway_api_base version".split()
    _kb_file().write_text("".join(f"{key}:{empty}\n" for key in keys), encoding="utf-8")
    caplog.set_level(logging.WARNING)
    effective = resolve_effective_config(_kb_file().parent.parent)[0]
    assert effective == config.DEFAULT_CONFIG
    assert client.get(KB_CONFIG, params={"kb": "k"}).status_code == 200
    assert not [r for r in caplog.records if "config:" in r.getMessage()]


@pytest.mark.parametrize("empty", EMPTY)
def test_empty_parallel_tool_calls_keeps_its_own_meaning(empty, tmp_path):
    data = yaml.safe_load(f"parallel_tool_calls:{empty}\n")
    assert usable_settings(data, tmp_path / "x") == {"parallel_tool_calls": None}
    assert "parallel_tool_calls" not in usable_settings({}, tmp_path / "x")


@pytest.mark.parametrize("empty", [None, "", " "])
def test_an_empty_litellm_key_leaves_the_top_level_one_alone(empty):
    own = {"timeout": 30, "extra_headers": {"A": "b"}}
    block = {"litellm": {"timeout": empty, "extra_headers": empty, "drop_params": None}}
    assert resolve_per_request_overrides({**own, **block}) == (
        {"A": "b"},
        30,
        {"drop_params": None},
    )


def test_a_list_that_holds_itself_does_not_end_in_an_error(client):
    _kb_file().write_text("entity_types: &a [*a]\n", encoding="utf-8")
    _read(client)


# Every kind of value that reading calls damaged.
DAMAGED = {
    "model": [HALF, NULL, 5, ["m"], {"a": 1}, True],
    "language": [HALF, NULL, 5, ["en"], {"a": 1}, True],
    "pageindex_threshold": [HALF, NULL, "many", ".nan", [5], {"a": 1}, True, False],
    "entity_types": [[HALF], [NULL], ["x", 5], [None], [["x"]], "person", 5, {"a": 1}],
}
CASES = [(key, value) for key, values in DAMAGED.items() for value in values]


@pytest.mark.parametrize(("key", "value"), CASES)
def test_what_reading_refuses_is_refused_before_it_is_stored(client, key, value):
    before = config.GLOBAL_CONFIG_PATH.read_bytes(), _kb_file().read_bytes()
    body = {"config": {key: value}}
    answers = [
        _send(client, "PATCH", CONFIG, body),
        _send(client, "PATCH", KB_CONFIG, {"kb": "k", **body}),
    ]
    if key == "model":
        answers.append(_send(client, "POST", "/api/v1/init", {"kb": "new", "model": value}))
        assert not (config.kb_root_dir() / "new").exists()
    for answer in answers:
        assert answer.status_code in (400, 422), answer.text
        assert key in answer.text
    assert (config.GLOBAL_CONFIG_PATH.read_bytes(), _kb_file().read_bytes()) == before


@pytest.mark.parametrize("value", [HALF, NULL, 5, ["/x"], "~nosuchuser-977/x"])
def test_the_folder_for_new_knowledge_bases_too(client, value):
    before = config.GLOBAL_CONFIG_PATH.read_bytes()
    assert _send(client, "PATCH", CONFIG, {"kb_root": value}).status_code in (400, 422)
    assert config.GLOBAL_CONFIG_PATH.read_bytes() == before


@pytest.mark.parametrize("option", ["--model", "--language"])
@pytest.mark.parametrize("value", [HALF, NULL])
def test_the_command_line_refuses_the_same(client, tmp_path, option, value):
    folder = tmp_path / "new"
    folder.mkdir()
    result = CliRunner().invoke(cli, ["--kb-dir", str(folder), "init", option, value], input="\n")
    assert result.exit_code == 2, result.output
    assert "must not contain" in result.output
    assert not list(folder.iterdir())


S3 = {"provider": "s3", "region": "r", "bucket": "b", "endpoint_url": "https://s3.example.com"}
DRIVE = {"provider": "gdrive", "folder": "0123456789abc"}
ONEDRIVE = {"provider": "onedrive", "path": "a/b"}
FIELDS = [
    *((S3, key) for key in ("kb", "name", "provider", "region", "bucket", "prefix")),
    (S3, "endpoint_url"),
    (DRIVE, "folder"),
    (ONEDRIVE, "path"),
]


@pytest.mark.parametrize("bad", [HALF, NULL])
@pytest.mark.parametrize(("body", "field"), FIELDS, ids=[f"{b['provider']}-{f}" for b, f in FIELDS])
def test_a_source_with_text_that_nothing_can_hold(client, monkeypatch, body, field, bad):
    monkeypatch.setenv("OPENKB_S3_ACCESS_KEY_ID", "id")
    monkeypatch.setenv("OPENKB_S3_SECRET_ACCESS_KEY", "dummy")
    before = _kb_file().read_bytes()
    answer = _send(
        client, "POST", "/api/v1/connectors", {"kb": "k", "name": "n", **body, field: bad}
    )
    assert 400 <= answer.status_code < 500, answer.text
    if field in ("region", "bucket", "prefix", "path"):
        assert "must not contain" in answer.json()["detail"]
    assert _kb_file().read_bytes() == before


@pytest.mark.parametrize("bad", [HALF, NULL])
@pytest.mark.parametrize("route", ["remove", "sync"])
@pytest.mark.parametrize("field", ["kb", "name"])
def test_the_other_routes_of_the_sources(client, route, field, bad):
    body = {"kb": "k", "name": "n", field: bad}
    answer = _send(client, "POST", f"/api/v1/connectors/{route}", body)
    assert answer.status_code < 500, answer.text


def test_a_damaged_source_does_not_hide_the_others(client):
    good = {"name": "good", "provider": "s3", "region": "r", "bucket": "b"}
    bad = [{**good, "name": HALF}, {**good, "name": "x", "bucket": HALF}, {"provider": HALF}]
    _kb_file().write_text(yaml.safe_dump({"connectors": [*bad, good]}), encoding="utf-8")
    answer = client.get("/api/v1/connectors", params={"kb": "k"})
    assert answer.status_code == 200, answer.text
    assert [row["error"] is None for row in answer.json()["connectors"]].count(True) == 1


def test_an_empty_field_of_a_source_is_not_the_text_none(client):
    _kb_file().write_text(
        "connectors:\n- {name: a, provider: s3, region: , bucket: b, endpoint_url: 'http://localhost'}\n"
        "- {name: c, provider: s3, region: r, bucket: }\n",
        encoding="utf-8",
    )
    (binding,) = load_bindings(_kb_file().parent.parent)
    assert (binding.name, binding.region) == ("a", "auto")


def test_the_number_zero_as_prefix_is_not_guessed(client):
    """It meant the whole bucket. As the folder ``0`` it would remove what is outside of it."""
    row = {"provider": "s3", "region": "r", "bucket": "b"}
    values = {"a": "0", "b": False, "c": [], "d": "x"}
    rows = [{**row, "name": name, "prefix": value} for name, value in values.items()]
    rows.append({**row, "name": "e", "endpoint_url": False})
    rows.append({**row, "name": "f", "endpoint_url": 0})
    rows.append({**row, "name": "g", "prefix": 0})
    _kb_file().write_text(yaml.safe_dump({"connectors": rows}), encoding="utf-8")
    kb_dir = _kb_file().parent.parent
    found = {binding.name: binding for binding in load_bindings(kb_dir)}
    assert {name: found[name].prefix for name in values} == {"a": "0", "b": "", "c": "", "d": "x"}
    assert found["e"].endpoint_url == ""
    reasons = {item.name: item.reason for item in unusable_bindings(kb_dir)}
    assert set(reasons) == {"f", "g"}
    assert "must start with http" in reasons["f"]
    assert "Write '0' in quotes" in reasons["g"]


GOOD = {"name": "good", "provider": "s3", "region": "r", "bucket": "b"}
UNUSABLE = [
    {**GOOD, "name": HALF},
    {**GOOD, "name": ["x"]},
    {**GOOD, "name": None},
    {"provider": "s3"},
    {**GOOD, "provider": "other"},
    {"provider": HALF},
    "text",
    None,
    5,
]


def _sources(client) -> list[dict]:
    answer = client.get("/api/v1/connectors", params={"kb": "k"})
    assert answer.status_code == 200, answer.text
    return answer.json()["connectors"]


@pytest.mark.parametrize("item", UNUSABLE, ids=repr)
def test_every_entry_that_cannot_be_used_can_be_removed(client, item):
    """Exactly this one, also when it has the name of a good one."""
    _kb_file().write_text(yaml.safe_dump({"connectors": [GOOD, item]}), encoding="utf-8")
    state = {"good": {"provider": "s3", "last_sync_at": "2026-12-28T00:00:00Z"}}
    state_path(_kb_file().parent.parent).write_text(json.dumps(state), encoding="utf-8")
    good, bad = _sources(client)
    assert "entry_id" not in good
    body = {"kb": "k", "entry_id": bad["entry_id"]}
    answer = client.post("/api/v1/connectors/remove", json=body)
    assert answer.status_code == 200, answer.text
    assert _sources(client) == [good] and good["last_sync_at"]
    again = client.post("/api/v1/connectors/remove", json=body)
    assert (again.status_code, "Load the list again" in again.text) == (404, True)


def test_the_id_of_an_entry_does_not_confirm_a_guess_of_its_content(monkeypatch):
    """A key written into an entry by hand is part of the content (#977)."""
    entry = {"provider": "s3", "secret_key": "made-up"}
    first = store._entry_id(entry)
    assert first == store._entry_id(dict(entry)) != store._entry_id({**entry, "secret_key": "x"})
    monkeypatch.setattr(store, "_ENTRY_ID_KEY", b"another start of the server")
    assert store._entry_id(entry) != first


@pytest.mark.parametrize("stored", [5, 0, " 5 "])
def test_a_source_is_removed_by_the_name_that_the_list_shows(client, stored):
    text = yaml.safe_dump({"connectors": [{**GOOD, "name": stored}]})
    _kb_file().write_text(text, encoding="utf-8")
    (row,) = _sources(client)
    body = {"kb": "k", "name": row["name"]}
    assert client.post("/api/v1/connectors/remove", json=body).status_code == 200
    assert _sources(client) == []


def test_half_of_a_character_in_a_stored_name_is_no_error_after_the_removal(client):
    text = yaml.safe_dump({"connectors": [{**GOOD, "name": HALF}]})
    _kb_file().write_text(text, encoding="utf-8")
    answer = _send(client, "POST", "/api/v1/connectors/remove", {"kb": "k", "name": HALF})
    assert answer.status_code == 200, answer.text
    assert _sources(client) == []


@pytest.mark.parametrize("body", [{}, {"name": "a", "entry_id": "b"}, {"name": ""}])
def test_a_removal_names_one_entry(client, body):
    _kb_file().write_text(yaml.safe_dump({"connectors": ["text", GOOD]}), encoding="utf-8")
    answer = client.post("/api/v1/connectors/remove", json={"kb": "k", **body})
    assert answer.status_code in (404, 422), answer.text
    assert len(_sources(client)) == 2
