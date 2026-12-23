"""One retry policy for LLM provider calls (#223).

Before #223 four retry tiers were stacked, each with its own error
classification and its own wait: LiteLLM's internal ``num_retries`` (its own
backoff and its own transient-error set), a 3-attempt loop in
``compiler._llm_call``/``_llm_call_async`` (no wait between attempts), the
deferred sweep in ``compiler._compile_concepts``, and the wholesale compile
retry in ``cli._run_compile_with_retry`` (fixed 2s). The worst-case number of
provider calls was multiplicative and undocumented.

This module is the single retry policy every tier consults:

* one isinstance classifier — :func:`is_retryable` decides every
  identical-call retry (conservative: unrecognized errors are not retried);
* one backoff — :func:`backoff_seconds` computes every wait between retry
  attempts (exponential, capped). LiteLLM's internal retry tier is switched
  off at the call sites (``num_retries=0``) so it can't add a second,
  invisible backoff;
* a documented maximum number of provider calls — :data:`MAX_LLM_ATTEMPTS`
  bounds one LLM call; the full pipeline budget (including the bounded
  recovery tiers below) is documented in ``docs/llm-retry-policy.md``.

Two recovery tiers are deliberately NOT identical-call retries and keep
exactly one bounded fallback each, counted in the documented budget: the
summary-as-source prompt shrink (a smaller request, so the classifier's
"identical retry is doomed" verdict does not apply) and the deferred
regeneration sweep (a fresh generation sample, which can succeed where an
identical retry cannot).
"""

from __future__ import annotations

import litellm

# The provider-call cap for one ``_llm_call``/``_llm_call_async``: 1 initial
# attempt + 2 retries. The only attempt-count knob in the codebase.
MAX_LLM_ATTEMPTS = 3

# The one backoff schedule: doubles per consecutive failure, capped.
BACKOFF_BASE_SECONDS = 2.0
BACKOFF_CAP_SECONDS = 30.0


class TransientStreamError(Exception):
    """A completion stream ended without producing any chunk (gateway drop).

    Raised in place of a bare ``RuntimeError`` so the isinstance classifier
    can recognize the case as transient: a fresh attempt usually gets through
    where the first stream was silently dropped.
    """


# Exception class references are captured at import time on purpose: tests
# replace ``openkb.agent.compiler.litellm`` wholesale with a mock, and an
# isinstance check against an attribute of that mock raises TypeError (the
# ``_NON_RETRYABLE_LLM_ERRORS`` pattern this module replaces).
TRANSIENT_LLM_ERRORS: tuple[type[Exception], ...] = (
    # Builtins raised by sockets and gateways.
    TimeoutError,
    ConnectionError,
    # LiteLLM's transient family: connection/timeout, 429 and 5xx classes.
    # (Bare litellm.APIError is deliberately absent: it is judged by its
    # status_code in is_retryable, so a 4xx never classifies as transient.)
    litellm.Timeout,
    litellm.APIConnectionError,
    litellm.RateLimitError,
    litellm.ServiceUnavailableError,
    litellm.InternalServerError,
    litellm.BadGatewayError,
    # Our own empty-stream signal (see the class docstring).
    TransientStreamError,
)

_LLM_API_ERROR: type[Exception] = litellm.APIError

# Prompt-too-large failures get a different remedy than a retry: the call
# sites shrink the input (drop the full document, keep the summary) and call
# once more. Kept separate from the retry classifier because that remedy is a
# smaller request, not another attempt at the same one.
CONTEXT_WINDOW_EXCEEDED_ERRORS: tuple[type[Exception], ...] = (litellm.ContextWindowExceededError,)


# Failures that stay permanent even when they surface mid-stream.
PERMANENT_LLM_ERRORS: tuple[type[Exception], ...] = (
    ValueError,
    TypeError,
    PermissionError,
    litellm.AuthenticationError,
    litellm.PermissionDeniedError,
    litellm.BadRequestError,
)


def is_retryable(exc: BaseException, *, stream_phase: bool = False) -> bool:
    """Whether an identical retry of the failed call may succeed.

    THE classifier for every retry decision (the LLM call loops in
    ``compiler`` and the wholesale compile retry in ``cli``). Conservative:
    errors not recognized as transient — including anything unknown — are
    not retried, so a permanent failure costs exactly one provider call.

    ``stream_phase`` marks a failure that surfaced while the response stream
    was being consumed: the request was accepted and answered, so anything but
    a known-permanent error is a transport hiccup (#195).
    """
    if isinstance(exc, PERMANENT_LLM_ERRORS):
        return False
    if stream_phase or isinstance(exc, TRANSIENT_LLM_ERRORS):
        return True
    # A generic litellm.APIError is decided by its HTTP status (#215).
    if isinstance(exc, _LLM_API_ERROR):
        status_code = getattr(exc, "status_code", None)
        return isinstance(status_code, int) and status_code >= 500
    return False


def backoff_seconds(failed_attempt: int) -> float:
    """Seconds to wait after ``failed_attempt`` (1-based) failed.

    THE wait schedule for every retry tier: exponential from
    ``BACKOFF_BASE_SECONDS``, capped at ``BACKOFF_CAP_SECONDS``.
    """
    return min(BACKOFF_BASE_SECONDS * 2 ** (failed_attempt - 1), BACKOFF_CAP_SECONDS)
