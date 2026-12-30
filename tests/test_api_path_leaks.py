"""Watch, delete, page, init and lookup answers hold no server path or raw error (#703)."""

from __future__ import annotations

import json

import pytest
from fastapi.testclient import TestClient

from openkb.api import create_app
from openkb.watch_service import WatchRegistry


@pytest.fixture
def client(monkeypatch, kb_dir):
    monkeypatch.delenv("OPENKB_API_TOKEN", raising=False)
    monkeypatch.setattr("openkb.api_helpers.resolve_kb_alias", lambda _kb: kb_dir)
    monkeypatch.setattr("openkb.api_kbs_router.resolve_kb_alias", lambda _kb: kb_dir)
    return TestClient(create_app(), base_url="http://localhost", raise_server_exceptions=False)


def _clean(text: str, tmp_path) -> None:
    assert str(tmp_path) not in text
    assert str(tmp_path.resolve()) not in text


def _raising(exc: Exception):
    def fail(*args, **kwargs):
        raise exc

    return fail


def test_watch_events_and_status(monkeypatch, kb_dir, tmp_path):
    class Observer:
        def stop(self) -> None:
            pass

        def join(self, timeout=None) -> None:
            pass

    reports = []

    def start_watch(raw_dir, callback, debounce=2.0):
        reports.append(callback)
        return Observer()

    monkeypatch.setattr("openkb.watch_service.start_watch", start_watch)
    monkeypatch.setattr(
        "openkb.watch_service._add_for_api",
        _raising(RuntimeError(f"cannot open {kb_dir}/raw/notes.md")),
    )
    registry = WatchRegistry()
    state = registry.start("kb", kb_dir)
    reports[0]([str(kb_dir / "raw" / "notes.md"), str(kb_dir / "raw" / "image.xyz")])
    registry.stop("kb")
    assert state.worker_thread is not None and not state.worker_thread.is_alive()

    # stop() forgets the watcher; its events stay on the state.
    events = {e["event"]: e["data"] for e in state.events}
    assert events["error"]["path"] == "raw/notes.md"
    assert events["error"]["message"] == "Failed to add: notes.md (see server logs)"
    assert events["file_done"]["path"] == "raw/image.xyz"
    _clean(json.dumps(list(state.events)), tmp_path)

    registry.start("kb", kb_dir)
    status = registry.status("kb")
    registry.stop_all()
    assert status["raw_dir"] == "raw"
    _clean(json.dumps(status), tmp_path)


@pytest.mark.parametrize(
    ("error", "code", "detail"),
    [
        (ValueError, 400, "Delete of the knowledge base failed: see server logs"),
        (OSError, 500, "Delete of the knowledge base failed: see server logs"),
    ],
)
def test_delete_kb(client, monkeypatch, kb_dir, tmp_path, error, code, detail):
    monkeypatch.setattr(
        "openkb.api_kbs_router.delete_kb", _raising(error(f"cannot delete {kb_dir}"))
    )
    response = client.post("/api/v1/kb/delete", json={"kb": "kb", "confirm_name": "kb"})
    assert (response.status_code, response.json()["detail"]) == (code, detail)
    _clean(response.text, tmp_path)


@pytest.mark.parametrize(
    ("method", "url", "name", "action"),
    [
        ("post", "/api/v1/page/delete", "delete_wiki_page", "Page delete"),
        ("post", "/api/v1/page/links", "page_link_context", "Page links"),
        ("put", "/api/v1/page", "edit_wiki_page", "Page save"),
    ],
)
def test_page(client, monkeypatch, kb_dir, tmp_path, method, url, name, action):
    body = {"kb": "kb", "path": "concepts/a", "content": "text"}
    send = getattr(client, method)
    monkeypatch.setattr(
        f"openkb.api_pages_router.{name}",
        _raising(ValueError(f"'{kb_dir}/x' is not in the subpath")),
    )
    response = send(url, json=body)
    assert response.status_code == 400
    assert response.json()["detail"] == f"{action} failed: see server logs"
    _clean(response.text, tmp_path)


def test_page_keeps_the_reason_for_a_bad_page_name(client):
    response = client.post("/api/v1/page/delete", json={"kb": "kb", "path": "summaries/a"})
    assert response.status_code == 400
    assert response.json()["detail"].startswith("section must be one of")


def test_init_of_an_existing_kb(client, monkeypatch, tmp_path):
    monkeypatch.setenv("OPENKB_KB_ROOT", str(tmp_path / "root"))
    state = tmp_path / "root" / "taken" / ".openkb"
    state.mkdir(parents=True)
    (state / "config.yaml").write_text("model: m\n", encoding="utf-8")
    response = client.post("/api/v1/init", json={"kb": "taken"})
    assert response.status_code == 400
    assert response.json()["detail"] == "Knowledge base already initialized: taken"
    _clean(response.text, tmp_path)


def test_init_of_a_kb_that_lost_its_settings_says_so(client, monkeypatch, tmp_path):
    monkeypatch.setenv("OPENKB_KB_ROOT", str(tmp_path / "root"))
    state = tmp_path / "root" / "lost" / ".openkb"
    state.mkdir(parents=True)
    (state / "hashes.json").write_text("{}", encoding="utf-8")
    response = client.post("/api/v1/init", json={"kb": "lost"})
    assert response.status_code == 400
    assert ".openkb/config.yaml is missing" in response.json()["detail"]
    assert response.json()["detail"].endswith(": lost")
    _clean(response.text, tmp_path)


@pytest.mark.parametrize(
    "error",
    [
        FileExistsError(17, "File exists", "/srv/kbs/new"),
        UnicodeDecodeError("utf-8", b"\xff", 0, 1, "invalid start byte"),
    ],
)
def test_init_over_a_broken_folder(client, monkeypatch, tmp_path, error):
    monkeypatch.setenv("OPENKB_KB_ROOT", str(tmp_path / "root"))
    monkeypatch.setattr("openkb.api._init_kb_for_api", _raising(error))
    response = client.post("/api/v1/init", json={"kb": "new"})
    assert response.status_code == 400
    assert response.json()["detail"].startswith("Init failed: ")
    assert "/srv" not in response.text and "codec" not in response.text


@pytest.mark.parametrize("url", ["/api/v1/list", "/api/v1/kb/delete"])
def test_lookup_of_a_kb(client, monkeypatch, tmp_path, url):
    lookup = _raising(ValueError(f"bad entry {tmp_path}"))
    monkeypatch.setattr("openkb.api_helpers.resolve_kb_alias", lookup)
    monkeypatch.setattr("openkb.api_kbs_router.resolve_kb_alias", lookup)
    response = client.post(url, json={"kb": "kb", "confirm_name": "kb"})
    assert response.status_code == 400
    assert response.json()["detail"] == "Knowledge base lookup failed: see server logs"
    _clean(response.text, tmp_path)


def test_lookup_keeps_the_reason_for_a_bad_name(client, monkeypatch):
    monkeypatch.setattr("openkb.api_helpers.resolve_kb_alias", _raising(ValueError("anything")))
    response = client.post("/api/v1/list", json={"kb": "no such name"})
    assert response.status_code == 400
    assert response.json()["detail"].startswith("KB name may contain only")
