"""How OpenKB CE reads the pages of a PageIndex Cloud document with the real client (#945, #965).

No network: the HTTP requests are a stand-in.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from pageindex import PageIndexAPIError, PageIndexCloudClient

from openkb.indexer import _fetch_cloud_pages

pytestmark = pytest.mark.contract


@pytest.fixture
def client(monkeypatch) -> PageIndexCloudClient:
    client = PageIndexCloudClient("pi-dummy")
    client.downloads = []
    client.answer = {"status": "completed", "result": []}

    def get(url, **kwargs):
        client.downloads.append(url)
        return SimpleNamespace(status_code=200, json=lambda: client.answer)

    monkeypatch.setattr(client._api._http, "get", get)
    return client


def _answer(count: int, missing: tuple[int, ...] = ()) -> dict:
    return {
        "status": "completed",
        "result": [{"page": n, "text": f"p{n}"} for n in range(1, count + 1) if n not in missing],
    }


@pytest.mark.parametrize(
    ("pages", "page_count"),
    [(26, 26), (10_000, 10_000), (10_050, 10_050), (10_050, None)],
)
def test_every_page_comes_with_one_download(client, pages, page_count):
    client.answer = _answer(pages)
    found = _fetch_cloud_pages(client, "pi-x", page_count)
    assert [page["page"] for page in found] == list(range(1, pages + 1))
    assert len(client.downloads) == 1
    assert "type=ocr" in client.downloads[0] and "format=page" in client.downloads[0]


@pytest.mark.parametrize(
    "answer",
    [{"status": "processing", "result": None}, {"result": None}],
)
def test_a_document_that_is_not_ready_raises(client, answer):
    client.answer = answer
    with pytest.raises(
        PageIndexAPIError, match="not ready.*status: " + answer.get("status", "unknown")
    ):
        _fetch_cloud_pages(client, "pi-x", None)


def test_missing_pages_after_the_first_download_boundary_are_named(client, caplog):
    client.answer = _answer(10_050, missing=(3, 10_001))
    found = _fetch_cloud_pages(client, "pi-x", 10_050)
    assert len(found) == 10_048
    assert "no text for 2 page(s) of document pi-x: 3, 10001." in caplog.text


def test_a_page_count_above_the_limit_counts_as_unknown(client, caplog):
    """A count of ``10**9`` made the search for missing pages use all memory (#1067)."""
    client.answer = _answer(3, missing=(2,))
    found = _fetch_cloud_pages(client, "pi-x", 1_000_001)
    assert [page["page"] for page in found] == [1, 3]
    assert "no text for 1 page(s) of document pi-x: 2." in caplog.text


def test_page_numbers_outside_the_range_are_left_out(client):
    client.answer = {
        "status": "completed",
        "result": [
            {"page": 0, "text": "zero"},
            {"page": 1, "text": "Привет"},
            {"page": 10**9, "text": "far"},
            {"page": "2", "text": "text number"},
        ],
    }
    found = _fetch_cloud_pages(client, "pi-x", 1)
    assert [(page["page"], page["content"]) for page in found] == [(1, "Привет")]
