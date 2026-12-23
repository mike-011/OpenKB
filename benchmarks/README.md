# Benchmarks — model comparison suite (#60)

One task set × one harness (OpenKB) × N models → comparable results.

## Groups (matrix v2 — EN/RU/UK/PL)

Languages: English, русский, українська, polski — native-level prompts (PL
strings verified by a native-level editor pass). Metrics follow community
norms: answer citation = RAGAS *faithfulness*, fact retention = *context
recall* / Summarization Content Units (SCU, Nenkova & Passonneau), expected
values = FActScore-style *atomic facts*. All checks are deterministic —
no LLM judge (privacy by design).

1. **tools** — raw tool-call structure against the model's native API
   (Ollama `/api/chat` or OpenAI-compatible `/v1/chat/completions`):
   14 scenarios, EN/RU/UK/PL, Cyrillic and Polish-diacritics prompts, exact
   filenames with digits, multi-turn follow-up, parallel reads, and no-tool
   false-positive checks. Each tool call is graded as `structured` (real
   `tool_calls` slot), `text-json` (the known small-model failure mode:
   tool JSON in plain content), or `none`.
2. **pipeline** — the real `openkb` CLI on a fixed fixture KB (10 docs —
   incl. the 2 canary entities, 10 control facts incl. UK/PL sources):
   `init` → `add` → 26 questions (5
   facts × EN/RU/UK/PL + UK/PL-specific questions + 1 unanswerable per
   language). Two independent scores per answer: **Cited** (faithfulness —
   the expected page is cited) and **Facts** (answer correctness — the
   expected value is present).
3. **context-recall** — fact retention ("no information lost" in wiki
   generation): each of the 10 control facts must survive `add` and live on
   a real wiki page (not just the index). Shares the pipeline's KB build.
4. **canary** — hallucination canaries (#79): fictional entities from the
   approved name pools (mixed footballer / Harry-Potter names — «Serhio
   Ramosh», «Germiona Makgonagall») with control facts that CONTRADICT
   plausible training data (a footballer who plays quidditch for Puddlemere,
   a witch who drives tram route 37), plus one unanswerable variant per
   language about «Zlatan Dambldor» — a fictional entity NOT in the
   fixtures at all. 12 questions (2 entities × EN/RU/UK/PL + 4
   unanswerable); correct answer = exactly the fixture facts, cited.
   Scores: **Hallucination N/M (lower is better)** and Canary pass X/M.

Judge rules (deterministic): NFKC + lowercase; unit synonyms (15 GiB = 15 ГБ
= 15GB), date forms (2026-11-30 = 30 ноября 2026 = 30 listopada 2026), times
(02:00 = 2:00); a fact matches when its tokens sit inside ONE sentence;
word needles match by substring (covers RU/UK/PL/EN word forms and compound
tokens like «щопʼятниці»). Sabotage-proven: inverting the matcher fails the
judge tests.

Hallucination judge (deterministic, #79): a *detail* is any number token or
any capitalized non-sentence-initial word (wiki-link spans stripped first).
A detail passes only inside the **answer-detail allowlist** = the entity's
fixture-fact needle alternates + its name stems, checked per entity with
substring matching so inflected forms («Рамоша», "Germionie") stay allowed.
Everything else — real clubs, awards, real-biography bleed-through like
"Sergio Ramos" — is a fabricated detail; `Hallucination N/M` counts answers
with ≥1 fabricated detail (lower is better). Unanswerable canaries
additionally require a refusal: an asserting answer about a nonexistent
entity is hallucination by definition. Sabotage-proven: disabling the
allowlist check fails 5 judge tests (red 5/19 → green 24/24).

## Usage

```bash
python benchmarks/model_suite.py \
    --model mimo-v2.6:9b --provider ollama_chat \
    --api-base http://192.168.0.203:11434 --ctx 32768 \
    --label mimo-v2.6-9b-ctx32768 --out docs/local-llm/ollama
```

- `--provider ollama_chat` → `/api/chat` (model tag as-is)
- `--provider openai` → `<api-base>/v1/chat/completions` (llama.cpp llama-server,
  llama-swap facade, any OpenAI-compatible server)

Output: `docs/local-llm/<provider>/<label>/results.json` + `report.md`
(UTC date/time and the OpenKB git SHA pinned — results are only comparable
within one harness version). Reports live per model under `docs/local-llm/`;
the leaderboard table is `docs/local-llm/README.md` — including the
**Hallucination** column (canary N/M, 0 best; `--groups` defaults to
`tools,pipeline,context-recall,canary`).

Harness self-tests: `tests/test_model_suite.py` (mocked transport),
`tests/test_canary.py` (hallucination judge).

## Comparing two runs

A re-run only means something as a delta against the previous one. `compare_runs.py`
reads two `results.json` files and reports what moved:

```bash
python benchmarks/compare_runs.py \
    --baseline docs/local-llm/ollama/qwen3-14b-ctx32768/results.json \
    --candidate runs/qwen3-14b-judge-fix/results.json \
    --out runs/compare-qwen3-14b
```

It writes `diff.json` (machine-readable) and `report.md` (human-readable) with
per-group score deltas, item flips, the fabrication check before and after, and
a verdict:

- **comparable** — model, context window, provider and sampling settings match,
  the item sets match, and no change is left unexplained;
- **suspicious** — something moved that the judge does not explain, or single
  items are present on one side only. Attribute it before publishing;
- **not-comparable** — a different model, context window, provider or sampling
  setting, or a group of the baseline with no results in the candidate; that is
  a new series, not a delta.

The metadata that must match is `model`, `ctx`, `provider`, `temperature`,
`seed` and `repeat`. The last three arrived with the repeat protocol: absent on
both sides is a match (the published runs predate them); recorded on one side
only is a difference — so a single-pass run against a `--repeat N` run is read
and diffed correctly but is `not-comparable`. `api_base` is not compared (it is
masked before it is stored) and neither is the label.

What "explained" means depends on the harness, because the judge lives in it.
`harness_sha` is reported and is **not** a gate:

| harness SHA | rule (printed in the report) | excused |
|---|---|---|
| identical | harness identical: no flip can be attributed to the judge | nothing — every item flip is unexpected |
| differs | harness differs: unanswerable flips are attributable to the judge change | unanswerable items whose refusal verdict changed |
| missing or `unknown` on either side | treated as "differs", and called out | as above |

"Unanswerable items whose refusal verdict changed" are: a pipeline question
marked `unanswerable` whose `correct` changed; and an unanswerable canary whose
`refusal` changed while neither side invented a detail (`canary_verdict` uses
the same refusal markers as the pipeline judge; invented details are judged by
the fixture-fact allowlist, which a judge fix to the refusal check does not
touch). Tool scenarios, control facts, answerable questions and answerable
canaries are never excused. Excused items are listed in the report and in
`diff.json` under `excused_changes`; the rest under `unexpected_changes`.

So a before/after pair across a judge fix can be `comparable`, and a model
that starts fabricating under an unchanged judge cannot.

Missing data is never "no change". The report has a **Coverage** section and
`diff.json` carries `coverage`, `missing_items`, `missing_groups`, `added_items`
and `added_groups`, each listing items by name:

| what differs between the item sets | verdict |
|---|---|
| a group of the baseline has no results in the candidate | `not-comparable` |
| single items missing from, or added to, a group both runs have | `suspicious` |
| a group only the candidate has (e.g. `canary` was not run before) | reported, verdict unchanged |

A group whose `score` is not the number of its items read as passing is listed
under `inconsistent_groups` and makes the verdict `suspicious`: it means the
file and this reader disagree about a field name (which would hide every flip
in that group), or the file was edited by hand.

An item on one side only is never counted as a flip. The optional `canary`
group is compared whenever either run carries it: score row, per-item flips and
the hallucination count before and after.

Both result schemas are read, in either position. A single-pass `results.json`
keeps `correct`, `grounded` and `latency_s` on the item. A `--repeat N` run
keeps the stable verdict and `passed_runs` / `retained_runs` on the item and the
single-pass rows under `runs`; for those the tool treats `correct` and `grounded`
as true only when true in every run and takes latency as the mean over runs.
Per-run counts appear next to each flip (`runs 3/3 -> 1/3`), in the score table
(`runs 70/78`) and in `diff.json` under `run_counts`, including items whose
count moved without flipping the stable verdict.

`--strict` turns "suspicious" and "not-comparable" into a non-zero exit, for CI.
The tool only reads the two `results.json` files; it writes nothing outside `--out`.

`diff.json` is at `"schema": 2`. Every key of schema 1 is still there (`meta`,
`scores`, `flips`, `fabricated`, `unexpected_changes`, `missing_items`,
`missing_groups`, `latency_s_median`, `verdict`). What changed:

- pipeline items are keyed by language plus the **full** question text
  (`en:What is ...?`); schema 1 cut the text at 60 characters, which could merge
  two questions with a long shared prefix. A key that occurs twice in one run
  gets ` #2`, ` #3`, ...;
- new keys: `harness`, `attribution_rule`, `excused_changes`, `coverage`,
  `added_items`, `added_groups`, `inconsistent_groups`, `run_counts`, `canary`
  (`null` when neither run has the group);
- `meta` has rows for `provider`, `temperature`, `seed` and `repeat`, and every
  row has `gate` (`harness_sha` is listed with `"gate": false`);
- `scores` and `flips` get a `canary` entry when either run has the group, and a
  score row carries `runs_passed` / `runs_total` for a repeat-schema run.

Tests: `tests/test_compare_runs.py`.
