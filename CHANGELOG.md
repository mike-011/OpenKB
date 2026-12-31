# Changelog

All notable changes to this fork of OpenKB are recorded here. One section per release,
newest first; the section for a tag is the text of that release.

The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and the
project uses [Semantic Versioning](https://semver.org/) with PEP 440 pre-releases
(`0.6.0rc1` sorts below `0.6.0`).

## [Unreleased]

### Changed

- OpenKB CE reads all pages of a PageIndex Cloud document with one download, also for a
  document of 10,000 pages or more and for an import without a page count.

### Documentation

- `PRIVACY.md` and the configuration guide name the LiteLLM providers that send the text
  or the sign-in to a fixed host although `api_base` names another address (#1034).

### Fixed

- `.xls` files keep the text of error cells such as `#DIV/0!`, as `.xlsx` files do, instead
  of showing an empty cell. Durations in `.xls` and `.xlsx` are written as hours, minutes
  and seconds (`30:00:00`); a long duration in `.xls` was written as a date in 1900 (#1040).
- A model behind `watsonx_text/` gets the text of the messages. For most models LiteLLM sent `"input": null`, so the answer had nothing to do with the document or the question. OpenKB CE now sends the texts of the messages joined with spaces when LiteLLM builds no prompt (#1035).
- Questions, chat, the semantic lint and skills now stop with a clear message when the model would not receive the tools that read the wiki, such as a `replicate/` model. Before, with `drop_params` on, such a model could answer without reading the wiki, and without it the error spoke only of unsupported parameters. Adding documents with these models is unchanged (#1036).
- The commit lint accepts only an actual remote-tracking branch for `--ignore-reachable`, and a single-branch clone gets a fetch command that works; the local pytest run still lints its commits there (#1004).
- Reading the data of a `huggingface/` model makes no connection any more. LiteLLM asked
  huggingface.co for the file `config.json` of the model before a document was compiled and
  after every answer, also when the model ran at another address; only the name of the model
  was sent. OpenKB CE itself did not use the number in that file. PageIndex no
  longer downloads the model table in a Python program that imports `openkb.indexer`. To
  fetch the model table, set both `LITELLM_OFFLINE_MODE=false` and
  `LITELLM_LOCAL_MODEL_COST_MAP=false`; the second alone no longer does it on the command
  line. The larger margin for Llama 2 also covers names like `llama-v2-7b-chat` (#1025).
- Building a request makes no connection to huggingface.co any more. For providers that take
  one text instead of a list of messages (`replicate/`, `sagemaker/`, `petals/`,
  `predibase/`, `triton/`, `text-completion-codestral/`, `watsonx_text/` with gpt-oss,
  some `bedrock/invoke/` models) LiteLLM asked there for the chat template of the model; only the
  name of the model was sent. Now the texts of the messages are joined with spaces, unless
  LiteLLM has a template for the model in its package. An answer can be worse where the
  template was found before; `LITELLM_OFFLINE_MODE=false` brings the download back (#1030).
- An interruption of `benchmarks/model_suite.py` no longer costs hours of finished work.
  `--work` keeps the finished steps and the knowledge bases on disk, the same command goes
  on with the first open step, and `--max-seconds` ends a slice after the running step.
  `--only` does single groups, passes or steps, `--drop` leaves a test out, `--list` shows
  the steps. A partial run says "not complete". A refused or lost connection, HTTP 502 to
  504 and a timeout are tried again up to twice; the report names these steps (#1042).
- Counting tokens makes no connection any more. For a model with `llama-3`, `llama-2` or
  `replicate` in its name, LiteLLM asked huggingface.co for a tokenizer file, also when the
  model ran on the same machine; now it uses an estimate. OpenKB CE sets
  `LITELLM_OFFLINE_MODE=true`, so LiteLLM also no longer fetches its model table when the API
  server starts, nor its list of beta headers for Claude models; it uses the copies in its
  package. `LITELLM_OFFLINE_MODE=false` in the environment allows the downloads again; the
  model table also needs `LITELLM_LOCAL_MODEL_COST_MAP=false`.
  `context_length` keeps a larger margin for Llama 2 and Code Llama (#984).
- The source archive of a release holds only the files that `pyproject.toml` names. A file that
  git ignores outside the root `.gitignore`, such as a private note in `docs/`, could get into
  it. `scripts/check_sdist.py` compares an archive with git before it is published (#1017).
- `openkb add` no longer hangs forever while it retries a model of the Responses API whose
  answer failed while it was read (a server that speaks only the chat API, or a
  `response.failed` event). The failed answer stayed open and could block the next attempt
  with no time limit; now every answer is closed as soon as it is read or has failed (#985).
- An S3 endpoint on the metadata address of AWS over IPv6, of Google Cloud over IPv6 or of
  Alibaba Cloud (`fd00:ec2::254`, `fd20:ce::254`, `100.100.100.200`) is refused on the command
  line and over REST, like a link-local address (#1052).

### Dependencies

- `.xls` files are still read with `xlrd`. `calamine`, which pandas names as the
  replacement, was compared and not taken: it turns plain numbers of Excel 95 files into
  dates and leaves out some results of formulas, both without an error.
  `docs/dependency-pins.md` has the comparison (#948).

## [0.7.0] — 2026-12-29

Released on GitHub only, not on PyPI: install from the release file or by the repository
address; the package is named `openkb`. The release file includes the Workbench (the web
interface); an install by the repository address does not. Since `0.6.0-rc1` (23 December):
the API and configuration sweep (#958, #964, #968), the per-knowledge-base LLM gateway
(#424), S3-compatible endpoints (#526), and the Python tests run in four processes (#831).
`0.6.0` was not released: coming from `0.5`, read the `0.6.0-rc1` section too.

### Changed

- A command that did not do what it was asked for ends with **exit code 1** (was 0 for
  most commands): no knowledge base, unknown document, session or knowledge base name,
  a failed `query`, `chat` or knowledge lint, `recompile` with a document that failed, was
  skipped or stayed partial, `skill eval` with failed grader calls. Answering "no" and
  "nothing to do" stay 0. Check scripts that relied on 0 (#571).

- The API server reports nothing over OpenTelemetry unless `OPENKB_API_TELEMETRY=1` is set.
  `FASTAPI_OTEL_AUTO_CONFIGURE=true` or a provider set up by another library, such as
  LiteLLM with `callbacks: [otel]`, no longer turns it on (#945).
- Only a model name that starts with `ollama/` or `ollama_chat/` (optionally
  after `litellm/`) is treated as an Ollama backend; before, the text anywhere
  in the name did (#423).
- For contributors: the commit lint of a pull request does not check again the commits that
  are already on `main` (`--ignore-reachable origin/main`, #815).

### Added

- `openkb source add s3 --endpoint-url` binds S3-compatible storage — Cloudflare R2, MinIO,
  Hetzner and others — besides Amazon S3; the region defaults to `auto` with an endpoint
  (R2), and the same field is in `POST /api/v1/connectors` and the Workbench form (#526).
- `openkb source add s3` and `POST /api/v1/connectors` warn when the endpoint uses plain
  `http://` to a host that is not local (#745). The Workbench shows the answer of the server
  to a saved cloud source, with this warning, until it is closed (#793).
- `docs/local-llm/shared-instance/`: measured speed of one home machine that runs local
  models, the time of `openkb add` and `openkb query` on it, and how to tell a queue from a
  fault (#980).

### Fixed

- The REST API refuses a key, a model address, a folder or a name that it cannot store,
  with a 4xx and the reason. Most of them ended in a 500, and a model name with half of a
  character made the settings unreadable. A key with `${...}` is refused at init too: it was
  stored and read back as something else (#958).
- Long PDFs added to two knowledge bases at the same time could end the server with a
  segmentation fault. The PDF libraries are used by one thread at a time now; the calls to
  the model still run in parallel (#911).
- `openkb watch` looks through `raw/` again when the system dropped file events, so a document
  is no longer left out in silence (#947).
- A warning names an `.xls` file that its reader could not read and that MarkItDown tries to
  read instead (#947). The Workbench shows it with the result of the upload, and a file that
  nothing could read gets the advice to save it as `.xlsx` (#958).
- The Workbench names the pages that PageIndex Cloud gave no text for, with the result of the
  upload. A sync of a cloud source over REST and in the Workbench shows this warning and the
  one for `.xls` files too. An entity type with half of a character is refused; it made the
  settings unreadable. A folder for knowledge bases below a file is refused, and init
  answers 400 when the server may not write to the folder (#964).
- A `.env` above the installed packages or in or above the current folder is no longer read:
  its `OPENAI_API_BASE` got the key of the knowledge base. The server names such a file at
  start when it holds an `OPENKB_API_TOKEN` that is not used (#672).
- `openkb init` and init over REST write the key and the model address so that they are read
  back unchanged. Of a key such as `abc #def` only `abc` was left. A value that `.env` cannot
  hold is refused before anything is created (#964).
- A 422 of the REST API no longer repeats a key or a whole request. Init without `kb`, or with a
  list as `api_key`, sent the key back in the answer (#964). It names the field and the
  expected type, never the value: a key put in a place not meant for one came back too. Every
  refusal that names a page, a document or a knowledge base shows at most 16 characters of the
  name, else its start and its length. Init showed a long `model` (#968).
- S3 sync no longer reads an answer that is not a complete `ListObjectsV2` listing
  (an HTML page, an empty body, a truncated page without a continuation token) as an empty
  or short bucket; the binding fails and no synced document is removed (#526).
- An S3 endpoint URL with credentials in it is refused before it is parsed, so no part of
  a secret key appears in the error on the command line or in the REST answer (#526).
- The `error` of a sync report — command line, saved status and REST answer — no longer
  carries raw exception text or a server path; the full error goes to the log (#526, #703).
- An S3 endpoint on a link-local address (`169.254.0.0/16`, `fe80::/10`, among them the
  cloud metadata address) is refused on the command line and over REST (#526).
- A source sync over the REST API (`POST /api/v1/connectors/sync`) no longer sets the
  model address, key and headers of its knowledge base for the whole server. Until the
  next restart, questions of other knowledge bases without an address of their own went to
  that address, with their own key (#909).
- Two S3 bindings with the same bucket name at different endpoints and overlapping prefixes
  no longer replace and delete each other's documents: the second one is refused, and two
  that are saved already are not synced until one of them is removed (#742).
- `AWS_ENDPOINT_URL`, `AWS_ENDPOINT_URL_S3` and `endpoint_url` in the AWS config file no
  longer send an Amazon S3 binding to another server, where an empty bucket of the same name
  removed its documents. To read another server, bind it with `--endpoint-url` (#743).
- The refusal of link-local S3 endpoints covers every spelling of an address (`2852039166`,
  `0xa9fea9fe`, octal and short forms) and, at sync, the addresses a host name resolves to
  (#749).
- With a PageIndex key, `openkb add` reads the text of a PDF of more than 10,000 pages from the
  cloud; one request for all pages was refused. When the cloud has no text for some pages, an
  add and an import go on to the last page, and a warning names the missing ones (#958).
- A value in `config.yaml` or `global.yaml` that cannot be used, such as an entity type with half
  of a character, no longer makes the settings unreadable. A warning names the key, the file and
  the way out. What counts instead never sends more data away: with a `pageindex_threshold` that is
  no number, PageIndex is not used for long PDFs, and `.inf` still means never. With a damaged
  `model` nothing is sent; the command line and the REST API (409) say why, and the web interface
  offers a field for a new one (#968).
- A key without a value in `config.yaml` or `global.yaml`, such as `language:` or `model: ""`, is
  not set: the setting below it or the default counts. In `global.yaml` it made the settings
  unreadable, and an empty `known_kbs:` stopped the creation of a knowledge base. What reading
  would refuse is refused before it is stored: a null character in a model, a language or an
  entity type, `true` as `pageindex_threshold`, and such characters in the fields of a cloud
  source, which ended in a 500 (#977).
- A source in `config.yaml` with `prefix: 0` or `endpoint_url: 0`, the number, is not synced any
  more and says why. `0` was read as "not set", so the whole bucket or Amazon S3 was meant.
  Write `'0'` in quotes for a folder of that name, or leave the value empty (#977).
- The Workbench can remove an entry of a cloud source whose name is damaged or missing, or whose
  provider is unknown. Removing one with half of a character in its name ended in a 500 (#977).
- S3 source: a host name that no S3 client accepts (`min_io`, an unreplaced `<ACCOUNT_ID>`)
  is refused when the binding is added; a file name of 122 or more Cyrillic letters no
  longer fails; a server that does not answer is given up after minutes, not a quarter of an
  hour; a redirect gets a clear error; the 512 MiB limit per file holds for S3 too; an entry
  of `config.yaml` that cannot be used is reported instead of left out (#746).
- When a request fails, the error no longer shows the password of a proxy or model address
  that has a login in it: console, logs, REST answers and saved files (#950).
- S3 source: a listing that contradicts itself no longer removes documents; an error shows
  the code of the remote answer only when it is a plain word; every failed sync is saved in
  the status; an unknown host name and a dead port have different errors (#750).
- `gateway_api_base` in a knowledge base's `config.yaml` puts it behind one
  OpenAI-compatible LLM gateway (#423). Every model call goes there, whatever
  the model name starts with, and the key of the gateway goes to no other host. It also
  wins over LiteLLM's proxy switch (`USE_LITELLM_PROXY`), `model_fallbacks` and
  `model_alias_map`, which sent questions past the gateway (#944).
- When model requests go to a host that the knowledge base itself names (`gateway_api_base`,
  the `litellm:` block, its `.env`), one warning per run says which host, on the command
  line and in the server log. It never asks and never blocks (#932). On the command line it
  also names a proxy and a switched-off certificate check from the knowledge base, and the
  right hosts with `USE_LITELLM_PROXY`. A server started inside the folder of a knowledge
  base says so in its log (#937). On the command line the same line names the loggers of
  LiteLLM that the `litellm:` block switches on (`success_callback: [langsmith]`): they get
  copies of requests and answers, also with a gateway (#951). A logger that can get a text
  is always named: also `deepeval` for failed requests, `callbacks` written as a mapping,
  `supabase` in `input_callback`, and an address in `callback_settings` (#974).
- `model: 5` in `config.yaml` is a one-line error instead of a traceback (#937).
- The message about a missing connector library no longer suggests a command that removes
  the web interface (#1008).
- The source archive of a release no longer contains `frontend/node_modules` (#1009).

### Removed

- The `generation:` setting of `config.yaml`. OpenKB CE adds no sampling parameter
  (`temperature`, `top_p`, `seed` and the like) to a request: providers do not accept
  them in one common form, and Ollama ignored the documented form. A `config.yaml`
  that still has the key loads with one warning and the key is ignored. Nothing
  under it is sent any more, also not other request fields that were written there
  (`options.num_ctx`, `keep_alive`, `think`). Set such values on the model server;
  for Ollama: `OLLAMA_CONTEXT_LENGTH`, `OLLAMA_KEEP_ALIVE` or a Modelfile
  `PARAMETER`. A request of a knowledge base without the key is unchanged.

### Dependencies at this tag

- Python direct (163 packages resolved in `uv.lock`): pageindex 0.8.13, markitdown
  0.1.10, trafilatura 2.4.0, click 8.5.1, watchdog 7.1.1, litellm 1.115.1,
  openai-agents 0.30.0, openai 3.76.1, pyyaml 6.0.5, python-dotenv 1.2.4,
  json-repair 0.64.10, prompt_toolkit 3.0.53, rich 15.0.0, portalocker 4.5.0,
  pydantic 2.14.4, pymupdf 1.27.2.3, openpyxl 3.1.5, pandas 3.1.2.
  Extras: fastapi 0.168.4, starlette 1.11.2, uvicorn 0.58.0, python-multipart 0.0.37,
  opentelemetry-api 1.46.2 (web/api); boto3 1.43.124 (s3);
  google-api-python-client 2.204.1, google-auth 2.63.7 (gdrive); msal 1.40.0 (onedrive);
  pytest 9.2.0, pytest-asyncio 1.5.0, pytest-xdist 3.8.0, httpx 0.29.0, ruff 0.17.8,
  mypy 2.5.0 (dev); mutmut 3.10.0 (mutation).
- Frontend direct (exact pins): react 19.3.1, react-dom 19.3.1, react-router 8.5.5,
  vite 8.4.5, typescript 5.9.3, tailwindcss 3.4.19, mermaid 13.0.0, katex 0.19.1,
  zod 4.6.7, @playwright/test 1.66.1.
- Left the Python lock: async-timeout, babel, distro, httpx-sse, justext,
  lxml-html-clean, socksio, tld, tomli, types-requests. 25 packages entered it, among
  them `pytest-xdist` and `execnet` (the four-process test run).

### Upgrade notes

- **Python 3.11–3.13 is required. 3.10 is no longer supported, and 3.14 is not yet**
  (#397, #428).
- The command line reads `.env` only from the knowledge base and `~/.config/openkb/`. Keys
  kept in a `.env` in the current folder or above it are no longer picked up (#672).
- An S3 binding that reached another server through `AWS_ENDPOINT_URL`,
  `AWS_ENDPOINT_URL_S3` or the AWS config file needs `--endpoint-url` now (#743).
- Only a model name that starts with `ollama/` or `ollama_chat/` (optionally after
  `litellm/`) is treated as Ollama (#423).
- A command that did not do what it was asked for ends with exit code 1 instead of 0
  (#571). Check scripts that relied on 0.
- The API server reports nothing over OpenTelemetry unless `OPENKB_API_TELEMETRY=1`
  is set (#945).
- The `generation:` setting of `config.yaml` is removed (#690): the key loads with one
  warning and is ignored; set sampling on the model server.
- The model-suite numbers in `docs/local-llm/` were counted again under the present
  rules (#773, #806, #940); no model was run again — the reports are from the November
  and 23 December runs.

### Known limitations

- S3: tested live against Cloudflare R2; not run against Amazon S3 itself (#1014). The live
  test is read-only: changed or deleted files were not run against a real service (#975).
- Google Drive: not verified against a real Google account (#976, set-up guide #1015);
  tested with stand-ins only. Shared drives are not supported, and Google Docs are not
  exported.
- OneDrive: not verified against a real Microsoft account (#370, #174, set-up guide
  #1016); tested with stand-ins only. SharePoint is not supported.

### Not in this release

- A fresh run of the model suite on this tag with the local models — issue #988.
- The full leaderboard re-run on a pinned harness SHA (#380).

## [0.6.0-rc1] — 2026-12-23

Release candidate, tagged on `dev`. ~30 commits since `0.5.1`: the reviewed
audit work landed, the benchmark judge was repaired, and a tool now diffs two leaderboard
runs.

### Added

- `benchmarks/compare_runs.py` — diff two `results.json` runs, write `diff.json` and
  `report.md`, and return a verdict: `comparable`, `suspicious` or `not-comparable`
  (`--strict` exits non-zero on the last two). A missing item or group counts as lost
  evidence, never as "no change".
- `benchmarks/canary.py`, `benchmarks/refusal.py`, `benchmarks/scrub.py` — the
  hallucination canaries, the shared refusal-marker fold and the endpoint scrubber
  split out of the harness.
- `openkb/agent/retry_policy.py` — one retry policy: one classifier, one backoff, one
  provider-call budget, driven by the real litellm exception classes.
- `openkb/llm_endpoint.py` — one pure LLM-endpoint resolver used by the CLI and the
  REST API.
- `openkb/api_security.py` (host allow-list, bind guard, CSRF Origin check, SPA
  fallback, upload size limit), `openkb/log_redaction.py`, `openkb/entity_types.py`.
- `scripts/commit_lint.py`, `scripts/telegram_send.py`, `scripts/state_repo.py` and
  `tests/contract/` (the suite against the real pinned dependencies).
- Docs: `docs/llm-retry-policy.md`, `docs/connectors-sync.md`,
  `docs/contract-tests.md`, `docs/onedrive-smoke-test.md`.

### Changed

- `openkb add` returns **exit code 1** when any file failed to add (was 0); `-v` prints
  what failed.
- The REST API refuses state-changing requests that carry a foreign `Origin` (default
  ports normalised, CORS headers on the guard's own error responses), narrows the SPA
  fallback, and enforces the upload limit both on a declared `Content-Length` and while
  a chunked body streams.
- Local LLM auto-detection is skipped whenever any `*_API_KEY` is configured; non-local
  models need `OPENKB_LOCAL_AUTODETECT=1`. Non-LLM keys no longer disable detection.
- `publish.yml` is split into an untrusted `build` job and a privileged `publish` job
  (OIDC + GitHub Release, no build steps); it runs on manual dispatch only while the
  fork cannot own `openkb` on PyPI.
- CI checks the merge result on `dev` as well as `main`; dependabot targets `dev` with
  minor/patch groups and individual major PRs.
- Frontend dependencies are exact-pinned, with a production `npm audit` gate.

### Fixed

- Benchmark judge: the unanswerable check requires exit 0, non-empty output and a
  refusal signal (the `correct = True` default is gone); a repeat protocol `--repeat
  N` (N≥3) with temperature 0 and a recorded seed; the canary group combines with
  repeat (a row passes only if every pass passes); dotted-quad addresses stay atomic;
  Polish diacritics and month dates are preserved; ordinal dates (`November 30th, 2026`)
  are no longer read as numbers; stored output scrubs endpoint identifiers; `--ctx`
  scope is reported honestly; the report's sampling line is scoped per group.
- Agent: a retried stream result is reassigned and the attempt boundary marked;
  ungrounded output is replaced only when it parses as tool-call JSON; the prompt
  catalog is capped and refreshed after `/add`; quoted FTS terms are handled.
- Connectors: Google Drive downloads are capped at 512 MiB; OneDrive downloads stream
  and are size-capped; incremental sync propagates deletions with per-source isolation;
  connector SDK adapters are executed against stub modules in tests.
- Notifications: board-watch self-chain removed (ticks are triggered externally), state
  moved to a private state repository, per-message delivery state with `retry_after`-aware
  sends and a retry for a timed-out send; the idle-warning stop date is computed from the
  last activity and stays true on and after the auto-disable day; message bodies stay out
  of the run log; release refs accept only `refs/tags/v…`; CI alerts get the same bounded
  retry as board alerts.
- Rules and CI: commit discipline is linted on the PR title and on the merge result; the
  message lint shares one rule set with the dependency exemption; a blank `PR_TITLE` on
  a push run is treated as absent.

### Security

- Foreign `Origin` rejected on state-changing routes; host allow-list and refusal to
  bind a non-loopback host without authentication.
- `session_id` validated before it is joined into a path; sign-in listener, env merge
  and secret guard hardened.
- Credentials are redacted in per-file debug logs, which are created `0600`; personal
  identifiers dropped from shipped docstrings; Telegram chat and topic ids live in
  repository secrets only.
- es-toolkit raised 1.49.0 → 1.53.1 (GHSA-mc5p-3gj7-h877); 20 transitive frontend
  packages bumped inside existing ranges.

### Documentation

- One canonical rule set (`CONTRIBUTING.md` → `docs/golden-principles.md`) for commit
  types, ticket references and the English-only rule; `AGENTS.md` module map names
  every module; `SECURITY.md` states supported versions; supported Python documented as
  3.10–3.13 with `uv sync --extra dev --extra api --python 3.12`; notification docs
  carry no literal topic numbers.

### Dependencies at this tag

- Python direct (149 packages resolved in `uv.lock`): pageindex 0.3.0.dev3, markitdown
  [docx,pptx,xlsx,xls] 0.1.8b1, trafilatura 2.0.0, click 8.4.0, watchdog 6.0.0,
  litellm 1.98.0, openai-agents 0.17.3, openai 2.44.0, pyyaml 6.0.3, python-dotenv 1.2.2,
  json-repair 0.59.10, prompt_toolkit 3.0.52, rich 15.0.0, portalocker 3.2.0.
  Extras: fastapi 0.139.0, starlette 1.0.0, uvicorn 0.47.0, python-multipart 0.0.29,
  opentelemetry-api 1.45.2 (web/api); boto3 1.43.124 (s3);
  google-api-python-client 2.201.0, google-auth 2.62.1 (gdrive); msal 1.39.0 (onedrive);
  pytest 9.0.3, pytest-asyncio 1.3.0, httpx 0.28.1, ruff 0.9.7, mypy 1.15.0 (dev).
- Frontend direct (exact pins): react 19.2.7, react-dom 19.2.7, react-router 7.18.5,
  vite 7.3.6, typescript 5.9.3, tailwindcss 3.4.19, mermaid 11.17.2, katex 0.18.2,
  zod 4.6.6, @playwright/test 1.65.1.
- `tenacity` left the Python lock (no longer required by the resolved litellm build).

### Upgrade notes

- `openkb add` exit code 1 on a partial add; a client that sends a foreign `Origin`
  (or runs behind a proxy that rewrites it) is refused on state-changing routes;
  local auto-detection is gated as described above.
- Benchmark numbers from before this tag are **not comparable** to numbers after it —
  the judge changed; re-run the suite and diff against the old file with
  `compare_runs.py`.

### Not in this release

- The full leaderboard re-run on the pinned harness (`8face85`) is still to be executed.
- The `openkb/config.py` package split is an open proposal, not landed.

## Earlier releases

- [v0.5.1](https://github.com/mike-011/OpenKB/releases/tag/v0.5.1) — documentation and CI
  hygiene (contribution flow, ticket template, security policy, dependabot config).
- [v0.5.0](https://github.com/mike-011/OpenKB/releases/tag/v0.5.0) — first release after
  the Knowledge Workbench line.

[Unreleased]: https://github.com/mike-011/OpenKB/compare/v0.7.0..dev
[0.6.0-rc1]: https://github.com/mike-011/OpenKB/releases/tag/v0.6.0-rc1
[0.7.0]: https://github.com/mike-011/OpenKB/releases/tag/v0.7.0
