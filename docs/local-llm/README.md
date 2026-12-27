# Local LLM bench reports

Local models compared on the same OpenKB tasks (suite: `benchmarks/`; method
and scenarios are in `benchmarks/README.md`). One directory per model:
`{runtime}/{label}`. In the v2 runs the label is `{model}-ctx{N}`, where N is
the REQUESTED context (#219): it was applied only to the requests of the tools
group (Ollama `/api/chat`, `num_ctx`), and was "not applied" to the pipeline
(spelled out in the header of each `report.md`). New runs are labelled
`{model}-reqctx{N}` by default. The model's actual limit is given in the
report. Each directory holds `report.md` (UTC date and time, versions,
metrics) and `results.json` (raw data).

## Leaderboard

### Marathon summary (tools / answers / retention)

- ☁️ mimo-v2.6-flash — 13/14 · 22/26 · 9/10 (reference)
- 🟢 qwen3-14b — 13/14 · 22/26 · 9/10 — on par with the cloud model!
- ⚡ mimo-v2.6-9b (llama.cpp) — 13/14 · 20/26 · 9/10 — leads the local models
- ⚡ ministral — 14/14 · 10/26 · 9/10 — flawless tool calls
- 🟡 gemma4-12b — 13/14 · 9/26 · 9/10
- 🟡 qwen3.5-9b — 13/14 · 7/26 · 9/10

| Model | Runtime | Tools (14) | Pipeline (26) | Retention (10) | Hallucination (0 best) | Notes | Report |
|---|---|---|---|---|---|---|---|
| _v2 matrix (EN/RU/UK/PL), rerun on 2026-11-23_ | | | | | | | |
| mimo-v2.6-flash | cloud (Ollama Cloud) | 13 | 22 | 9 | — | reference for speed and quality | [report](cloud/mimo-v2.6-flash-ctx32768/report.md) |
| ministral-3-14b-q4km | llama.cpp | 14 | 10 | 9 | — | flawless tool calls, weak citations | [report](llama-cpp/ministral-3-14b-q4km-ctx32768/report.md) |
| mimo-v2.6-9b | llama.cpp | 13 | 20 | 9 | — | leads the local models | [report](llama-cpp/mimo-v2.6-9b-ctx32768/report.md) |
| gemma4-12b | Ollama | 13 | 9 | 9 | — | facts are right, skips citations | [report](ollama/gemma4-12b-ctx32768/report.md) |
| qwen3-14b | Ollama | 13 | 22 | 9 | — | second only to the cloud model on answers | [report](ollama/qwen3-14b-ctx32768/report.md) |
| qwen3.5-9b | Ollama | 13 | 7 | 9 | — | tools fine, answers weak | [report](ollama/qwen3.5-9b-ctx32768/report.md) |

**Harness commits.** The rows above come from four harness versions, recorded
as `harness_sha` in each `results.json`, so they are not strictly comparable.
Three of them (`c3c0a8b`, `9328525`, `a79a414`) are pull request commits that
a squash merge left out of the branch history. To check one out, fetch those
pull requests first:

```bash
git fetch origin refs/pull/78/head refs/pull/85/head
```

The **Hallucination** column (#79): N/M is the share of answers with at least
one invented detail beyond the facts in the fixtures (the #79 canaries; lower
is better). Runs made before the canaries existed show "—", and the column
fills in as new runs are made (each run is its own ticket).

The old v1 results (a single RU/EN matrix) are obsolete; every model is being
rerun for four languages plus context recall (see benchmarks/README.md).

> ⚠️ Note on the Retention column: runs made before the #217 fix were scored by
> a matcher that split an IP address into four number tokens, so the
> `ip-monitor` fact could never match — "9/10" in those reports is in effect
> "9 out of 9" for every model. The old reports were not recalculated (each
> rerun is its own ticket); new runs are scored out of 10 again.

Rows are added as runs are made; each run is its own ticket, and the report is
also posted as a comment on that ticket.

## Other measurements

- [Indexing of long PDFs](indexing/README.md): cost and resulting tree per PageIndex version and mode (not part of the model suite).
- [Pictures from tools](pictures/README.md): in which form a picture goes to the model, and the checks to run per host.
