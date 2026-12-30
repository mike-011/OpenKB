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

- ☁️ mimo-v2.6-flash — 13/14 · 22/26\* · 8/10 (reference)
- 🟢 qwen3-14b — 13/14 · 22/26\* · 9/10 — on par with the cloud model!
- ⚡ mimo-v2.6-9b (llama.cpp) — 13/14 · 19/26\* · 9/10 — leads the local models
- ⚡ ministral — 14/14 · 10/26\* · 7/10 — flawless tool calls
- 🟡 gemma4-12b — 12/14 · 9/26\* · 7/10
- 🟡 ornith-9b — 13/14 · 8/26 · 8/10 (run of 2026-12-24)
- 🟡 qwen3.5-9b — 13/14 · 6/26\* · 6/10

| Model | Runtime | Tools (14) | Pipeline (26) | Retention (10) | Hallucination (0 best) | Notes | Report |
|---|---|---|---|---|---|---|---|
| _v2 matrix (EN/RU/UK/PL), rerun on 2026-11-23_ | | | | | | | |
| mimo-v2.6-flash | cloud (Ollama Cloud) | 13 | 22\* | 8 | — | reference for speed and quality | [report](cloud/mimo-v2.6-flash-ctx32768/report.md) |
| ministral-3-14b-q4km | llama.cpp | 14 | 10\* | 7 | — | flawless tool calls, weak citations | [report](llama-cpp/ministral-3-14b-q4km-ctx32768/report.md) |
| mimo-v2.6-9b | llama.cpp | 13 | 19\* | 9 | — | leads the local models | [report](llama-cpp/mimo-v2.6-9b-ctx32768/report.md) |
| gemma4-12b | Ollama | 12 | 9\* | 7 | — | facts are right, skips citations | [report](ollama/gemma4-12b-ctx32768/report.md) |
| qwen3-14b | Ollama | 13 | 22\* | 9 | — | second only to the cloud model on answers | [report](ollama/qwen3-14b-ctx32768/report.md) |
| qwen3.5-9b | Ollama | 13 | 6\* | 6 | — | tools fine, answers weak | [report](ollama/qwen3.5-9b-ctx32768/report.md) |
| _v2 matrix (EN/RU/UK/PL), run of 2026-12-24, harness `b901265`_ | | | | | | | |
| ornith-9b | Ollama | 13 | 8 | 8 | — | facts are right, citations weak; context 262144 ✓ (first rung of the ladder, 28 tok/s) | [report](ollama/ornith-9b-ctx32768/report.md) |

**The scores were counted again on 2026-12-26 (#773, #806)** by the present
rules, as far as the stored `results.json` files allow. No model was run again, and those
files are unchanged. ornith-9b was counted again by the same rules on 2026-12-27
(#940). To repeat it: `python -m benchmarks.recount docs/local-llm`.
Bold: the number changed.

| Model | Tools (14) | Pipeline (26) | Retention (10) | Pipeline questions not decidable (`*`) |
|---|---|---|---|---|
| mimo-v2.6-flash | 13 | 22 | 9 → **8** | 17 |
| ministral-3-14b-q4km | 14 | 10 | 9 → **7** | 1 |
| mimo-v2.6-9b | 13 | 20 → **19** | 9 | 13 |
| gemma4-12b | 13 → **12** | 9 | 9 → **7** | 3 |
| qwen3-14b | 13 | 22 | 9 | 5 |
| qwen3.5-9b | 13 | 7 → **6** | 9 → **6** | 1 |
| ornith-9b | 13 | 9 → **8** | 9 → **8** | 0 |

`*` **The pipeline score cannot be counted again in full.** Only the last 600
characters of an answer are stored. A question that they do not decide keeps its
old verdict; the last column says how many. The old check was softer for these
questions, so a marked score can be too high. For mimo-v2.6-9b one kept question
is a failed one that could pass today (the English one about the router).

Why the numbers changed:

- **Tools, gemma4-12b, 13 → 12:** the scenario `t10-parallel` asks for two
  files. The model read one, and one call was enough then (#774).
- **Pipeline, mimo-v2.6-9b, 20 → 19:** the answer to the Ukrainian question
  about the router password is an error text, `Max turns (50) exceeded`.
- **Pipeline, qwen3.5-9b, 7 → 6:** the answer to the Polish question about the
  router password is empty. An empty answer passed then (#216).
- **Pipeline, ornith-9b, 9 → 8:** the answer to the Polish question about access
  for a new employee names no page. The old check took the word
  "onboardingowy" for the page `onboarding.md`.
- **Retention, five models:** the score also counted `wiki/sources/`, a copy of
  the input made without the model, and `wiki/log.md`. Now a fact counts only on
  a page the model wrote (`summaries/`, `concepts/`, `entities/`):

| Model | Facts on no page of the model |
|---|---|
| mimo-v2.6-flash | pl-konserwacja-sat-0300 |
| ministral-3-14b-q4km | backup-2-gen, pl-konserwacja-sat-0300 |
| mimo-v2.6-9b | - |
| gemma4-12b | uk-service-friday-2300, pl-konserwacja-sat-0300 |
| qwen3-14b | - |
| qwen3.5-9b | disk-15, uk-service-friday-2300, pl-konserwacja-sat-0300 |
| ornith-9b | uk-service-friday-2300 |

The report of qwen3-14b said "add: ok", but its log says `Added: 7` and
`Failed: 1`: one of the eight documents failed. The report says so now (#873).
Its scores are not changed.

**Harness commits.** The rows above come from five harness versions, recorded
as `harness_sha` in each `results.json`, so they are not strictly comparable.
Four of them (`c3c0a8b`, `9328525`, `a79a414`, `b901265`) are pull request
commits that a squash merge left out of the branch history. To check one out, fetch those
pull requests first:

```bash
git fetch origin refs/pull/78/head refs/pull/85/head refs/pull/137/head
```

The **Hallucination** column (#79): N/M is the share of answers with at least
one invented detail beyond the facts in the fixtures (the #79 canaries; lower
is better). Runs made before the canaries existed show "—", and the column
fills in as new runs are made (each run is its own ticket).

The old v1 results (a single RU/EN matrix) are obsolete; every model is being
rerun for four languages plus context recall (see benchmarks/README.md).

> ⚠️ Note on the Retention column: runs made before the #217 fix were scored by
> a matcher that split an IP address into four number tokens, so the
> `ip-monitor` fact could never match. All seven rows above are such runs: the
> best possible score in them is 9, so read "8/10" as "8 of 9". This cannot be
> recounted from the stored files (each rerun is its own ticket); new runs are
> scored out of 10 again.

Rows are added as runs are made; each run is its own ticket, and the report is
also posted as a comment on that ticket.

## Other measurements

- [Indexing of long PDFs](indexing/README.md): cost and resulting tree per PageIndex version and mode (not part of the model suite).
- [Pictures from tools](pictures/README.md): in which form a picture goes to the model, and the checks to run per host.
- [Speed of the shared local-model instance](shared-instance/README.md): what is normal on the two-card home machine, and the rules for using it.
