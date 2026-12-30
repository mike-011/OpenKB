# One LLM retry policy

Every LLM provider call the wiki compiler makes obeys a single retry policy,
defined in `openkb/agent/retry_policy.py` (#223). Covered: the calls that go
through `compiler._llm_call` / `_llm_call_async` — summary, concepts plan,
summary rewrite, concept and entity pages, the long-document overview — and
the two tiers above them (the regeneration sweep, the wholesale compile
retry). **Not covered** — these reach the provider by other routes, and this
policy's classifier, backoff and budget do not apply to them:

- **Agents-SDK calls** — `openkb query`, `openkb chat`, the semantic lint,
  skill generation and the REST `/query` and `/chat` endpoints call the
  provider through the SDK's `LitellmModel`. OpenKB adds no retry of its own
  for a transient provider error there.
- **PageIndex's own calls** — indexing a long document (`indexer.py`) runs
  PageIndex's internal TOC/tree/summary calls with PageIndex's own handling.
  It tries a failed call ten times and goes on with an empty text, so
  `indexer.py` asks the model for one word before it starts (this policy
  applies: at most 3 calls) and checks afterwards that the sections have
  summaries.

Before #223, four retry tiers were
stacked — LiteLLM's internal `num_retries`, a 3-attempt loop in
`compiler._llm_call`, the deferred sweep in `compiler._compile_concepts`, and
the wholesale compile retry in `cli._run_compile_with_retry` — each with its
own error classification and its own wait, multiplying into an undocumented
worst case of up to 18 provider calls per page.

A **provider call** is one `litellm.completion`/`litellm.acompletion`
request made by `_llm_call` / `_llm_call_async` (a streamed response counts
as one call).

## The policy

**One isinstance classifier** — `retry_policy.is_retryable(exc)` decides every
identical-call retry. Transient (retryable): builtin `TimeoutError` and
`ConnectionError`, LiteLLM's `Timeout`, `APIConnectionError`,
`RateLimitError`, `ServiceUnavailableError`, `InternalServerError`,
`BadGatewayError`, a generic `litellm.APIError` whose `status_code` is 500 or
above (#215), and `TransientStreamError` (a stream that produced no chunks —
a gateway drop). A failure while the response stream is being consumed is
also transient unless it is a known-permanent class (#195). The classifier is
conservative: anything else — 4xx (including a generic `APIError` below 500),
auth failures, validation errors (`ValueError`, `TypeError`), truncation,
unknown exception types — is permanent and is never retried, so a permanent
failure costs exactly one provider call.

**One backoff** — `retry_policy.backoff_seconds(n)` computes every wait
between retry attempts: exponential from 2s (2s, 4s, 8s, …), capped at 30s.
It is used by the attempt loop in `_llm_call`/`_llm_call_async`, the deferred
regeneration sweep, and the wholesale compile retry. LiteLLM's internal retry
tier (with its own backoff and its own classification) is switched off at the
call sites, so no second, invisible backoff exists. Two things switch it off:

- `num_retries=0` is passed on every call;
- the sync call site also clears the process-global `litellm.num_retries`
  before calling. It has to: LiteLLM's sync wrapper evaluates
  `kwargs.get("num_retries") or litellm.num_retries`, so an explicit `0` falls
  through to the global. With `litellm: num_retries: 3` in `config.yaml` (which
  sets that global) an HTTP 500 used to make one provider call, enter
  LiteLLM's own retry tier, fail to import `tenacity` (not an OpenKB
  dependency) and surface as a bare `Exception("tenacity import failed …")`,
  which the classifier treats as permanent — a transient 5xx became a hard
  failure (#389). The async wrapper tests `is None` and never had the problem.

So `litellm: num_retries:` in `config.yaml` is **not** a retry knob for these
calls: it is cleared before the first one. An explicit `num_retries=N` passed
by a caller directly to `_llm_call` is still forwarded unchanged (escape hatch
for experiments; it voids the budget below, and needs `tenacity` installed).

**A closed answer before the next attempt** — the sync call closes the HTTP
response of an attempt when it is read or fails
(`llm_clients.closed_after_use`). LiteLLM leaves a failed one of its Responses
API open, and the next attempt could then wait for itself forever (#985).

**A documented maximum number of provider calls** — `retry_policy.
MAX_LLM_ATTEMPTS = 3` bounds one LLM call. The full pipeline budget:

| Unit | Max provider calls | Why |
| --- | --- | --- |
| one LLM call (`_llm_call` / `_llm_call_async`) | 3 | `MAX_LLM_ATTEMPTS` (1 + 2 retries); a permanent error costs exactly 1 |
| summary call, long-document overview | 6 | 3 + 3 for one fresh try after a cut-off answer (see below) |
| concepts plan | 12 | (3 + 3 for one fresh try after a cut-off answer) × 2 for one summary-as-source shrink (see below) |
| summary rewrite | 6 | 3 + 3 for one summary-as-source shrink |
| one concept/entity page | 6 | 3 for the generation + 3 for the regeneration sweep; 1 when the provider rejects the request (401/403/404/400) |
| one short-doc compile with *k* planned pages | 48 + 12·*k* | (6 + 12 + 6 + 6·*k*) × 2 — the wholesale compile retry doubles the worst case |

The long-doc path follows the same per-call and per-page rows, multiplied by
its section count instead of *k*.

**Cut-off answers (#609).** An answer that stops at the length limit
(`finish_reason == "length"`) is never used as if it were whole:

- summary, long-document overview and concepts plan get one fresh try
  (`_llm_call_whole`). If the second answer is cut off too, the summary or
  overview call raises `TruncatedResponseError` and the document is not added;
  a cut-off plan generates no pages and the document is registered as partial.
- a cut-off summary rewrite is dropped and the first version of the summary
  is kept;
- a cut-off concept or entity page is not written; the regeneration sweep
  tries it once more (#148).

The usual cause is a small output limit of the model (`max_tokens`, or
`num_predict` for Ollama).

The tiers multiply — 3 per call × 2 for the sweep × 2 for the wholesale
retry — and the budget is that product of fixed tiers: there is no counter
that is decremented across them, and nothing is process-global.

**A folder stops at a server that is off (#1045).** The policy above applies to
each document. When the last error of a document is a refused connection —
nothing listens at the address of the model — `openkb add <folder>` and `/add`
in the chat do not try the remaining files: each would wait through the same
retries. The summary names the address and the number of files left out. A
timeout, an unknown host name or an HTTP error stops nothing: the next document
can work.

The same holds for `openkb recompile --all`, for `openkb source sync` within one source
(the objects left out are fetched again with the next sync), and over REST and in the web
interface for a recompile and for an upload of several files (#1083, #1091). The message
names the proxy instead when `HTTP_PROXY` or `HTTPS_PROXY` leads there.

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
  wall-clock time the batch itself consumed. Its gate is
  `retry_policy.is_worth_regenerating(exc)`, not `is_retryable`: the failures
  the sweep exists for (`ValueError` for empty content, a truncated page) are
  exactly the ones `is_retryable` calls permanent. An item is **not** re-run
  when the provider rejected the request itself — `AuthenticationError`
  (401), `PermissionDeniedError` (403), `NotFoundError` (404),
  `BadRequestError` (400) — so such an item costs one provider call, not two
  (#389). One known exception: a context-window overflow
  (`ContextWindowExceededError`, a `BadRequestError` subclass) on a page call
  is still re-run once, although the identical prompt cannot fit the second
  time either; it costs one wasted call.

## Out of scope

The Agents-SDK and PageIndex provider calls named at the top are outside this
policy. Retries that are not LLM provider calls keep their own budgets:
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
kwarg name), the neutralised global (`TestGlobalNumRetriesIsNeutralised`: the
real `litellm` against a local server answering 500 makes exactly 3 provider
calls and raises `InternalServerError`) and the compile-retry gating.
