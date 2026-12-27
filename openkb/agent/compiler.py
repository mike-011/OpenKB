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
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import sys
import threading
import time
import unicodedata
from pathlib import Path
from typing import Any, NamedTuple

import litellm

from openkb import frontmatter
from openkb.agent import retry_policy
from openkb.agent.answer_form import read_answer
from openkb.agent.llm_clients import close_clients_of_this_loop
from openkb.agent.ollama_adapter import is_ollama_backend
from openkb.agent.page_names import (
    MAX_NAME_BYTES,
    fold,
    keep_old_pages,
    refuse_shared_files,
    with_digest,
)
from openkb.config import (
    DEFAULT_ENTITY_TYPES,
    get_extra_headers,
    get_timeout,
    resolve_entity_types,
)
from openkb.context_length import (
    ensure_fits,
    refuse_long_document,
    resolve_context_length,
)
from openkb.entity_types import clean_entity_type, entity_type_title
from openkb.lint import list_existing_wiki_targets, strip_ghost_wikilinks
from openkb.locks import atomic_write_text
from openkb.log_redaction import redact_mapping
from openkb.schema import INDEX_SEED, get_agents_md

logger = logging.getLogger(__name__)


class CompileOutcome(NamedTuple):
    """Result of one compile pass over a document (#224).

    ``complete`` is ``True`` iff every planned concept/entity update was
    written (after the deferred retry sweep). When it is ``False``, the
    sanitized slugs of the updates that never generated are listed in
    ``missing_concepts`` / ``missing_entities`` — both may be empty when the
    failure happened before the plan was known (e.g. an unparseable plan),
    i.e. "missing but unnamed".

    The registry records this on the document's entry (``status: "partial"``
    plus the two slug lists), which is what makes ``list``/``remove``/
    ``recompile`` and a targeted retry work on partial documents.

    Truthiness mirrors ``complete`` so ``if compile_ok:`` call sites keep
    their pre-#224 meaning. Legacy returns (``None`` = nothing planned,
    bare ``bool`` from old test doubles) are coerced by
    ``openkb.cli._normalize_compile_outcome``.
    """

    complete: bool
    missing_concepts: list[str]
    missing_entities: list[str]

    def __bool__(self) -> bool:
        return self.complete


# ---------------------------------------------------------------------------
# Prompt templates
# ---------------------------------------------------------------------------

# DeepSeek/Qwen require the prompt itself to mention "json" when this kwarg
# is set; the templates below already do.
_JSON_RESPONSE_FORMAT = {"type": "json_object"}

_SYSTEM_TEMPLATE = """\
You are OpenKB's wiki compilation agent for a personal knowledge base.

{schema_md}

Write all content in {language} language.
Use [[wikilinks]] to connect related pages (e.g. [[concepts/attention]]).
"""

_SUMMARY_USER = """\
New document: {doc_name}

Full text:
{content}

Write a summary page for this document in Markdown.

Return a JSON object with two keys:
- "description": A single sentence (under 100 chars) describing the document's main contribution
- "content": The full summary in Markdown. Include key concepts, findings, ideas, \
and [[wikilinks]] to concepts that could become cross-document concept pages

Return ONLY valid JSON, no fences.
"""


# Default entity-type enum lives in the config layer (so config validation is
# centralized there and reusable by any command). ``_ENTITY_TYPE_LIST`` /
# ``_ENTITY_TYPES`` are the default name + validation set used when no
# config-driven set is threaded through; the EFFECTIVE set is resolved per-KB
# via ``resolve_entity_types(config)`` and substituted into the plan +
# entity-page prompts at call time inside ``_compile_concepts`` via the
# ``__ENTITY_TYPES__`` token.
_ENTITY_TYPE_LIST = DEFAULT_ENTITY_TYPES
_ENTITY_TYPES = frozenset(_ENTITY_TYPE_LIST)


_CONCEPTS_PLAN_USER = """\
Based on the summary above, decide how to update the wiki's CONCEPT pages and
ENTITY pages.

A CONCEPT is an abstract, recurring idea/pattern/mechanism (e.g. "agentic
systems"). An ENTITY is a specific named thing — a person, organization,
place, product, named work, or event (e.g. "Anthropic"). Each name goes in
exactly ONE group. A topic may have both (entity "NVIDIA" and concept
"ai-infrastructure-demand"); they cross-link, they do not merge.

Existing concept pages:
{concept_briefs}

Existing entity pages (with source counts = how many docs already cite them):
{entity_briefs}

Return a JSON object with two top-level keys, "concepts" and "entities".

"concepts" is an object with:
1. "create" — new concepts. Array of {{"name": "concept-slug", "title": "Title"}}
2. "update" — existing concepts with significant new info. Same shape.
3. "related" — existing concept slugs to cross-link only. Array of strings.

"entities" is an object with the same three keys, but create/update objects
add a "type" field, one of: __ENTITY_TYPES__. Example:
   {{"name": "anthropic", "title": "Anthropic", "type": "organization"}}

Rules:
- For the first few documents, create 2-3 foundational concepts at most.
- Create an ENTITY page only when the entity is (a) central to this document
  or (b) likely to recur across sources. Do NOT page proper nouns mentioned
  only in passing. Roughly 5-15 entities per document is typical; fewer for
  sparse documents.
- Prefer "update" over "create" for any concept or entity already listed above.
- Do NOT create a concept/entity that overlaps an existing one — use "update".
- Do NOT create concepts that are just the document topic itself.
- "related" is lightweight cross-linking only, no content rewrite.

Return ONLY valid JSON, no fences, no explanation.
"""

_KNOWN_TARGETS_USER = """\
The wiki currently contains these pages, and they are the COMPLETE list of \
valid [[wikilink]] targets you may use in the responses that follow:

{known_targets}

Rules for [[wikilinks]] in all subsequent responses:
- For [[concepts/X]]: X must appear in the whitelist above.
- For [[summaries/Y]]: Y must appear in the whitelist above.
- For [[entities/Z]]: Z must appear in the whitelist above.
- Do NOT invent new wikilink targets. If you want to mention a concept \
or entity that is not in the whitelist, write it as plain text without brackets.
"""

_CONCEPT_PAGE_USER = """\
Write the concept page for: {title}

This concept relates to the document "{doc_name}" summarized above.
{update_instruction}

Return a JSON object with two keys:
- "description": A single sentence (under 100 chars) defining this concept
- "content": The full concept page in Markdown. Include clear explanation, \
key details from the source document, and [[wikilinks]] to related concepts \
and [[summaries/{doc_name}]] — subject to the wikilink rules from the \
whitelist message above.

Return ONLY valid JSON, no fences.
"""

_CONCEPT_UPDATE_USER = """\
Update the concept page for: {title}

Current content of this page:
{existing_content}

New information from document "{doc_name}" (summarized above) should be \
integrated into this page. Rewrite the full page incorporating the new \
information naturally — do not just append. Preserve the existing structure \
and intent of the page.

For [[wikilinks]] in the rewrite, follow the whitelist rules from the \
message above: keep links whose target is in the whitelist, convert any \
existing links whose target is NOT in the whitelist to plain text, and do \
not invent new wikilink targets.

Return a JSON object with two keys:
- "description": A single sentence (under 100 chars) defining this concept (may differ from before)
- "content": The rewritten full concept page in Markdown

Return ONLY valid JSON, no fences.
"""

_ENTITY_PAGE_USER = """\
Write the entity page for: {title} (type: {type})

This entity relates to the document "{doc_name}" summarized above.

Return a JSON object with three keys:
- "description": A single sentence (under 100 chars) identifying this entity
- "type": one of __ENTITY_TYPES__
- "content": The full entity page in Markdown — what this entity is, the key
  facts about it from this document, and [[wikilinks]] to related concepts,
  other [[entities/...]], and [[summaries/{doc_name}]] — subject to the
  whitelist rules from the message above.

Return ONLY valid JSON, no fences.
"""

_ENTITY_UPDATE_USER = """\
Update the entity page for: {title} (type: {type})

Current content of this page:
{existing_content}

Integrate the new facts about this entity from document "{doc_name}"
(summarized above). Rewrite the full page — do not just append. Preserve the
existing structure and intent. Follow the whitelist rules from the message
above for all [[wikilinks]].

Return a JSON object with three keys:
- "description": A single sentence (under 100 chars) identifying this entity
- "type": one of __ENTITY_TYPES__
- "content": The rewritten full entity page in Markdown

Return ONLY valid JSON, no fences.
"""

# NOTE: the prompt templates intentionally KEEP the literal ``__ENTITY_TYPES__``
# token at import time. The effective entity-type list is resolved per-compile
# from config (see ``resolve_entity_types``) and substituted via ``str.replace``
# at call time inside ``_compile_concepts``. This lets ``entity_types:`` in
# ``.openkb/config.yaml`` override the default enum everywhere at once. The
# token is a plain string (not a ``{}`` placeholder) so it does not collide with
# the ``{{ }}`` JSON braces these templates feed to ``str.format``.

_SUMMARY_REWRITE_USER = """\
Task: Rewrite the summary you wrote above into a final version that is \
consistent with the concept pages now in the wiki (per the whitelist message \
above).

STRICT rules:
- Preserve every factual claim, finding, and detail from your draft. Do \
NOT add or remove technical content, examples, or claims.
- For [[wikilinks]], follow the whitelist message above: keep valid links, \
replace targets not in the whitelist with plain text, do not invent new \
wikilink targets.
- You MAY upgrade plain-text mentions to [[wikilinks]] when the concept \
appears in the whitelist — this is encouraged.
- Keep the headings, paragraph structure, and approximately the same length \
as the draft.

Return ONLY the rewritten Markdown content (no JSON, no fences, no frontmatter).
"""

_LONG_DOC_SUMMARY_USER = """\
This is a PageIndex summary for long document "{doc_name}" (doc_id: {doc_id}):

{content}

Based on this structured summary, write a concise overview that captures \
the key themes and findings. This will be used to generate concept pages.

Return ONLY the Markdown content (no frontmatter, no code fences).
"""


# ---------------------------------------------------------------------------
# LLM helpers
# ---------------------------------------------------------------------------

# Retry decisions, the wait between attempts and the provider-call budget are
# all defined by the one retry policy: openkb/agent/retry_policy.py (and
# docs/llm-retry-policy.md for the full pipeline budget).


def _cached_text(text: str) -> list[dict]:
    """Wrap a text payload into a content-block list with an Anthropic
    ephemeral cache_control marker.

    LiteLLM passes the marker through to Anthropic (and OpenRouter →
    Anthropic). For other providers the marker is stripped at the request
    egress (see :func:`_strip_cache_control`, applied in :func:`_llm_call`),
    because not every provider merely *ignores* it — Gemini in particular
    turns it into a 400. The list-of-blocks payload that remains is a valid
    OpenAI-compatible content shape.
    """
    return [{"type": "text", "text": text, "cache_control": {"type": "ephemeral"}}]


def _accepts_cache_control(model: str) -> bool:
    """Whether ``model`` honours Anthropic-style ``cache_control`` markers.

    The markers emitted by :func:`_cached_text` are an Anthropic feature.
    LiteLLM forwards them to Anthropic directly, and to Anthropic (Claude)
    models served via OpenRouter, Bedrock and Vertex. For other providers —
    notably Gemini — LiteLLM instead translates the marker into a
    provider-native cached-content object that conflicts with
    ``system_instruction``/``tools`` and makes *every* request fail with
    ``400 CachedContent can not be used with ...``. Detect the provider so the
    marker can be dropped before it reaches such a backend.
    """
    # Import the real symbol rather than going through the module-level
    # ``litellm`` reference: provider detection must stay correct even when a
    # caller patches ``openkb.agent.compiler.litellm`` to stub out completion.
    from litellm import get_llm_provider

    try:
        provider = get_llm_provider(model)[1]
    except Exception:
        provider = ""
    lowered = model.lower()
    if provider == "anthropic":
        return True
    if provider in ("openrouter", "bedrock", "vertex_ai") and (
        "claude" in lowered or "anthropic" in lowered
    ):
        return True
    return False


def _strip_cache_control(messages: list[dict]) -> list[dict]:
    """Return ``messages`` with every ``cache_control`` key removed.

    Only list-of-blocks contents (see :func:`_cached_text`) can carry the
    marker; plain-string contents pass through untouched. The input is not
    mutated.
    """
    cleaned: list[dict] = []
    for msg in messages:
        content = msg.get("content")
        if isinstance(content, list):
            blocks = [
                {k: v for k, v in block.items() if k != "cache_control"}
                if isinstance(block, dict)
                else block
                for block in content
            ]
            msg = {**msg, "content": blocks}
        cleaned.append(msg)
    return cleaned


def _prepare_messages(model: str, messages: list[dict]) -> list[dict]:
    """Drop cache_control markers when ``model`` would reject them."""
    if _accepts_cache_control(model):
        return messages
    return _strip_cache_control(messages)


class _Spinner:
    """Animated dots spinner that runs in a background thread."""

    def __init__(self, label: str):
        self._label = label
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        sys.stdout.write(f"    {self._label}")
        sys.stdout.flush()
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    def _run(self) -> None:
        while not self._stop.wait(timeout=1.0):
            sys.stdout.write(".")
            sys.stdout.flush()

    def stop(self, suffix: str = "") -> None:
        self._stop.set()
        if self._thread:
            self._thread.join()
        sys.stdout.write(f" {suffix}\n")
        sys.stdout.flush()


def _format_usage(elapsed: float, usage) -> str:
    """Format timing and token usage into a short summary string."""
    cached = getattr(usage, "prompt_tokens_details", None)
    cache_info = ""
    if cached and hasattr(cached, "cached_tokens") and cached.cached_tokens:
        cache_info = f", cached={cached.cached_tokens}"
    return f"{elapsed:.1f}s (in={usage.prompt_tokens}, out={usage.completion_tokens}{cache_info})"


def _fmt_messages(messages: list[dict], max_content: int = 200) -> str:
    """Format messages for debug output, truncating long content.

    Accepts both plain-string content and the list-of-blocks shape used by
    cache_control-tagged messages (joins all text blocks for preview).
    """
    parts = []
    for msg in messages:
        role = msg["role"]
        raw = msg["content"]
        if isinstance(raw, list):
            text = "".join(b.get("text", "") for b in raw if isinstance(b, dict))
        else:
            text = raw
        if len(text) > max_content:
            preview = text[:max_content] + f"... ({len(text)} chars)"
        else:
            preview = text
        parts.append(f"      [{role}] {preview}")
    return "\n".join(parts)


class TruncatedResponseError(Exception):
    """Raised when an LLM response hit the length cap and the caller asked to
    treat truncation as a failure (so a partial page is skipped, not written)."""


def _max_input_tokens(model: str) -> int | None:
    """Best-effort context-window lookup for ``model``; ``None`` if unknown.

    Used only to skip a call that's already known to be doomed before it's
    even sent — never to second-guess a model litellm/the provider doesn't
    also recognize, so an unmapped model just disables the preflight check.
    """
    try:
        max_input_tokens = litellm.get_model_info(model).get("max_input_tokens")
    except Exception:
        return None
    return int(max_input_tokens) if isinstance(max_input_tokens, int | float) else None


# Reserved headroom (completion + rough token-counting slack) subtracted from
# a model's context window before comparing it to the prompt's token count —
# a prompt that just barely fits leaves no room for the model to respond.
_CONTEXT_WINDOW_HEADROOM_TOKENS = 4096


def _merge_stream_chunks(chunks: list, messages: list[dict]):
    """Merge streamed LLM chunks back into a single, non-streaming response.

    Genuine LiteLLM stream chunks only ever carry a ``.delta`` (never a
    ``.message``), so a real multi-chunk stream is merged via LiteLLM's own
    :func:`litellm.stream_chunk_builder`. A single chunk that already looks
    like a complete, non-streaming ``ModelResponse`` (exposing ``.message``)
    is used as-is — there's nothing left to merge, and it lets test doubles
    fake a one-shot response without simulating LiteLLM's internal delta
    format.
    """
    choices = getattr(chunks[0], "choices", None) or []
    if len(chunks) == 1 and choices and hasattr(choices[0], "message"):
        return chunks[0]
    return litellm.stream_chunk_builder(chunks, messages=messages)


def _log_stream_start(step_name: str, t0: float, first_chunk_t: float) -> None:
    """Debug-log the time-to-first-chunk (TTFT) once a stream's first chunk arrives.

    Marks the start of a "chunk phase" in the log. The counterpart is
    :func:`_log_stream_end` (clean finish) or :func:`_log_stream_interrupted`
    (mid-stream failure) — together these replace a debug line per chunk
    (which used to drown out the rest of the log on a long response, e.g.
    hundreds of lines for one LLM call) with exactly one line at the start
    and exactly one more at the end/interruption.
    """
    logger.debug(
        "LLM stream started [%s]: first chunk after %.2fs",
        step_name,
        first_chunk_t - t0,
    )


def _log_stream_end(step_name: str, chunk_count: int, t0: float, last_chunk_t: float) -> None:
    """Debug-log a stream's clean completion: total chunk count and elapsed time."""
    logger.debug(
        "LLM stream finished [%s]: %d chunk(s), last chunk after %.2fs total",
        step_name,
        chunk_count,
        last_chunk_t - t0,
    )


def _log_stream_interrupted(
    step_name: str, chunk_count: int, t0: float, last_chunk_t: float
) -> None:
    """Debug-log a stream that raised mid-iteration, right before it is re-raised.

    ``chunk_count`` is how many chunks were successfully received before the
    failure (0 if the very first chunk never arrived). The exception itself
    (with traceback) is attached via ``exc_info=True`` so the failure and the
    chunk-phase summary land in a single log record.
    """
    now = time.time()
    if chunk_count == 0:
        logger.debug(
            "LLM stream [%s] interrupted unexpectedly before any chunk arrived (%.2fs total)",
            step_name,
            now - t0,
            exc_info=True,
        )
        return
    logger.debug(
        "LLM stream [%s] interrupted unexpectedly after chunk %d "
        "(last chunk after %.2fs, failure after %.2fs total)",
        step_name,
        chunk_count,
        last_chunk_t - t0,
        now - t0,
        exc_info=True,
    )


def _consume_stream(stream, step_name: str, t0: float) -> list:
    """Collect a sync LiteLLM stream into a list, debug-logging the chunk phase.

    Logs exactly one line when the first chunk arrives (time-to-first-token)
    and exactly one more line when the stream ends — either
    :func:`_log_stream_end` on a clean finish or :func:`_log_stream_interrupted`
    if it raises mid-iteration. A mid-stream exception (e.g. the gateway
    idle-timeout firing) propagates after being logged, so callers still see
    a complete failure — no partial buffer is ever returned.
    """
    if not logger.isEnabledFor(logging.DEBUG):
        return list(stream)

    chunks: list = []
    last_t = t0
    try:
        for chunk in stream:
            now = time.time()
            if not chunks:
                _log_stream_start(step_name, t0, now)
            chunks.append(chunk)
            last_t = now
    except Exception:
        _log_stream_interrupted(step_name, len(chunks), t0, last_t)
        raise
    _log_stream_end(step_name, len(chunks), t0, last_t)
    return chunks


async def _consume_stream_async(stream, step_name: str, t0: float) -> list:
    """Collect an async LiteLLM stream into a list, debug-logging the chunk phase.

    Mirrors :func:`_consume_stream`, including the start/end-or-interrupted
    logging and the no-partial-buffer invariant on failure.
    """
    if not logger.isEnabledFor(logging.DEBUG):
        return [chunk async for chunk in stream]

    chunks: list = []
    last_t = t0
    try:
        async for chunk in stream:
            now = time.time()
            if not chunks:
                _log_stream_start(step_name, t0, now)
            chunks.append(chunk)
            last_t = now
    except Exception:
        _log_stream_interrupted(step_name, len(chunks), t0, last_t)
        raise
    _log_stream_end(step_name, len(chunks), t0, last_t)
    return chunks


def _llm_call(
    model: str,
    messages: list[dict],
    step_name: str,
    raise_on_truncation: bool = False,
    *,
    bundle=None,
    **kwargs,
) -> str:
    """Single LLM call with animated progress, debug logging, and retry support.

    Uses ``stream=True``: some corporate LLM gateways enforce an idle
    timeout on buffered (non-streaming) requests, which a long-running
    completion can hit before the response is ever sent. Streaming keeps
    bytes flowing over the connection so that timeout never fires; the
    chunks are merged back into a single response via
    :func:`_merge_stream_chunks` so callers see the same shape as before.

    Transient errors (Timeout, 5xx, 429) are retried under the one retry
    policy (``openkb/agent/retry_policy.py``): at most ``MAX_LLM_ATTEMPTS``
    provider calls per LLM call, the one classifier decides, the one backoff
    separates attempts. The classifier drives this loop (#195); a failure
    while consuming the stream is a transport hiccup. Permanent errors
    (4xx, truncation, validation) are
    raised immediately.
    """
    messages = _prepare_messages(model, messages)
    extra_headers = bundle.extra_headers if bundle is not None else get_extra_headers()
    if extra_headers:
        kwargs.setdefault("extra_headers", extra_headers)
    timeout = bundle.timeout if bundle is not None else get_timeout()
    if timeout is not None:
        kwargs.setdefault("timeout", timeout)
    ensure_fits(model, messages, bundle)
    if bundle is not None:
        kwargs.setdefault("api_key", bundle.api_key)
        kwargs.setdefault("base_url", bundle.base_url)
    elif "api_base" not in kwargs and is_ollama_backend(model):
        # The ollama_chat LiteLLM provider does not read OPENAI_API_BASE, so
        # the endpoint from the one pure resolver (#222) is passed explicitly
        # -- only for Ollama models: forcing it on another provider would
        # misroute its requests (#243). An explicit ``api_base=`` still wins.
        # No bundle = a CLI process: its order, over the environment that
        # ``cli._setup_llm_key`` already merged the KB ``.env`` into (#389).
        from openkb.llm_endpoint import PROCESS_FIRST, resolve_llm_endpoint

        _api_base = resolve_llm_endpoint(model=model, precedence=PROCESS_FIRST)
        if _api_base:
            kwargs.setdefault("api_base", _api_base)

    # LiteLLM's internal retry tier is switched off under the one retry
    # policy (openkb/agent/retry_policy.py): the attempt loop below is the
    # only retry engine and the only backoff. The kwarg is LiteLLM's
    # recognized ``num_retries`` — NOT ``retries``, which LiteLLM does not
    # treat as an internal control parameter. An unrecognized kwarg falls
    # through as a provider request-body field, which strict-mode proxies
    # reject with e.g. "retries: Extra inputs are not permitted" (#233).
    kwargs.setdefault("num_retries", 0)
    if not kwargs["num_retries"]:
        # LiteLLM's sync wrapper reads ``num_retries or litellm.num_retries``:
        # a 0 falls through to the global (the ``litellm: num_retries:``
        # config key), whose retry tier needs tenacity and turns a 5xx into
        # a bare Exception. Clear it, as LiteLLM itself does on a failure.
        litellm.num_retries = None
    kwargs.setdefault("stream_options", {"include_usage": True})
    logger.debug("LLM request [%s]:\n%s", step_name, _fmt_messages(messages))
    if kwargs and logger.isEnabledFor(logging.DEBUG):
        logger.debug("LLM kwargs [%s]: %s", step_name, redact_mapping(kwargs))

    spinner = _Spinner(step_name)
    spinner.start()
    t0 = time.time()

    # One retry policy (openkb/agent/retry_policy.py): transient errors get
    # at most retry_policy.MAX_LLM_ATTEMPTS provider calls here, separated by
    # the one backoff — a resilience floor, not a tunable knob. The
    # regeneration sweep in _compile_concepts is the bounded tier above this
    # one (see docs/llm-retry-policy.md for the full provider-call budget).
    attempts = retry_policy.MAX_LLM_ATTEMPTS
    for attempt in range(attempts):
        stream_phase = False
        try:
            stream = litellm.completion(model=model, messages=messages, stream=True, **kwargs)
            # Everything below is stream transport: the request was accepted
            # and answered, so a failure here is a mid-flight hiccup (#195).
            stream_phase = True
            chunks = _consume_stream(stream, step_name, t0)
            if not chunks:
                raise retry_policy.TransientStreamError(
                    f"LLM [{step_name}] stream produced no chunks"
                )
            response = _merge_stream_chunks(chunks, messages)
            break
        except Exception as exc:
            # The classifier drives the loop (#195): permanent errors (auth,
            # bad request, truncation, unknown types) fail fast on the first
            # attempt; only transient ones — including stream-transport
            # failures — are retried. Truncation stays a hard block on
            # top of the classifier's decision.
            retryable = retry_policy.is_retryable(
                exc, stream_phase=stream_phase
            ) and not isinstance(exc, TruncatedResponseError)
            if attempt == attempts - 1 or not retryable:
                if retryable:
                    logger.warning(
                        "LLM [%s] failed with transient error after %d attempts: %s",
                        step_name,
                        attempts,
                        exc,
                        exc_info=False,  # Don't spam stack traces for known transient errors
                    )
                else:
                    logger.warning(
                        "LLM [%s] failed with permanent error (no retry): %s",
                        step_name,
                        exc,
                        exc_info=True,  # Full trace for unexpected errors
                    )
                spinner.stop("failed")
                raise
            delay = retry_policy.backoff_seconds(attempt + 1)
            logger.warning(
                "LLM [%s] attempt %d/%d failed: %s; retrying in %.1fs...",
                step_name,
                attempt + 1,
                attempts,
                exc,
                delay,
            )
            time.sleep(delay)
    content = response.choices[0].message.content or ""
    truncated = _warn_if_truncated(response, step_name, kwargs.get("max_tokens"))

    spinner.stop(_format_usage(time.time() - t0, response.usage))
    logger.debug(
        "LLM response [%s]:\n%s", step_name, content[:500] + ("..." if len(content) > 500 else "")
    )
    if raise_on_truncation and truncated:
        raise TruncatedResponseError(
            f"LLM [{step_name}] hit the length limit; skipping to avoid a truncated page"
        )
    return content.strip()


def _llm_call_whole(
    model: str, messages: list[dict], step_name: str, *, bundle=None, **kwargs
) -> str:
    """``_llm_call`` for an answer that is only usable whole (#609).

    The summary, the overview and the plan are what everything after them is
    built on; the JSON repair would turn a cut-off answer into a shorter but
    valid one. A cut-off answer gets one fresh try, then
    :class:`TruncatedResponseError` is raised.
    """
    try:
        return _llm_call(
            model, messages, step_name, raise_on_truncation=True, bundle=bundle, **kwargs
        )
    except TruncatedResponseError:
        return _llm_call(
            model, messages, step_name, raise_on_truncation=True, bundle=bundle, **kwargs
        )


async def _llm_call_async(
    model: str,
    messages: list[dict],
    step_name: str,
    raise_on_truncation: bool = False,
    *,
    bundle=None,
    **kwargs,
) -> str:
    """Async LLM call with timing output, debug logging, and retry support.

    See ``_llm_call`` for why ``stream=True`` is used.

    Transient errors are retried under the same one retry policy; permanent
    errors are raised immediately — exactly as in ``_llm_call`` (#195).
    """
    messages = _prepare_messages(model, messages)
    extra_headers = bundle.extra_headers if bundle is not None else get_extra_headers()
    if extra_headers:
        kwargs.setdefault("extra_headers", extra_headers)
    timeout = bundle.timeout if bundle is not None else get_timeout()
    if timeout is not None:
        kwargs.setdefault("timeout", timeout)
    ensure_fits(model, messages, bundle)
    if bundle is not None:
        kwargs.setdefault("api_key", bundle.api_key)
        kwargs.setdefault("base_url", bundle.base_url)
    elif "api_base" not in kwargs and is_ollama_backend(model):
        # The ollama_chat LiteLLM provider does not read OPENAI_API_BASE, so
        # the endpoint from the one pure resolver (#222) is passed explicitly
        # -- only for Ollama models: forcing it on another provider would
        # misroute its requests (#243). An explicit ``api_base=`` still wins.
        # No bundle = a CLI process: its order, over the environment that
        # ``cli._setup_llm_key`` already merged the KB ``.env`` into (#389).
        from openkb.llm_endpoint import PROCESS_FIRST, resolve_llm_endpoint

        _api_base = resolve_llm_endpoint(model=model, precedence=PROCESS_FIRST)
        if _api_base:
            kwargs.setdefault("api_base", _api_base)

    # LiteLLM's internal retry tier is switched off under the one retry
    # policy (openkb/agent/retry_policy.py): the attempt loop below is the
    # only retry engine and the only backoff. The kwarg is LiteLLM's
    # recognized ``num_retries`` — NOT ``retries``, which LiteLLM does not
    # treat as an internal control parameter. An unrecognized kwarg falls
    # through as a provider request-body field, which strict-mode proxies
    # reject with e.g. "retries: Extra inputs are not permitted" (#233).
    kwargs.setdefault("num_retries", 0)
    kwargs.setdefault("stream_options", {"include_usage": True})
    logger.debug("LLM request [%s]:\n%s", step_name, _fmt_messages(messages))
    if kwargs and logger.isEnabledFor(logging.DEBUG):
        logger.debug("LLM kwargs [%s]: %s", step_name, redact_mapping(kwargs))

    t0 = time.time()

    # One retry policy (openkb/agent/retry_policy.py): transient errors get
    # at most retry_policy.MAX_LLM_ATTEMPTS provider calls here, separated by
    # the one backoff — a resilience floor, not a tunable knob. The
    # regeneration sweep in _compile_concepts is the bounded tier above this
    # one (see docs/llm-retry-policy.md for the full provider-call budget).
    attempts = retry_policy.MAX_LLM_ATTEMPTS
    for attempt in range(attempts):
        stream_phase = False
        try:
            stream = await litellm.acompletion(
                model=model, messages=messages, stream=True, **kwargs
            )
            # Everything below is stream transport: the request was accepted
            # and answered, so a failure here is a mid-flight hiccup (#195).
            stream_phase = True
            if hasattr(stream, "__aiter__"):
                chunks = await _consume_stream_async(stream, step_name, t0)
            else:
                chunks = _consume_stream(stream, step_name, t0)
            if not chunks:
                raise retry_policy.TransientStreamError(
                    f"LLM [{step_name}] stream produced no chunks"
                )
            response = _merge_stream_chunks(chunks, messages)
            break
        except Exception as exc:
            # The classifier drives the loop (#195): permanent errors (auth,
            # bad request, truncation, unknown types) fail fast on the first
            # attempt; only transient ones — including stream-transport
            # failures — are retried. Truncation stays a hard block on
            # top of the classifier's decision.
            retryable = retry_policy.is_retryable(
                exc, stream_phase=stream_phase
            ) and not isinstance(exc, TruncatedResponseError)
            if attempt == attempts - 1 or not retryable:
                if retryable:
                    logger.warning(
                        "LLM [%s] failed with transient error after %d attempts: %s",
                        step_name,
                        attempts,
                        exc,
                        exc_info=False,
                    )
                else:
                    logger.warning(
                        "LLM [%s] failed with permanent error (no retry): %s",
                        step_name,
                        exc,
                        exc_info=True,
                    )
                raise
            delay = retry_policy.backoff_seconds(attempt + 1)
            logger.warning(
                "LLM [%s] attempt %d/%d failed: %s; retrying in %.1fs...",
                step_name,
                attempt + 1,
                attempts,
                exc,
                delay,
            )
            await asyncio.sleep(delay)
    content = response.choices[0].message.content or ""
    truncated = _warn_if_truncated(response, step_name, kwargs.get("max_tokens"))

    elapsed = time.time() - t0
    sys.stdout.write(f"    {step_name}... {_format_usage(elapsed, response.usage)}\n")
    sys.stdout.flush()
    logger.debug(
        "LLM response [%s]:\n%s", step_name, content[:500] + ("..." if len(content) > 500 else "")
    )
    if raise_on_truncation and truncated:
        raise TruncatedResponseError(
            f"LLM [{step_name}] hit the length limit; skipping to avoid a truncated page"
        )
    return content.strip()


async def _llm_call_page_async(
    model: str, messages: list[dict], step_name: str, *, bundle=None, **kwargs
) -> str:
    """``_llm_call_async`` for a step that writes a wiki page from the response.

    Hard-codes ``raise_on_truncation=True`` so a truncated response skips the
    write instead of silently persisting a partial page (#148). Use this for
    every page-generating call so the guarantee can't be forgotten at a new
    call site.
    """
    return await _llm_call_async(
        model, messages, step_name, raise_on_truncation=True, bundle=bundle, **kwargs
    )


async def _close_async_llm_clients() -> None:
    """Close LiteLLM's cached async (aiohttp) clients for the current loop.

    LiteLLM caches its async clients per event loop. ``add_single_file`` runs
    each doc in its own ``asyncio.run`` loop, so without this the clients are
    orphaned when the loop is torn down and their connections pile up in
    CLOSE-WAIT, leaking sockets/FDs across a long ingest. Call this from a
    ``finally`` inside the compile coroutines so the clients are closed in the
    same loop that created them. Best-effort: never raises, so cleanup can't
    mask a real compilation error or break ingest.
    """
    try:
        await close_clients_of_this_loop()
    except Exception:
        logger.debug("litellm async client cleanup failed", exc_info=True)


def _warn_if_truncated(response, step_name: str, max_tokens: int | None) -> bool:
    """Warn when the LLM hit the max_tokens cap; return True if it did.

    ``json_repair`` will silently salvage the truncated prefix, so without
    this the caller can't tell a short response from a cut-off one. Callers
    that write a page from the response can pass ``raise_on_truncation=True``
    to ``_llm_call``/`_llm_call_async`` to turn a truncated response into a
    skip instead of persisting partial content.
    """
    try:
        finish_reason = response.choices[0].finish_reason
    except (AttributeError, IndexError):
        return False
    if finish_reason != "length":
        return False
    cap = f" (max_tokens={max_tokens})" if max_tokens else ""
    logger.warning("LLM [%s] hit length limit%s — output may be truncated.", step_name, cap)
    sys.stdout.write(f"    [WARN] {step_name} hit length limit{cap} — output may be truncated.\n")
    sys.stdout.flush()
    return True


def _parse_json(text: str) -> list | dict:
    """Parse JSON from LLM response, handling fences, prose, and malformed JSON."""
    from json_repair import repair_json

    cleaned = text.strip()
    if cleaned.startswith("```"):
        first_nl = cleaned.find("\n")
        cleaned = cleaned[first_nl + 1 :] if first_nl != -1 else cleaned[3:]
        if cleaned.endswith("```"):
            cleaned = cleaned[:-3]
    result = json.loads(repair_json(cleaned.strip()))
    if not isinstance(result, (dict, list)):
        raise ValueError(f"Expected JSON object or array, got {type(result).__name__}")
    return result


# Answers about the task instead of a description, lower case, no final dot.
_NOT_A_DESCRIPTION = frozenset(
    {
        "n/a",
        "no change",
        "no change from previous output",
        "no changes",
        "no description",
        "none",
        "not applicable",
        "null",
        "same as before",
        "same as previous",
        "unchanged",
    }
)


def _clean_description(value: object) -> str:
    """Return a model's description as one line, or "" if it is not one."""
    if not isinstance(value, str):
        return ""
    text = " ".join(value.split())
    return "" if text.lower().strip(".!()[]") in _NOT_A_DESCRIPTION else text


def _nonempty_str(value: object) -> bool:
    return isinstance(value, str) and bool(value.strip())


# Text fields of a summary answer that are not the summary itself.
_NOT_THE_SUMMARY = frozenset({"description", "title", "name", "type", "language"})


def _summary_fields(raw: str) -> tuple[str, str]:
    """Map the answer of the summary call to ``(brief, summary)`` (#610).

    Markdown is taken as the summary, as a whole. A JSON object gives
    ``description`` and ``content``; if the text is under another key, the
    single other text value is taken, and so is an array with one text. JSON
    without one usable text raises ``ValueError``: it must not become the body
    of the summary page.
    """
    is_json, value = read_answer(raw)
    if not is_json:
        return "", raw
    obj = value if isinstance(value, dict) else {}
    if _nonempty_str(obj.get("content")):
        return _clean_description(obj.get("description")), obj["content"]
    values = (
        value if isinstance(value, list) else [obj[k] for k in obj if k not in _NOT_THE_SUMMARY]
    )
    texts = [v for v in values if _nonempty_str(v)]
    if len(texts) != 1:
        raise ValueError("the summary answer is JSON without a usable 'content' text")
    return _clean_description(obj.get("description")), texts[0]


def _page_fields(raw: str) -> tuple[str, str, dict | None]:
    """Map a page LLM response to ``(brief, content, obj)``.

    - JSON object (or a single-element ``[{...}]`` array): brief/content come
      from it and ``obj`` is the dict (entity callers read ``type`` from it).
    - Valid JSON of the wrong shape (multi/empty array): ``("", "", None)`` —
      the empty content makes ``_require_nonempty_content`` skip the page
      rather than persisting the raw JSON text as its body.
    - Not JSON at all: ``("", raw, None)`` — ``raw`` is written as a
      prose-markdown body (the legitimate fallback for models that emit
      markdown instead of JSON). See ``read_answer`` for the difference.

    Shared by all four page-generation closures and the summary rewrite so a
    new edge case is handled in one place.
    """
    is_json, value = read_answer(raw)
    if not is_json:
        return "", raw, None
    if not isinstance(value, dict):
        return "", "", None
    content = value["content"] if _nonempty_str(value.get("content")) else ""
    return _clean_description(value.get("description")), content, value


def _filter_concept_items(items: list, label: str) -> list[dict]:
    """Keep only dicts that carry a non-empty ``name``; warn about anything else."""
    if not isinstance(items, list):
        logger.warning(
            "concepts plan: %s was %s, expected list — dropping", label, type(items).__name__
        )
        return []
    valid = [
        c
        for c in items
        if isinstance(c, dict) and isinstance(c.get("name"), str) and c["name"].strip()
    ]
    if len(valid) < len(items):
        reasons: list[str] = []
        for c in items:
            if not isinstance(c, dict):
                reasons.append(type(c).__name__)
            elif not isinstance(c.get("name"), str) or not c["name"].strip():
                reasons.append("dict-missing-name")
        logger.warning(
            "concepts plan: dropped %d malformed %s item(s) (reasons: %s)",
            len(items) - len(valid),
            label,
            ", ".join(sorted(set(reasons))),
        )
    return valid


def _require_nonempty_content(content, name: str) -> None:
    """Raise if a concept body is missing or whitespace-only."""
    if not isinstance(content, str) or not content.strip():
        raise ValueError(f"LLM returned empty content for concept {name!r}")


def _filter_related_slugs(items: list) -> list[str]:
    """Keep only non-empty string slugs; warn about anything else."""
    if not isinstance(items, list):
        logger.warning(
            "concepts plan: related was %s, expected list — dropping", type(items).__name__
        )
        return []
    valid = [s for s in items if isinstance(s, str) and s.strip()]
    if len(valid) < len(items):
        bad_types = sorted(
            {type(s).__name__ for s in items if not (isinstance(s, str) and s.strip())}
        )
        logger.warning(
            "concepts plan: dropped %d malformed related item(s) (types: %s)",
            len(items) - len(valid),
            ", ".join(bad_types),
        )
    return valid


def _filter_entity_items(items: object, valid_types: frozenset | None = None) -> list[dict]:
    """Validate entity create/update objects: require name+title, coerce type.

    Each kept item is normalized to ``{"name", "title", "type"}`` where
    ``type`` falls back to ``"other"`` when missing or outside ``valid_types``
    and ``title`` falls back to ``name``. ``valid_types`` defaults to the
    module-level ``_ENTITY_TYPES`` so callers that don't thread a config-driven
    set keep today's behavior.
    """
    if valid_types is None:
        valid_types = _ENTITY_TYPES
    out: list[dict] = []
    if not isinstance(items, list):
        return out
    for it in items:
        if not isinstance(it, dict):
            continue
        name = it.get("name")
        if not isinstance(name, str) or not name.strip():
            continue
        title = it.get("title") if isinstance(it.get("title"), str) else name
        etype = it.get("type")
        # As the list was cleaned: the model may write a capital or another apostrophe.
        etype = clean_entity_type(etype) if isinstance(etype, str) else ""
        if etype not in valid_types:
            etype = "other"
        out.append({"name": name, "title": title, "type": etype})
    return out


def _parse_entities_plan(parsed: object, valid_types: frozenset | None = None) -> dict:
    """Extract the entities group from a plan dict, with graceful fallback.

    Returns ``{"create": [...], "update": [...], "related": [...]}``. A
    missing/malformed ``entities`` key yields empty lists, so older or
    partial LLM responses never raise.
    """
    empty = {"create": [], "update": [], "related": []}
    if not isinstance(parsed, dict):
        return empty
    group = parsed.get("entities")
    if not isinstance(group, dict):
        return empty
    return {
        "create": _filter_entity_items(group.get("create", []), valid_types),
        "update": _filter_entity_items(group.get("update", []), valid_types),
        "related": _filter_related_slugs(group.get("related", [])),
    }


def _valid_entity_type(obj: dict | None, valid_types: frozenset) -> str | None:
    """The ``type`` of an entity answer if it is one of ``valid_types``.

    A model may send a list or a number here; those are not hashable or not
    text and must not raise (#612).
    """
    value = obj.get("type") if obj else None
    return value if isinstance(value, str) and value in valid_types else None


def _distinct_file_names(groups: list[list[dict]]) -> None:
    """Give plan items that would share a page file distinct names (#612).

    ``A/B`` and ``A B`` both sanitize to ``A-B``; the second page would
    overwrite the first. An item whose file name is taken gets a short digest at
    its name (its title is kept); a plain repeat of the same name is dropped,
    also with other spaces, hyphens or letter case. This is the last resort: the
    usual cases (``C++``, ``C#``) get readable names in ``_sanitize_concept_name``.
    """
    taken: dict[str, str] = {}
    for group in groups:
        for item in list(group):
            name, same = item["name"], fold(item["name"])
            slug = _sanitize_concept_name(name)
            if slug in taken and taken[slug] != same:
                item.setdefault("title", name)
                slug = item["name"] = with_digest(slug, same)
                logger.warning("Plan name %r: its file name is taken, it becomes %s", name, slug)
            if slug not in taken:
                taken[slug] = same
            elif taken[slug] == same:
                # By identity: list.remove() would take the first equal dict.
                group[:] = [other for other in group if other is not item]


# ---------------------------------------------------------------------------
# File I/O helpers
# ---------------------------------------------------------------------------


def _read_wiki_context(wiki_dir: Path) -> tuple[str, list[str]]:
    """Read current index.md content and list of existing concept slugs."""
    index_path = wiki_dir / "index.md"
    index_content = index_path.read_text(encoding="utf-8") if index_path.exists() else ""

    concepts_dir = wiki_dir / "concepts"
    existing = sorted(p.stem for p in concepts_dir.glob("*.md")) if concepts_dir.exists() else []

    return index_content, existing


def _resolve_description(fm: dict) -> str:
    """Return a non-empty description string from a frontmatter dict.

    Checks ``description`` first, then the legacy ``brief`` key. Returns
    an empty string when neither key holds a non-blank string value.
    """
    for key in ("description", "brief"):
        v = fm.get(key)
        if isinstance(v, str) and v.strip():
            return v.strip()
    return ""


def _read_concept_briefs(wiki_dir: Path) -> str:
    """Read existing concept pages and return compact one-line summaries.

    For each concept, reads the ``description:`` field (falling back to legacy
    ``brief:``) from YAML frontmatter if present; otherwise falls back to
    truncating the first 150 chars of the body (newlines collapsed to spaces).
    Formats each as ``- {slug}: {description}``.

    Returns "(none yet)" if the concepts directory is missing or empty.
    """
    concepts_dir = wiki_dir / "concepts"
    if not concepts_dir.exists():
        return "(none yet)"

    md_files = sorted(concepts_dir.glob("*.md"))
    if not md_files:
        return "(none yet)"

    lines: list[str] = []
    for path in md_files:
        text = path.read_text(encoding="utf-8")
        fm_dict = frontmatter.parse(text)
        brief = _resolve_description(fm_dict)
        if not brief:
            parts = frontmatter.split(text)
            body = parts[1] if parts is not None else text
            brief = body.strip().replace("\n", " ")[:150]
        if brief:
            lines.append(f"- {path.stem}: {brief}")

    return "\n".join(lines) or "(none yet)"


def _read_entity_briefs(wiki_dir: Path) -> str:
    """Read existing entity pages as compact lines for the plan call.

    Formats each as ``- {slug} ({type}, {n} sources) — {brief}``. The source
    count is the cross-document recurrence signal the LLM uses to decide
    create-vs-update and salience. Returns "(none yet)" when empty.
    """
    entities_dir = wiki_dir / "entities"
    if not entities_dir.exists():
        return "(none yet)"

    md_files = sorted(entities_dir.glob("*.md"))
    if not md_files:
        return "(none yet)"

    lines: list[str] = []
    for path in md_files:
        text = path.read_text(encoding="utf-8")
        fm_dict = frontmatter.parse(text)
        brief = _resolve_description(fm_dict)
        etype = clean_entity_type(str(fm_dict.get("type") or "")) or "other"
        n_sources = len(fm_dict["sources"]) if isinstance(fm_dict.get("sources"), list) else 0
        if not brief:
            parts = frontmatter.split(text)
            body = parts[1] if parts is not None else text
            brief = body.strip().replace("\n", " ")[:150]
        suffix = f" — {brief}" if brief else ""
        lines.append(f"- {path.stem} ({etype}, {n_sources} sources){suffix}")

    return "\n".join(lines) or "(none yet)"


def _iter_h2_headings(lines: list[str]) -> list[tuple[int, str]]:
    """Return ``[(line_index, normalized_heading), ...]`` for every ATX H2.

    A line counts as H2 when it starts with ``"## "`` (two hashes + space).
    ``normalized_heading`` is the line with trailing whitespace stripped, so
    ``"## Documents "`` normalizes to ``"## Documents"`` — letting callers
    use exact-string comparison without tripping on stray whitespace.

    Used by ``_get_section_bounds`` so heading lookup and the next-section
    boundary share one scan and one normalization rule.
    """
    return [(i, line.rstrip()) for i, line in enumerate(lines) if line.startswith("## ")]


def _get_section_bounds(lines: list[str], heading: str) -> tuple[int, int] | None:
    """Return the [start, end) bounds for a Markdown H2 section.

    Uses ``_iter_h2_headings`` so the same H2 detection that finds the
    target heading also determines the section's end (the next H2). A
    drifted ``"## Documents "`` matches ``"## Documents"`` because both
    sides are normalized.
    """
    headings = _iter_h2_headings(lines)
    for k, (idx, normalized) in enumerate(headings):
        if normalized == heading:
            start = idx + 1
            end = headings[k + 1][0] if k + 1 < len(headings) else len(lines)
            return start, end
    return None


def _ensure_h2_section(lines: list[str], heading: str, *, quiet: bool = False) -> None:
    """Ensure an H2 section ``heading`` exists in ``lines``; append if missing.

    Recovers from hand-edited or drifted index.md files where the expected
    section was removed or renamed — without this, downstream inserts would
    silently no-op and entries would be dropped.

    ``quiet=True`` suppresses the drift warning. Use it when adding a section
    is the normal, expected operation (e.g. a backlink helper creating a
    ``## Related Documents`` / ``## Entities`` section on a page for the first
    time), as opposed to repairing a drifted index.
    """
    if _get_section_bounds(lines, heading) is not None:
        return
    if not quiet:
        logger.warning(
            "Wiki page is missing %r section; appending it. "
            "Check whether the file was hand-edited away from the canonical layout.",
            heading,
        )
    while lines and lines[-1] == "":
        lines.pop()
    if lines:
        lines.append("")
    lines.append(heading)
    lines.append("")


def _ensure_h2_section_before(
    lines: list[str],
    heading: str,
    before: str,
) -> None:
    """Ensure H2 ``heading`` exists, inserting it just before ``before``.

    If ``heading`` is already present, no-op. If ``before`` is absent, fall
    back to :func:`_ensure_h2_section` (append at end). This keeps the
    canonical index order (e.g. ``## Entities`` ahead of ``## Explorations``)
    when recovering an older index.md that predates the section.
    """
    if _get_section_bounds(lines, heading) is not None:
        return
    before_bounds = _get_section_bounds(lines, before)
    if before_bounds is None:
        _ensure_h2_section(lines, heading)
        return
    # ``start`` is the line after the ``before`` heading; insert the new
    # section (heading + blank line) right before that heading line.
    insert_at = before_bounds[0] - 1
    logger.warning(
        "Wiki index is missing %r section; inserting it before %r. "
        "Check whether the file was hand-edited away from the canonical layout.",
        heading,
        before,
    )
    lines[insert_at:insert_at] = [heading, ""]


def _section_contains_link(lines: list[str], heading: str, link: str) -> bool:
    """Check whether an index entry already exists inside the named section."""
    bounds = _get_section_bounds(lines, heading)
    if bounds is None:
        return False

    start, end = bounds
    entry_prefix = f"- {link}"
    return any(line.startswith(entry_prefix) for line in lines[start:end])


def _replace_section_entry(lines: list[str], heading: str, link: str, entry: str) -> bool:
    """Replace the first matching entry within a specific section."""
    bounds = _get_section_bounds(lines, heading)
    if bounds is None:
        return False

    start, end = bounds
    entry_prefix = f"- {link}"
    for i in range(start, end):
        if lines[i].startswith(entry_prefix):
            lines[i] = entry
            return True
    return False


def _insert_section_entry(lines: list[str], heading: str, entry: str) -> bool:
    """Insert a new entry at the top of a specific section."""
    bounds = _get_section_bounds(lines, heading)
    if bounds is None:
        return False

    start, _ = bounds
    lines.insert(start, entry)
    return True


def _remove_section_entry(lines: list[str], heading: str, link: str) -> bool:
    """Remove the first entry whose line starts with ``- {link}`` in the named
    section. Returns True if an entry was removed.

    Matching is intentionally strict (prefix-only, matching the canonical
    bullet form written by ``_insert_section_entry`` and friends). An earlier
    substring fallback could wrongly delete sibling bullets whose brief text
    referenced the removed link.
    """
    bounds = _get_section_bounds(lines, heading)
    if bounds is None:
        return False

    start, end = bounds
    entry_prefix = f"- {link}"
    for i in range(start, end):
        if lines[i].startswith(entry_prefix):
            del lines[i]
            return True
    return False


def _write_summary(
    wiki_dir: Path, doc_name: str, summary: str, doc_type: str = "short", description: str = ""
) -> None:
    """Write summary page with frontmatter."""
    summary = frontmatter.strip_generated(summary)
    summaries_dir = wiki_dir / "summaries"
    summaries_dir.mkdir(parents=True, exist_ok=True)
    ext = "md" if doc_type == "short" else "json"
    fm_lines = [_yaml_kv_line("type", "Summary")]
    if description:
        fm_lines.append(_yaml_kv_line("description", description))
    fm_lines.append(f"doc_type: {doc_type}")
    fm_lines.append(_yaml_kv_line("full_text", f"sources/{doc_name}.{ext}"))
    fm_block = "---\n" + "\n".join(fm_lines) + "\n---\n\n"
    atomic_write_text(summaries_dir / f"{doc_name}.md", fm_block + summary)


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


_SAFE_NAME_RE = re.compile(r"[^\w\-]")


# "++", "+" and "#" at the end of a word are part of the name ("C++"), between
# two words they are not ("A+B").
_SIGN_AFTER_WORD_RE = re.compile(r"(?<=\w)(?:\+\+|\+|#)(?![\w+#])")
_SIGN_WORDS = {"++": "pp", "+": "plus", "#": "sharp"}


def _sanitize_concept_name(name: str) -> str:
    """Sanitize a concept name for safe use as a filename."""
    name = unicodedata.normalize("NFKC", name)
    # Names that differ only in these signs must not share a file (#612):
    # "C++" -> "Cpp", "C#" -> "Csharp", "Google+" -> "Googleplus".
    name = _SIGN_AFTER_WORD_RE.sub(lambda m: _SIGN_WORDS[m.group()], name)
    sanitized = _SAFE_NAME_RE.sub("-", name).strip("-")
    if len(sanitized.encode("utf-8")) > MAX_NAME_BYTES:
        # Two long names with the same start must not share a file (#612).
        sanitized = with_digest(sanitized, sanitized)
    return sanitized or "unnamed-concept"


def _concept_page_exists(wiki_dir: Path, name: str) -> bool:
    return (wiki_dir / "concepts" / f"{_sanitize_concept_name(name)}.md").exists()


_yaml_kv_line = frontmatter.kv_line
_yaml_list_line = frontmatter.list_line
_parse_yaml_list_value = frontmatter.parse_list_value


def _write_concept(
    wiki_dir: Path, name: str, content: str, source_file: str, is_update: bool, brief: str = ""
) -> None:
    """Write or update a concept page, managing the sources frontmatter."""
    concepts_dir = wiki_dir / "concepts"
    concepts_dir.mkdir(parents=True, exist_ok=True)
    safe_name = _sanitize_concept_name(name)
    path = (concepts_dir / f"{safe_name}.md").resolve()
    if not path.is_relative_to(concepts_dir.resolve()):
        logger.warning("Concept name escapes concepts dir: %s", name)
        return

    if is_update and path.exists():
        existing = path.read_text(encoding="utf-8")
        if source_file not in existing:
            existing = _prepend_source_to_frontmatter(existing, source_file)
        # Strip frontmatter from LLM content to avoid duplicate blocks
        clean = frontmatter.strip_generated(content)
        # Replace body with LLM rewrite (prompt asks for full rewrite, not delta)
        ex_parts = frontmatter.split(existing)
        if ex_parts is not None:
            fm_block, _ = ex_parts
            existing = fm_block + "\n" + clean
        else:
            # Malformed/absent frontmatter (opening ``---`` with no closing
            # delimiter, or no frontmatter at all): rebuild valid frontmatter
            # rather than writing a bare body. Recover any sources already
            # listed in the broken block first.
            recovered: list[str] = []
            for ln in existing.split("\n"):
                if ln.lstrip().startswith("sources:"):
                    parsed = _parse_yaml_list_value(ln)
                    if parsed:
                        recovered = parsed
                    break
            merged = [source_file] + [s for s in recovered if s != source_file]
            fm_lines = [
                _yaml_kv_line("type", "Concept"),
                _yaml_list_line("sources", merged),
            ]
            if brief:
                fm_lines.append(_yaml_kv_line("description", brief))
            existing = frontmatter.block(fm_lines) + clean
            atomic_write_text(path, existing)
            return
        # Guarantee type + refresh description on update; remove legacy brief:.
        ex_parts2 = frontmatter.split(existing)
        if ex_parts2 is not None:
            fm_block, body = ex_parts2
            fm_block = _set_fm_line(fm_block, "type", "Concept")
            if brief:
                fm_block = _set_fm_line(fm_block, "description", brief)
            # Drop legacy brief: lines (migrated to description:).
            fm_block = frontmatter.drop_line(fm_block, "brief")
            existing = fm_block + body
        atomic_write_text(path, existing)
    else:
        content = frontmatter.strip_generated(content)
        fm_lines = [
            _yaml_kv_line("type", "Concept"),
            _yaml_list_line("sources", [source_file]),
        ]
        if brief:
            fm_lines.append(_yaml_kv_line("description", brief))
        fm_block = "---\n" + "\n".join(fm_lines) + "\n---\n\n"
        atomic_write_text(path, fm_block + content)


def _write_entity(
    wiki_dir: Path,
    name: str,
    content: str,
    source_file: str,
    is_update: bool,
    brief: str = "",
    type_: str = "other",
    aliases: list[str] | None = None,
) -> None:
    """Write or update an entity page in entities/, managing frontmatter.

    Frontmatter fields: ``sources`` (list), ``type`` (one of the entity
    enum, capitalized on write), ``description`` (one-liner), and optional
    ``aliases`` (list, omitted when empty). On update the new source is prepended and the body replaced
    with the LLM rewrite; ``type`` is preserved from the new write.
    """
    entities_dir = wiki_dir / "entities"
    entities_dir.mkdir(parents=True, exist_ok=True)
    safe_name = _sanitize_concept_name(name)
    path = (entities_dir / f"{safe_name}.md").resolve()
    if not path.is_relative_to(entities_dir.resolve()):
        logger.warning("Entity name escapes entities dir: %s", name)
        return

    # Strip any frontmatter the LLM body may carry.
    clean = frontmatter.strip_generated(content)

    def _build_entity_frontmatter(sources: list[str]) -> str:
        fm_lines = [_yaml_list_line("sources", sources)]
        fm_lines.append(_yaml_kv_line("type", entity_type_title(type_ or "other")))
        if brief:
            fm_lines.append(_yaml_kv_line("description", brief))
        if aliases:
            fm_lines.append(_yaml_list_line("aliases", aliases))
        return "---\n" + "\n".join(fm_lines) + "\n---\n\n"

    if is_update and path.exists():
        existing = path.read_text(encoding="utf-8")
        if source_file not in existing:
            existing = _prepend_source_to_frontmatter(existing, source_file)
        ex_parts = frontmatter.split(existing)
        if ex_parts is not None:
            fm_block, _ = ex_parts
            fm_block = _set_fm_line(fm_block, "description", brief) if brief else fm_block
            fm_block = (
                _set_fm_line(fm_block, "type", entity_type_title(type_)) if type_ else fm_block
            )
            # Drop any legacy ``brief:`` key (migrated to ``description:``),
            # mirroring _write_concept's update path.
            fm_block = frontmatter.drop_line(fm_block, "brief")
            existing = fm_block + "\n" + clean
        else:
            # Malformed/absent frontmatter (opening ``---`` with no closing
            # delimiter, or no frontmatter at all): rebuild valid frontmatter
            # rather than writing a body-only page. Recover any sources already
            # listed in the broken block first — otherwise a multi-source
            # entity would be truncated to just this document.
            recovered: list[str] = []
            for ln in existing.split("\n"):
                if ln.lstrip().startswith("sources:"):
                    parsed = _parse_yaml_list_value(ln)
                    if parsed:
                        recovered = parsed
                    break
            merged = [source_file] + [s for s in recovered if s != source_file]
            existing = _build_entity_frontmatter(merged) + clean
        atomic_write_text(path, existing)
        return

    atomic_write_text(path, _build_entity_frontmatter([source_file]) + clean)


_set_fm_line = frontmatter.set_line


def _frontmatter_lines(fm_block: str) -> tuple[list[str], str]:
    """Split a block of :func:`frontmatter.split` into its lines and its end.

    The end is the closing ``---`` line with the newline before it, exactly as
    written: it may lack a newline after it or have spaces there. Joining the
    lines and adding the end gives the block back.
    """
    closing = fm_block.rindex("\n---")
    return fm_block[:closing].split("\n"), fm_block[closing:]


def _prepend_source_to_frontmatter(text: str, source_file: str) -> str:
    """Prepend ``source_file`` to the ``sources:`` list in YAML frontmatter.

    The list may be on one line or over several (:func:`frontmatter.find_list`);
    it is written back on one line. Creates the frontmatter or the ``sources:``
    line if missing. Returns the text unchanged if ``source_file`` is already
    present in the list, if the list is not understood, or if the frontmatter is
    malformed (no closing ``---``).
    """
    if not text.startswith("---"):
        return f"---\n{_yaml_list_line('sources', [source_file])}\n---\n\n" + text

    parts = frontmatter.split(text)
    if parts is None:
        return text

    fm_block, body = parts
    fm_lines, closing = _frontmatter_lines(fm_block)

    if any(line.lstrip().startswith("sources:") for line in fm_lines):
        found = frontmatter.find_list(fm_lines, "sources")
        if found is None:
            return text
        start, end, items = found
        if source_file in items:
            return text
        items.insert(0, source_file)
        fm_lines[start:end] = [_yaml_list_line("sources", items)]
        return "\n".join(fm_lines) + closing + body

    fm_lines.insert(1, _yaml_list_line("sources", [source_file]))
    return "\n".join(fm_lines) + closing + body


def _remove_source_from_frontmatter(text: str, source_file: str) -> tuple[str, bool]:
    """Remove ``source_file`` from the ``sources:`` list in YAML frontmatter.

    The list may be on one line or over several (:func:`frontmatter.find_list`);
    it is written back on one line.

    Returns ``(rewritten_text, sources_now_empty)``. ``sources_now_empty`` is
    True when ``source_file`` was the only remaining item in the list (callers
    can use this to decide whether to delete the page entirely).

    If the frontmatter is missing or malformed, has no ``sources:`` list that is
    understood, or the source is not in the list, returns ``(text, False)``.
    """
    if not text.startswith("---"):
        return text, False

    parts = frontmatter.split(text)
    if parts is None:
        return text, False

    fm_block, body = parts
    fm_lines, closing = _frontmatter_lines(fm_block)

    found = frontmatter.find_list(fm_lines, "sources")
    if found is None:
        return text, False
    start, end, items = found
    if source_file not in items:
        return text, False
    items.remove(source_file)
    fm_lines[start:end] = [_yaml_list_line("sources", items)]
    return "\n".join(fm_lines) + closing + body, len(items) == 0


def _add_related_link(
    wiki_dir: Path,
    slug: str,
    doc_name: str,
    source_file: str,
    page_dir: str = "concepts",
) -> bool:
    """Add a cross-reference link to an existing page (no LLM call).

    Works for any page directory (``concepts`` or ``entities``). Returns True
    when the page exists (whether or not a link was added), so callers can
    track which related slugs are real pages. The standalone ``See also:``
    paragraph it writes is symmetric with ``remove_doc_from_pages``' cleanup.
    """
    path = wiki_dir / page_dir / f"{slug}.md"
    if not path.exists():
        return False

    text = path.read_text(encoding="utf-8")
    link = f"[[summaries/{doc_name}]]"
    if link in text:
        return True

    if source_file not in text:
        text = _prepend_source_to_frontmatter(text, source_file)

    text += f"\n\nSee also: {link}"
    atomic_write_text(path, text)
    return True


def _backlink_summary_pages(
    wiki_dir: Path,
    doc_name: str,
    slugs: list[str],
    *,
    page_dir: str,
    section: str,
) -> None:
    """Append missing ``[[{page_dir}/slug]]`` wikilinks to the summary page.

    Closes the bidirectional link the pages already hold toward the summary,
    inserting them under ``section`` (created if absent). Shared by the
    concept and entity summary-backlink wrappers below.
    """
    summary_path = wiki_dir / "summaries" / f"{doc_name}.md"
    if not summary_path.exists():
        return

    text = summary_path.read_text(encoding="utf-8")
    missing = [slug for slug in slugs if f"[[{page_dir}/{slug}]]" not in text]
    if not missing:
        return

    lines = text.split("\n")
    _ensure_h2_section(lines, section, quiet=True)
    for slug in reversed(missing):
        _insert_section_entry(lines, section, f"- [[{page_dir}/{slug}]]")
    atomic_write_text(summary_path, "\n".join(lines))


def _backlink_pages(
    wiki_dir: Path,
    doc_name: str,
    slugs: list[str],
    *,
    page_dir: str,
) -> None:
    """Append the source summary wikilink to each page under '## Related
    Documents'. Shared by the concept and entity page-backlink wrappers."""
    link = f"[[summaries/{doc_name}]]"
    pages_dir = wiki_dir / page_dir

    for slug in slugs:
        path = pages_dir / f"{slug}.md"
        if not path.exists():
            continue
        text = path.read_text(encoding="utf-8")
        if link in text:
            continue
        lines = text.split("\n")
        _ensure_h2_section(lines, "## Related Documents", quiet=True)
        _insert_section_entry(lines, "## Related Documents", f"- {link}")
        atomic_write_text(path, "\n".join(lines))


def _backlink_summary(wiki_dir: Path, doc_name: str, concept_slugs: list[str]) -> None:
    """Link the summary page back to every related concept (no LLM call)."""
    _backlink_summary_pages(
        wiki_dir,
        doc_name,
        concept_slugs,
        page_dir="concepts",
        section="## Related Concepts",
    )


def _backlink_concepts(wiki_dir: Path, doc_name: str, concept_slugs: list[str]) -> None:
    """Link every related concept page back to the source summary (no LLM call)."""
    _backlink_pages(wiki_dir, doc_name, concept_slugs, page_dir="concepts")


def _backlink_summary_entities(wiki_dir: Path, doc_name: str, entity_slugs: list[str]) -> None:
    """Link the summary page back to every related entity under '## Entities'."""
    _backlink_summary_pages(
        wiki_dir,
        doc_name,
        entity_slugs,
        page_dir="entities",
        section="## Entities",
    )


def _backlink_entities(wiki_dir: Path, doc_name: str, entity_slugs: list[str]) -> None:
    """Link every related entity page back to the source summary (no LLM call)."""
    _backlink_pages(wiki_dir, doc_name, entity_slugs, page_dir="entities")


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
        # Every list is read, as the preview does it: the name may be written with
        # an escape such as "\\u005f", so a search in the text can miss it (#877).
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
    ``remove_doc_from_concept_pages`` / ``remove_doc_from_entity_pages``, and
    reads the list with ``frontmatter.find_list`` as they do, so the preview and
    the executor can't drift apart: a page whose list is not understood is in
    neither, see :func:`pages_with_unread_sources`.
    """
    affected: list[tuple[str, int]] = []
    if not pages_dir.is_dir():
        return affected
    for path in sorted(pages_dir.glob("*.md")):
        parts = frontmatter.split(path.read_text(encoding="utf-8"))
        found = parts and frontmatter.find_list(_frontmatter_lines(parts[0])[0], "sources")
        if found and source_file_marker in found[2]:
            affected.append((path.stem, len(found[2]) - 1))
    return affected


def pages_with_unread_sources(pages_dir: Path, source_file_marker: str) -> list[str]:
    """Slugs of pages that name the document in a ``sources:`` list that is not understood.

    ``openkb remove`` leaves the sources of these pages alone (half a list would
    cost the rest, #611), so the preview says that they need a look.
    """
    unread: list[str] = []
    for path in sorted(pages_dir.glob("*.md")) if pages_dir.is_dir() else []:
        parts = frontmatter.split(path.read_text(encoding="utf-8"))
        if parts is None or not re.search(r"""^\s*["']?sources["']?\s*:""", parts[0], re.MULTILINE):
            continue
        listed = frontmatter.parse(parts[0]).get("sources")
        named = source_file_marker in parts[0] or (
            isinstance(listed, list) and source_file_marker in map(str, listed)
        )
        if named and frontmatter.find_list(_frontmatter_lines(parts[0])[0], "sources") is None:
            unread.append(path.stem)
    return unread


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


def _update_index(
    wiki_dir: Path,
    doc_name: str,
    concept_names: list[str],
    doc_brief: str = "",
    concept_briefs: dict[str, str] | None = None,
    doc_type: str = "short",
    entity_names: list[str] | None = None,
    entity_meta: dict[str, tuple[str, str]] | None = None,
) -> None:
    """Append document and concept entries to index.md.

    When ``doc_brief`` or entries in ``concept_briefs`` are provided, entries
    are written as ``- [[link]] (type) — brief text``. Existing entries are
    detected within their own section by exact entry prefix and replaced in
    their place.
    ``doc_type`` is ``"short"`` or ``"pageindex"`` — shown in the entry so the
    query agent knows how to access detailed content.
    """
    if concept_briefs is None:
        concept_briefs = {}

    index_path = wiki_dir / "index.md"
    if not index_path.exists():
        atomic_write_text(index_path, INDEX_SEED)

    lines = index_path.read_text(encoding="utf-8").split("\n")

    _ensure_h2_section(lines, "## Documents")
    if concept_names:
        _ensure_h2_section(lines, "## Concepts")

    doc_link = f"[[summaries/{doc_name}]]"
    if not doc_brief:
        # A compile without a description keeps the one from before.
        start, end = _get_section_bounds(lines, "## Documents") or (0, 0)
        old = next((x for x in lines[start:end] if x.startswith(f"- {doc_link}")), "")
        doc_brief = old.partition(" — ")[2]
    doc_entry = f"- {doc_link} ({doc_type})"
    if doc_brief:
        doc_entry += f" — {doc_brief}"
    if not _replace_section_entry(lines, "## Documents", doc_link, doc_entry):
        _insert_section_entry(lines, "## Documents", doc_entry)

    for name in concept_names:
        concept_link = f"[[concepts/{name}]]"
        concept_entry = f"- {concept_link}"
        if name in concept_briefs:
            concept_entry += f" — {concept_briefs[name]}"
        if _section_contains_link(lines, "## Concepts", concept_link):
            if name in concept_briefs:
                _replace_section_entry(lines, "## Concepts", concept_link, concept_entry)
        else:
            _insert_section_entry(lines, "## Concepts", concept_entry)

    entity_names = entity_names or []
    entity_meta = entity_meta or {}
    if entity_names:
        # Keep canonical order: Entities sits before Explorations. On an older
        # index.md that predates the Entities section, plain ``_ensure_h2_section``
        # would append it after Explorations.
        _ensure_h2_section_before(lines, "## Entities", "## Explorations")
    for name in entity_names:
        link = f"[[entities/{name}]]"
        # Callers always populate entity_meta alongside entity_names; the
        # default is a defensive fallback, never hit in practice.
        etype, brief = entity_meta.get(name, ("other", ""))
        entry = f"- {link} ({etype})"
        if brief:
            entry += f" — {brief}"
        if _section_contains_link(lines, "## Entities", link):
            _replace_section_entry(lines, "## Entities", link, entry)
        else:
            _insert_section_entry(lines, "## Entities", entry)

    atomic_write_text(index_path, "\n".join(lines))


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------

DEFAULT_COMPILE_CONCURRENCY = 5


def _format_known_targets(targets: set[str]) -> str:
    """Format the whitelist as a bulleted Markdown list for prompt injection."""
    if not targets:
        return "(none yet — do not use any [[wikilinks]] in your output)"
    return "\n".join(f"- {t}" for t in sorted(targets))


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
) -> CompileOutcome | None:
    """Shared Steps 2-4: concepts plan → generate/update → index.

    Uses ``_CONCEPTS_PLAN_USER`` to get a plan with create/update/related
    actions, then executes each action type accordingly. Concept bodies are
    generated in memory, scrubbed of unresolved wikilinks, and only then
    written to disk. When ``rewrite_summary=True`` (short-doc path), the
    summary is rewritten by the LLM after concepts are finalized so its
    wikilinks reflect the actual concept pages on disk.

    Returns a :class:`CompileOutcome` — ``complete=True`` when every planned
    concept and entity was written (after the deferred retry sweep), and the
    missing slugs named when any are still absent (#224). ``None`` (the
    plan-call context-window fallback path) means nothing was planned, which
    callers treat as complete.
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
        cleaned, ghosts = strip_ghost_wikilinks(summary, fallback_targets, wiki=wiki_dir)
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
        try:
            plan_raw = _llm_call_whole(
                model,
                [system_msg, doc_msg, summary_msg, concepts_plan_user_msg],
                "concepts-plan",
                response_format=_JSON_RESPONSE_FORMAT,
                bundle=bundle,
            )
        except retry_policy.CONTEXT_WINDOW_EXCEEDED_ERRORS as exc:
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
                plan_raw = _llm_call_whole(
                    model,
                    [system_msg, summary_msg, concepts_plan_user_msg],
                    "concepts-plan",
                    response_format=_JSON_RESPONSE_FORMAT,
                    bundle=bundle,
                )
            except retry_policy.CONTEXT_WINDOW_EXCEEDED_ERRORS as retry_exc:
                # Still too large even with just the summary (e.g. the existing
                # concept/entity index alone is huge) — the summary itself
                # already exists (unlike the doc-too-large case above), so it's
                # kept — same fallback as an unparseable/empty plan, just
                # skipping concept/entity generation for this doc.
                logger.warning("Skipping concept/entity extraction for %s: %s", doc_name, retry_exc)
                if rewrite_summary:
                    _write_v1_summary_stripped()
                _update_index(wiki_dir, doc_name, [], doc_brief=doc_brief, doc_type=doc_type)
                # Unlike a malformed plan below, this request is deterministically
                # over-window (the concept/entity index plus the summary already
                # overflow it), so no retry can ever succeed — the doc is fully
                # handled as a summary-only page: complete, never None.
                return CompileOutcome(True, [], [])

    except TruncatedResponseError as exc:
        # Cut off twice (#609). A repaired half plan would silently drop the
        # concepts after the cut, so nothing is generated and the document is
        # reported as incomplete, like an unparseable plan below.
        logger.warning("concepts plan cut off for %s: %s", doc_name, exc)
        sys.stdout.write(
            f"    [WARN] concepts plan for {doc_name} was cut off at the length limit — "
            "no concept pages generated. Raise the output limit of the model.\n"
        )
        sys.stdout.flush()
        if rewrite_summary:
            _write_v1_summary_stripped()
        _update_index(wiki_dir, doc_name, [], doc_brief=doc_brief, doc_type=doc_type)
        return CompileOutcome(False, [], [])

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
        # The missing slugs are unknown (the plan never parsed), hence empty.
        return CompileOutcome(False, [], [])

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
        return CompileOutcome(False, [], [])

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

    for group, folder in ((plan, "concepts"), (entities_plan, "entities")):
        items, related = group["update"] + group["create"], group["related"]
        keep_old_pages(wiki_dir / folder, items, related, _sanitize_concept_name)
    _distinct_file_names([plan["update"], plan["create"]])
    _distinct_file_names([entities_plan["update"], entities_plan["create"]])

    create_items = plan["create"]
    update_items = plan["update"]
    related_items = plan["related"]
    entity_create = entities_plan["create"]
    entity_update = entities_plan["update"]
    entity_related = entities_plan["related"]

    # Whether a concept is new is decided by the file, not by the model
    # (#608): a "create" for a page that exists would replace its text and its
    # sources. It is generated as an update instead, as entities already are.
    update_slugs = {_sanitize_concept_name(c["name"]) for c in update_items}
    for item in [c for c in create_items if _concept_page_exists(wiki_dir, c["name"])]:
        create_items.remove(item)
        if _sanitize_concept_name(item["name"]) not in update_slugs:
            update_items.append(item)
            update_slugs.add(_sanitize_concept_name(item["name"]))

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
        return CompileOutcome(original_total == 0, [], [])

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
        etype_out = _valid_entity_type(obj, valid_types) or etype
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
        etype_out = _valid_entity_type(obj, valid_types) or etype
        _require_nonempty_content(content, name)
        return name, content, brief, etype_out

    # Kept alongside the coroutine lists below (in the same create-then-update
    # order) so a failed item can be identified and retried by calling the
    # same generator function again with its original plan dict — see the
    # deferred regeneration sweep after the first gather.
    concept_task_items: list[tuple[str, dict]] = [("create", c) for c in create_items] + [
        ("update", c) for c in update_items
    ]
    entity_task_items: list[tuple[str, dict]] = [("create", e) for e in entity_create] + [
        ("update", e) for e in entity_update
    ]

    def _run_concept(kind: str, item: dict):
        return _gen_create(item) if kind == "create" else _gen_update(item)

    def _run_entity(kind: str, item: dict):
        # As for concepts (#608): a "create" for a page that exists would replace
        # the text from earlier documents.
        path = wiki_dir / "entities" / f"{_sanitize_concept_name(item['name'])}.md"
        is_new = kind == "create" and not path.exists()
        return _gen_entity_create(item) if is_new else _gen_entity_update(item)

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

    # --- Deferred regeneration sweep ------------------------------------------
    # Not another tier of identical-call retries (that budget is spent inside
    # _llm_call_async under the one retry policy, openkb/agent/retry_policy.py):
    # a failed item is re-generated once — a fresh sample can succeed where an
    # identical retry cannot (e.g. empty or unparseable output). Once every
    # item in the batch has had its first attempt, re-run only the ones that
    # failed: by now real wall-clock time has passed (the rest of the batch ran
    # in the meantime), giving a transient failure a real chance to have
    # cleared, while Anthropic's prompt cache (~5 min TTL) is still warm from
    # the sibling calls — so the re-run is nearly as cheap as the original
    # attempt. Bounded to a single extra sweep (not unbounded retries).
    # A request the provider rejected (401/400/...) is not re-run: no fresh
    # sample changes that verdict (#389).
    def _resample(r: Any) -> bool:
        return isinstance(r, Exception) and retry_policy.is_worth_regenerating(r)

    failed_concepts = [
        (kind, item) for (kind, item), r in zip(concept_task_items, results) if _resample(r)
    ]
    failed_entities = [
        (kind, item) for (kind, item), r in zip(entity_task_items, entity_results) if _resample(r)
    ]
    if failed_concepts or failed_entities:
        sys.stdout.write(
            f"    Retrying {len(failed_concepts)} concept(s) and {len(failed_entities)} "
            "entity(ies) that failed on the first attempt...\n"
        )
        sys.stdout.flush()
        # The one retry policy's backoff on top of the batch's own elapsed
        # time (#223) — every wait between retry attempts comes from
        # ``retry_policy.backoff_seconds``.
        await asyncio.sleep(retry_policy.backoff_seconds(1))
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
        results = [next(retry_iter) if _resample(r) else r for r in results]
        retry_entity_iter = iter(retry_entity_results)
        entity_results = [next(retry_entity_iter) if _resample(r) else r for r in entity_results]

    results = refuse_shared_files(results, _sanitize_concept_name)
    entity_results = refuse_shared_files(entity_results, _sanitize_concept_name)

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
        cleaned, ghosts = strip_ghost_wikilinks(page_content, known_targets, wiki=wiki_dir)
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
        cleaned, ghosts = strip_ghost_wikilinks(page_content, known_targets, wiki=wiki_dir)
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
                    # A cut-off rewrite must not replace the full first
                    # version (#609): it raises, and v1 is kept below.
                    raise_on_truncation=True,
                    bundle=bundle,
                )
            except retry_policy.CONTEXT_WINDOW_EXCEEDED_ERRORS as exc:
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
                    # A cut-off rewrite must not replace the full first
                    # version (#609): it raises, and v1 is kept below.
                    raise_on_truncation=True,
                    bundle=bundle,
                )
            # JSON again instead of Markdown (#610) gives its text, or nothing,
            # which keeps the first version below.
            candidate = _page_fields(rewrite_raw)[1].strip()
            # Strip frontmatter if the model added one anyway.
            candidate = frontmatter.strip_generated(candidate)
            # Safety net: strip any wikilink the rewrite emitted that is
            # not in the whitelist.
            candidate, summary_ghosts = strip_ghost_wikilinks(
                candidate, known_targets, wiki=wiki_dir
            )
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
                wiki=wiki_dir,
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

    # Complete only if every planned concept and entity survived the retry
    # sweep above. Callers (compile_short_doc/compile_long_doc →
    # add_single_file) use this to carry the ``partial`` registered state
    # (#224) when some planned updates are still missing, so the document
    # stays visible to list/remove/recompile and a targeted retry can
    # converge the missing pieces instead of silently losing them. The
    # missing slugs are the plan items whose generation failed twice.
    missing_concepts = [
        _sanitize_concept_name(item["name"])
        for (kind, item), r in zip(concept_task_items, results)
        if isinstance(r, Exception)
    ]
    missing_entities = [
        _sanitize_concept_name(item["name"])
        for (kind, item), r in zip(entity_task_items, entity_results)
        if isinstance(r, Exception)
    ]
    return CompileOutcome(
        len(pending_writes) >= total and len(entity_pending) >= etotal,
        missing_concepts,
        missing_entities,
    )


def refuse_too_long(
    doc_name: str, page: Path, kb_dir: Path, model: str, context_length: int | None
) -> None:
    """Raise when *page*, with the instructions around it, exceeds ``context_length``.

    *page* is what the compiler sends: the converted text of a short document,
    the summary page of a long one. Called before any model call.
    """
    if context_length is None:
        return
    prompt = _SYSTEM_TEMPLATE + get_agents_md(kb_dir / "wiki") + _SUMMARY_USER
    text = prompt + page.read_text(encoding="utf-8")
    refuse_long_document(doc_name, text, context_length, model)


async def compile_short_doc(
    doc_name: str,
    source_path: Path,
    kb_dir: Path,
    model: str,
    max_concurrency: int = DEFAULT_COMPILE_CONCURRENCY,
    bundle=None,
) -> CompileOutcome | None:
    """Compile a short document using a multi-step LLM pipeline with caching.

    Step 1: Build base context A (schema + doc content), generate summary.
    Steps 2-4: Delegated to ``_compile_concepts``.

    Returns a :class:`CompileOutcome` whose ``complete`` is True iff every
    planned concept/entity update was written (see ``_compile_concepts``);
    ``complete=False`` (with the missing slugs named) signals a partial
    compile. A doc skipped as permanently unprocessable (a stub/reference page
    is written) is complete: nothing is planned and no retry could do better.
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
    # see _max_input_tokens) instead of sending a request that's certain to
    # fail. The doc stays in the KB as a plain reference, like an unreadable
    # image would.
    # An administrator's context_length wins over LiteLLM's model table. Such a
    # document is refused instead: nothing in the wiki changes (#708).
    context_length = resolve_context_length(config)
    refuse_too_long(doc_name, source_path, kb_dir, model, context_length)
    max_input_tokens = None if context_length else _max_input_tokens(model)
    if max_input_tokens is not None:
        prompt_tokens = litellm.token_counter(model=model, messages=[system_msg, doc_msg])
        if prompt_tokens > max_input_tokens - _CONTEXT_WINDOW_HEADROOM_TOKENS:
            logger.warning(
                "Skipping LLM ingestion for %s: %d prompt tokens > %s's %d-token context window",
                doc_name,
                prompt_tokens,
                model,
                max_input_tokens,
            )
            _write_unprocessable_stub(
                wiki_dir,
                doc_name,
                f"{prompt_tokens} tokens > {model}'s {max_input_tokens}-token context window",
            )
            # Terminal skip: the doc stays in the KB as a plain reference and a
            # retry would fail the same way — nothing was planned, so this is a
            # clean compile, not a partial one.
            return CompileOutcome(True, [], [])

    # --- Step 1: Generate summary (v1, held in memory) ---
    # The summary is NOT written to disk yet — it's used as cache context
    # for the plan + concept-generation calls, then rewritten into a final
    # v2 (with a whitelist of known wikilink targets) inside
    # _compile_concepts before being written to disk.
    try:
        summary_raw = _llm_call_whole(
            model,
            [system_msg, doc_msg],
            "summary",
            response_format=_JSON_RESPONSE_FORMAT,
            bundle=bundle,
        )
    except retry_policy.CONTEXT_WINDOW_EXCEEDED_ERRORS as exc:
        if context_length is not None:
            raise
        # The preflight check above is best-effort (unmapped model, or
        # litellm's token_counter estimate came in under the real one) — this
        # is the safety net for when it still slips through.
        logger.warning("Skipping LLM ingestion for %s: %s", doc_name, exc)
        _write_unprocessable_stub(wiki_dir, doc_name, str(exc))
        # Same terminal skip as the preflight above: kept as a plain reference,
        # nothing left a retry could improve — complete, not a partial.
        return CompileOutcome(True, [], [])
    doc_brief, summary = _summary_fields(summary_raw)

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
) -> CompileOutcome | None:
    """Compile a long (PageIndex) document's concepts and index.

    The summary page is already written by the indexer. This function
    generates concept pages and updates the index.

    Returns a :class:`CompileOutcome` whose ``complete`` is True iff every
    planned concept/entity update was written (see ``_compile_concepts``);
    ``complete=False`` (with the missing slugs named) signals a partial
    compile (#224).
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

    refuse_too_long(doc_name, summary_path, kb_dir, model, resolve_context_length(config))

    # --- Step 1: Generate overview ---
    overview = _llm_call_whole(model, [system_msg, doc_msg], "overview", bundle=bundle)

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
