"""One stored value that cannot be used does not make the settings unreadable (#968)."""

from __future__ import annotations

import logging

import pytest
import yaml
from fastapi.testclient import TestClient

from openkb import config
from openkb.api import create_app
from openkb.config import resolve_effective_config

CONFIG, KB_CONFIG = "/api/v1/config", "/api/v1/kb/config"
HALF = "a\ud800"
DAMAGED = {
    "language": [HALF, 5, ["en"]],
    "pageindex_threshold": ["many", [], float("nan"), float("inf"), True, HALF],
    "entity_types": [HALF, 5, {"a": 1}, "person"],
    "kb_root": [HALF, 5, ["/x"], "a\0b"],
}
CASES = [(key, value) for key, values in DAMAGED.items() for value in values]


@pytest.fixture
def client(tmp_path, monkeypatch) -> TestClient:
    monkeypatch.chdir(tmp_path)
    for name in ("OPENKB_API_TOKEN", "OPENKB_KB_ROOT"):
        monkeypatch.delenv(name, raising=False)
    client = TestClient(create_app(), base_url="http://localhost", raise_server_exceptions=False)
    assert client.post("/api/v1/init", json={"kb": "k"}).status_code == 200
    return client


def _store(path, **values) -> None:
    data = yaml.safe_load(path.read_text(encoding="utf-8")) if path.exists() else {}
    path.write_text(yaml.safe_dump({**(data or {}), **values}), encoding="utf-8")


def _read(client) -> tuple[dict, dict]:
    answers = client.get(CONFIG), client.get(KB_CONFIG, params={"kb": "k"})
    assert [answer.status_code for answer in answers] == [200, 200], [a.text for a in answers]
    return answers[0].json(), answers[1].json()


@pytest.mark.parametrize(("key", "value"), CASES)
def test_a_damaged_global_value_is_ignored(client, key, value):
    before = _read(client)
    _store(config.GLOBAL_CONFIG_PATH, **{key: value})
    assert _read(client) == before


@pytest.mark.parametrize(("key", "value"), [case for case in CASES if case[0] != "kb_root"])
def test_a_damaged_value_of_a_knowledge_base_is_ignored(client, key, value):
    path = config.kb_root_dir() / "k" / ".openkb" / "config.yaml"
    _store(path, **{key: None})  # inherited, as after a reset
    before = _read(client)
    _store(path, **{key: value})
    assert _read(client) == before


def test_the_other_entity_types_stay(client, caplog):
    _store(config.GLOBAL_CONFIG_PATH, entity_types=["animal", HALF, 5, "plant"])
    general, kb = _read(client)
    assert general["entity_types"] == kb["entity_types"] == ["animal", "plant", "other"]
    assert kb["global_values"]["entity_types"] == ["animal", "plant"]


def test_a_warning_names_the_key_and_the_way_out_once(client, caplog):
    _store(config.GLOBAL_CONFIG_PATH, entity_types=[HALF])
    caplog.set_level(logging.WARNING)
    for _ in range(3):
        _read(client)
    (text,) = [r.getMessage() for r in caplog.records if "cannot be used" in r.getMessage()]
    assert "'entity_types'" in text and str(config.GLOBAL_CONFIG_PATH) in text
    assert "Set it again in the settings" in text


def test_another_change_keeps_the_damaged_value_and_a_new_one_repairs_it(client):
    _store(config.GLOBAL_CONFIG_PATH, entity_types=[HALF])

    def stored():
        return yaml.safe_load(config.GLOBAL_CONFIG_PATH.read_text(encoding="utf-8"))

    assert client.patch(CONFIG, json={"config": {"language": "uk"}}).status_code == 200
    assert (stored()["entity_types"], stored()["language"]) == ([HALF], "uk")
    assert client.patch(CONFIG, json={"config": {"entity_types": ["x"]}}).status_code == 200
    assert stored()["entity_types"] == ["x"]


def test_a_threshold_with_a_fraction_still_counts(client):
    _store(config.GLOBAL_CONFIG_PATH, pageindex_threshold=7.5)
    general, kb = _read(client)
    assert (general["pageindex_threshold"], kb["global_values"]["pageindex_threshold"]) == (8, 8)


def test_the_command_line_reads_the_same(client):
    _store(config.GLOBAL_CONFIG_PATH, language=[HALF], entity_types=["animal", HALF])
    effective, sources = resolve_effective_config(config.kb_root_dir() / "k")
    assert effective["entity_types"] == ["animal"]
    assert isinstance(effective["language"], str) and sources["language"] != "global"


@pytest.mark.parametrize("model", [HALF, 5, ["m"], {"a": 1}])
def test_no_other_model_stands_in_for_a_damaged_one(client, model):
    """The model decides which provider gets the documents."""
    path = config.kb_root_dir() / "k" / ".openkb" / "config.yaml"
    _store(path, model=None)
    _store(config.GLOBAL_CONFIG_PATH, model=model)
    for answer in (client.get(CONFIG), client.get(KB_CONFIG, params={"kb": "k"})):
        assert answer.status_code == 409, answer.text
        assert "'model' in global.yaml must be text" in answer.json()["detail"]
        assert str(config.GLOBAL_CONFIG_DIR) not in answer.text

    # One of the knowledge base itself wins, as always.
    _store(path, model="openai/own")
    assert client.get(KB_CONFIG, params={"kb": "k"}).json()["model"] == "openai/own"
    _store(path, model=model)
    answer = client.get(KB_CONFIG, params={"kb": "k"})
    assert (answer.status_code, "'model' in config.yaml" in answer.text) == (409, True)

    # The way out that the answer names.
    body = {"config": {"model": "openai/new"}}
    assert client.patch(CONFIG, json=body).status_code == 200
    assert client.patch(KB_CONFIG, json={"kb": "k", **body}).json()["model"] == "openai/new"
