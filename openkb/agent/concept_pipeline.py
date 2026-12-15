"""Concept pipeline of the wiki compiler (issue #225): plan → generate/update → index."""

from __future__ import annotations

import asyncio
import json
import logging
import sys
from pathlib import Path
from typing import Any

from openkb import frontmatter

# fmt: off
# Import names are packed 4-per-line (frozen from the formatter) so this
# module — one 754-line function plus its imports — fits the 800-line gate of
# tests/test_file_size.py. Issue #225.
from openkb.agent.llm_call import (
    _NON_RETRYABLE_LLM_ERRORS, _cached_text, _llm_call, _llm_call_page_async
)
from openkb.agent.prompts import (
    _CONCEPT_PAGE_USER, _CONCEPT_UPDATE_USER, _CONCEPTS_PLAN_USER, _ENTITY_PAGE_USER,
    _ENTITY_UPDATE_USER, _JSON_RESPONSE_FORMAT, _KNOWN_TARGETS_USER, _SUMMARY_REWRITE_USER
)
from openkb.agent.wiki_index import (
    _add_related_link, _backlink_concepts, _backlink_entities, _backlink_summary,
    _backlink_summary_entities, _update_index
)
from openkb.agent.wiki_pages import (
    _ENTITY_TYPE_LIST, _filter_concept_items, _filter_related_slugs, _format_known_targets,
    _page_fields, _parse_entities_plan, _parse_json, _read_concept_briefs, _read_entity_briefs,
    _require_nonempty_content, _sanitize_concept_name, _write_concept, _write_entity, _write_summary
)
# fmt: on
from openkb.lint import list_existing_wiki_targets, strip_ghost_wikilinks

logger = logging.getLogger(__name__)


async def _compile_concepts(
    wiki_dir: Path,
    kb_dir: Path,
    model: str,
    system_msg: dict,
    doc_msg: dict,
    summary: str,
    doc_name: str,
    max_concurrency: int,
    doc_brief: str = "",
    doc_type: str = "short",
    rewrite_summary: bool = False,
    entity_types: list[str] | None = None,
    bundle=None,
) -> bool:
    """Shared Steps 2-4: concepts plan → generate/update → index.

    Uses ``_CONCEPTS_PLAN_USER`` to get a plan with create/update/related
    actions, then executes each action type accordingly. Concept bodies are
    generated in memory, scrubbed of unresolved wikilinks, and only then
    written to disk. When ``rewrite_summary=True`` (short-doc path), the
    summary is rewritten by the LLM after concepts are finalized so its
    wikilinks reflect the actual concept pages on disk.

    Returns ``True`` when every planned concept and entity was written
    (after the deferred retry sweep), ``False`` if any are still missing —
    the caller uses this to decide whether the source document can be
    considered fully compiled.
    """
    source_file = f"summaries/{doc_name}.md"

    # Effective entity types for this compile (config-driven; defaults to the
    # canonical enum when unset, keeping behavior byte-identical to today).
    if entity_types is None:
        entity_types = list(_ENTITY_TYPE_LIST)
    types_str = ", ".join(entity_types)
    valid_types = frozenset(entity_types)

    # --- Step 2: Get concepts plan (A cached) ---
    concept_briefs = _read_concept_briefs(wiki_dir)
    entity_briefs = _read_entity_briefs(wiki_dir)

    # Second cache breakpoint: end of the assistant summary message. Covers
    # (system + doc + summary) for the plan call and every concept call.
    summary_msg = {"role": "assistant", "content": _cached_text(summary)}

    def _write_v1_summary_stripped() -> None:
        """Fallback writer for the v1 summary on early-return paths.

        Strips against the set of wikilink targets currently on disk before
        writing, so the v1 summary's LLM-hallucinated links don't slip past
        the ghost-link defense when plan parsing fails or the plan is empty.
        ``plan.create`` slugs are unknown at this point, so the whitelist
        is just what physically exists.
        """
        fallback_targets = list_existing_wiki_targets(wiki_dir)
        fallback_targets.add(f"summaries/{doc_name}")
        cleaned, ghosts = strip_ghost_wikilinks(summary, fallback_targets)
        if ghosts:
            logger.info(
                "stripped %d ghost wikilink(s) from fallback v1 summary %s: %s",
                len(ghosts),
                doc_name,
                ghosts[:5],
            )
        _write_summary(wiki_dir, doc_name, cleaned, description=doc_brief)

    concepts_plan_user_msg = {
        "role": "user",
        "content": _CONCEPTS_PLAN_USER.format(
            concept_briefs=concept_briefs,
            entity_briefs=entity_briefs,
        ).replace("__ENTITY_TYPES__", types_str),
    }
    try:
        plan_raw = _llm_call(
            model,
            [system_msg, doc_msg, summary_msg, concepts_plan_user_msg],
            "concepts-plan",
            response_format=_JSON_RESPONSE_FORMAT,
            bundle=bundle,
        )
    except _NON_RETRYABLE_LLM_ERRORS as exc:
        # The existing concept/entity index grows with the KB (see
        # _read_concept_briefs/_read_entity_briefs) and is added on top of the
        # already-cached document — a doc that was fine for the summary call
        # can still blow the window here once the index gets large enough.
        # Retry once without the full document: the plan prompt already asks
        # the model to work "based on the summary above" (see
        # _CONCEPTS_PLAN_USER), so dropping doc_msg usually shrinks the
        # prompt back under the window without losing the plan's intent.
        logger.warning(
            "concepts plan exceeded context window for %s: %s; retrying with summary as source",
            doc_name,
            exc,
        )
        sys.stdout.write(
            f"    [WARN] concepts plan exceeded context window for {doc_name} — "
            "retrying with the summary as source instead of the full document.\n"
        )
        sys.stdout.flush()
        try:
            plan_raw = _llm_call(
                model,
                [system_msg, summary_msg, concepts_plan_user_msg],
                "concepts-plan",
                response_format=_JSON_RESPONSE_FORMAT,
                bundle=bundle,
            )
        except _NON_RETRYABLE_LLM_ERRORS as retry_exc:
            # Still too large even with just the summary (e.g. the existing
            # concept/entity index alone is huge) — the summary itself
            # already exists (unlike the doc-too-large case above), so it's
            # kept — same fallback as an unparseable/empty plan, just
            # skipping concept/entity generation for this doc.
            logger.warning("Skipping concept/entity extraction for %s: %s", doc_name, retry_exc)
            if rewrite_summary:
                _write_v1_summary_stripped()
            _update_index(wiki_dir, doc_name, [], doc_brief=doc_brief, doc_type=doc_type)
            return

    try:
        parsed = _parse_json(plan_raw)
    except (json.JSONDecodeError, ValueError) as exc:
        preview = plan_raw[:500] + ("..." if len(plan_raw) > 500 else "")
        logger.warning(
            "Failed to parse concepts plan: %s. Raw output (first 500 chars): %r",
            exc,
            preview,
        )
        logger.debug("Concepts plan raw output (full, %d chars): %s", len(plan_raw), plan_raw)
        sys.stdout.write(
            f"    [WARN] concepts plan unparseable for {doc_name} — "
            f"no concept pages generated. See log (stderr) for details.\n"
        )
        sys.stdout.flush()
        if rewrite_summary:
            _write_v1_summary_stripped()
        _update_index(wiki_dir, doc_name, [], doc_brief=doc_brief, doc_type=doc_type)
        # Unparseable plan output means nothing was even attempted — treat as
        # incomplete (not a "nothing to do" success) so the caller retries.
        return False

    # Fallback: if LLM returns a flat list, treat all items as "create".
    # The new plan contract nests concepts under a "concepts" key alongside
    # an "entities" key; the legacy flat shape (create/update/related at top
    # level) is still honored by falling back to ``parsed`` itself.
    if not isinstance(parsed, (list, dict)):
        # A JSON scalar (int/str/None/bool) is valid JSON but not a usable
        # plan. ``_parse_json`` normally rejects scalars, but guard here too
        # so ``parsed.get(...)`` can never raise AttributeError and abort the
        # compile — treat it as an empty/unparseable plan.
        logger.warning(
            "Concepts plan parsed to a %s scalar, not an object/array — "
            "treating as empty plan for %s.",
            type(parsed).__name__,
            doc_name,
        )
        if rewrite_summary:
            _write_v1_summary_stripped()
        _update_index(wiki_dir, doc_name, [], doc_brief=doc_brief, doc_type=doc_type)
        # Same as above: a scalar plan is a malformed-response case, not a
        # deliberate "no concepts here" plan — treat as incomplete.
        return False

    if isinstance(parsed, list):
        plan = {"create": _filter_concept_items(parsed, "list"), "update": [], "related": []}
        entities_plan = {"create": [], "update": [], "related": []}
    else:
        concepts_group = (
            parsed.get("concepts") if isinstance(parsed.get("concepts"), dict) else parsed
        )
        plan = {
            "create": _filter_concept_items(concepts_group.get("create", []), "create"),
            "update": _filter_concept_items(concepts_group.get("update", []), "update"),
            "related": _filter_related_slugs(concepts_group.get("related", [])),
        }
        entities_plan = _parse_entities_plan(parsed, valid_types)

    create_items = plan["create"]
    update_items = plan["update"]
    related_items = plan["related"]
    entity_create = entities_plan["create"]
    entity_update = entities_plan["update"]
    entity_related = entities_plan["related"]

    # "related" must reference pages that ALREADY exist on disk (the plan
    # prompt asks for existing slugs). The LLM sometimes lists non-existent
    # slugs here; keeping them would whitelist [[concepts/...]] /
    # [[entities/...]] links as valid AND back-link them into the summary, yet
    # no page is ever created (related items are linked, never generated) —
    # producing a flood of dangling wikilinks. Drop the non-existent ones so
    # body references to them are stripped as ghosts instead.
    related_items = [
        s
        for s in related_items
        if (wiki_dir / "concepts" / f"{_sanitize_concept_name(s)}.md").exists()
    ]
    entity_related = [
        s
        for s in entity_related
        if (wiki_dir / "entities" / f"{_sanitize_concept_name(s)}.md").exists()
    ]

    # Distinguish "filters dropped everything" from "LLM emitted an empty plan".
    # Count entity items too, so a plan that emitted only entities — all of
    # which were dropped as malformed — still surfaces the warning.
    def _raw_group_count(group: object) -> int:
        if not isinstance(group, dict):
            return 0
        return sum(
            len(group.get(k, [])) if isinstance(group.get(k), list) else 0
            for k in ("create", "update", "related")
        )

    if isinstance(parsed, list):
        original_total = len(parsed)
    else:
        original_total = _raw_group_count(concepts_group) + _raw_group_count(parsed.get("entities"))
    post_filter_total = (
        len(create_items)
        + len(update_items)
        + len(related_items)
        + len(entity_create)
        + len(entity_update)
        + len(entity_related)
    )
    if original_total > 0 and post_filter_total == 0:
        sys.stdout.write(
            f"    [WARN] plan for {doc_name} had {original_total} "
            f"item(s), all dropped as malformed — see log (stderr).\n"
        )
        sys.stdout.flush()

    if (
        not create_items
        and not update_items
        and not related_items
        and not entity_create
        and not entity_update
        and not entity_related
    ):
        if rewrite_summary:
            _write_v1_summary_stripped()
        _update_index(wiki_dir, doc_name, [], doc_brief=doc_brief, doc_type=doc_type)
        # A genuinely empty plan (original_total == 0) is a complete, valid
        # outcome — nothing was planned, so nothing is missing. But if items
        # were planned and all got dropped as malformed (original_total > 0,
        # already warned above), that's real content loss — report incomplete
        # so the caller retries instead of silently accepting it.
        return original_total == 0

    # Build the whitelist of valid wikilink targets the LLM may emit. It
    # combines what already exists on disk with what *this* round will
    # produce (plan.create + plan.update + plan.related), plus the
    # summary about to be written for this document.
    planned_slugs = {_sanitize_concept_name(c["name"]) for c in create_items + update_items} | {
        _sanitize_concept_name(s) for s in related_items
    }
    entity_planned = {_sanitize_concept_name(e["name"]) for e in entity_create + entity_update} | {
        _sanitize_concept_name(s) for s in entity_related
    }
    known_targets: set[str] = (
        list_existing_wiki_targets(wiki_dir)
        | {f"concepts/{s}" for s in planned_slugs}
        | {f"entities/{s}" for s in entity_planned}
        | {f"summaries/{doc_name}"}
    )
    known_targets_str = _format_known_targets(known_targets)

    # Third cache breakpoint: the whitelist of valid wikilink targets. By
    # carrying this list in its own cached user message — placed between
    # summary_msg (BP2) and each per-concept user turn — every concept
    # generation call and the summary-rewrite call reuses the whitelist
    # tokens from cache instead of re-billing them on every request. This
    # matters as the KB grows (the list can reach 5-10k tokens for a
    # 500-concept wiki). Plan call deliberately omits this message — at
    # plan time the whitelist isn't known yet, and plan uses concept_briefs
    # via _CONCEPTS_PLAN_USER instead.
    known_targets_msg = {
        "role": "user",
        "content": _cached_text(
            _KNOWN_TARGETS_USER.format(
                known_targets=known_targets_str,
            )
        ),
    }

    # --- Step 3: Generate/update concept pages concurrently (A cached) ---
    semaphore = asyncio.Semaphore(max_concurrency)

    async def _gen_create(concept: dict) -> tuple[str, str, bool, str]:
        name = concept["name"]
        title = concept.get("title", name)
        async with semaphore:
            raw = await _llm_call_page_async(
                model,
                [
                    system_msg,
                    doc_msg,  # cached (BP1)
                    summary_msg,  # cached (BP2)
                    known_targets_msg,  # cached (BP3) — whitelist
                    {
                        "role": "user",
                        "content": _CONCEPT_PAGE_USER.format(
                            title=title,
                            doc_name=doc_name,
                            update_instruction="",
                        ),
                    },
                ],
                f"concept: {name}",
                response_format=_JSON_RESPONSE_FORMAT,
                bundle=bundle,
            )
        brief, content, _ = _page_fields(raw)
        _require_nonempty_content(content, name)
        return name, content, False, brief

    async def _gen_update(concept: dict) -> tuple[str, str, bool, str]:
        name = concept["name"]
        title = concept.get("title", name)
        concept_path = wiki_dir / "concepts" / f"{_sanitize_concept_name(name)}.md"
        if concept_path.exists():
            raw_text = concept_path.read_text(encoding="utf-8")
            ex_parts = frontmatter.split(raw_text)
            existing_content = ex_parts[1].strip() if ex_parts is not None else raw_text
        else:
            existing_content = "(page not found — create from scratch)"
        async with semaphore:
            raw = await _llm_call_page_async(
                model,
                [
                    system_msg,
                    doc_msg,  # cached (BP1)
                    summary_msg,  # cached (BP2)
                    known_targets_msg,  # cached (BP3) — whitelist
                    {
                        "role": "user",
                        "content": _CONCEPT_UPDATE_USER.format(
                            title=title,
                            doc_name=doc_name,
                            existing_content=existing_content,
                        ),
                    },
                ],
                f"update: {name}",
                response_format=_JSON_RESPONSE_FORMAT,
                bundle=bundle,
            )
        brief, content, _ = _page_fields(raw)
        _require_nonempty_content(content, name)
        return name, content, True, brief

    async def _gen_entity_create(ent: dict) -> tuple[str, str, str, str]:
        name = ent["name"]
        title = ent.get("title", name)
        etype = ent.get("type", "other")
        async with semaphore:
            raw = await _llm_call_page_async(
                model,
                [
                    system_msg,
                    doc_msg,  # cached (BP1)
                    summary_msg,  # cached (BP2)
                    known_targets_msg,  # cached (BP3) — whitelist
                    {
                        "role": "user",
                        "content": _ENTITY_PAGE_USER.format(
                            title=title,
                            type=etype,
                            doc_name=doc_name,
                        ).replace("__ENTITY_TYPES__", types_str),
                    },
                ],
                f"entity: {name}",
                response_format=_JSON_RESPONSE_FORMAT,
                bundle=bundle,
            )
        brief, content, obj = _page_fields(raw)
        etype_out = obj.get("type") if obj and obj.get("type") in valid_types else etype
        _require_nonempty_content(content, name)
        return name, content, brief, etype_out

    async def _gen_entity_update(ent: dict) -> tuple[str, str, str, str]:
        name = ent["name"]
        title = ent.get("title", name)
        etype = ent.get("type", "other")
        epath = wiki_dir / "entities" / f"{_sanitize_concept_name(name)}.md"
        if epath.exists():
            raw_text = epath.read_text(encoding="utf-8")
            ex_parts = frontmatter.split(raw_text)
            existing_content = ex_parts[1].strip() if ex_parts is not None else raw_text
        else:
            existing_content = "(page not found — create from scratch)"
        async with semaphore:
            raw = await _llm_call_page_async(
                model,
                [
                    system_msg,
                    doc_msg,  # cached (BP1)
                    summary_msg,  # cached (BP2)
                    known_targets_msg,  # cached (BP3) — whitelist
                    {
                        "role": "user",
                        "content": _ENTITY_UPDATE_USER.format(
                            title=title,
                            type=etype,
                            doc_name=doc_name,
                            existing_content=existing_content,
                        ).replace("__ENTITY_TYPES__", types_str),
                    },
                ],
                f"entity-update: {name}",
                response_format=_JSON_RESPONSE_FORMAT,
                bundle=bundle,
            )
        brief, content, obj = _page_fields(raw)
        etype_out = obj.get("type") if obj and obj.get("type") in valid_types else etype
        _require_nonempty_content(content, name)
        return name, content, brief, etype_out

    # Kept alongside the coroutine lists below (in the same create-then-update
    # order) so a failed item can be identified and retried by calling the
    # same generator function again with its original plan dict — see the
    # deferred retry sweep after the first gather.
    concept_task_items: list[tuple[str, dict]] = [("create", c) for c in create_items] + [
        ("update", c) for c in update_items
    ]
    entity_task_items: list[tuple[str, dict]] = [("create", e) for e in entity_create] + [
        ("update", e) for e in entity_update
    ]

    def _run_concept(kind: str, item: dict):
        return _gen_create(item) if kind == "create" else _gen_update(item)

    def _run_entity(kind: str, item: dict):
        return _gen_entity_create(item) if kind == "create" else _gen_entity_update(item)

    tasks = [_run_concept(kind, item) for kind, item in concept_task_items]

    # --- Step 3 (entities): build the entity task list up front so it can be
    # gathered concurrently with the concept tasks below. Entity coroutines
    # return 4-arity tuples (name, content, brief, type), so their results are
    # processed in their own loop rather than mixed with the concept tuples.
    entity_tasks = [_run_entity(kind, item) for kind, item in entity_task_items]

    concept_names: list[str] = []
    concept_briefs_map: dict[str, str] = {}
    pending_writes: list[tuple[str, str, bool, str]] = []
    entity_names: list[str] = []
    entity_meta: dict[str, tuple[str, str]] = {}
    entity_pending: list[tuple[str, str, str, str]] = []

    # Concepts and entities are independent and share the cached prompt
    # context + the same concurrency ``semaphore``, so overlap them in one
    # outer gather instead of running entities only after concepts finish.
    total = len(tasks)
    etotal = len(entity_tasks)
    if tasks:
        sys.stdout.write(f"    Generating {total} concept(s) (concurrency={max_concurrency})...\n")
        sys.stdout.flush()
    if entity_tasks:
        sys.stdout.write(
            f"    Generating {etotal} entity(ies) (concurrency={max_concurrency})...\n"
        )
        sys.stdout.flush()

    results: list[Any] = []
    entity_results: list[Any] = []
    if tasks or entity_tasks:
        results, entity_results = await asyncio.gather(
            asyncio.gather(*tasks, return_exceptions=True),
            asyncio.gather(*entity_tasks, return_exceptions=True),
        )

    # --- Deferred retry sweep -------------------------------------------------
    # LiteLLM's own ``num_retries`` already retries a failing call, but those
    # retries fire back-to-back against the very same transient provider hiccup
    # (e.g. an Anthropic gateway timeout). Once every item in the batch has had
    # its first attempt, retry only the ones that failed: by now real wall-clock
    # time has passed (the rest of the batch ran in the meantime), giving a
    # transient failure a real chance to have cleared, while Anthropic's prompt
    # cache (~5 min TTL) is still warm from the sibling calls — so the retry is
    # nearly as cheap as the original attempt. Bounded to a single extra sweep
    # (not unbounded retries).
    failed_concepts = [
        (kind, item)
        for (kind, item), r in zip(concept_task_items, results)
        if isinstance(r, Exception)
    ]
    failed_entities = [
        (kind, item)
        for (kind, item), r in zip(entity_task_items, entity_results)
        if isinstance(r, Exception)
    ]
    if failed_concepts or failed_entities:
        sys.stdout.write(
            f"    Retrying {len(failed_concepts)} concept(s) and {len(failed_entities)} "
            "entity(ies) that failed on the first attempt...\n"
        )
        sys.stdout.flush()
        retry_results, retry_entity_results = await asyncio.gather(
            asyncio.gather(
                *(_run_concept(kind, item) for kind, item in failed_concepts),
                return_exceptions=True,
            ),
            asyncio.gather(
                *(_run_entity(kind, item) for kind, item in failed_entities),
                return_exceptions=True,
            ),
        )
        # Splice the retry outcomes back into the original result lists (in
        # the same relative order the failures were collected in), so the
        # processing below sees a single, already-reconciled result set and
        # doesn't need to know a retry sweep happened.
        retry_iter = iter(retry_results)
        results = [next(retry_iter) if isinstance(r, Exception) else r for r in results]
        retry_entity_iter = iter(retry_entity_results)
        entity_results = [
            next(retry_entity_iter) if isinstance(r, Exception) else r for r in entity_results
        ]

    if tasks:
        failure_types: list[str] = []
        for r in results:
            if isinstance(r, Exception):
                logger.warning("Concept generation failed: %s", r)
                failure_types.append(type(r).__name__)
                continue
            name, page_content, is_update, brief = r
            pending_writes.append((name, page_content, is_update, brief))
            safe_name = _sanitize_concept_name(name)
            concept_names.append(safe_name)
            if brief:
                concept_briefs_map[safe_name] = brief

        # Include exception type names inline so the stdout line is
        # self-contained — per-failure WARNINGs go to stderr.
        written = len(pending_writes)
        if written < total:
            reason = ", ".join(sorted(set(failure_types))) if failure_types else "see log (stderr)"
            sys.stdout.write(
                f"    [WARN] {total} concept(s) planned but only {written} written "
                f"for {doc_name} ({reason}).\n"
            )
            sys.stdout.flush()

    if entity_tasks:
        entity_failure_types: list[str] = []
        for r in entity_results:
            if isinstance(r, Exception):
                logger.warning("Entity generation failed: %s", r)
                entity_failure_types.append(type(r).__name__)
                continue
            name, page_content, brief, etype = r
            entity_pending.append((name, page_content, brief, etype))

        ewritten = len(entity_pending)
        if ewritten < etotal:
            reason = (
                ", ".join(sorted(set(entity_failure_types)))
                if entity_failure_types
                else "see log (stderr)"
            )
            sys.stdout.write(
                f"    [WARN] {etotal} entity(ies) planned but only {ewritten} written "
                f"for {doc_name} ({reason}).\n"
            )
            sys.stdout.flush()

    # Strip ghost wikilinks from entity bodies and write each page.
    for name, page_content, brief, etype in entity_pending:
        cleaned, ghosts = strip_ghost_wikilinks(page_content, known_targets)
        if ghosts:
            logger.info(
                "stripped %d ghost wikilink(s) from entity %s: %s",
                len(ghosts),
                name,
                ghosts[:5],
            )
        safe = _sanitize_concept_name(name)
        is_update = (wiki_dir / "entities" / f"{safe}.md").exists()
        _write_entity(wiki_dir, name, cleaned, source_file, is_update, brief=brief, type_=etype)
        entity_names.append(safe)
        entity_meta[safe] = (etype, brief)

    # Strip unresolved wikilinks from concept bodies before writing. The
    # whitelist includes existing files + this round's planned slugs +
    # the summary for this document.
    for i, (name, page_content, is_update, brief) in enumerate(pending_writes):
        cleaned, ghosts = strip_ghost_wikilinks(page_content, known_targets)
        if ghosts:
            logger.info(
                "stripped %d ghost wikilink(s) from concept %s: %s",
                len(ghosts),
                name,
                ghosts[:5],
            )
        pending_writes[i] = (name, cleaned, is_update, brief)

    # --- Optional Step 3a: LLM rewrite the summary with full whitelist ---
    # Only for the short-doc path. The long-doc path leaves the indexer-
    # written summary untouched.
    #
    # The rewrite call is best-effort: on any failure (API error, empty
    # response, exception) we fall back to the v1 summary stripped against
    # the full whitelist, so the summary is always written and never wiped.
    if rewrite_summary:
        candidate: str | None = None
        summary_rewrite_user_msg = {"role": "user", "content": _SUMMARY_REWRITE_USER}
        try:
            # No max_tokens cap — matches the v1 summary call. The rewrite
            # prompt asks the model to keep length within ±20% of the v1.
            try:
                rewrite_raw = _llm_call(
                    model,
                    [
                        system_msg,
                        doc_msg,  # cached (BP1)
                        summary_msg,  # cached (BP2) — contains the v1 summary text
                        known_targets_msg,  # cached (BP3) — whitelist
                        summary_rewrite_user_msg,
                    ],
                    "summary-rewrite",
                    bundle=bundle,
                )
            except _NON_RETRYABLE_LLM_ERRORS as exc:
                # known_targets_msg grows with the KB just like the
                # concepts-plan index (#226) — a doc whose earlier calls fit
                # can still blow the window here once the whitelist gets
                # large enough. Retry once without the full document: the
                # rewrite prompt only asks the model to reconcile the
                # already-generated summary (summary_msg) against the
                # whitelist, not the original document.
                logger.warning(
                    "summary-rewrite exceeded context window for %s: %s; "
                    "retrying with summary as source",
                    doc_name,
                    exc,
                )
                sys.stdout.write(
                    f"    [WARN] summary-rewrite exceeded context window for {doc_name} — "
                    "retrying with the summary as source instead of the full document.\n"
                )
                sys.stdout.flush()
                rewrite_raw = _llm_call(
                    model,
                    [system_msg, summary_msg, known_targets_msg, summary_rewrite_user_msg],
                    "summary-rewrite",
                    bundle=bundle,
                )
            candidate = rewrite_raw.strip()
            # Strip frontmatter if the model added one anyway.
            cand_parts = frontmatter.split(candidate)
            if cand_parts is not None:
                candidate = cand_parts[1].lstrip("\n")
            # Safety net: strip any wikilink the rewrite emitted that is
            # not in the whitelist.
            candidate, summary_ghosts = strip_ghost_wikilinks(candidate, known_targets)
            if summary_ghosts:
                logger.info(
                    "stripped %d ghost wikilink(s) from summary %s: %s",
                    len(summary_ghosts),
                    doc_name,
                    summary_ghosts[:5],
                )
        except Exception as exc:
            logger.warning(
                "summary-rewrite failed for %s: %s. Falling back to v1.",
                doc_name,
                exc,
            )
            candidate = None

        if candidate:
            final_summary = candidate
        else:
            # Rewrite produced no content (empty response or exception).
            # Strip the v1 summary against the same whitelist so the
            # fallback doesn't reintroduce ghost links.
            if candidate is not None:
                logger.warning(
                    "summary-rewrite returned empty for %s; using v1 fallback.",
                    doc_name,
                )
            final_summary, fallback_ghosts = strip_ghost_wikilinks(
                summary,
                known_targets,
            )
            if fallback_ghosts:
                logger.info(
                    "stripped %d ghost wikilink(s) from v1 fallback summary %s: %s",
                    len(fallback_ghosts),
                    doc_name,
                    fallback_ghosts[:5],
                )
        _write_summary(wiki_dir, doc_name, final_summary, description=doc_brief)

    # --- Write concept pages to disk ---
    for name, page_content, is_update, brief in pending_writes:
        _write_concept(
            wiki_dir,
            name,
            page_content,
            source_file,
            is_update,
            brief=brief,
        )

    # --- Step 3b: Process related items (code only, no LLM) ---
    sanitized_related = [_sanitize_concept_name(s) for s in related_items]
    for slug in sanitized_related:
        _add_related_link(wiki_dir, slug, doc_name, source_file)

    # --- Step 3c: Backlink — summary ↔ concepts (code only) ---
    all_concept_slugs = concept_names + sanitized_related
    if all_concept_slugs:
        _backlink_summary(wiki_dir, doc_name, all_concept_slugs)
        _backlink_concepts(wiki_dir, doc_name, all_concept_slugs)

    # --- Step 3d: Process entity related items + backlinks (code only) ---
    # Reuse _add_related_link (page_dir="entities") so related-entity
    # cross-refs are written in the same "See also:" form the concept path
    # uses — and torn down symmetrically by _remove_doc_from_pages.
    entity_related_slugs = [
        slug
        for slug in (_sanitize_concept_name(s) for s in entity_related)
        if _add_related_link(wiki_dir, slug, doc_name, source_file, page_dir="entities")
    ]

    entity_backlink_slugs = entity_names + entity_related_slugs
    if entity_backlink_slugs:
        _backlink_summary_entities(wiki_dir, doc_name, entity_backlink_slugs)
        _backlink_entities(wiki_dir, doc_name, entity_backlink_slugs)

    # --- Step 4: Update index (code only) ---
    _update_index(
        wiki_dir,
        doc_name,
        concept_names,
        doc_brief=doc_brief,
        concept_briefs=concept_briefs_map,
        doc_type=doc_type,
        entity_names=entity_names,
        entity_meta=entity_meta,
    )

    # True only if every planned concept and entity survived the retry sweep
    # above. Callers (compile_short_doc/compile_long_doc → add_single_file)
    # use this to avoid registering the source hash / deleting the raw file
    # when some planned updates are still missing, so the next `openkb add`
    # of the same file retries them instead of silently losing them.
    return len(pending_writes) >= total and len(entity_pending) >= etotal
