"""Request values that ended in a 500 get a refusal with a reason (#958)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from openkb.api import create_app

HALF = r'"\ud800"'
KB_CONFIG, CONFIG, INIT = "/api/v1/kb/config", "/api/v1/config", "/api/v1/init"


@pytest.fixture
def client(tmp_path, monkeypatch) -> TestClient:
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("OPENKB_API_TOKEN", raising=False)
    monkeypatch.delenv("OPENKB_KB_ROOT", raising=False)
    client = TestClient(create_app(), base_url="http://localhost", raise_server_exceptions=False)
    assert client.post(INIT, json={"kb": "k"}).status_code == 200
    return client


def _refused(client: TestClient, method: str, path: str, body: str | bytes, **headers) -> str:
    """The ``detail`` of a refusal; it holds a reason and nothing of the server (#665)."""
    headers = {"Content-Type": "application/json", **headers}
    answer = client.request(method, path, content=body, headers=headers)
    assert 400 <= answer.status_code < 500, f"{answer.status_code} {answer.text[:200]}"
    detail = answer.json()["detail"]
    text = detail if isinstance(detail, str) else json.dumps(detail)
    for raw in (str(Path.home()), "Errno", "surrogates not allowed", "Could not determine"):
        assert raw not in text
    return text


@pytest.mark.parametrize("field", ["api_key", "openai_api_base"])
@pytest.mark.parametrize(
    ("value", "reason"),
    [
        (HALF, "half of a character"),
        ('"a${HOME}b"', "must not contain ${...}"),
        (r'"a\u0000b"', "null character"),
        (r'"a\nB=1"', "newline"),
    ],
)
@pytest.mark.parametrize("route", ["config", "kb config", "init"])
def test_a_key_or_address_that_env_cannot_hold(client, field, value, reason, route):
    method, path, start = {
        "config": ("PATCH", CONFIG, "{"),
        "kb config": ("PATCH", KB_CONFIG, '{"kb": "k", "config": {"language": "uk"}, '),
        "init": ("POST", INIT, '{"kb": "new", '),
    }[route]
    text = _refused(client, method, path, f'{start}"{field}": {value}}}')
    assert text.startswith(field) and reason in text
    # Nothing of a refused request is kept.
    assert client.get(KB_CONFIG, params={"kb": "k"}).json()["language"] == "en"
    assert "new" not in client.get("/api/v1/kbs").text


@pytest.mark.parametrize("field", ["model", "language"])
def test_a_setting_that_no_answer_can_repeat_is_not_kept(client, field):
    """It was stored, and then the settings could not be read any more."""
    for path, start in ((CONFIG, "{"), (KB_CONFIG, '{"kb": "k", ')):
        assert "half of a character" in _refused(
            client, "PATCH", path, f'{start}"config": {{"{field}": {HALF}}}}}'
        )
        assert client.get(path, params={"kb": "k"}).status_code == 200


def test_init_refuses_such_a_model(client):
    assert "half of a character" in _refused(
        client, "POST", INIT, f'{{"kb": "new", "model": {HALF}}}'
    )


BAD_FOLDERS = {
    "unknown user": ("~nosuchuser/x", "home folder"),
    "null character": ("/tmp/a\0b", "null character"),
    "half of a character": ("/tmp/\ud800", "half of a character"),
    "relative": ("a/b", "absolute"),
    "long name": ("/tmp/" + "a" * 5000, "too long"),
    "long path": ("/tmp/" + "b/" * 2500, "too long"),
}


@pytest.mark.parametrize(("folder", "reason"), BAD_FOLDERS.values(), ids=BAD_FOLDERS)
def test_a_folder_that_cannot_be_used(client, folder, reason):
    body = json.dumps({"kb": "new", "path": folder})
    assert reason in _refused(client, "POST", INIT, body)
    assert reason in _refused(client, "PATCH", CONFIG, json.dumps({"kb_root": folder}))
    # The server still finds its knowledge bases.
    assert [kb["name"] for kb in client.get("/api/v1/kbs").json()["knowledge_bases"]] == ["k"]


def test_links_in_a_circle(client, tmp_path):
    (tmp_path / "a").symlink_to(tmp_path / "b")
    (tmp_path / "b").symlink_to(tmp_path / "a")
    text = _refused(client, "PATCH", CONFIG, json.dumps({"kb_root": str(tmp_path / "a")}))
    assert "circle" in text and str(tmp_path) not in text


def test_a_name_that_is_too_long(client):
    assert "too long" in _refused(client, "POST", INIT, json.dumps({"kb": "a" * 5000}))
    # 200 letters, but 400 bytes: the limit is in bytes.
    assert "too long" in _refused(client, "POST", INIT, json.dumps({"kb": "ї" * 200}))
    assert client.post(INIT, json={"kb": "a" * 200}).status_code == 200


def test_the_sync_of_a_source_with_such_a_name(client):
    text = _refused(client, "POST", "/api/v1/connectors/sync", f'{{"kb": "k", "name": {HALF}}}')
    assert "half of a character" in text


@pytest.mark.parametrize("depth", [100, 960, 985, 1100, 5000])
@pytest.mark.parametrize(("start", "end"), [("[", "]"), ('{"a":', "}")])
def test_a_refused_value_with_many_levels(client, depth, start, end):
    body = f'{{"kb": {start * depth}1{end * depth}}}'
    text = _refused(client, "POST", INIT, body)
    # Python 3.11 refuses the deep ones while it reads the JSON, with a 400.
    unread = depth > 900 and text == "There was an error parsing the body"
    assert unread or ("valid string" in text and start * 2 not in text)


def test_a_body_that_is_no_text(client):
    assert _refused(client, "POST", INIT, b"\xff\xfe", **{"Content-Type": "text/plain"})
