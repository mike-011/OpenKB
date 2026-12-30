"""A folder for knowledge bases in which none can be created (#964)."""

from __future__ import annotations

import os

import pytest
from fastapi.testclient import TestClient

from openkb.api import create_app
from openkb.config import save_global_config

INIT, CONFIG = "/api/v1/init", "/api/v1/config"


@pytest.fixture
def client(tmp_path, monkeypatch) -> TestClient:
    monkeypatch.chdir(tmp_path)
    for name in ("OPENKB_API_TOKEN", "OPENKB_KB_ROOT"):
        monkeypatch.delenv(name, raising=False)
    return TestClient(create_app(), base_url="http://localhost", raise_server_exceptions=False)


@pytest.fixture
def file(tmp_path):
    path = tmp_path / "a-file"
    path.write_text("x", encoding="utf-8")
    return path


@pytest.mark.parametrize("below", ["", "x", "x/y"])
def test_a_folder_below_a_file_is_refused(client, file, below):
    folder = str(file / below)
    before = client.get(CONFIG).json()["kb_root"]
    for answer in (
        client.patch(CONFIG, json={"kb_root": folder}),
        client.post(INIT, json={"kb": "k", "path": folder}),
    ):
        assert answer.status_code == 400, answer.text
        assert "a part of its path is a file" in answer.json()["detail"]
        assert str(file) not in answer.text
    assert client.get(CONFIG).json()["kb_root"] == before


def test_init_says_so_when_such_a_folder_was_stored_before(client, file):
    save_global_config({"kb_root": str(file / "x")})
    answer = client.post(INIT, json={"kb": "k"})
    assert answer.status_code == 400, answer.text
    assert answer.json()["detail"].startswith("The folder for new knowledge bases cannot be used")
    assert str(file) not in answer.text


@pytest.mark.skipif(os.geteuid() == 0, reason="root may write everywhere")
def test_init_in_a_folder_the_server_may_not_write_to(client, tmp_path):
    locked = tmp_path / "locked"
    locked.mkdir(mode=0o500)
    # It can become writable later, so the setting itself is accepted.
    assert client.patch(CONFIG, json={"kb_root": str(locked)}).status_code == 200
    for body in ({"kb": "k"}, {"kb": "k", "path": str(locked / "a" / "b")}):
        answer = client.post(INIT, json=body)
        assert answer.status_code == 400, answer.text
        assert "the server may not write there" in answer.json()["detail"]
        assert str(locked) not in answer.text


def test_a_folder_that_does_not_exist_yet_is_fine(client, tmp_path):
    root = tmp_path / "new" / "root"
    assert client.patch(CONFIG, json={"kb_root": str(root)}).status_code == 200
    assert client.post(INIT, json={"kb": "k"}).status_code == 200
    assert (root / "k" / "wiki").is_dir()
