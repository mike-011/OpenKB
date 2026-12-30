"""Empty files are left out at the entry and listed for the user (#680)."""

from __future__ import annotations

import json
import tempfile
from pathlib import Path

import pymupdf
import pytest
from click.testing import CliRunner
from fastapi.testclient import TestClient
from prompt_toolkit.styles import Style

from openkb.agent.chat import _run_add
from openkb.api import create_app
from openkb.cli import cli
from openkb.connectors.backend import ProviderError, RemoteObject
from openkb.connectors.model import parse_s3_binding
from openkb.connectors.store import upsert_binding
from openkb.connectors.sync import sync_bindings
from openkb.converter import is_empty_file
from openkb.state import HashRegistry


@pytest.fixture
def compiled(monkeypatch) -> list[str]:
    """Names of the documents that reached the model."""
    names: list[str] = []

    async def compile_short_doc(doc_name, *args, **kwargs):
        names.append(doc_name)

    monkeypatch.setattr("openkb.agent.compiler.compile_short_doc", compile_short_doc)
    monkeypatch.setattr("openkb.cli._setup_llm_key", lambda *args, **kwargs: None)
    return names


def _registered(kb_dir: Path) -> set[str]:
    entries = HashRegistry(kb_dir / ".openkb" / "hashes.json").all_entries()
    return {meta["name"] for meta in entries.values()}


def _scan_pdf(path: Path, pages: int = 1) -> Path:
    with pymupdf.open() as doc:
        for _ in range(pages):
            doc.new_page()
        doc.save(path)
    return path


def _folder(root: Path, **files: str) -> Path:
    root.mkdir()
    for stem, text in files.items():
        (root / f"{stem}.md").write_text(text, encoding="utf-8")
    return root


def _cli_add(kb_dir: Path, target: Path):
    return CliRunner().invoke(cli, ["--kb-dir", str(kb_dir), "add", str(target)])


@pytest.mark.parametrize(
    ("name", "content", "empty"),
    [
        ("a.md", b"", True),
        ("a.pdf", b"", True),
        ("a.docx", b"", True),
        ("a.txt", b" \r\n\t\n", True),
        ("a.csv", b"\xef\xbb\xbf\n", True),
        ("a.html", "\u00a0\n".encode(), True),
        ("a.md", b"x", False),
        ("a.txt", "\n\nДа".encode(), False),
        ("a.txt", "Привет".encode("cp1251"), False),
        ("a.pdf", b" \n", False),
    ],
)
def test_what_counts_as_empty(tmp_path, name, content, empty):
    path = tmp_path / name
    path.write_bytes(content)
    assert is_empty_file(path) is empty


# --- openkb add -------------------------------------------------------------


@pytest.mark.parametrize("name", ["void.md", "void.pdf"])
def test_cli_one_empty_file(kb_dir, tmp_path_factory, compiled, name):
    path = tmp_path_factory.mktemp("in") / name
    path.touch()

    result = _cli_add(kb_dir, path)

    assert result.exit_code == 0, result.output
    assert f"[SKIP] {name} is empty and will not be processed." in result.output
    assert "ERROR" not in result.output
    assert compiled == []
    assert _registered(kb_dir) == set()
    assert list((kb_dir / "raw").iterdir()) == []
    assert list((kb_dir / ".openkb" / "staging").glob("*")) == []


def test_cli_folder_lists_the_empty_files_and_adds_the_rest(kb_dir, tmp_path_factory, compiled):
    folder = _folder(tmp_path_factory.mktemp("in") / "docs", blank=" \n", good="# Good", void="")

    result = _cli_add(kb_dir, folder)

    assert result.exit_code == 0, result.output
    assert compiled == ["good"]
    assert _registered(kb_dir) == {"good.md"}
    assert "Added: 1, Skipped: 2, Failed: 0" in result.output
    listed = result.output.split("Empty files, not processed (2):\n")[1].splitlines()
    assert listed == [f"  - {folder / 'blank.md'}", f"  - {folder / 'void.md'}"]


def test_cli_folder_without_empty_files_has_no_list(kb_dir, tmp_path_factory, compiled):
    result = _cli_add(kb_dir, _folder(tmp_path_factory.mktemp("in") / "docs", good="# Good"))
    assert "Empty files" not in result.output


@pytest.mark.parametrize("pages", [1, 25], ids=["short", "long"])
def test_cli_scan_is_skipped_with_its_reason(
    kb_dir, tmp_path_factory, compiled, monkeypatch, pages
):
    monkeypatch.delenv("PAGEINDEX_API_KEY", raising=False)
    path = _scan_pdf(tmp_path_factory.mktemp("in") / "scan.pdf", pages)

    result = _cli_add(kb_dir, path)

    assert result.exit_code == 0, result.output
    assert "[SKIP] scan.pdf has no text. It is probably a scan" in result.output
    assert "ERROR" not in result.output
    assert _registered(kb_dir) == set()


def test_long_scan_still_goes_to_pageindex_cloud(kb_dir, tmp_path_factory, monkeypatch):
    from openkb.converter import convert_document

    monkeypatch.setenv("PAGEINDEX_API_KEY", "test-key")
    path = _scan_pdf(tmp_path_factory.mktemp("in") / "scan.pdf", 25)
    assert convert_document(path, kb_dir).is_long_doc is True


# --- /add in the chat -------------------------------------------------------


@pytest.mark.asyncio
async def test_chat_folder_lists_the_empty_files(
    kb_dir, tmp_path_factory, compiled, monkeypatch, capsys
):
    folder = _folder(tmp_path_factory.mktemp("in") / "docs", good="# Good", void="")
    printed: list[str] = []
    monkeypatch.setattr(
        "openkb.agent.chat._fmt", lambda _style, *parts: printed.extend(text for _, text in parts)
    )

    await _run_add(str(folder), kb_dir, Style.from_dict({}))

    assert compiled == ["good"]
    assert f"Empty files, not processed (1):\n  - {folder / 'void.md'}" in "".join(printed)

    await _run_add(str(folder / "void.md"), kb_dir, Style.from_dict({}))

    assert "[SKIP] void.md is empty and will not be processed." in capsys.readouterr().out


# --- REST API ---------------------------------------------------------------


@pytest.fixture
def upload(monkeypatch, kb_dir, compiled):
    monkeypatch.delenv("OPENKB_API_TOKEN", raising=False)
    monkeypatch.setattr("openkb.api_helpers.resolve_kb_alias", lambda kb: kb_dir)
    client = TestClient(create_app(), base_url="http://localhost")

    def send(*files: tuple[str, bytes], **fields: str) -> dict:
        response = client.post(
            "/api/v1/add",
            data={"kb": "test-kb", "stream": "false", **fields},
            files=[("files", (name, content, "text/plain")) for name, content in files],
        )
        assert response.status_code == 200, response.text
        return response.json()

    return send


@pytest.fixture
def upload_stream(upload):
    client = TestClient(create_app(), base_url="http://localhost")

    def send(*files: tuple[str, bytes]) -> str:
        response = client.post(
            "/api/v1/add",
            data={"kb": "test-kb", "stream": "true"},
            files=[("files", (name, content, "text/plain")) for name, content in files],
        )
        assert response.status_code == 200, response.text
        return response.text

    return send


def test_api_upload_names_the_empty_file(kb_dir, upload, compiled, tmp_path_factory):
    scan = _scan_pdf(tmp_path_factory.mktemp("in") / "scan.pdf").read_bytes()

    body = upload(("void.md", b""), ("good.md", b"# Good"), ("scan.pdf", scan))

    assert (body["added_count"], body["skipped_count"], body["failed_count"]) == (1, 2, 0)
    void, good, scanned = body["files"]
    assert (void["status"], void["reason_code"]) == ("skipped", "empty")
    assert void["message"] == "Not processed: void.md: the file is empty"
    assert (scanned["status"], scanned["reason_code"]) == ("skipped", "no_text")
    assert "OCR" in scanned["message"]
    assert "reason_code" not in good
    assert compiled == ["good"]
    assert [p.name for p in (kb_dir / "raw").iterdir()] == ["good.md"]


def test_api_stream_sends_the_reasons_and_no_server_path(
    kb_dir, upload_stream, compiled, tmp_path_factory
):
    scan = _scan_pdf(tmp_path_factory.mktemp("in") / "scan.pdf").read_bytes()

    text = upload_stream(("void.md", b""), ("good.md", b"# Good"), ("scan.pdf", scan))

    frames = [frame.split("\ndata: ") for frame in text.strip().split("\n\n")]
    events = [(head.removeprefix("event: "), json.loads(data)) for head, data in frames]
    done = [data for name, data in events if name == "file_done"]
    assert [(f["original_name"], f["status"], f.get("reason_code")) for f in done] == [
        ("void.md", "skipped", "empty"),
        ("good.md", "added", None),
        ("scan.pdf", "skipped", "no_text"),
    ]
    assert done[0]["message"] == "Not processed: void.md: the file is empty"
    (final,) = [data for name, data in events if name == "final"]
    assert final["files"] == done
    assert (final["added_count"], final["skipped_count"], final["failed_count"]) == (1, 2, 0)
    assert str(kb_dir) not in text
    assert [f["saved_path"] for f in done] == [None, "raw/good.md", None]


def test_api_known_document_is_skipped_without_a_reason(upload):
    upload(("good.md", b"# Good"))
    (again,) = upload(("good.md", b"# Good"))["files"]
    assert again["status"] == "skipped"
    assert "reason_code" not in again
    assert again["message"].startswith("Already in knowledge base")


def test_api_empty_new_version_keeps_the_document(kb_dir, upload):
    upload(("good.md", b"# Good"))
    (item,) = upload(("good.md", b""), on_conflict="replace")["files"]
    assert (item["status"], item["reason_code"]) == ("skipped", "empty")
    assert (kb_dir / "raw" / "good.md").read_text() == "# Good"
    assert _registered(kb_dir) == {"good.md"}


# --- sync of a cloud folder -------------------------------------------------


class _Backend:
    """A stand-in connector: object name -> (version, content)."""

    def __init__(self, files: dict[str, tuple[str, bytes]]) -> None:
        self.files = files
        self.downloads: list[str] = []

    def list_objects(self) -> list[RemoteObject]:
        return [
            RemoteObject(identity=f"s3://acme/{name}", name=name, version=version)
            for name, (version, _) in self.files.items()
        ]

    def download(self, obj: RemoteObject, dest: Path) -> None:
        self.downloads.append(obj.name)
        dest.write_bytes(self.files[obj.name][1])


@pytest.fixture
def synced(kb_dir, compiled, monkeypatch):
    monkeypatch.delenv("PAGEINDEX_API_KEY", raising=False)
    monkeypatch.setenv("OPENKB_S3_ACCESS_KEY_ID", "test-id")
    monkeypatch.setenv("OPENKB_S3_SECRET_ACCESS_KEY", "test-secret-value")
    upsert_binding(
        kb_dir, parse_s3_binding(name="papers", region="us-east-1", bucket="acme", prefix="")
    )

    def run(backend: _Backend):
        return sync_bindings(kb_dir, backend_for=lambda *args: backend, bundle=None)

    return run


def test_sync_lists_empty_files_each_time_but_downloads_them_once(
    kb_dir, synced, compiled, tmp_path_factory
):
    scan = _scan_pdf(tmp_path_factory.mktemp("in") / "scan.pdf").read_bytes()
    backend = _Backend(
        {"void.md": ("1", b""), "good.md": ("1", b"# Good"), "scan.pdf": ("1", scan)}
    )
    expected = [("void.md", "empty"), ("scan.pdf", "no_text")]

    first = synced(backend)

    (report,) = first.reports
    assert first.exit_code == 0
    assert (report.ok, report.added, report.skipped, report.failed) == (True, 1, 2, 0)
    assert report.error is None
    assert [(item.name, item.reason_code) for item in report.not_processed] == expected
    assert _registered(kb_dir) == {"good.md"}

    backend.downloads.clear()
    (report,) = synced(backend).reports

    assert backend.downloads == []
    assert (report.ok, report.skipped, report.failed) == (True, 3, 0)
    assert [(item.name, item.reason_code) for item in report.not_processed] == expected


def test_sync_adds_an_empty_file_that_gets_text(kb_dir, synced, compiled):
    backend = _Backend({"void.md": ("1", b"")})
    synced(backend)

    backend.files["void.md"] = ("2", b"# Now with text")
    (report,) = synced(backend).reports

    assert (report.added, report.not_processed) == (1, [])
    assert _registered(kb_dir) == {"void.md"}
    (report,) = synced(backend).reports
    assert (report.skipped, report.not_processed) == (1, [])


def test_sync_keeps_a_document_that_became_empty_until_it_is_deleted(kb_dir, synced, compiled):
    backend = _Backend({"note.md": ("1", b"# Note")})
    synced(backend)

    backend.files["note.md"] = ("2", b"")
    for _ in range(2):
        (report,) = synced(backend).reports
        assert [item.name for item in report.not_processed] == ["note.md"]
        assert _registered(kb_dir) == {"note.md"}

    backend.files.clear()
    (report,) = synced(backend).reports
    assert report.removed == 1
    assert _registered(kb_dir) == set()


def test_failed_listing_does_not_forget_the_empty_files(kb_dir, synced, compiled):
    backend = _Backend({"void.md": ("1", b"")})
    synced(backend)

    class _Down(_Backend):
        def list_objects(self):
            raise ProviderError("the listing failed")

    assert synced(_Down({})).exit_code == 1

    backend.downloads.clear()
    (report,) = synced(backend).reports
    assert backend.downloads == []
    assert [item.name for item in report.not_processed] == ["void.md"]


def test_source_sync_and_the_api_show_the_list(kb_dir, synced, compiled, monkeypatch):
    backend = _Backend({"void.md": ("1", b"")})
    monkeypatch.setattr("openkb.connectors.sync.S3Backend", lambda *args: backend)

    result = CliRunner().invoke(cli, ["--kb-dir", str(kb_dir), "source", "sync"])

    assert result.exit_code == 0, result.output
    assert "Not processed: void.md: the file is empty" in result.output

    monkeypatch.delenv("OPENKB_API_TOKEN", raising=False)
    monkeypatch.setattr("openkb.api_helpers.resolve_kb_alias", lambda kb: kb_dir)
    client = TestClient(create_app(), base_url="http://localhost")
    response = client.post("/api/v1/connectors/sync", json={"kb": "test-kb"})
    body = response.json()

    # Neither the knowledge base nor the temporary folder of the download.
    assert str(kb_dir) not in response.text
    assert tempfile.gettempdir() not in response.text
    assert body["exit_code"] == 0
    assert body["results"][0]["not_processed"] == [
        {
            "name": "void.md",
            "reason_code": "empty",
            "message": "Not processed: void.md: the file is empty",
        }
    ]
