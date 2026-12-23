# One LLM retry policy

Every LLM provider call in OpenKB obeys a single retry policy, defined in
`openkb/agent/retry_policy.py` (#223). Before that, four retry tiers were
stacked — LiteLLM's internal `num_retries`, a 3-attempt loop in
`compiler._llm_call`, the deferred sweep in `compiler._compile_concepts`, and
the wholesale compile retry in `cli._run_compile_with_retry` — each with its
own error classification and its own wait, multiplying into an undocumented
worst case of up to 18 provider calls per page.

A **provider call** is one `litellm.completion`/`litellm.acompletion`
request (a streamed response counts as one call).

## The policy

**One isinstance classifier** — `retry_policy.is_retryable(exc)` decides every
identical-call retry. Transient (retryable): builtin `TimeoutError` and
`ConnectionError`, LiteLLM's `Timeout`, `APIConnectionError`,
`RateLimitError`, `ServiceUnavailableError`, `InternalServerError`, and
`TransientStreamError` (a stream that produced no chunks — a gateway drop).
The classifier is conservative: anything else — 4xx, auth failures,
validation errors, truncation, unknown exception types — is permanent and is
never retried, so a permanent failure costs exactly one provider call.

**One backoff** — `retry_policy.backoff_seconds(n)` computes every wait
between retry attempts: exponential from 2s (2s, 4s, 8s, …), capped at 30s.
It is used by the attempt loop in `_llm_call`/`_llm_call_async`, the deferred
regeneration sweep, and the wholesale compile retry. LiteLLM's internal retry
tier (with its own backoff and its own classification) is switched off at the
call sites with `num_retries=0`, so no second, invisible backoff exists. An
explicit `num_retries` passed by a caller to `_llm_call` is still forwarded
unchanged (escape hatch for experiments; it voids the budget below).

**A documented maximum number of provider calls** — `retry_policy.
MAX_LLM_ATTEMPTS = 3` bounds one LLM call. The full pipeline budget:

| Unit | Max provider calls | Why |
| --- | --- | --- |
| one LLM call (`_llm_call` / `_llm_call_async`) | 3 | `MAX_LLM_ATTEMPTS` (1 + 2 retries); a permanent error costs exactly 1 |
| summary call | 3 | one LLM call |
| concepts plan | 6 | 3 + 3 for one summary-as-source shrink (see below) |
| summary rewrite | 6 | 3 + 3 for one summary-as-source shrink |
| one concept/entity page | 6 | 3 for the generation + 3 for the regeneration sweep |
| one short-doc compile with *k* planned pages | 30 + 12·*k* | (3 + 6 + 6 + 6·*k*) × 2 — the wholesale compile retry doubles the worst case |

The long-doc path follows the same per-call and per-page rows, multiplied by
its section count instead of *k*.

## Bounded recoveries that are not retries

Two recovery tiers deliberately do not retry an identical call, so the
classifier's "doomed on identical retry" verdict does not apply to them.
Each keeps exactly **one** bounded fallback and is counted in the budget
above:

- **Summary-as-source shrink** — when a plan or rewrite prompt exceeds the
  context window (`retry_policy.CONTEXT_WINDOW_EXCEEDED_ERRORS`), the call is
  re-issued *without* the full document, keeping the summary as source. A
  smaller request, not another attempt at the same one.
- **Deferred regeneration sweep** — after a concept/entity batch, items whose
  generation failed are re-generated once with a fresh sample: a new sample
  can succeed where an identical retry cannot (empty or unparseable output).
  The sweep waits `backoff_seconds(1)` before re-running, on top of the
  wall-clock time the batch itself consumed.

## Out of scope

Retries that are not LLM provider calls keep their own budgets:
the Ollama tool-call adapter (`ollama_adapter.arun_with_retry`, behavioral
corrections over one shared attempt pool — see
`docs/ollama_no_tools_retry.md`), connector sync (`connectors.TransientError`),
crash-safe mutation (`mutation.py` rollback re-attempts) and the PageIndex
TOC-accuracy loop in `indexer.py` (stochastic re-generation, not a transient
error retry).

## How to verify

```
pytest tests/test_compiler_retry.py
```

That suite pins the classifier table, the backoff schedule, the
`MAX_LLM_ATTEMPTS` cap, the `num_retries=0` wiring (#233 keeps the recognized
kwarg name) and the compile-retry gating.
