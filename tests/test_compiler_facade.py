"""Guards for the compiler.py seam split (issue #225).

``openkb.agent.compiler`` is the compatibility facade over the seam modules
the split introduced: every name that callers and tests import from it must
stay importable, and for moved names the facade attribute must BE the seam
module's object (a re-export, never a fork).
"""

from __future__ import annotations

import importlib

import pytest

_FACADE = "openkb.agent.compiler"

# Home module of every moved name that stays importable from
# ``openkb.agent.compiler``. Keep in sync with the facade's re-export block.
_SEAM_OWNERS = {
    "TruncatedResponseError": "openkb.agent.llm_call",
    "_accepts_cache_control": "openkb.agent.llm_call",
    "_cached_text": "openkb.agent.llm_call",
    "_close_async_llm_clients": "openkb.agent.llm_call",
    "_llm_call": "openkb.agent.llm_call",
    "_llm_call_async": "openkb.agent.llm_call",
    "_should_retry_exception": "openkb.agent.llm_call",
    "_strip_cache_control": "openkb.agent.llm_call",
    "_max_input_tokens": "openkb.agent.context_window",
    "_CONCEPTS_PLAN_USER": "openkb.agent.prompts",
    "_KNOWN_TARGETS_USER": "openkb.agent.prompts",
    "_compile_concepts": "openkb.agent.concept_pipeline",
    "_add_related_link": "openkb.agent.wiki_index",
    "_backlink_concepts": "openkb.agent.wiki_index",
    "_backlink_entities": "openkb.agent.wiki_index",
    "_backlink_summary": "openkb.agent.wiki_index",
    "_backlink_summary_entities": "openkb.agent.wiki_index",
    "_ensure_h2_section": "openkb.agent.wiki_index",
    "_remove_section_entry": "openkb.agent.wiki_index",
    "_update_index": "openkb.agent.wiki_index",
    "_ENTITY_TYPE_LIST": "openkb.agent.wiki_pages",
    "_filter_entity_items": "openkb.agent.wiki_pages",
    "_page_fields": "openkb.agent.wiki_pages",
    "_parse_entities_plan": "openkb.agent.wiki_pages",
    "_parse_json": "openkb.agent.wiki_pages",
    "_parse_page_json": "openkb.agent.wiki_pages",
    "_prepend_source_to_frontmatter": "openkb.agent.wiki_pages",
    "_read_concept_briefs": "openkb.agent.wiki_pages",
    "_read_entity_briefs": "openkb.agent.wiki_pages",
    "_read_wiki_context": "openkb.agent.wiki_pages",
    "_remove_source_from_frontmatter": "openkb.agent.wiki_pages",
    "_sanitize_concept_name": "openkb.agent.wiki_pages",
    "_write_concept": "openkb.agent.wiki_pages",
    "_write_entity": "openkb.agent.wiki_pages",
    "_write_summary": "openkb.agent.wiki_pages",
}

# Public API that must remain defined by openkb.agent.compiler itself.
_PUBLIC_API = (
    "compile_long_doc",
    "compile_short_doc",
    "scan_affected_pages",
    "remove_doc_from_concept_pages",
    "remove_doc_from_entity_pages",
    "remove_doc_from_index",
)


@pytest.mark.parametrize(("name", "home"), sorted(_SEAM_OWNERS.items()))
def test_facade_reexports_the_seam_object(name: str, home: str) -> None:
    compiler = importlib.import_module(_FACADE)
    seam = importlib.import_module(home)
    assert getattr(compiler, name) is getattr(seam, name)


def test_historical_import_surface_stays_importable() -> None:
    compiler = importlib.import_module(_FACADE)
    for name in _SEAM_OWNERS:
        assert hasattr(compiler, name), f"{name} dropped from the compiler facade"


@pytest.mark.parametrize("name", _PUBLIC_API)
def test_public_api_is_defined_by_compiler(name: str) -> None:
    compiler = importlib.import_module(_FACADE)
    fn = getattr(compiler, name)
    assert fn.__module__ == _FACADE


def test_compile_concurrency_constant_stays_public() -> None:
    compiler = importlib.import_module(_FACADE)
    assert isinstance(compiler.DEFAULT_COMPILE_CONCURRENCY, int)
