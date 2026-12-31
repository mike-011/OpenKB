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
   tool JSON in plain content), or `none`. "Parallel reads" (`t10-parallel`)
   needs a call for each of the two files in one answer. Before #774 one call to
   any file passed, so older runs were judged by a softer rule. Arguments that
   are not a JSON object fail the scenario.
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
   **Limits of the marker check** (`benchmarks/refusal.py`): it reads the
   whole answer for a listed phrase or stem, so (a) a correct refusal in a
   wording that is not listed is scored as a failure — the list was widened
   in #389 and will need widening again when a model words it differently —
   and (b) a fabricated answer that also contains a marker could pass,
   because a phrase list cannot tell what the marker refers to. Since
   #398 the fabrication check also rejects an answer that states a
   concrete value after a copula or a colon — a token mixing letters and
   digits, as in «The router password is admin123. No data loss is
   expected when changing it.» (`refuses` in `benchmarks/refusal.py`).
   What stays open: an invented value that is not introduced that way
   («admin123 is the router password. Not specified.»), a value of
   letters only or digits only («the password is swordfish»), a Polish
   «to» sentence written without diacritics, and a quoted value («the password is `swordfish`»). The pipeline's
   unanswerable score is therefore a lower bound on fabrication, not a
   proof of its absence; read the stored `answer_excerpt` before quoting
   it. The canary group is less exposed to (b): there any number or
   capitalised name outside the fixture facts counts as fabricated even
   when the answer refuses.
3. **context-recall** — fact retention ("no information lost" in wiki
   generation): each of the 10 control facts must survive `add` and live on
   a page that the model wrote: in `wiki/summaries/`, `wiki/concepts/` or
   `wiki/entities/`. `wiki/sources/` (a copy of the input), `wiki/log.md`,
   `wiki/index.md` and all other folders do not count. Runs made before #773
   counted `sources/` and `log.md` too (see "Counting stored runs again").
   Shares the pipeline's KB build.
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
= 15GB), date forms (2026-11-30 = 30 ноября 2026 = 30 listopada 2026 =
November 30th, 2026 — a month name counts only in date position, directly
beside a day or year number, and the number may carry an English ordinal
suffix; lowercase "may" after a number is the month only when another number
follows, so "Phase 2 may take 14 days" yields no 5 while "2 May" and
"2 may 2026" do), times
(02:00 = 2:00); a fact matches when its tokens sit inside ONE sentence;
word needles match by substring (covers RU/UK/PL/EN word forms and compound
tokens like «щопʼятниці»); dotted-quad addresses stay ONE token and match
exactly, like numbers (192.168.0.137 ≠ 192.168.0.1; a longer dotted number
such as 192.168.0.1375 or 192.168.0.137.5 is not that address, while a
trailing full stop, `:port` or `/24` does not break the token; any four-part
dotted number — `1.2.3.4` — is one token); a page citation matches the file stem as a whole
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

## Third-party documents

`benchmarks/thirdparty/` holds 60 documents in 24 languages that other people
kindly shared, with questions. Credits and licences are in its `README.md`. The
suite does not use them yet (#468).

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

**Your own settings are not used and not changed** (#781). Both this suite and
the multilingual benchmark run the `openkb` commands with an empty home folder
of their own: no `~/.config/openkb` (global settings, saved keys, list of
knowledge bases) and no `OPENKB_*` variables. If the model server needs a key
for the pipeline groups, put it into the environment as `LLM_API_KEY`; a key
saved in `~/.config/openkb/.env` is not read. If `openkb init` fails, the run
stops with its message.

**Errors are not answers** (#774). An HTTP error, a timeout, a reply without a
message or a failed `openkb` command counts as an error of that one item: the
item is not passed, its text is not judged, and the run goes on. Each group
stores `errors`, and the report shows the number next to the score. A canary
question without any answer is left out of the total of **Hallucination N/M**,
so a server that is down gives `0/0`. For context recall, `errors` is the number
of passes in which `openkb add` failed. The finished tools group is saved before
the pipeline starts. If the run stops later, the report says "not complete" and
why, and the exit code is not 0. An unknown name in `--groups` is refused.

Sampling protocol (#220; scoped per group since #389): temperature 0 and a
fixed `--seed` (default 0) are **sent** as follows, and the report prints one
`sampling:` line per group saying so — there is no run-wide claim:

| Group | temperature / seed |
|---|---|
| tools | sent on every request (the suite builds each payload) |
| pipeline, canary, context-recall | not applied — these groups run the `openkb` CLI, which adds no sampling parameter to a request (#668) |

The wiki and the answers of these groups come from the model server's default
sampling. To fix it for a run, set it on the model server (an Ollama Modelfile
with `PARAMETER temperature 0`, or `llama-server --temp 0 --seed 42`). Pipeline
and canary runs published before #668 sent temperature 0 and the seed on the
query step; keep that in mind when you compare them with newer runs. "Sent" is
what the suite controls; whether a server honours
a seed is up to the provider. `--repeat` is the run-wide part: every measured
item is scored N times (min 3 — `--repeat <3` is rejected), the report shows
per-item `passed/runs` cells next to the stable-pass score, and that repeat —
not the pins — is what bounds the variance of wiki generation. A report
rendered from a `results.json` without these keys says `sampling: not
recorded` instead of omitting the line.

`--ctx N` is the **requested** context (directory suffix `-reqctx{N}`): it is
applied only to the tools group's Ollama `/api/chat` calls (`options.num_ctx`).
The pipeline group runs the real `openkb` CLI and the suite does not pass
`--ctx` to it, and OpenAI-compatible requests carry no ctx
knob — so every
group the flag did not reach says **"not applied"** in the report (per-group
`ctx:` line, and the header value is marked `(requested)`). Contexts of runs
published before this fix are clarified in their `report.md` headers (#219).

Output: `docs/local-llm/<provider>/<label>/results.json` + `report.md`
(UTC date/time and the OpenKB git SHA pinned — results are only comparable
within one harness version). Reports live per model under `docs/local-llm/`;
the leaderboard table is `docs/local-llm/README.md` — including the
**Hallucination** column (canary N/M, 0 best; `--groups` defaults to
`tools,pipeline,context-recall,canary`).

Output hygiene (rule #77): every stored string is scrubbed before writing,
after judging (`benchmarks/scrub.py`; `mask_endpoint` / `mask_stored` are also
importable from `benchmarks.model_suite`). Rewritten to the approved
placeholder `192.168.0.203`:

- every URL host (IP literal or hostname); URL credentials, the query string
  and the fragment are dropped — keys travel there — while port and path are
  kept. JSON-escaped (`http:\/\/…`) and percent-encoded (`http%3A%2F%2F…`)
  URLs are handled the same way;
- bare IPv4/IPv6 literals, including one at the end of a sentence and an
  IPv4-mapped IPv6 address;
- `host='name'` / `host=name` / `'host': 'name'`, and `name:port` (a dotted
  name with any port; a single-label name with a 4–5 digit port; either after
  the word "host", as in `Cannot connect to host name:11434`).

Two things to know when reading a stored excerpt:

- **Over-masking is accepted.** A four-part dotted number cannot be told from
  an address, so `version 1.2.3.4` is stored as `version 192.168.0.203`; a
  word followed by a 4–5 digit number (`retries:1000`) is stored as a host
  unless the word is a common key name (`port`, `seed`, `ctx`, …). The
  fixture address itself is masked too: an answer that said `192.168.0.137`
  and one that said another address are stored alike — the verdict was
  computed before masking and is the record.
- **Some identifiers are out of reach.** A bare single-label host name with
  no port and no `host=` key (`lookup hogwarts failed`) cannot be told from a
  word; a dotted host name with no port and no "host" in front cannot be told
  from a file name; a name ending in a source-file suffix (`cli.py:852`) is
  read as file and line; a secret inside a URL *path* stays with the path.
  Read `add_err_excerpt` before publishing a run that failed to connect.

Ordinary text is left alone: `tests/test_x.py::test_name` and `std::string`
are not IPv6 literals, and punctuation around a URL is kept.

Harness self-tests: `tests/test_model_suite.py` (mocked transport) — including
one fixture self-check per control fact: a fact that cannot match its own
source fixture can never be retained (#217) — and `tests/test_canary.py`
(hallucination judge). Focused files added by #389:
`tests/test_model_suite_dates.py` (ordinal dates, modal "may"),
`…_sampling.py` (per-group sampling lines), `…_canary_runs.py` (canary ×
repeat aggregation and the `main()` end-to-end run), `…_refusal.py` (shared
fold, refusal wordings), `…_quads.py` (exact address tokens) and
`…_scrub.py` (endpoint scrubber). Slices: `tests/test_model_suite_slices.py`.

## Running in slices

A full run of the suite takes hours. It can be done in slices, each with a time
budget, and an interruption costs at most the step that was running (#1042):

```bash
python benchmarks/model_suite.py \
    --model mimo-v2.6:9b --provider ollama_chat \
    --api-base http://192.168.0.203:11434 \
    --label mimo-v2.6-9b-reqctx32768 --out docs/local-llm/ollama \
    --work ~/bench-work/mimo --max-seconds 900
```

Give the same command again until the report no longer says "not complete".
The slices add up to the `results.json` and `report.md` of one uninterrupted run.

- **`--work DIR`** holds `state.json` with the result of every finished step, and
  one knowledge base for each pass (`pass-1/kb`, `pass-2/kb` ...). It stays on disk
  until you delete it. Keep it outside the repository and do not publish it.
  Without `--work` a temporary folder is used. It is removed when the run is
  complete; after an interruption it stays, and its name is printed.
- **`--max-seconds N`** is the time budget of this start: 300 for 5 minutes, 900
  for 15, 18000 for 300. The step that reaches the budget is finished, then the
  state is saved and the exit code is 0. A question is a short step. `add` is one step
  for all ten documents and can take longer than a small budget.
- **`--only LIST`** does only these steps in this start: a group (`canary`), a pass
  (`pipeline/2`) or a step (`pipeline/2/add`, `canary/3/c03-en-dambldor`).
  What a step builds on is done too: a question needs `init` and `add` of its pass.
- **`--list`** shows the names of all steps and which are done.
- **`--drop LIST`** leaves a test out of the run from now on, in every pass:
  `pipeline/en-disk-15`, `tools/t06-list`. All other results stay, and the report
  names what was left out.
- **`--redo-errors`** opens the steps again that ended with an error of the connection or
  a timeout, and stops. The next start without it does them. With an `add` the questions
  of that pass are opened too. Every earlier error stays in the report. It needs `--work`,
  and `--only` limits it. A command that ran into the limit of an hour is not opened.

The groups `pipeline`, `context-recall` and `canary` share the knowledge base of a
pass. Its steps are `pipeline/N/init`, `pipeline/N/add` and `context-recall/N/facts`.

**A partial run is never shown as complete.** `results.json` has the key `stopped`,
and the report says "not complete", why, and how many steps are done. A group is
published only when all its passes are finished.

**Runs are never mixed.** The model, provider, address, `--ctx`, `--seed`, `--repeat`,
`--groups`, the `openkb` command, and the code of the suite and of OpenKB CE with its
pinned dependencies must be the same in every slice. If one differs, the start is
refused and the difference is named. So do not update the checkout during a run, and
use `--drop` instead of editing the list of questions. A second start in a folder that
is in use is refused too. The run also stops when the wiki of a pass was
changed after its `add`.

**After an interruption** (Ctrl-C, `kill`, a crash) the same command does the
interrupted step again and no finished one. An interrupted `add` goes on in the same
knowledge base: `openkb` takes back the half-added document and skips the finished
ones. The report then says that the time of `add` covers only the last part.

**Errors of the connection are tried again:** connection refused or lost, HTTP 502, 503
and 504, and timeouts, after 30 and after 120 seconds. Every such error is kept in the
state, and the report names the steps that needed another attempt. If the last attempt
fails too, the error is the result of the step, as before, and the next steps are
tried only once until one gets an answer. If the server cannot be reached at all and
`--work` is given, the run stops with exit code 1 and the step stays open; a step that
meets no server in two starts gets the error as its result. Other errors and wrong
answers are never tried again, nor is a command that ran into the limit of an hour.

**An `add` that meets a server which is down stays open.** The run stops with exit code
1, no question of the pass is asked, and the next start goes on with the `add`, however
often this happens. A timeout or HTTP 504 is different: the model can be too slow for a
document. After three attempts it is the result, and the questions follow. If it was the
server after all, use `--redo-errors`.

`add` is repeated as a whole: next to a document that met such an error, one that failed
for another reason gets a second chance too.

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
`seed` and `repeat`, and in each group `sampling_applied`: a pipeline run whose
queries got the pins is another series than one where they did not. The settings
`temperature`, `seed` and `repeat` arrived with the repeat protocol: absent on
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

The tool reads the verdicts as they are stored. In a run made before #773 a
control fact can be stored as retained only because of the copy of the input,
so against a newer run it can show up as lost. Count the older run again (next section) before you blame the model.

## Counting stored runs again

```bash
python -m benchmarks.recount docs/local-llm
```

It judges every stored run by the present rules, without a model, and prints the
stored and the new score of tools, pipeline and context recall, with the items
that changed. Tool calls and the pages of each fact are stored in full. Of an
answer only the last 600 characters are stored. A question that they do not
decide keeps its stored verdict and is counted under "Not decidable"; the
leaderboard marks such a pipeline score with `*`. `tests/test_leaderboard.py`
compares every score of the leaderboard with this count.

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

## Document pack

`benchmarks/pack/` holds invented documents in several languages, built from one
template, with questions and expected facts. CI adds them to a knowledge base
with a faked model (`tests/test_document_pack.py`). The suite above does not use
them; the benchmark below does. How to add a language: `benchmarks/pack/README.md`.

## Multilingual benchmark

`benchmarks/multilingual.py` adds the document pack to one knowledge base with
the real `openkb` CLI and asks questions with known answers:

```bash
python -m benchmarks.multilingual --model mimo-v2.6:9b \
    --api-base http://192.168.0.203:11434 --work ~/bench-work --out ~/bench-results
```

- **Core, once:** six documents and seven questions. Markdown, Word, HTML, plain
  text, a long PDF, and a rule that replaces an older one.
- **Per language:** one page and three questions: a fact from the page, a fact
  from an English document, and a question without an answer.
- **Time limit:** `--limit-minutes`, 90 by default. The step that is running is
  stopped too. The report lists everything that was not reached as "not run".
- **Continue:** start it again with the same `--work` directory. Finished steps
  are kept and steps that broke are repeated. The limit counts the time of all
  starts together, so give a higher one to continue after it was reached.
- **Context length:** `--context-length`, 65536 by default. It limits what OpenKB
  sends and is recorded in the report. It is not sent to the model server: set
  the same length there.
- **Sampling:** not applied. The benchmark runs the `openkb` CLI and sets no
  sampling parameters, and the report says so. For repeatable runs, set
  temperature and seed on the model server (an Ollama Modelfile with
  `PARAMETER temperature 0` and `PARAMETER seed 42`, used as `--model`, or
  `llama-server --temp 0 --seed 42`).
- **Scoring** needs no judge model. The expected text must be in the answer, a
  question without an answer must be refused, and the answer must be in the
  language of the part. The language check counts frequent words, so a very short
  answer is not checked.

The core contains documents of other authors (`benchmarks/thirdparty`). Use a
model server of your own for this benchmark, not a public service.

Its results are not part of the published leaderboard. Tests:
`tests/test_multilingual_benchmark.py`.
