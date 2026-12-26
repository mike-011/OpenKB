# No-Tools-Called Retry

## Problem

When using local Ollama models (12-14B) with OpenKB's `query` and `chat`
commands, the model may return a final answer **without calling any tools**.
The answer is typically "I cannot find relevant information" or empty —
the model didn't attempt to read wiki files, even though tools are
available and the `add` (ingestion) path works correctly.

This is a **model capability limitation**, not a transport bug — the
adapter from PR #210 correctly rewrites `ollama/` → `ollama_chat/` and
handles `ModelBehaviorError`, but it cannot force a model to *initiate*
tool calls. The model simply answers from its own knowledge (or says "not
found") without reading the wiki.

## Solution

The adapter now includes a **no-tools-called retry** mechanism. After
`Runner.run()` completes successfully, the adapter checks whether any
`ToolCallItem` exists in `result.new_items`. If the agent has tools but
none were called, the adapter retries with an escalating **nudge message**:

### Attempt 1 (gentle)
```
You answered without reading any wiki files. You have tools available.
Call read_file with path 'index.md' first to see what
documents exist, then answer the question.
```

### Attempt 2 (firm)
```
You MUST use the read_file tool. Do NOT answer without reading files
first. Start with read_file(path='index.md').
Available tools: search, read_file, read_files, list_directory, get_page_content, get_image.
```

### Attempt 3 (final)
```
IMPORTANT: Your previous answer was not grounded in the wiki.
Call read_file now. The available tools are: search, read_file, read_files, list_directory, get_page_content, get_image.
Do not answer until you have called a tool.
```

If all retries are exhausted, the adapter returns the last (ungrounded)
answer — it does not loop infinitely.

The tool lists in attempts 2–3 are interpolated from the registered
tools (`{tool_list}` in code); the examples show the query/chat agent's
current set (incl. the FTS5 `search` pre-filter, see
`docs/fts-hybrid-retrieval.md`).

## How It Works

### Detection

`_has_tool_calls(result)` checks `result.new_items` for any instance of
`ToolCallItem` (from `agents.items`). If none found and the agent has
registered tools, the no-tools retry is triggered.

### Retry Flow

Applies to the non-streamed path (`arun_with_retry()`); the streamed path
retries `ModelBehaviorError` only (see Limitations).

1. `Runner.run()` completes successfully.
2. Adapter checks: did the model call any tools?
3. If yes → return result (normal path, no retry).
4. If no → append nudge message, retry.
5. Repeat up to `tool_call_retries` times (default 3, configurable).
6. If exhausted → return last result with a warning log.

### Interaction with ModelBehaviorError retry

The no-tools retry and the `ModelBehaviorError` retry share the same
`tool_call_retries` budget (resolved internally as `max_retries`). A run that first hallucinates a tool name (triggering
a `ModelBehaviorError` retry) and then answers without tools (triggering
a no-tools retry) consumes two retry attempts from the same pool.

### Configuration

Uses the same `ollama:` config block as PR #210:

```yaml
ollama:
  timeout: 300              # per-request timeout (s), default 300
  tool_call_retries: 3      # max retries (hallucination + no-tools), default 3
```

The block is read from the KB's effective config (`.openkb/config.yaml`)
and threaded into the wrappers by `run_query()` /
`iter_agent_response_events()` (issue #173); the retry budget above is the
`tool_call_retries` value from that config.

## Files

| File | Description |
|---|---|
| `openkb/agent/ollama_adapter.py` | Added `_has_tool_calls()`, `_build_nudge_message()`, `_append_nudge()`, and no-tools retry loop in `arun_with_retry()` |
| `tests/test_ollama_adapter.py` | Unit tests (nudge retry, sanitize, streaming retry, config) |

## Testing

```bash
python -m pytest tests/test_ollama_adapter.py -v
python -m pytest tests/ -q
```

## Sanitization of Ungrounded Output

When all retries are exhausted and the model never called any tools, the
adapter sanitizes the output before returning it to the user:

- **A leaked tool call** → replaced with a clear message: *"I could not
  find relevant information in the knowledge base. The available tools were
  not used successfully. Try rephrasing your question or adding more
  documents."*
- **Empty output** (`""`) → same message
- **Anything else** — prose, or JSON the user asked for — → returned as-is

What counts as a leaked tool call (`_looks_like_tool_call_json`, #197):

| Form | Example |
|---|---|
| a tool-call object, or a list of nothing but them | `{"name": "read_file", "arguments": {...}}`, `{"name": ..., "parameters": {...}}`, `{"function": "read_file", "arguments": ...}`, `{"type": "function", "function": {"name": ...}}`, `{"tool_calls": [...]}` |
| the flat form naming a registered tool | `{"tool": "read_file", "path": "index.md"}` |
| the same inside one fenced code block | <code>```json … ```</code> holding only the call |
| a `<tool_call>` wrapper, closed or not | `<tool_call>{"name": "read_file"}</tool_call>` |
| a leading call followed by prose | `{"name": "read_file", "arguments": {}}` then `Let me read that.` |

A tool-call object names its tool with a string and either that tool is
registered on the agent or the object carries `arguments` / `parameters`
(a hallucinated name is still a call); it has no keys beyond the call's own
(`name`, `function`, `arguments`, `parameters`, `type`, `id`, `call_id`,
`index`, `tool_calls`).

Everything else is a real answer and is kept: `{"capital": "Paris",
"population": 2100000}`, `[{"term": "widget", "year": 1900}]`, an object
with a `name` that is not a call, and text that merely *starts* with `[` or
`{` (a `[[wikilink]]`, a `[1]` citation, brace-wrapped prose). Not
recognised: a call written as code (`read_file(path="index.md")`) and a call
that follows prose — both are returned as the model wrote them.

## Minimum Model Requirements

Based on live testing with tg-collector:

| Model | Size | add (ingestion) | query (tool-loop) |
|---|---|---|---|
| qwen3.5 (cloud) | 397B | ✅ stable | ✅ grounded answer, stable |
| gemma4 | 12B | ✅ | ⚠️ unstable (grounded on some runs, "could not retrieve" on others) |
| qwen2.5-coder | 14B | ✅ | ❌ model ignores nudges; sanitize returns clear message |
| mimo-v2.6-flash (cloud) | — | — | ✅ grounded, stable (27/27 tool battery, 2026-11-23) |

**Recommendation**: for `query` and `chat` tool-loop, use models with
strong instruction-following capability (general-purpose, not code-focused).
Minimum tested working size: 12B (gemma4, with nudge retry). For `add`
(ingestion), 12-14B models work fine — tool-calling is not required.

See also `docs/ollama_tool_call_adapter.md` for full model requirements.

## Limitations

- The nudge cannot **force** a model to call tools — it can only
  encourage. Very small models (1B) may ignore the nudge entirely.
- Models that produce empty output (`""`) may not benefit from the nudge
  if the empty output is caused by a timeout or inference failure rather
  than a decision not to call tools.
- The retry budget is shared with `ModelBehaviorError` retries. If a model
  both hallucinates tool names AND answers without tools, the retries may
  be consumed by the hallucination loop before the no-tools check runs.
- The no-tools nudge runs only on the non-streamed path
  (`arun_with_retry()`). `run_streamed_with_retry()`
  retries `ModelBehaviorError` only — a streamed run that answers without
  tools is returned as-is.
- The interactive `openkb chat` REPL runs its turns through a bare
  `Runner.run_streamed()` and gets neither nudge nor retry (see
  `docs/ollama_tool_call_adapter.md` Limitations).