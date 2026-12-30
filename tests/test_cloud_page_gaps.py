"""Pages of a PageIndex Cloud document: long PDFs and gaps (#958)."""

from __future__ import annotations

import json
import logging
import re
from pathlib import Path
from unittest.mock import patch

import pytest
from pageindex import PageIndexCloudClient

from openkb.indexer import _CLOUD_PAGE_WINDOW, import_cloud_document, index_long_document

README = Path(__file__).parent.parent / "examples" / "pageindex-cloud" / "README.md"


class Cloud(PageIndexCloudClient):
    """The real client, with its own check of a page range; only the requests are made up."""

    def __init__(self, pages: list[int], page_count: int | None):
        super().__init__("pi-dummy")
        self.pages, self.page_count, self.downloads = pages, page_count, 0

    def get_ocr(self, doc_id, format="page"):
        self.downloads += 1
        result = [{"page": n, "text": f"text {n}"} for n in self.pages]
        return {"doc_id": doc_id, "status": "completed", "result": result}

    def get_document(self, doc_id):
        meta = {"id": doc_id, "name": "long.pdf", "description": "d", "status": "completed"}
        return meta if self.page_count is None else {**meta, "pageNum": self.page_count}

    def get_tree(self, doc_id, **kwargs):
        return {"result": [{"title": "All", "start_index": 1, "end_index": 2, "summary": "s"}]}

    def submit_document(self, *args, **kwargs):
        return {"doc_id": "pi-x"}

    def wait_document(self, *args, **kwargs):
        return {}


def _without(count: int, *missing: int) -> list[int]:
    return [n for n in range(1, count + 1) if n not in missing]


def _stored(kb_dir: Path) -> list[int]:
    (source,) = (kb_dir / "wiki" / "sources").glob("*.json")
    return [page["page"] for page in json.loads(source.read_text(encoding="utf-8"))]


@pytest.fixture
def read(kb_dir, tmp_path, monkeypatch, caplog):
    """Read a document through an import or an add; gives the stored pages and warnings."""
    monkeypatch.setenv("PAGEINDEX_API_KEY", "pi-dummy")

    def run(way: str, cloud: Cloud, pdf_pages: int = 0) -> tuple[list[int], str]:
        pdf = tmp_path / "long.pdf"
        pdf.write_bytes(b"%PDF-1.4")
        with (
            caplog.at_level(logging.WARNING, logger="openkb.indexer"),
            patch("openkb.indexer.PageIndexCloudClient", return_value=cloud),
            patch("openkb.indexer._get_pdf_page_count", return_value=pdf_pages),
        ):
            if way == "import":
                import_cloud_document("pi-x", kb_dir, "pageindex-cloud:pi-x")
            else:
                index_long_document(pdf, kb_dir)
        return _stored(kb_dir), caplog.text

    return run


def test_an_add_of_a_very_long_pdf_reads_every_page_from_the_cloud(read):
    pages, warnings = read("add", Cloud(_without(10_050), 10_050), pdf_pages=10_050)
    assert pages == _without(10_050)
    assert warnings == ""


@pytest.mark.parametrize("way", ["import", "add"])
@pytest.mark.parametrize("missing", [7, 10_000, 10_001])
def test_a_missing_page_is_named_and_the_rest_is_kept(read, way, missing):
    pages, warnings = read(way, Cloud(_without(10_050, missing), 10_050), pdf_pages=10_050)
    assert pages == _without(10_050, missing)
    assert f"no text for 1 page(s) of document pi-x: {missing}." in warnings


@pytest.mark.parametrize("missing", [7, 10_000])
def test_the_same_when_the_cloud_gives_no_page_count(read, missing):
    pages, warnings = read("import", Cloud(_without(10_050, missing), None))
    assert pages == _without(10_050, missing)
    assert f": {missing}." in warnings


def test_a_whole_window_can_be_missing(read):
    kept = [*range(1, 5), *range(20_001, 20_004)]
    pages, warnings = read("import", Cloud(kept, 20_003))
    assert pages == kept
    assert ": 5-20000." in warnings


def test_the_last_pages_are_missing(read):
    pages, warnings = read("import", Cloud(_without(3), 5))
    assert pages == [1, 2, 3] and ": 4-5." in warnings


def test_a_page_count_that_is_too_low_loses_nothing(read):
    pages, _warnings = read("import", Cloud(_without(10_003), 10_000))
    assert pages == _without(10_003)


def test_an_ordinary_document_needs_one_download_and_no_warning(read):
    cloud = Cloud(_without(30), 30)
    assert read("import", cloud) == (_without(30), "")
    assert cloud.downloads == 1


def test_many_gaps_fit_a_log_line(read):
    _pages, warnings = read("import", Cloud(list(range(1, 200, 2)), 199))
    assert "no text for 99 page(s)" in warnings and ", 20 (+89)" in warnings


def test_the_sample_for_finding_an_id_runs(monkeypatch, capsys):
    """The sample of the page is run; only the request of the real client is made up."""
    text = README.read_text(encoding="utf-8").split("### Finding a `doc_id`", 1)[1]
    sample = re.search(r"```python\n(.*?)```", text, re.DOTALL)
    assert sample
    monkeypatch.setenv("PAGEINDEX_API_KEY", "pi-dummy")
    asked = {}

    def answer(self, limit=50, offset=0, **kwargs):
        asked["limit"] = limit
        document = {"id": "pi-cmn3k8", "name": "attention.pdf", "status": "completed"}
        return {"documents": [document], "total": 1, "limit": limit, "offset": offset}

    monkeypatch.setattr("pageindex.cloud_api.CloudAPI.list_documents", answer)
    exec(sample[1], {})  # noqa: S102 - our own page
    assert capsys.readouterr().out == "pi-cmn3k8 — attention.pdf\n"
    assert 1 <= asked["limit"] <= 10_000 and _CLOUD_PAGE_WINDOW == 10_000
