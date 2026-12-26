"""The deck endpoint, and every GET that answers HTML, is served sandboxed (#683)."""

from __future__ import annotations

import re

from fastapi.testclient import TestClient

from openkb.api import create_app
from openkb.api_output import ARTIFACT_HEADERS

# A value for every parameter of a GET route of the API. A new route that needs
# a parameter missing here fails the walk below until it gets one.
_PATH_PARAMS = {"name": "my-deck"}
_QUERY = {"kb": "test-kb", "path": "output/page.html"}


def _client(monkeypatch, kb_dir) -> TestClient:
    monkeypatch.setenv("OPENKB_API_TOKEN", "secret")
    for module in ("openkb.api", "openkb.api_output", "openkb.api_graph"):
        monkeypatch.setattr(f"{module}._resolve_kb", lambda kb: kb_dir)
    deck = kb_dir / "output" / "decks" / "my-deck"
    deck.mkdir(parents=True)
    (deck / "index.html").write_text("<html>deck</html>", encoding="utf-8")
    (kb_dir / "output" / "page.html").write_text("<html>page</html>", encoding="utf-8")
    return TestClient(create_app(), base_url="http://localhost")


def _get(client: TestClient, url: str, params: dict[str, str] | None = None):
    return client.get(url, params=params, headers={"Authorization": "Bearer secret"})


def _assert_sandboxed(response) -> None:
    for header, value in ARTIFACT_HEADERS.items():
        assert response.headers.get(header) == value, f"{response.url}: {header}"


def test_deck_is_served_sandboxed(monkeypatch, kb_dir):
    response = _get(_client(monkeypatch, kb_dir), "/api/v1/deck/my-deck", {"kb": "test-kb"})

    assert response.status_code == 200
    _assert_sandboxed(response)


def test_every_html_answer_of_the_api_is_sandboxed(monkeypatch, kb_dir):
    client = _client(monkeypatch, kb_dir)
    html_routes = set()
    # The schema lists the routes of the included routers too.
    for path, operations in client.app.openapi()["paths"].items():
        skip = path == "/api/v1/watch/events" or not path.startswith("/api/v1/")
        if skip or "get" not in operations:
            continue  # watch/events is an endless event stream, not HTML
        url = re.sub(r"\{(\w+)\}", lambda m: _PATH_PARAMS[m[1]], path)
        response = _get(client, url, _QUERY)
        if response.headers.get("content-type", "").startswith("text/html"):
            html_routes.add(path)
            _assert_sandboxed(response)

    # The walk really reached the HTML endpoints.
    assert html_routes >= {"/api/v1/deck/{name}", "/api/v1/graph/html", "/api/v1/output"}


def test_deck_file_that_links_out_of_the_decks_folder_is_refused(monkeypatch, kb_dir):
    client = _client(monkeypatch, kb_dir)
    index = kb_dir / "output" / "decks" / "my-deck" / "index.html"
    index.unlink()
    index.symlink_to(kb_dir / "output" / "page.html")

    response = _get(client, "/api/v1/deck/my-deck", {"kb": "test-kb"})

    assert response.status_code == 400
