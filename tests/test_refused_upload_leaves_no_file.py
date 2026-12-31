"""An add that a linked ``raw/`` refuses leaves no file of its own behind (#1137)."""

from __future__ import annotations

import pytest
from click.testing import CliRunner

from openkb import cli
from openkb.state import HashRegistry

TEXT = "# Звіт\n\ntext"


@pytest.fixture
def place(kb_dir, tmp_path_factory, monkeypatch):
    """``raw/`` is a link to this folder outside of the knowledge base."""
    place = tmp_path_factory.mktemp("disk")
    (kb_dir / ".openkb").mkdir(exist_ok=True)
    (kb_dir / ".openkb" / "config.yaml").write_text("model: gpt-4o\n", encoding="utf-8")
    if (kb_dir / "raw").exists():
        (kb_dir / "raw").rmdir()
    (kb_dir / "raw").symlink_to(place)
    monkeypatch.setenv("LLM_API_KEY", "fake")
    return place


def _upload(kb_dir, monkeypatch, name: str, stream: bool = False) -> str:
    testclient = pytest.importorskip("fastapi.testclient")
    from openkb.api import create_app
    from openkb.config import register_kb_alias

    monkeypatch.setenv("OPENKB_API_TOKEN", "t")
    register_kb_alias("linked", kb_dir)
    client = testclient.TestClient(create_app(), base_url="http://localhost")
    answer = client.post(
        "/api/v1/add",
        headers={"Authorization": "Bearer t"},
        data={"kb": "linked", "stream": str(stream).lower()},
        files={"files": (name, TEXT.encode(), "text/markdown")},
    )
    assert answer.status_code == 200, answer.text
    return answer.text


def _files(place) -> dict[str, str]:
    return {path.name: path.read_text(encoding="utf-8") for path in place.iterdir()}


@pytest.mark.parametrize("stream", [False, True])
@pytest.mark.parametrize("before", [None, "another text", TEXT])
def test_a_refused_upload(kb_dir, place, monkeypatch, before, stream):
    """A file of the user with that name stays, also one with the same text."""
    if before:
        (place / "мій звіт.md").write_text(before, encoding="utf-8")

    answer = _upload(kb_dir, monkeypatch, "мій звіт.md", stream)

    assert "link_outside" in answer, answer
    assert _files(place) == ({"мій звіт.md": before} if before else {})


@pytest.mark.parametrize("before", [None, "another text"])
def test_a_refused_download(kb_dir, place, monkeypatch, before):
    if before:
        (place / "my page.md").write_text(before, encoding="utf-8")

    def fetch(url, kb_dir):
        file = kb_dir / "raw" / ("my page_2.md" if before else "my page.md")
        file.write_text(TEXT, encoding="utf-8")
        return file

    monkeypatch.setattr("openkb.url_ingest.fetch_url_to_raw", fetch)
    run = CliRunner().invoke(
        cli.cli, ["--kb-dir", str(kb_dir), "add", "https://example.com/my%20page"]
    )

    assert run.exit_code == 1 and "raw/ is a link to a place outside" in run.output, run.output
    assert _files(place) == ({"my page.md": before} if before else {})


def test_an_upload_that_fails_for_another_reason_is_kept(kb_dir, place, monkeypatch):
    """It can be tried again, as with a ``raw/`` that is a folder."""

    async def broken(*args, **kwargs):
        raise RuntimeError("no model")

    monkeypatch.setattr("openkb.agent.compiler.compile_short_doc", broken)
    answer = _upload(kb_dir, monkeypatch, "report.md")

    assert '"failed"' in answer, answer
    assert _files(place) == {"report.md": TEXT}
    assert not HashRegistry(kb_dir / ".openkb" / "hashes.json").all_entries()


@pytest.mark.parametrize("stream", [False, True])
def test_an_upload_that_was_edited_before_its_turn_is_kept(kb_dir, place, monkeypatch, stream):
    from openkb import api_helpers

    turn = api_helpers.replace_document

    def edited_first(saved_path, *args, **kwargs):
        saved_path.write_text("my own words", encoding="utf-8")
        return turn(saved_path, *args, **kwargs)

    monkeypatch.setattr(api_helpers, "replace_document", edited_first)

    answer = _upload(kb_dir, monkeypatch, "мій звіт.md", stream)

    assert "link_outside" in answer, answer
    assert _files(place) == {"мій звіт.md": "my own words"}
