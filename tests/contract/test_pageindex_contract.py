"""Contract tests against the real pinned ``pageindex`` (0.3.0.dev3).

The mock-based suite patches ``PageIndexClient`` wholesale (16x), so a call
kwarg the pinned version does not declare survives every test — QA proved this
with mutation P1 on ``origin/dev`` = ``a9c87bc`` (#227). These tests build the
real client offline (a dummy ``OPENAI_API_KEY`` plus ``tmp_path`` storage are
enough — no network) and pin the call contract ``openkb/indexer.py`` relies on.
"""

from __future__ import annotations

import inspect
from pathlib import Path
from types import SimpleNamespace

import pageindex
import pydantic
import pytest
from contract_utils import assert_call_kwargs_match
from pageindex import IndexConfig, PageIndexClient

pytestmark = pytest.mark.contract

_MODEL = "gpt-4o-mini"


@pytest.fixture(autouse=True)
def _dummy_llm_key(monkeypatch):
    """The real local-mode client resolves an LLM key from the environment."""
    monkeypatch.setenv("OPENAI_API_KEY", "dummy" + chr(45) + "contract" + chr(45) + "key")


def _production_index_config() -> IndexConfig:
    """The IndexConfig production builds at indexer.py:156-213 (concurrency on)."""
    from openkb.indexer import _build_index_config

    bundle = SimpleNamespace(
        api_key="dummy" + chr(45) + "key",
        base_url=None,
        extra_headers=None,
        timeout=None,
        context_length=None,
    )
    return _build_index_config({"concurrency": 2}, bundle)


@pytest.fixture
def real_client(tmp_path):
    client = PageIndexClient(
        api_key=None,
        model=_MODEL,
        storage_path=str(tmp_path),
        index_config=_production_index_config(),
    )
    yield client
    from openkb.indexer import _close_pageindex_client

    _close_pageindex_client(client)


def test_real_client_accepts_the_production_constructor_kwargs(real_client, tmp_path):
    """indexer.py:255-260 passes exactly these keywords to PageIndexClient.

    The construction is the contract: a pinned pageindex that stops declaring
    one of ``api_key``/``model``/``storage_path``/``index_config`` must fail
    here (the AST audit below guards the source side of the same contract).
    """
    assert isinstance(real_client, PageIndexClient)
    assert (tmp_path / "pageindex.db").exists()


def test_collection_is_real_and_missing_doc_raises_document_not_found(real_client):
    col = real_client.collection()
    assert isinstance(col, pageindex.Collection)
    # ``include_text=True`` is a real kwarg of the pinned get_document — the
    # call must reach the lookup and raise the real not-found error (mutation
    # P1's ``include_text_flag`` raises TypeError before any lookup).
    with pytest.raises(pageindex.errors.DocumentNotFoundError):
        col.get_document("missing", include_text=True)


def test_get_page_content_accepts_a_page_range_string(real_client):
    col = real_client.collection()
    # indexer.py:324,390 pass "1-N"-style range strings (the pinned signature is
    # get_page_content(doc_id, pages: str)); a missing doc must reach the lookup
    # instead of dying on the call contract.
    with pytest.raises(pageindex.errors.DocumentNotFoundError):
        col.get_page_content("missing", "1-3")


def test_index_config_gates_on_real_field_names_and_rejects_unknown_ones():
    # _build_index_config (indexer.py:185,204) gates behaviour on exactly these
    # two IndexConfig field names; a pinned rename would silently degrade the
    # gates, so pin the names. Unknown fields must still raise (production
    # relies on IndexConfig forbidding them).
    assert {"max_concurrency", "llm_params"} <= set(IndexConfig.model_fields)
    with pytest.raises(pydantic.ValidationError):
        IndexConfig(max_parallel=2)


def test_indexer_call_kwargs_match_the_real_pageindex_signatures():
    """Machine-checkable mirror of mutation P1 (QA probe pageindex_probe)."""
    import openkb.indexer as indexer_mod

    targets = {
        "PageIndexClient": inspect.signature(PageIndexClient.__init__),
        "get_document": inspect.signature(pageindex.Collection.get_document),
        "get_page_content": inspect.signature(pageindex.Collection.get_page_content),
        "add": inspect.signature(pageindex.Collection.add),
    }
    assert_call_kwargs_match(Path(indexer_mod.__file__), targets)
