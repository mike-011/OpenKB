"""How many pages the real ``pageindex`` client allows in one request (#945).

Comments and documentation said 1000; the pinned client allows 10,000. Every
request downloads the whole document, so a window below the limit only costs
more downloads. No network: the download is a stand-in.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from pageindex import PageIndexAPIError, PageIndexCloudClient

from openkb.indexer import _CLOUD_PAGE_WINDOW, _fetch_cloud_pages

pytestmark = pytest.mark.contract


@pytest.fixture
def client(monkeypatch) -> PageIndexCloudClient:
    """The real cloud client; ``client.pages`` is the length of its only document."""
    client = PageIndexCloudClient("pi-dummy")
    client.pages = 0
    client.downloads = 0

    def get_ocr(doc_id, format="page"):
        client.downloads += 1
        pages = [{"page": n, "text": f"p{n}"} for n in range(1, client.pages + 1)]
        return {"doc_id": doc_id, "status": "completed", "result": pages}

    monkeypatch.setattr(client, "get_ocr", get_ocr)
    return client


def test_the_window_is_the_most_the_client_allows(client):
    client.pages = 1
    assert len(client.get_page_content("pi-x", f"1-{_CLOUD_PAGE_WINDOW}")) == 1
    with pytest.raises(PageIndexAPIError, match=f"more than {_CLOUD_PAGE_WINDOW} pages"):
        client.get_page_content("pi-x", f"1-{_CLOUD_PAGE_WINDOW + 1}")


@pytest.mark.parametrize(("pages", "downloads"), [(26, 1), (2_500, 1), (10_000, 2), (10_050, 2)])
def test_every_page_comes_with_as_few_downloads_as_possible(client, pages, downloads):
    client.pages = pages
    found = _fetch_cloud_pages(client, "pi-x", pages)
    assert [page["page"] for page in found] == list(range(1, pages + 1))
    assert client.downloads == downloads


def test_the_page_for_users_names_the_limit():
    guide = Path(__file__).parents[2] / "examples" / "pageindex-cloud" / "README.md"
    assert f"more than {_CLOUD_PAGE_WINDOW:,}" in guide.read_text(encoding="utf-8")
