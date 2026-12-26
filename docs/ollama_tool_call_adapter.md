# Ollama Tool-Call Adapter

## Problem

When using Ollama models with OpenKB's `query` and `chat` commands, the
openai-agents SDK tool-calling loop fails in three ways (issue #205):

1. **LiteLLM prompt injection fallback** — models addressed as
   `ollama/<model>` are treated as "legacy" by LiteLLM. Tools are stripped
   from the API call and injected into the prompt text with
   `format: json`. The model returns tool-call JSON in `content` instead
   of `tool_calls`, and the SDK cannot execute the tool.

2. **Tool-name hallucination** — small models call non-existent tools
   (e.g. `get_topics` instead of `read_file`), causing
   `ModelBehaviorError: Tool X not found in agent wiki-query`.

3. **Timeouts** — local models on modest hardware can take 60-130s per
   tool-calling turn; LiteLLM's default timeout is too short.

## Solution

OpenKB includes an adapter (`openkb/agent/ollama_adapter.py`) with four
mechanisms. All are **Ollama-only** — other providers keep the original
behaviour unchanged.

### 1. Model rewrite: `ollama/` → `ollama_chat/`

`rewrite_ollama_model()` converts `ollama/<model>` to
`ollama_chat/<model>` so LiteLLM uses the native Ollama Chat API endpoint,
which supports `tools` natively (Ollama >= 0.4). This is the **primary
fix** — without it, LiteLLM falls back to prompt injection and tool calls
never work.

Applied in `build_query_agent()`, `build_run_config_from_bundle()`, and
all 12 model-resolution sites in `cli.py`.

### 2. Retry on tool-name hallucination

`arun_with_retry()` and `run_streamed_with_retry()` wrap the SDK Runner
in try/except for `ModelBehaviorError`. On error, a corrective message is
appended:

```
[SYSTEM CORRECTION 1] You tried to call a tool named 'get_topics',
but that tool does not exist. The only available tools are:
read_file, get_page_content, get_image, search. Please answer the original
question using ONLY these tools. Do not invent tool names.
```

The tool list is interpolated from the registered tools (the example
shows the query/chat agent's current set). Up to `tool_call_retries` times (configurable, default 3).

### 3. Configurable timeout

`_ensure_ollama_settings()` injects the resolved timeout into the agent's
`ModelSettings.extra_args` if none is already set.

### 4. `drop_params` and endpoint wiring

For `ollama_chat`, LiteLLM rejects `parallel_tool_calls` and does not read
`OPENAI_API_BASE`. The adapter sets `litellm.drop_params = True` (drop
unsupported params) and touches nothing else: since #222 the endpoint is
decided in ONE pure resolver, `openkb/llm_endpoint.py`
(`resolve_llm_endpoint`), honoring `OPENAI_API_BASE` (and, for Ollama models
only, `OLLAMA_API_BASE`, which wins over it for them) plus the #49
local-server probe (gated per #238) when nothing is configured. The layers are
ranked in the one order of the calling process (#389): the CLI passes
`PROCESS_FIRST` — shell environment → KB `.env` → global `.env`, the
documented user contract and the order of `load_dotenv(override=False)` in
`cli._setup_llm_key` — and a REST request resolves its
`config.LlmCredentialBundle` with `KB_FIRST` — KB `.env` → server environment
→ global `.env`, because the server process is shared by every KB. The CLI
applies the result to `OLLAMA_API_BASE` in `cli._setup_llm_key`, REST threads
it through the bundle, and bare LLM calls in `agent/compiler.py` pass
`api_base` explicitly for Ollama models, in the CLI order when there is no
bundle. `tests/test_endpoint_single_process.py` drives the real `litellm` and
Agents SDK against two fake servers and asserts that every request of one
process reaches the same one. The process-global `litellm.api_base` is never written — it
would reroute every provider (#243) — and the adapter no longer mutates
`os.environ` or `litellm` at import time.

## Configuration

All settings are in `config.yaml`, under the optional `ollama:` key:

```yaml
ollama:
  timeout: 300              # per-request timeout (s), default 300
  tool_call_retries: 3      # max retries on hallucinated tool names, default 3
```

### Where it is read

The block is read from the KB's effective config (`resolve_effective_config`:
defaults layered with `.openkb/config.yaml`) and passed into the retry
wrappers' `config` parameter by `run_query()` and
`iter_agent_response_events()` — covering `openkb query`, the REST `/query`
stream and the REST `/chat` stream (issue #173). Callers that pass no
`config` fall back to process-wide / built-in defaults.

### Timeout precedence (highest to lowest)

1. `ollama.timeout` in `config.yaml`
2. `litellm.timeout` in `config.yaml` (process-wide)
3. Top-level `timeout:` in `config.yaml`
4. Built-in default: **300s**

### Retry precedence

1. `ollama.tool_call_retries` in `config.yaml`
2. Built-in default: **3**

### Example config for slow hardware

```yaml
model: ollama_chat/gemma4:12b
language: en
parallel_tool_calls: false
ollama:
  timeout: 600              # 10 minutes per request
  tool_call_retries: 5      # more patience for small models
litellm:
  drop_params: true
```

### Environment variables

For Ollama, set in `.env`:

```
LLM_API_KEY=dummy
OPENAI_API_BASE=http://your-ollama-host:11434
```

The CLI applies the resolved endpoint to `OLLAMA_API_BASE` automatically
(`cli._setup_llm_key`, #222); an explicit `OLLAMA_API_BASE` is never
overwritten.

With an `ollama/*` (or `ollama_chat/*`) model and no key or base configured,
OpenKB auto-detects a local server on `127.0.0.1` (Ollama `:11434`, then
OpenAI-compatible facades `:8081`/`:8080`), taking the first that answers
with a valid service body. Detection is conservative (#238): it is skipped
— with one warning naming the variable — whenever a cloud credential is
configured (any `*_API_KEY` except `PAGEINDEX_API_KEY`/`OLLAMA_API_KEY`, and
well-known cloud secrets; see `examples/configuration/README.md`), and for
non-local models it needs the `OPENKB_LOCAL_AUTODETECT=1` opt-in. Setting `OPENAI_API_BASE` explicitly, as
above, bypasses detection entirely.

With an `ollama/*` (or `ollama_chat/*`) model and no key or base configured,
OpenKB auto-detects a local server on `127.0.0.1` (Ollama `:11434`, then
OpenAI-compatible facades `:8081`/`:8080`), taking the first that answers
with a valid service body. Detection is conservative (#238): it is skipped
whenever any `*_API_KEY` is configured, and for non-local models it needs the
`OPENKB_LOCAL_AUTODETECT=1` opt-in. Setting `OPENAI_API_BASE` explicitly, as
above, bypasses detection entirely.

## How It Works

### Detection

`is_ollama_backend(model)` returns `True` for any model string containing
`ollama/` or `ollama_chat/` (with or without `litellm/` prefix).

### Rewrite

`rewrite_ollama_model(model)` converts:
- `ollama/gemma4:12b` → `ollama_chat/gemma4:12b`
- `litellm/ollama/gemma4:12b` → `ollama_chat/gemma4:12b`
- `ollama_chat/gemma4:12b` → unchanged
- `openai/gpt-4o` → unchanged

### Retry Flow

1. The agent runs normally via `Runner.run()` / `Runner.run_streamed()`.
2. If `ModelBehaviorError` is raised, the bad tool name is extracted.
3. A corrective user message is appended to the input.
4. The run is retried (up to `tool_call_retries` times).
5. If all retries are exhausted, the original error is re-raised.

### Streaming

`_RetryableStreamResult` wraps `RunResult.stream_events()`. If a
`ModelBehaviorError` occurs mid-stream, the wrapper re-creates the stream
with a corrective message and keeps yielding events. Two rules keep a
retried stream coherent (issue #194):

- the wrapper re-points at the fresh run on every retry, so `final_output`
  and `to_input_list()` always report the attempt that actually finished;
- each retry first yields an `AttemptResetEvent(attempt=N)` marker — the
  events before it belong to the failed attempt, and consumers accumulating
  text must discard that text when the marker arrives.

Every consumer honours the marker (`tests/test_stream_retry_consumers.py`):

| Consumer | On the marker |
|---|---|
| `iter_agent_response_events` (REST `/query`, `/chat`) | drops the collected text, yields `{"event": "reset", "data": {"attempt": N, "reason": "retry"}}`; `final.answer` holds only the finished attempt |
| `iter_chat_turn_events` (chat session) | clears the turn trace, so history and the restored turn hold only the finished attempt |
| `run_query(stream=True)` (`openkb query`) | drops the collected text and prints `[retrying - the partial text above is discarded]` on its own line; the returned (and `--save`d) answer holds only the finished attempt |

Text that already reached a terminal or an SSE client cannot be unsent; the
notice line and the `reset` event are the explicit signal for it. The
Workbench (`frontend/src/api/chat.ts`, `foldSseEvent`) ignores unknown event
types, so until it handles `reset` the live view of a retried turn still shows
the failed fragment above the answer; the stored answer and a reloaded session
are correct. The interactive `openkb chat` REPL does not use the retry wrapper
and never sees the marker.

## Files

| File | Description |
|---|---|
| `openkb/agent/ollama_adapter.py` | Adapter module (rewrite + retry + timeout + config) |
| `openkb/agent/query.py` | Uses adapter for Ollama models in query/chat |
| `openkb/agent/compiler.py` | Passes `api_base` from the resolver for Ollama models on the CLI path |
| `openkb/llm_endpoint.py` | One pure endpoint resolver shared by CLI and REST (#222) |
| `openkb/cli.py` | `rewrite_ollama_model` on all model resolutions; applies the resolved endpoint |
| `tests/test_ollama_adapter.py` | Adapter tests (rewrite, retry, sanitize, streaming, config→behaviour) |
| `tests/test_ollama_api_base.py` | api_base resolution tests (compiler + import purity) |
| `tests/test_llm_endpoint.py` | Endpoint-resolver contract tests (#222) |
| `tests/test_ollama_wiring.py` | query routing / model rewrite tests |
| `docs/ollama_tool_call_adapter.md` | This documentation |

## Testing

```bash
# Run adapter tests
python -m pytest tests/test_ollama_adapter.py -v

# Run full test suite (non-Ollama path unchanged)
python -m pytest tests/ -q
```

## Minimum Model Requirements

OpenKB uses two LLM workloads with different requirements:

### 1. Ingestion (`add`) — low requirements

The `add` command compiles documents into wiki pages (summary, concepts,
entities). It uses direct LLM completion — **no tool-calling needed**.
Models ≥12B work reliably.

### 2. Query / Chat — higher requirements

The `query` and `chat` commands use a multi-step tool-calling loop: the
model must call `read_file` to read wiki pages, process the results, and
produce a grounded answer. This requires **instruction-following** and
**tool-use capability**, which smaller models may lack.

### Tested models

| Model | Size | `add` | `query` | Notes |
|---|---|---|---|---|
| qwen3.5 (cloud) | 397B | ✅ | ✅ grounded | Stable across all runs |
| gemma4 | 12B | ✅ | ⚠️ unstable | Grounded answer on some runs; "could not retrieve" on others |
| qwen2.5-coder | 14B | ✅ | ❌ | Model ignores nudge retries; sanitize fallback returns clear message |
| mimo-v2.6-flash (cloud) | — | — | ✅ grounded | 27/27 tool-call battery (EN/RU, Cyrillic args, streaming); grounded query loop via agents SDK (2026-11-23) |

### Recommendations

- **For `add` (ingestion):** any Ollama model ≥12B works. Tool-calling
  is not required.
- **For `query` / `chat`:** use models with strong instruction-following
  capability. General-purpose models (e.g. gemma4, qwen3) perform better
  than code-focused models (e.g. qwen2.5-coder) for tool-use tasks.
- **For slow hardware:** set `ollama.timeout: 600` or higher. Local 12B
  models can take 60-730s per request depending on GPU and model size.
- **Context length:** OpenKB CE does not set `num_ctx`. Set it on the
  Ollama server (`OLLAMA_CONTEXT_LENGTH`, or a Modelfile `PARAMETER num_ctx`).
- **Instability:** 12B models may produce different results between runs
  (grounded answer on one run, "could not retrieve" on the next). This is
  model-level variance, not an adapter issue. If you need reproducibility,
  set temperature and seed on the model server (a Modelfile `PARAMETER`).

## Live Test Results

Tested with Ollama 0.32.5, LiteLLM 1.94.0, openai-agents 0.19.1:

| Model | Test | Result |
|---|---|---|
| gemma4:12b | LiteLLM raw tool call | `read_file` with correct name, 14s |
| gemma4:12b | Full SDK tool-loop | `index.md` → `messages.md` → final answer, 132s |
| qwen3.5:397b (cloud) | Full tool-loop | Grounded answer with time/equipment details |
| qwen2.5-coder:14b | Full tool-loop | 3 nudge retries → sanitize fallback (clear message) |
| Non-Ollama path | Full test suite | 1148 passed, 0 regressions |

### 2026-11-23 — mimo-v2.6-flash (Ollama Cloud)

Battery: 8 cells x 3 variants (default temp / temp 0.2 / streaming) against
`https://ollama.com/api/chat` with the OpenKB tool set, incl. Russian prompts
and Cyrillic tool arguments, plus a 2-turn tool-result follow-up.

| Model | Test | Result |
|---|---|---|
| mimo-v2.6-flash | Tool-call battery | 27/27 — structured tool_calls (valid names, parseable args), plain text where no tool is needed |
| mimo-v2.6-flash | Full query loop (agents SDK + adapter) | grounded RU answers with wiki links on live KB data |
| gemma4:31b-cloud (control) | Tool-call battery, variant A | 9/9 |

Note: mimo's `tool_calls` carry `id` and `function.index`, with `arguments`
as an object; the LiteLLM/agents-SDK path normalizes both shapes.

## Limitations

- Very small models (1B params) may still fail after retries — the
  adapter prevents crashes but cannot fix a model's fundamental inability
  to follow tool-use instructions.
- The interactive `openkb chat` REPL runs its turns through a bare
  `Runner.run_streamed()` and does not use this adapter (no retry loop, no
  `ollama:` timeout). `openkb query` and the REST `/query` and `/chat`
  streams are covered.
- The `add` path makes multiple sequential LLM calls (summary +
  concepts); on very slow hardware the second call may time out. Raise
  `ollama.timeout` or `litellm.timeout` to accommodate.
- The adapter does not extract tool-call JSON from `content` (the
  `ollama_chat/` rewrite makes this unnecessary for models that support
  native tool calling).