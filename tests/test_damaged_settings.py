"""One stored value that cannot be used does not make the settings unreadable (#968)."""

from __future__ import annotations

import logging

import pymupdf
import pytest
import yaml
from click.testing import CliRunner
from fastapi.testclient import TestClient

from openkb import config
from openkb.api import create_app
from openkb.cli import cli
from openkb.config import resolve_effective_config
from openkb.converter import convert_document
from openkb.stored_settings import NEVER

CONFIG, KB_CONFIG = "/api/v1/config", "/api/v1/kb/config"
HALF = "a\ud800"
DAMAGED = {
    "language": [HALF, 5, ["en"]],
    "entity_types": [HALF, 5, {"a": 1}, "person"],
    "kb_root": [HALF, 5, ["/x"], "a\0b", "~nosuchuser-968/x"],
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


# A stored threshold is never replaced by one that sends more documents to PageIndex.
NUMBERS = [
    (7.5, 8),
    ("7.5", 8),
    (" 20 ", 20),
    (0, 0),
    (-5, 0),
    (float("inf"), NEVER),
    (".inf", None),
    ("inf", NEVER),
    (1e30, NEVER),
    (10**400, NEVER),
    (float("nan"), None),
    ("many", None),
    (HALF, None),
    (True, None),
    ([], None),
    ({"a": 1}, None),
]


@pytest.mark.parametrize(("value", "pages"), NUMBERS)
@pytest.mark.parametrize("level", ["global", "kb"])
def test_a_threshold_never_sends_more_than_the_stored_one(client, caplog, level, value, pages):
    kb = config.kb_root_dir() / "k" / ".openkb" / "config.yaml"
    path = config.GLOBAL_CONFIG_PATH if level == "global" else kb
    _store(kb, pageindex_threshold=None)
    _store(path, pageindex_threshold=value)
    caplog.set_level(logging.WARNING)
    general, own = _read(client)
    expected = NEVER if pages is None else pages
    assert own["pageindex_threshold"] == expected
    if level == "global":
        assert general["pageindex_threshold"] == expected
        assert own["global_values"]["pageindex_threshold"] == expected
    lines = [r.getMessage() for r in caplog.records if "threshold" in r.getMessage()]
    assert len(lines) == (pages is None)
    if lines:  # said once: the key, the file, what happens now, and the way out
        assert "'pageindex_threshold'" in lines[0] and str(path) in lines[0]
        assert "PageIndex is not used for long PDFs. Set it again in the settings" in lines[0]


@pytest.mark.parametrize("value", [float("inf"), 1e30, float("nan"), "many", 31])
def test_a_long_pdf_stays_on_the_short_path(client, tmp_path, monkeypatch, value):
    """With a key of PageIndex the long path uploads the whole file."""
    monkeypatch.setenv("PAGEINDEX_API_KEY", "pi-dummy")
    pdf = tmp_path / "long.pdf"
    with pymupdf.open() as doc:
        for number in range(30):
            doc.new_page().insert_text((72, 72), f"Page {number}")
        doc.save(pdf)
    kb = config.kb_root_dir() / "k"
    _store(kb / ".openkb" / "config.yaml", pageindex_threshold=value)
    assert not convert_document(pdf, kb).is_long_doc
    _store(kb / ".openkb" / "config.yaml", pageindex_threshold=30)
    pdf2 = tmp_path / "again.pdf"
    pdf2.write_bytes(pdf.read_bytes() + b"\n")
    assert convert_document(pdf2, kb).is_long_doc


def test_the_command_line_reads_the_same(client):
    _store(config.GLOBAL_CONFIG_PATH, language=[HALF], entity_types=["animal", HALF])
    effective, sources = resolve_effective_config(config.kb_root_dir() / "k")
    assert effective["entity_types"] == ["animal"]
    assert isinstance(effective["language"], str) and sources["language"] != "global"


DAMAGED_MODELS = [HALF, "a\0b", 5, ["m"], {"a": 1}]


@pytest.mark.parametrize("model", DAMAGED_MODELS)
def test_no_other_model_stands_in_for_a_damaged_one(client, model):
    """The model decides which provider gets the documents."""
    path = config.kb_root_dir() / "k" / ".openkb" / "config.yaml"
    _store(path, model=None)
    _store(config.GLOBAL_CONFIG_PATH, model=model)
    for answer in (client.get(CONFIG), client.get(KB_CONFIG, params={"kb": "k"})):
        assert answer.status_code == 409, answer.text
        assert "Cannot use global.yaml: 'model' must be text" in answer.json()["detail"]
        assert "Set it again in the settings" in answer.json()["detail"]
        assert str(config.GLOBAL_CONFIG_DIR) not in answer.text

    # One of the knowledge base itself wins, as always.
    _store(path, model="openai/own")
    assert client.get(KB_CONFIG, params={"kb": "k"}).json()["model"] == "openai/own"
    _store(path, model=model)
    answer = client.get(KB_CONFIG, params={"kb": "k"})
    assert (answer.status_code, "Cannot use config.yaml" in answer.text) == (409, True)

    # The way out that the answer names.
    body = {"config": {"model": "openai/new"}}
    assert client.patch(CONFIG, json=body).status_code == 200
    assert client.patch(KB_CONFIG, json={"kb": "k", **body}).json()["model"] == "openai/new"


@pytest.mark.parametrize("model", DAMAGED_MODELS)
@pytest.mark.parametrize("stream", [False, True])
def test_the_routes_that_use_a_model_say_the_same(client, model, stream):
    _store(config.kb_root_dir() / "k" / ".openkb" / "config.yaml", model=model)
    upload = {
        "data": {"kb": "k", "stream": str(stream).lower()},
        "files": {"files": ("a.md", b"# Luna\n")},
    }
    same = {"kb": "k", "stream": stream}
    for path, request in {
        "query": {"json": {**same, "question": "q"}},
        "chat": {"json": {**same, "message": "q"}},
        "deck": {"json": {**same, "name": "d", "intent": "i"}},
        "skill": {"json": {**same, "name": "d", "intent": "i"}},
        "add": upload,
    }.items():
        answer = client.post(f"/api/v1/{path}", **request)
        assert "Cannot use config.yaml: 'model' must be text" in answer.text, (path, answer.text)
        assert "provider returned an error" not in answer.text
        assert str(config.GLOBAL_CONFIG_DIR) not in answer.text


@pytest.mark.parametrize("model", DAMAGED_MODELS)
def test_the_command_line_says_the_same(client, tmp_path, model):
    kb = config.kb_root_dir() / "k"
    _store(kb / ".openkb" / "config.yaml", model=model)
    (tmp_path / "a.md").write_text("# Luna\n", encoding="utf-8")
    for command in (["query", "q"], ["add", str(tmp_path / "a.md")]):
        result = CliRunner().invoke(cli, ["--kb-dir", str(kb), *command])
        assert result.exit_code == 1, result.output
        assert isinstance(result.exception, SystemExit)
        assert "'model' must be text" in result.output
