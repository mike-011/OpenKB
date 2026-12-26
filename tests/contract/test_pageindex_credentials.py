"""Forwarded credentials against the real pinned ``pageindex`` client (#201).

The client refuses to construct without a provider key in the environment,
before it ever looks at ``llm_params`` - which broke exactly the KBs the
forwarding was written for. No network: construction only.
"""

from __future__ import annotations

import litellm
import pytest
from pageindex.errors import PageIndexError

from openkb.config import LlmCredentialBundle
from openkb.indexer import PageIndexClient, _build_index_config, _close_pageindex_client

pytestmark = pytest.mark.contract

_MODEL = "gpt-4o-mini"


@pytest.fixture(autouse=True)
def _no_ambient_key(monkeypatch):
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.setattr(litellm, "api_key", None)
    monkeypatch.setattr(litellm, "openai_key", None)


def _client(tmp_path, bundle):
    return PageIndexClient(
        model=_MODEL,
        storage_path=str(tmp_path),
        index_config=_build_index_config({}, bundle),
    )


@pytest.mark.parametrize(
    "bundle",
    [
        LlmCredentialBundle("dummy-kb-key"),
        LlmCredentialBundle(None, extra_headers={"Authorization": "Bearer dummy"}),
    ],
    ids=["kb-api-key", "header-only-gateway"],
)
def test_forwarded_credentials_are_enough_to_construct(tmp_path, bundle):
    client = _client(tmp_path, bundle)
    _close_pageindex_client(client)
    assert (tmp_path / "pageindex.db").exists()


def test_without_any_credentials_the_client_still_refuses(tmp_path):
    with pytest.raises(PageIndexError, match="API key not configured"):
        _client(tmp_path, LlmCredentialBundle(None))


def test_remove_can_open_pageindex_for_a_header_only_gateway(tmp_path):
    """``openkb remove`` builds the same client to delete a long document."""
    from openkb.cli import _cleanup_pageindex

    openkb_dir = tmp_path / ".openkb"
    openkb_dir.mkdir()
    (openkb_dir / "config.yaml").write_text(
        f"model: {_MODEL}\nlitellm:\n  extra_headers:\n    Authorization: Bearer dummy\n",
        encoding="utf-8",
    )
    (openkb_dir / "pageindex.db").touch()
    cleaned, message = _cleanup_pageindex(openkb_dir, tmp_path, "absent", None)
    assert (cleaned, message) == (False, "no PageIndex doc to delete")
