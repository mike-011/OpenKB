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
   expected value is present). The unanswerable question per language is
   the fabrication check (#216): it passes only when the CLI exits 0 with
   a non-empty answer carrying a refusal signal in one of the four bench
   languages (deterministic marker phrases — no LLM judge); naming a
   checked page is not fabrication as long as the answer refuses.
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
= 15GB), date forms (2026-11-30 = 30 ноября 2026 = 30 listopada 2026 — a month
name counts only in date position, directly beside a number; the modal "may"
never becomes a 5), times
(02:00 = 2:00); a fact matches when its tokens sit inside ONE sentence;
word needles match by substring (covers RU/UK/PL/EN word forms and compound
tokens like «щопʼятниці»); dotted-quad addresses stay ONE token and match
exactly, like numbers (192.168.0.137 ≠ 192.168.0.1); a page citation matches the file stem as a whole
page name (wikilink, path or bare mention) — a stem inside a longer name
(`backup-rotation-policy`) is not a citation; scoring reads the CLI's stdout
only — log noise on stderr never flips a verdict; the add step is judged by
its `Summary:` line (exit 0, `Failed: 0`, Added + Skipped = all fixtures) —
the word "added" never decides. Sabotage-proven: inverting the matcher
fails the judge tests.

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
    --label mimo-v2.6-9b-reqctx32768 --out docs/local-llm/ollama
```

- `--provider ollama_chat` → `/api/chat` (model tag as-is)
- `--provider openai` → `<api-base>/v1/chat/completions` (llama.cpp llama-server,
  llama-swap facade, any OpenAI-compatible server)

Sampling protocol (#220): temperature 0 and a fixed `--seed` (default 0) on
every request the suite controls — the direct tools payloads and the fixture
KB's `generation:` config passthrough on the query path. `--repeat` scores
every measured item N times (min 3 — `--repeat <3` is rejected) and the
report shows per-item `passed/runs` cells next to the stable-pass score.
The `openkb add` compile step exposes no sampling params (the CLI has no
passthrough there), so wiki generation runs at the provider default;
`--repeat` is what quantifies that variance.

`--ctx N` is the **requested** context (directory suffix `-reqctx{N}`): it is
applied only to the tools group's Ollama `/api/chat` calls (`options.num_ctx`).
The pipeline group runs the real `openkb` CLI, whose LLM calls cannot receive
request options, and OpenAI-compatible requests carry no ctx knob — so every
group the flag did not reach says **"not applied"** in the report (per-group
`ctx:` line, and the header value is marked `(requested)`). Contexts of runs
published before this fix are clarified in their `report.md` headers (#219).

Output: `docs/local-llm/<provider>/<label>/results.json` + `report.md`
(UTC date/time and the OpenKB git SHA pinned — results are only comparable
within one harness version). Reports live per model under `docs/local-llm/`;
the leaderboard table is `docs/local-llm/README.md` — including the
**Hallucination** column (canary N/M, 0 best; `--groups` defaults to
`tools,pipeline,context-recall,canary`).

Output hygiene (rule #77): every stored string is scrubbed before writing —
URL credentials are dropped and hosts/IP literals are rewritten to the
approved placeholder `192.168.0.203` (`benchmarks.model_suite.mask_endpoint`).

Harness self-tests: `tests/test_model_suite.py` (mocked transport) — including
one fixture self-check per control fact: a fact that cannot match its own
source fixture can never be retained (#217) — and `tests/test_canary.py`
(hallucination judge).
