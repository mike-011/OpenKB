"""A document that changes between short and long keeps one source file (#652).

A short document is ``wiki/sources/<name>.md``, a long one is
``wiki/sources/<name>.json``. The indexer and the model are stand-ins; the
conversion and the add pipeline are real.
"""

from __future__ import annotations

from pathlib import Path
from unittest.mock import patch

import pymupdf
import pytest
from click.testing import CliRunner

from openkb.agent.tools import get_wiki_page_content, read_wiki_file
from openkb.cli import add_single_file, cli
from openkb.indexer import IndexResult, _write_long_doc_artifacts

SHORT, LONG = 4, 26
DIRECTIONS = [
    pytest.param(LONG, SHORT, id="long-to-short"),
    pytest.param(SHORT, LONG, id="short-to-long"),
]


def _kb(tmp_path: Path) -> Path:
    kb = tmp_path / "kb"
    for folder in ("raw", "wiki/sources", "wiki/summaries", "wiki/concepts", ".openkb"):
        (kb / folder).mkdir(parents=True)
    (kb / ".openkb" / "config.yaml").write_text("model: gpt-4o-mini\n", encoding="utf-8")
    (kb / ".openkb" / "hashes.json").write_text("{}", encoding="utf-8")
    return kb


def _write_pdf(path: Path, pages: int, version: str) -> None:
    with pymupdf.open() as doc:
        for number in range(1, pages + 1):
            doc.new_page().insert_text((72, 72), f"{version} page {number}")
        doc.save(str(path))


def _fake_index(raw_path: Path, kb_dir: Path, doc_name: str) -> IndexResult:
    with pymupdf.open(str(raw_path)) as doc:
        pages = [{"page": n, "content": page.get_text()} for n, page in enumerate(doc, 1)]
    _write_long_doc_artifacts({"structure": []}, pages, doc_name, "doc-id", kb_dir)
    return IndexResult(doc_id="doc-id", description="", tree={"structure": []})


@pytest.fixture(autouse=True)
def stand_ins():
    with (
        patch("openkb.indexer.index_long_document", side_effect=_fake_index),
        patch("openkb.agent.compiler.compile_long_doc", return_value=None) as long_compile,
        patch("openkb.agent.compiler.compile_short_doc", return_value=None) as short_compile,
        patch("openkb.cli._setup_llm_key"),
        patch("openkb.cli.time.sleep"),
    ):
        yield long_compile, short_compile


def _cli_add(kb: Path, path: Path) -> None:
    result = CliRunner().invoke(cli, ["--kb-dir", str(kb), "add", str(path)])
    assert "added to knowledge base" in result.output, result.output


def _sources(kb: Path) -> list[str]:
    return sorted(p.name for p in (kb / "wiki" / "sources").iterdir() if p.is_file())


def _expected_source(pages: int) -> str:
    return "report.json" if pages == LONG else "report.md"


def _assert_tools_see_only_new_version(kb: Path, pages: int) -> None:
    wiki = str(kb / "wiki")
    answer = get_wiki_page_content("report", "1", wiki)
    if pages == LONG:
        assert "new page 1" in answer
        assert read_wiki_file("sources/report.md", wiki) == "File not found: sources/report.md"
    else:
        assert answer == "File not found: sources/report.json"
        assert "new page 1" in read_wiki_file("sources/report.md", wiki)


@pytest.mark.parametrize(("before", "after"), DIRECTIONS)
def test_add_of_a_changed_file_removes_the_other_source_file(tmp_path, before, after):
    kb = _kb(tmp_path)
    pdf = tmp_path / "report.pdf"
    _write_pdf(pdf, before, "old")
    _cli_add(kb, pdf)
    assert _sources(kb) == [_expected_source(before)]

    _write_pdf(pdf, after, "new")
    _cli_add(kb, pdf)

    assert _sources(kb) == [_expected_source(after)]
    _assert_tools_see_only_new_version(kb, after)


@pytest.mark.parametrize(("before", "after"), DIRECTIONS)
def test_new_version_from_another_path_with_the_same_identity(tmp_path, before, after):
    """Connected sources, and a replaced upload, pass the old identity."""
    kb = _kb(tmp_path)
    for folder, pages, version in (("one", before, "old"), ("two", after, "new")):
        pdf = tmp_path / folder / "report.pdf"
        pdf.parent.mkdir()
        _write_pdf(pdf, pages, version)
        assert add_single_file(pdf, kb, identity="s3://bucket/report.pdf") == "added"

    assert _sources(kb) == [_expected_source(after)]
    _assert_tools_see_only_new_version(kb, after)


@pytest.mark.parametrize(("before", "after"), DIRECTIONS)
def test_failed_update_keeps_the_old_version_whole(tmp_path, stand_ins, before, after):
    kb = _kb(tmp_path)
    pdf = tmp_path / "report.pdf"
    _write_pdf(pdf, before, "old")
    _cli_add(kb, pdf)
    old_file = kb / "wiki" / "sources" / _expected_source(before)
    old_bytes = old_file.read_bytes()
    for compile_stand_in in stand_ins:
        compile_stand_in.side_effect = RuntimeError("boom")

    _write_pdf(pdf, after, "new")
    assert add_single_file(pdf, kb) == "failed"

    assert _sources(kb) == [old_file.name]
    assert old_file.read_bytes() == old_bytes
