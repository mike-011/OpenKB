"""Answers of Google Drive and OneDrive that are cut off or are no listing (#1094, #1098)."""

from __future__ import annotations

import json
import threading
from collections.abc import Callable
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace

import pytest

from openkb.connectors import gdrive, onedrive
from openkb.connectors.backend import ProviderError, TransientError


@pytest.fixture
def serve():
    """Start a server that gives ``body`` and says it has ``length`` bytes; return its address."""
    running = []

    def start(body: bytes, length: int | None = None) -> str:
        class Handler(BaseHTTPRequestHandler):
            def do_GET(self) -> None:  # noqa: N802
                self.send_response(200)
                self.send_header("Content-Length", str(len(body) if length is None else length))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, fmt: str, *args: object) -> None:
                return

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        running.append(server)
        return f"http://127.0.0.1:{server.server_address[1]}/"

    yield start
    for server in running:
        server.shutdown()
        server.server_close()


def test_a_download_that_breaks_off_is_no_document(serve, tmp_path):
    dest = tmp_path / "contract.md"
    with pytest.raises(TransientError, match="broke before everything arrived"):
        onedrive.download_graph_file(serve(b"start of the contract", 5000), "token", dest)
    assert not dest.exists()
    onedrive.download_graph_file(serve(b"all of it"), "token", dest)
    assert dest.read_bytes() == b"all of it"


def test_a_listing_that_breaks_off_is_tried_again(serve):
    with pytest.raises(TransientError, match="broke before everything arrived"):
        onedrive._request_json(serve(b'{"value": [', 5000), "token")


def _onedrive_items(answer: object, serve: Callable, monkeypatch) -> list[dict[str, object]]:
    monkeypatch.setattr(onedrive, "_load_msal", lambda: None)
    url = serve(answer if isinstance(answer, bytes) else json.dumps(answer).encode())
    monkeypatch.setattr(onedrive, "_children_url", lambda folder: url)
    return onedrive._GraphClient("token").list_children("Docs")


def _drive_items(answer: object, serve: Callable, monkeypatch) -> list[dict[str, object]]:
    files = SimpleNamespace(list=lambda **_: SimpleNamespace(execute=lambda: answer))
    service = SimpleNamespace(files=lambda: files)
    parts = (lambda **_: None, lambda *_, **__: service, None)
    monkeypatch.setattr(gdrive, "_load_google", lambda: parts)
    return gdrive._GoogleClient("token").list_folder("folder")


@pytest.mark.parametrize(
    ("items", "answer"),
    [
        (_onedrive_items, {}),
        (_onedrive_items, {"value": None}),
        (_onedrive_items, {"value": [{"id": "1", "eTag": "x"}]}),
        (_onedrive_items, {"value": [{"name": "a.md"}, "b.md"]}),
        (_onedrive_items, b"<html>Sign in to the guest network</html>"),
        (_drive_items, {}),
        (_drive_items, ""),
        (_drive_items, {"files": {}}),
        (_drive_items, {"files": [{"name": "a.md"}]}),
        (_drive_items, {"files": [{"id": "1", "name": ""}]}),
    ],
)
def test_an_answer_that_is_no_listing_stops_the_sync(items, answer, serve, monkeypatch):
    """Sync would take it for an empty folder and remove every document."""
    with pytest.raises(ProviderError):
        items(answer, serve, monkeypatch)


@pytest.mark.parametrize(
    ("items", "answer"),
    [
        (_onedrive_items, {"value": []}),
        (_drive_items, {"files": []}),
        (_drive_items, {"kind": "drive#fileList"}),
    ],
)
def test_an_empty_folder_is_a_listing(items, answer, serve, monkeypatch):
    assert items(answer, serve, monkeypatch) == []
