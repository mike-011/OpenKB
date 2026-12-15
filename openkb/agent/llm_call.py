"""LLM call/stream/retry seam of the wiki compiler.

One place for everything about *how* a request reaches the provider:
streaming with chunk merge, bounded retry for transient errors, prompt-cache
(``cache_control``) message normalization, progress/usage output and
truncation detection. Extracted from ``openkb/agent/compiler.py`` (issue
#225); the pipeline code lives in ``openkb/agent/concept_pipeline.py``.
"""

from __future__ import annotations

import logging
import sys
import threading
import time

import litellm

from openkb.config import get_extra_headers, get_timeout

logger = logging.getLogger(__name__)


def _should_retry_exception(exc: Exception) -> bool:
    """Determine whether an exception is retryable (transient error).

    Returns True for temporary API/network errors that may succeed on retry:
    - Timeout (client-side or server-side)
    - APIError 5xx (server errors)
    - RateLimitError (429)
    - ConnectionError / ServiceUnavailableError

    Returns False for permanent errors that won't be fixed by retry:
    - TruncatedResponseError (model hit max_tokens)
    - ValueError, TypeError (malformed input/output)
    - AuthenticationError (credentials issue)
    - BadRequestError (invalid parameters)
    - Unknown error types (conservative approach)
    """
    exc_type_name = type(exc).__name__

    # ===== RETRYABLE (transient errors) =====

    # Timeout (network/gateway timeout)
    if "Timeout" in exc_type_name:
        return True

    # Generic API errors (5xx range, but not 4xx)
    if "APIError" in exc_type_name:
        # Don't retry if it's a BadRequest/Invalid error (4xx)
        if "Invalid" not in exc_type_name and "BadRequest" not in exc_type_name:
            return True

    # Rate limiting (429)
    if "RateLimitError" in exc_type_name or "Rate" in exc_type_name:
        return True

    # Connection errors
    if "ConnectionError" in exc_type_name:
        return True

    # Service unavailable
    if "ServiceUnavailable" in exc_type_name:
        return True

    # ===== NOT RETRYABLE (permanent errors) =====

    # Model hit max_tokens limit
    if isinstance(exc, TruncatedResponseError):
        return False

    # Content validation failures
    if "ValueError" in exc_type_name or "TypeError" in exc_type_name:
        return False

    # Authentication failures
    if "Auth" in exc_type_name or "Permission" in exc_type_name:
        return False

    # Bad parameters/requests
    if "BadRequest" in exc_type_name or "Invalid" in exc_type_name:
        return False

    # ===== UNKNOWN: Conservative approach =====
    # Don't retry errors we don't recognize
    return False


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
    # caller patches ``openkb.agent.llm_call.litellm`` to stub out completion.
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


# Exceptions that are guaranteed to fail again on an identical retry (e.g. a
# prompt that already exceeds the model's context window) — retrying wastes
# whole attempts (and, for a stream, the connection time to discover the
# failure again) for zero chance of success.
_NON_RETRYABLE_LLM_ERRORS: tuple[type[Exception], ...] = (litellm.ContextWindowExceededError,)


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

    Transient errors (Timeout, 5xx, 429) are retried with a bounded budget
    (LiteLLM ``num_retries`` + 2 stream re-attempts); permanent errors
    (4xx, truncation, validation) are raised immediately.
    """
    messages = _prepare_messages(model, messages)
    extra_headers = bundle.extra_headers if bundle is not None else get_extra_headers()
    if extra_headers:
        kwargs.setdefault("extra_headers", extra_headers)
    timeout = bundle.timeout if bundle is not None else get_timeout()
    if timeout is not None:
        kwargs.setdefault("timeout", timeout)
    if bundle is not None:
        kwargs.setdefault("api_key", bundle.api_key)
        kwargs.setdefault("base_url", bundle.base_url)
    else:
        # For Ollama (ollama_chat) the LiteLLM provider does not read
        # OPENAI_API_BASE; pass api_base explicitly from the environment.
        import os as _os

        _api_base = _os.environ.get("OPENAI_API_BASE") or _os.environ.get("OLLAMA_API_BASE")
        if _api_base and "api_base" not in kwargs:
            kwargs.setdefault("api_base", _api_base)

    # Retry configuration for transient errors (fixed: 2 retries). Uses
    # LiteLLM's recognized ``num_retries`` kwarg — NOT ``retries``, which
    # LiteLLM does not treat as an internal control parameter. An
    # unrecognized kwarg falls through as a provider request-body field,
    # which strict-mode proxies reject with e.g. "retries: Extra inputs
    # are not permitted" (#233).
    kwargs.setdefault("num_retries", 2)
    kwargs.setdefault("stream_options", {"include_usage": True})
    logger.debug("LLM request [%s]:\n%s", step_name, _fmt_messages(messages))
    if kwargs:
        logger.debug("LLM kwargs [%s]: %s", step_name, kwargs)

    spinner = _Spinner(step_name)
    spinner.start()
    t0 = time.time()

    # Fixed 2 extra attempts for transient stream/LLM errors — not a tunable
    # knob, just a resilience floor. The concept/entity sweep in
    # _compile_concepts is the next retry tier above this one.
    attempts = 3
    for attempt in range(attempts):
        try:
            stream = litellm.completion(model=model, messages=messages, stream=True, **kwargs)
            chunks = _consume_stream(stream, step_name, t0)
            if not chunks:
                raise RuntimeError(f"LLM [{step_name}] stream produced no chunks")
            response = _merge_stream_chunks(chunks, messages)
            break
        except Exception as exc:
            if attempt == attempts - 1 or isinstance(exc, _NON_RETRYABLE_LLM_ERRORS):
                if _should_retry_exception(exc):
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
            logger.warning(
                "LLM [%s] attempt %d/%d failed: %s; retrying...",
                step_name,
                attempt + 1,
                attempts,
                exc,
            )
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

    Transient errors are retried with the same bounded budget; permanent
    errors are raised immediately.
    """
    messages = _prepare_messages(model, messages)
    extra_headers = bundle.extra_headers if bundle is not None else get_extra_headers()
    if extra_headers:
        kwargs.setdefault("extra_headers", extra_headers)
    timeout = bundle.timeout if bundle is not None else get_timeout()
    if timeout is not None:
        kwargs.setdefault("timeout", timeout)
    if bundle is not None:
        kwargs.setdefault("api_key", bundle.api_key)
        kwargs.setdefault("base_url", bundle.base_url)
    else:
        # For Ollama (ollama_chat) the LiteLLM provider does not read
        # OPENAI_API_BASE; pass api_base explicitly from the environment.
        import os as _os

        _api_base = _os.environ.get("OPENAI_API_BASE") or _os.environ.get("OLLAMA_API_BASE")
        if _api_base and "api_base" not in kwargs:
            kwargs.setdefault("api_base", _api_base)

    # Retry configuration for transient errors (fixed: 2 retries). Uses
    # LiteLLM's recognized ``num_retries`` kwarg — NOT ``retries``, which
    # LiteLLM does not treat as an internal control parameter. An
    # unrecognized kwarg falls through as a provider request-body field,
    # which strict-mode proxies reject with e.g. "retries: Extra inputs
    # are not permitted" (#233).
    kwargs.setdefault("num_retries", 2)
    kwargs.setdefault("stream_options", {"include_usage": True})
    logger.debug("LLM request [%s]:\n%s", step_name, _fmt_messages(messages))
    if kwargs:
        logger.debug("LLM kwargs [%s]: %s", step_name, kwargs)

    t0 = time.time()

    # Fixed 2 extra attempts for transient stream/LLM errors — not a tunable
    # knob, just a resilience floor. The concept/entity sweep in
    # _compile_concepts is the next retry tier above this one.
    attempts = 3
    for attempt in range(attempts):
        try:
            stream = await litellm.acompletion(
                model=model, messages=messages, stream=True, **kwargs
            )
            if hasattr(stream, "__aiter__"):
                chunks = await _consume_stream_async(stream, step_name, t0)
            else:
                chunks = _consume_stream(stream, step_name, t0)
            if not chunks:
                raise RuntimeError(f"LLM [{step_name}] stream produced no chunks")
            response = _merge_stream_chunks(chunks, messages)
            break
        except Exception as exc:
            if attempt == attempts - 1 or isinstance(exc, _NON_RETRYABLE_LLM_ERRORS):
                if _should_retry_exception(exc):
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
            logger.warning(
                "LLM [%s] attempt %d/%d failed: %s; retrying...",
                step_name,
                attempt + 1,
                attempts,
                exc,
            )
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
        await litellm.close_litellm_async_clients()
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
