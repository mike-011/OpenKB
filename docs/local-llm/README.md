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

- ☁️ mimo-v2.6-flash — 13/14 · 22/26 · 8/10 (reference)
- 🟢 qwen3-14b — 13/14 · 22/26 · 9/10 — on par with the cloud model!
- ⚡ mimo-v2.6-9b (llama.cpp) — 13/14 · 20/26 · 9/10 — leads the local models
- ⚡ ministral — 14/14 · 10/26 · 7/10 — flawless tool calls
- 🟡 gemma4-12b — 13/14 · 9/26 · 7/10
- 🟡 qwen3.5-9b — 13/14 · 7/26 · 6/10

| Model | Runtime | Tools (14) | Pipeline (26) | Retention (10) | Hallucination (0 best) | Notes | Report |
|---|---|---|---|---|---|---|---|
| _v2 matrix (EN/RU/UK/PL), rerun on 2026-11-23_ | | | | | | | |
| mimo-v2.6-flash | cloud (Ollama Cloud) | 13 | 22 | 8 | — | reference for speed and quality | [report](cloud/mimo-v2.6-flash-ctx32768/report.md) |
| ministral-3-14b-q4km | llama.cpp | 14 | 10 | 7 | — | flawless tool calls, weak citations | [report](llama-cpp/ministral-3-14b-q4km-ctx32768/report.md) |
| mimo-v2.6-9b | llama.cpp | 13 | 20 | 9 | — | leads the local models | [report](llama-cpp/mimo-v2.6-9b-ctx32768/report.md) |
| gemma4-12b | Ollama | 13 | 9 | 7 | — | facts are right, skips citations | [report](ollama/gemma4-12b-ctx32768/report.md) |
| qwen3-14b | Ollama | 13 | 22 | 9 | — | second only to the cloud model on answers | [report](ollama/qwen3-14b-ctx32768/report.md) |
| qwen3.5-9b | Ollama | 13 | 7 | 6 | — | tools fine, answers weak | [report](ollama/qwen3.5-9b-ctx32768/report.md) |

**Retention was recounted on 2026-12-26 (#773).** Up to then the score also
counted `wiki/sources/`, which is a copy of the input made without the model,
and `wiki/log.md`. So a fact the model had lost still counted as kept, and every
model got 9/10. Now a fact counts only on a page the model wrote (`summaries/`,
`concepts/`, `entities/`). The new numbers come from the `found_in` lists in the
stored `results.json` files; no model was run again, and those files are
unchanged.

| Model | Retention before | Retention now | Facts on no page of the model |
|---|---|---|---|
| mimo-v2.6-flash | 9/10 | 8/10 | pl-konserwacja-sat-0300 |
| ministral-3-14b-q4km | 9/10 | 7/10 | backup-2-gen, pl-konserwacja-sat-0300 |
| mimo-v2.6-9b | 9/10 | 9/10 | - |
| gemma4-12b | 9/10 | 7/10 | uk-service-friday-2300, pl-konserwacja-sat-0300 |
| qwen3-14b | 9/10 | 9/10 | - |
| qwen3.5-9b | 9/10 | 6/10 | disk-15, uk-service-friday-2300, pl-konserwacja-sat-0300 |

To repeat it: `python benchmarks/retention.py docs/local-llm`.

**Two scores above were given by older, softer rules** (#774). They are not
changed; this is what the stored answers show:

- *Tools:* the scenario `t10-parallel` asks for two files, but one call was
  enough. gemma4-12b asked for only one of them, so by the present rule it has
  12/14 instead of 13/14. The other five models asked for both.
- *Pipeline:* for mimo-v2.6-9b one of the 20 passed questions is an error
  message (`Max turns (50) exceeded`, the Ukrainian question without an answer).
  By the present rule it has 19/26.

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
> `ip-monitor` fact could never match. All six rows above are such runs: the
> best possible score in them is 9, so read "8/10" as "8 of 9". This cannot be
> recounted from the stored files (each rerun is its own ticket); new runs are
> scored out of 10 again.

Rows are added as runs are made; each run is its own ticket, and the report is
also posted as a comment on that ticket.
