"""Contract tests against the real pinned ``pageindex`` (0.8.13).

The other tests replace the PageIndex clients by mocks, so a keyword or a
result key that the pinned version does not have would pass all of them
(#227). These tests build the real clients offline and pin what
``openkb/indexer.py`` relies on. No network, no model call.
"""

from __future__ import annotations

import inspect
from pathlib import Path

import litellm
import pytest
from contract_utils import assert_call_kwargs_match
from pageindex import PageIndexAPIError, PageIndexCloudClient, PageIndexLocalClient

from openkb.config import LlmCredentialBundle
from openkb.indexer import _LOCAL_MODES, _fetch_tree, _local_client

pytestmark = pytest.mark.contract

_CONFIG = {"model": "gpt-4o-mini", "concurrency": 2}


@pytest.fixture(autouse=True)
def _no_ambient_key(monkeypatch):
    """No provider key anywhere: the KB's own settings must be enough (#201)."""
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.delenv("PAGEINDEX_API_KEY", raising=False)
    monkeypatch.setattr(litellm, "api_key", None)
    monkeypatch.setattr(litellm, "openai_key", None)


@pytest.mark.parametrize("mode", _LOCAL_MODES)
@pytest.mark.parametrize(
    "bundle",
    [
        LlmCredentialBundle("dummy-kb-key", base_url="https://gateway.invalid/v1", timeout=30),
        LlmCredentialBundle(None, extra_headers={"Authorization": "Bearer dummy"}),
        LlmCredentialBundle(None),
        None,
    ],
    ids=["kb-api-key", "header-only-gateway", "empty", "none"],
)
def test_the_real_local_client_takes_what_the_indexer_passes(tmp_path, mode, bundle):
    client = _local_client(_CONFIG, bundle, tmp_path, mode)

    assert isinstance(client, PageIndexLocalClient)
    # Nothing is written before a document is indexed, and never a database.
    assert not (tmp_path / "pageindex.db").exists()


def test_the_classic_mode_refuses_a_summary_concurrency(tmp_path):
    """Why ``_local_client`` leaves the setting out for mode "standard"."""
    client = PageIndexLocalClient(
        model="gpt-4o-mini", storage_path=str(tmp_path), summary_concurrency=2
    )

    with pytest.raises(PageIndexAPIError, match="flash-only"):
        client.submit_document(str(tmp_path / "absent.pdf"), mode="standard")


def test_both_modes_are_known_to_the_real_client(tmp_path):
    client = PageIndexLocalClient(model="gpt-4o-mini", storage_path=str(tmp_path))

    for mode in _LOCAL_MODES:
        # A known mode gets as far as looking for the file.
        with pytest.raises(FileNotFoundError):
            client.submit_document(str(tmp_path / "absent.pdf"), mode=mode)
    with pytest.raises(PageIndexAPIError, match="unknown local processing mode"):
        client.submit_document(str(tmp_path / "absent.pdf"), mode="no-such-mode")


def test_a_missing_document_raises_the_error_the_indexer_catches(tmp_path):
    client = PageIndexLocalClient(model="gpt-4o-mini", storage_path=str(tmp_path))

    with pytest.raises(PageIndexAPIError):
        client.get_document("missing")
    with pytest.raises(PageIndexAPIError):
        client.get_tree("missing", node_summary=True)
    with pytest.raises(PageIndexAPIError):
        client.get_page_content("missing", "1-3")
    with pytest.raises(PageIndexAPIError):
        client.delete_document("missing")


def test_a_stored_document_reads_back_in_the_shape_openkb_keeps(tmp_path):
    """Name, description and the node keys the summary renderer reads.

    The document is put into the real store directly (indexing needs a model);
    ``_store`` is private, so a change there fails here first, on purpose.
    """
    client = PageIndexLocalClient(model="gpt-4o-mini", storage_path=str(tmp_path))
    doc_id = "pi-" + "0" * 32
    meta = {
        "id": doc_id,
        "name": "paper.pdf",
        "description": "What the paper is about.",
        "status": "completed",
        "createdAt": "2026-12-26T00:00:00Z",
        "pageNum": 2,
        "folderId": None,
        "metadata": None,
    }
    node = {
        "title": "Introduction",
        "node_id": "0000",
        "start_index": 1,
        "end_index": 2,
        "summary": "Overview.",
        "nodes": [],
    }
    pages = [{"page_index": 1, "markdown": "First."}, {"page_index": 2, "markdown": "Second."}]
    client._api._store.save_document(doc_id, meta, [node], pages)

    tree = _fetch_tree(client, doc_id, "fallback")

    assert tree["doc_name"] == "paper.pdf"
    assert tree["doc_description"] == "What the paper is about."
    (read,) = tree["structure"]
    assert read["title"] == "Introduction"
    assert (read["start_index"], read["end_index"]) == (1, 2)
    assert read["summary"] == "Overview."
    assert "First." in read["text"] and "Second." in read["text"]
    assert [p["page"] for p in client.get_page_content(doc_id, "1-2")] == [1, 2]
    client.delete_document(doc_id)
    with pytest.raises(PageIndexAPIError):
        client.get_document(doc_id)


def test_the_cloud_client_is_built_from_a_key_without_a_request():
    assert isinstance(PageIndexCloudClient("dummy-cloud-key"), PageIndexCloudClient)


def test_indexer_call_kwargs_match_the_real_pageindex_signatures():
    import openkb.indexer as indexer_mod

    targets = {
        "PageIndexLocalClient": inspect.signature(PageIndexLocalClient.__init__),
        "PageIndexCloudClient": inspect.signature(PageIndexCloudClient.__init__),
        "submit_document": inspect.signature(PageIndexLocalClient.submit_document),
        "wait_document": inspect.signature(PageIndexCloudClient.wait_document),
        "get_document": inspect.signature(PageIndexLocalClient.get_document),
        "get_tree": inspect.signature(PageIndexLocalClient.get_tree),
        "get_page_content": inspect.signature(PageIndexLocalClient.get_page_content),
        "delete_document": inspect.signature(PageIndexLocalClient.delete_document),
    }
    assert_call_kwargs_match(Path(indexer_mod.__file__), targets)
