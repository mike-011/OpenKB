"""``openkb add`` when PageIndex Cloud refuses the upload itself (#945).

The other tests of the cloud fail later, when a document is there already. Here
nothing is stored in the account. The server of the cloud is a stand-in; the
client of PageIndex, the add and the knowledge base are real.
"""

from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

import pymupdf
import pytest
from click.testing import CliRunner
from pageindex import PageIndexCloudClient

from openkb.cli import cli

REASON = "The page limit of this plan is reached"


@pytest.fixture
def requests(monkeypatch):
    """The method and path of every request the refusing cloud gets."""
    received: list[tuple[str, str]] = []

    class Handler(BaseHTTPRequestHandler):
        def _refuse(self) -> None:
            self.rfile.read(int(self.headers.get("Content-Length", 0)))
            received.append((self.command, self.path))
            body = json.dumps({"detail": REASON}).encode()
            self.send_response(402)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        do_GET = do_POST = do_DELETE = _refuse

        def log_message(self, *args) -> None:
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    address = f"http://127.0.0.1:{server.server_address[1]}"
    monkeypatch.setattr(PageIndexCloudClient, "BASE_URL", address)
    monkeypatch.setenv("PAGEINDEX_API_KEY", "pi-key")
    with (
        patch("openkb.agent.compiler.compile_long_doc", return_value=None),
        patch("openkb.agent.compiler.compile_short_doc", return_value=None),
        patch("openkb.cli._setup_llm_key"),
    ):
        yield received
    server.shutdown()
    server.server_close()


@pytest.fixture
def kb(tmp_path) -> Path:
    kb = tmp_path / "kb"
    for folder in ("raw", "wiki/sources", "wiki/summaries", "wiki/concepts", ".openkb"):
        (kb / folder).mkdir(parents=True)
    (kb / ".openkb" / "config.yaml").write_text("model: gpt-4o-mini\n", encoding="utf-8")
    (kb / ".openkb" / "hashes.json").write_text("{}", encoding="utf-8")
    return kb


def _pdf(path: Path, pages: int) -> Path:
    path.parent.mkdir(exist_ok=True)
    with pymupdf.open() as doc:
        for number in range(1, pages + 1):
            doc.new_page().insert_text((72, 72), f"{path.stem} page {number}")
        doc.save(str(path))
    return path


def _names(kb: Path) -> list[str]:
    entries = json.loads((kb / ".openkb" / "hashes.json").read_text(encoding="utf-8"))
    return sorted(meta["name"] for meta in entries.values())


def _files(kb: Path) -> list[str]:
    return sorted(
        path.relative_to(kb).as_posix()
        for folder in ("raw", "wiki")
        for path in (kb / folder).rglob("*")
        if path.is_file() and path.name != "log.md"
    )


def _add(kb: Path, target: Path):
    return CliRunner().invoke(cli, ["--kb-dir", str(kb), "add", str(target)])


def test_the_add_stops_with_the_reason_and_leaves_nothing(kb, requests, tmp_path):
    result = _add(kb, _pdf(tmp_path / "in" / "long.pdf", 26))

    assert result.exit_code == 1, result.output
    assert REASON in result.output
    # One upload was tried. There is no document to wait for or to delete.
    assert requests == [("POST", "/doc/")]
    assert _names(kb) == []
    assert _files(kb) == []


def test_the_other_files_of_a_folder_are_added(kb, requests, tmp_path):
    _pdf(tmp_path / "in" / "a-long.pdf", 26)
    _pdf(tmp_path / "in" / "b-short.pdf", 2)

    result = _add(kb, tmp_path / "in")

    assert result.exit_code == 1, result.output
    assert REASON in result.output
    assert _names(kb) == ["b-short.pdf"]
    assert not [name for name in _files(kb) if "a-long" in name]
