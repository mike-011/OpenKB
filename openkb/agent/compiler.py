"""Wiki compilation pipeline for OpenKB.

Pipeline leveraging LLM prompt caching:
  Step 1: Build base context A (schema + document content).
  Step 2: A → generate summary.
  Step 3: A + summary → concepts plan (create/update/related).
  Step 4: Concurrent LLM calls (A cached) → generate new + rewrite updated concepts.
  Step 5: Code adds cross-ref links to related concepts, updates index.

Anthropic prompt caching is enabled via ``cache_control`` markers at two
breakpoints: end of the document message (caches system + doc across all
N+M+2 calls) and end of the assistant summary message (caches the additional
summary prefix across N+M concept-generation calls). Providers that do not
support cache_control receive a normalized list-of-blocks content payload,
which LiteLLM passes through cleanly.

The pipeline is split across focused modules (issue #225) along the seams
review #162 identified: ``openkb.agent.llm_call`` (LLM call/stream/retry),
``openkb.agent.context_window`` (context-window handling),
``openkb.agent.concept_pipeline`` (Steps 2-4), with prompt templates in
``openkb.agent.prompts`` and page/index I/O in ``openkb.agent.wiki_pages`` /
``openkb.agent.wiki_index``. This module keeps the compile entries (Step 1)
and the document-removal API — and re-exports every moved name so
``openkb.agent.compiler`` keeps its historical import surface (pinned by
tests/test_compiler_facade.py).
"""

from __future__ import annotations

import json
import logging
import re
from pathlib import Path

from openkb import frontmatter
from openkb.agent.concept_pipeline import _compile_concepts
from openkb.agent.context_window import _max_input_tokens, prompt_exceeds_context_window
from openkb.agent.llm_call import (
    _NON_RETRYABLE_LLM_ERRORS,
    TruncatedResponseError,
    _accepts_cache_control,
    _cached_text,
    _close_async_llm_clients,
    _llm_call,
    _llm_call_async,
    _should_retry_exception,
    _strip_cache_control,
)
from openkb.agent.prompts import (
    _CONCEPTS_PLAN_USER,
    _JSON_RESPONSE_FORMAT,
    _KNOWN_TARGETS_USER,
    _LONG_DOC_SUMMARY_USER,
    _SUMMARY_USER,
    _SYSTEM_TEMPLATE,
)
from openkb.agent.wiki_index import (
    _add_related_link,
    _backlink_concepts,
    _backlink_entities,
    _backlink_summary,
    _backlink_summary_entities,
    _ensure_h2_section,
    _remove_section_entry,
    _update_index,
)
from openkb.agent.wiki_pages import (
    _ENTITY_TYPE_LIST,
    _filter_entity_items,
    _page_fields,
    _parse_entities_plan,
    _parse_json,
    _parse_page_json,
    _prepend_source_to_frontmatter,
    _read_concept_briefs,
    _read_entity_briefs,
    _read_wiki_context,
    _remove_source_from_frontmatter,
    _sanitize_concept_name,
    _set_fm_line,
    _write_concept,
    _write_entity,
    _write_summary,
)
from openkb.config import resolve_entity_types
from openkb.locks import atomic_write_text
from openkb.schema import get_agents_md

logger = logging.getLogger(__name__)

# Compatibility facade: names owned by the seam modules stay importable from
# here (issue #225). Keep in sync with tests/test_compiler_facade.py.
__all__ = [
    "DEFAULT_COMPILE_CONCURRENCY",
    "TruncatedResponseError",
    "_CONCEPTS_PLAN_USER",
    "_ENTITY_TYPE_LIST",
    "_KNOWN_TARGETS_USER",
    "_accepts_cache_control",
    "_add_related_link",
    "_backlink_concepts",
    "_backlink_entities",
    "_backlink_summary",
    "_backlink_summary_entities",
    "_cached_text",
    "_close_async_llm_clients",
    "_compile_concepts",
    "_ensure_h2_section",
    "_filter_entity_items",
    "_llm_call",
    "_llm_call_async",
    "_max_input_tokens",
    "_page_fields",
    "_parse_entities_plan",
    "_parse_json",
    "_parse_page_json",
    "_prepend_source_to_frontmatter",
    "_read_concept_briefs",
    "_read_entity_briefs",
    "_read_wiki_context",
    "_remove_section_entry",
    "_remove_source_from_frontmatter",
    "_sanitize_concept_name",
    "_should_retry_exception",
    "_strip_cache_control",
    "_update_index",
    "_write_concept",
    "_write_entity",
    "_write_summary",
    "compile_long_doc",
    "compile_short_doc",
    "remove_doc_from_concept_pages",
    "remove_doc_from_entity_pages",
    "remove_doc_from_index",
    "scan_affected_pages",
]


def _write_unprocessable_stub(wiki_dir: Path, doc_name: str, reason: str) -> None:
    """Write a placeholder summary for a doc whose content can't be fed to the LLM.

    Mirrors how an unreadable/undecodable image is handled: the source stays
    in the knowledge base as a plain reference instead of aborting the whole
    ``add`` or discarding it, but it's skipped for LLM ingestion entirely (no
    summary/concept/entity generation), since a request this size is either
    already known to exceed the model's context window or has just failed
    with ``litellm.ContextWindowExceededError``. Also adds the usual
    ``## Documents`` index.md entry (via ``_update_index``, with no concepts)
    — without it the summary page would be an undiscoverable orphan, which
    ``openkb lint`` flags as an index-sync error.
    """
    description = "Not processed by the LLM \u2014 content too large for the context window."
    body = (
        "This document was not processed by the LLM: its content is too "
        f"large for the model's context window ({reason}). The raw source "
        "is still kept in the knowledge base for reference, but no summary "
        "or concept/entity extraction was generated for it."
    )
    _write_summary(wiki_dir, doc_name, body, description=description)
    _update_index(wiki_dir, doc_name, [], doc_brief=description)


def _remove_doc_from_pages(
    wiki_dir: Path,
    doc_name: str,
    *,
    page_dir: str,
    keep_empty: bool = False,
) -> dict[str, list[str]]:
    """Update or delete pages in ``page_dir`` affected by removing a document.

    For each ``{page_dir}/*.md`` whose frontmatter ``sources:`` lists
    ``summaries/{doc_name}``:

    - Remove that source from the frontmatter list.
    - Remove any ``- [[summaries/{doc_name}]]`` entries from the
      ``## Related Documents`` section.
    - Remove any standalone ``See also: [[summaries/{doc_name}]]`` lines
      (left by ``_add_related_link``).
    - If the ``sources:`` list becomes empty AND ``keep_empty`` is False,
      delete the page entirely.

    Shared by the concept and entity removal wrappers so the cleanup (in
    particular the standalone ``See also:`` strip) can never drift between
    the two page types.

    Returns ``{"modified": [slugs...], "deleted": [slugs...]}``.
    """
    pages_dir = wiki_dir / page_dir
    if not pages_dir.is_dir():
        return {"modified": [], "deleted": []}

    source_file = f"summaries/{doc_name}.md"
    bare_source = f"summaries/{doc_name}"
    link = f"[[{bare_source}]]"

    modified: list[str] = []
    deleted: list[str] = []

    for path in sorted(pages_dir.glob("*.md")):
        text = path.read_text(encoding="utf-8")
        # Cheap filter: skip pages that don't reference the doc at all.
        if source_file not in text and bare_source not in text:
            continue

        new_text, sources_empty = _remove_source_from_frontmatter(text, source_file)

        # Drop the doc's entry from the "## Related Documents" section.
        if link in new_text:
            lines = new_text.split("\n")
            while _remove_section_entry(lines, "## Related Documents", link):
                pass
            new_text = "\n".join(lines)

        # Drop standalone "See also: [[summaries/{doc_name}]]" lines.
        # The dominant form (written by ``_add_related_link``) is a
        # paragraph: preceded by a blank line and trailed by either a
        # newline or end-of-string. The first regex matches that shape
        # exactly, preserving one trailing newline so paragraph spacing
        # in surrounding content survives.
        new_text = re.sub(
            rf"\n\n[ \t]*See also:[ \t]*\[\[{re.escape(bare_source)}\]\][ \t]*(\n|\Z)",
            r"\1",
            new_text,
        )
        # Fallback for hand-edited inline "See also:" lines that lack the
        # paragraph-break separator above. Bounded to a single line via
        # `[ \t]` and an optional trailing newline.
        new_text = re.sub(
            rf"^[ \t]*See also:[ \t]*\[\[{re.escape(bare_source)}\]\][ \t]*\n?",
            "",
            new_text,
            flags=re.MULTILINE,
        )

        if sources_empty and not keep_empty:
            path.unlink()
            deleted.append(path.stem)
        elif new_text != text:
            atomic_write_text(path, new_text)
            modified.append(path.stem)

    return {"modified": modified, "deleted": deleted}


def scan_affected_pages(pages_dir: Path, source_file_marker: str) -> list[tuple[str, int]]:
    """Return ``(slug, remaining_sources)`` for pages under ``pages_dir`` whose
    frontmatter ``sources:`` list contains ``source_file_marker``.

    Used by the ``openkb remove`` dry-run preview. Lives here, beside
    ``remove_doc_from_concept_pages`` / ``remove_doc_from_entity_pages`` and
    sharing ``_parse_yaml_list_value`` with them, so the preview and the
    executor can't drift apart on how the sources list is parsed (a hand-rolled
    comma-split here once kept the JSON quotes and matched nothing).
    """
    affected: list[tuple[str, int]] = []
    if not pages_dir.is_dir():
        return affected
    for path in sorted(pages_dir.glob("*.md")):
        text = path.read_text(encoding="utf-8")
        fm_dict = frontmatter.parse(text)
        if not fm_dict:
            continue
        sources = fm_dict.get("sources")
        if not isinstance(sources, list):
            continue
        items = [str(x) for x in sources]
        if source_file_marker in items:
            affected.append((path.stem, max(len(items) - 1, 0)))
    return affected


def remove_doc_from_concept_pages(
    wiki_dir: Path,
    doc_name: str,
    *,
    keep_empty: bool = False,
) -> dict[str, list[str]]:
    """Update or delete concept pages affected by removing a document.

    ``keep_empty`` retains concept pages whose only source was the removed
    doc (leaving ``sources: []``) — useful when the doc is being replaced by
    a newer version that will repopulate the source on the next ``openkb
    add``. Returns ``{"modified": [slugs...], "deleted": [slugs...]}``.
    """
    return _remove_doc_from_pages(
        wiki_dir,
        doc_name,
        page_dir="concepts",
        keep_empty=keep_empty,
    )


def remove_doc_from_entity_pages(
    wiki_dir: Path,
    doc_name: str,
    *,
    keep_empty: bool = False,
) -> dict[str, list[str]]:
    """Update or delete entity pages affected by removing a document.

    Mirrors ``remove_doc_from_concept_pages`` for the entities/ directory.
    Returns ``{"modified": [...], "deleted": [...]}``.
    """
    return _remove_doc_from_pages(
        wiki_dir,
        doc_name,
        page_dir="entities",
        keep_empty=keep_empty,
    )


def remove_doc_from_index(
    wiki_dir: Path,
    doc_name: str,
    concept_slugs_deleted: list[str],
    entity_slugs_deleted: list[str] | None = None,
) -> None:
    """Remove the document's entry from ``index.md`` along with any concept
    and entity entries for pages that were deleted as a side effect.

    No-op when ``index.md`` doesn't exist. Section headings are kept even
    when their last entry is removed — adding a new doc later repopulates
    them.
    """
    index_path = wiki_dir / "index.md"
    if not index_path.exists():
        return

    lines = index_path.read_text(encoding="utf-8").split("\n")

    doc_link = f"[[summaries/{doc_name}]]"
    while _remove_section_entry(lines, "## Documents", doc_link):
        pass

    for slug in concept_slugs_deleted:
        concept_link = f"[[concepts/{slug}]]"
        while _remove_section_entry(lines, "## Concepts", concept_link):
            pass

    for slug in entity_slugs_deleted or []:
        entity_link = f"[[entities/{slug}]]"
        while _remove_section_entry(lines, "## Entities", entity_link):
            pass

    atomic_write_text(index_path, "\n".join(lines))


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------

DEFAULT_COMPILE_CONCURRENCY = 5


async def compile_short_doc(
    doc_name: str,
    source_path: Path,
    kb_dir: Path,
    model: str,
    max_concurrency: int = DEFAULT_COMPILE_CONCURRENCY,
    bundle=None,
) -> bool:
    """Compile a short document using a multi-step LLM pipeline with caching.

    Step 1: Build base context A (schema + doc content), generate summary.
    Steps 2-4: Delegated to ``_compile_concepts``.

    Returns ``True`` iff every planned concept/entity update was written
    (see ``_compile_concepts``); ``False`` signals a partial compile.
    """
    from openkb.config import resolve_effective_config

    config = resolve_effective_config(kb_dir)[0]
    language: str = config.get("language", "en")
    entity_types = resolve_entity_types(config)

    wiki_dir = kb_dir / "wiki"
    schema_md = get_agents_md(wiki_dir)
    content = source_path.read_text(encoding="utf-8")

    # Base context A: system + document. cache_control marker on the doc
    # message creates a cache breakpoint that covers (system + doc) for
    # every downstream call (summary, concepts-plan, every concept page).
    system_msg = {
        "role": "system",
        "content": _SYSTEM_TEMPLATE.format(
            schema_md=schema_md,
            language=language,
        ),
    }
    doc_msg = {
        "role": "user",
        "content": _cached_text(
            _SUMMARY_USER.format(
                doc_name=doc_name,
                content=content,
            )
        ),
    }

    # Preflight: skip the LLM entirely for a doc that's already known to
    # exceed the model's context window (only when the model is recognized —
    # see context_window._max_input_tokens) instead of sending a request
    # that's certain to fail. The doc stays in the KB as a plain reference,
    # like an unreadable image would.
    oversize_reason = prompt_exceeds_context_window(model, [system_msg, doc_msg])
    if oversize_reason is not None:
        logger.warning("Skipping LLM ingestion for %s: %s", doc_name, oversize_reason)
        _write_unprocessable_stub(wiki_dir, doc_name, oversize_reason)
        return

    # --- Step 1: Generate summary (v1, held in memory) ---
    # The summary is NOT written to disk yet — it's used as cache context
    # for the plan + concept-generation calls, then rewritten into a final
    # v2 (with a whitelist of known wikilink targets) inside
    # _compile_concepts before being written to disk.
    try:
        summary_raw = _llm_call(
            model,
            [system_msg, doc_msg],
            "summary",
            response_format=_JSON_RESPONSE_FORMAT,
            bundle=bundle,
        )
    except _NON_RETRYABLE_LLM_ERRORS as exc:
        # The preflight check above is best-effort (unmapped model, or
        # litellm's token_counter estimate came in under the real one) — this
        # is the safety net for when it still slips through.
        logger.warning("Skipping LLM ingestion for %s: %s", doc_name, exc)
        _write_unprocessable_stub(wiki_dir, doc_name, str(exc))
        return
    try:
        summary_parsed = _parse_json(summary_raw)
        doc_brief = summary_parsed.get("description", "")
        summary = summary_parsed.get("content", summary_raw)
    except (json.JSONDecodeError, ValueError):
        doc_brief = ""
        summary = summary_raw

    # --- Steps 2-4: Concept plan → generate/update → summary rewrite → index ---
    try:
        return await _compile_concepts(
            wiki_dir,
            kb_dir,
            model,
            system_msg,
            doc_msg,
            summary,
            doc_name,
            max_concurrency,
            doc_brief=doc_brief,
            doc_type="short",
            rewrite_summary=True,
            entity_types=entity_types,
            bundle=bundle,
        )
    finally:
        # Close per-loop litellm async clients before asyncio.run tears this
        # loop down, to avoid the CLOSE-WAIT/FD leak across a long ingest.
        await _close_async_llm_clients()


async def compile_long_doc(
    doc_name: str,
    summary_path: Path,
    doc_id: str,
    kb_dir: Path,
    model: str,
    doc_description: str = "",
    max_concurrency: int = DEFAULT_COMPILE_CONCURRENCY,
    bundle=None,
) -> bool:
    """Compile a long (PageIndex) document's concepts and index.

    The summary page is already written by the indexer. This function
    generates concept pages and updates the index.

    Returns ``True`` iff every planned concept/entity update was written
    (see ``_compile_concepts``); ``False`` signals a partial compile.
    """
    from openkb.config import resolve_effective_config

    config = resolve_effective_config(kb_dir)[0]
    language: str = config.get("language", "en")
    entity_types = resolve_entity_types(config)

    wiki_dir = kb_dir / "wiki"
    schema_md = get_agents_md(wiki_dir)
    summary_content = summary_path.read_text(encoding="utf-8")

    # Backfill OKF fields on the indexer-written summary. Idempotent: set
    # description before type so that when both keys are missing the prepends
    # leave `type` first (canonical order); only rewrite when content changed.
    fm_parts = frontmatter.split(summary_content)
    if fm_parts is not None:
        fm_block, body = fm_parts
        if doc_description:
            fm_block = _set_fm_line(fm_block, "description", doc_description)
        fm_block = _set_fm_line(fm_block, "type", "Summary")
        updated = fm_block + body
        if updated != summary_content:
            summary_content = updated
            atomic_write_text(summary_path, summary_content)

    # Base context A. cache_control marker on the doc message creates a
    # cache breakpoint covering (system + doc) for every concept call.
    system_msg = {
        "role": "system",
        "content": _SYSTEM_TEMPLATE.format(
            schema_md=schema_md,
            language=language,
        ),
    }
    doc_msg = {
        "role": "user",
        "content": _cached_text(
            _LONG_DOC_SUMMARY_USER.format(
                doc_name=doc_name,
                doc_id=doc_id,
                content=summary_content,
            )
        ),
    }

    # --- Step 1: Generate overview ---
    overview = _llm_call(model, [system_msg, doc_msg], "overview", bundle=bundle)

    # --- Steps 2-4: Concept plan → generate/update → index ---
    try:
        return await _compile_concepts(
            wiki_dir,
            kb_dir,
            model,
            system_msg,
            doc_msg,
            overview,
            doc_name,
            max_concurrency,
            doc_brief=doc_description,
            doc_type="pageindex",
            entity_types=entity_types,
            bundle=bundle,
        )
    finally:
        # Close per-loop litellm async clients before asyncio.run tears this
        # loop down, to avoid the CLOSE-WAIT/FD leak across a long ingest.
        await _close_async_llm_clients()
