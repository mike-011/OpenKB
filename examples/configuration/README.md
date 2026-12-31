# Configuration & setup

Everything that controls how OpenKB talks to your LLM lives in two places:
`.openkb/config.yaml` (model, language, tuning) and a `.env` file (your API key).

---

## Install

This fork is not published to PyPI (the `openkb` name there is the upstream
project), so install it from this repository:

```bash
pip install "openkb @ git+https://github.com/mike-011/OpenKB.git"
```

This gives **no web interface**. For it, install the release file, see
[Install](../../README.md#install).

If `openkb` isn't found *after* a successful install, the console-script directory
isn't on your `PATH` (e.g. `pip --user` installs to `~/.local/bin`) — add it to
`PATH`.

---

## 1. Initialize a knowledge base

```bash
mkdir my-kb && cd my-kb
openkb init
```

`init` is interactive in a terminal and prompts for three things:

- **Model** — in LiteLLM `provider/model` format. OpenAI models can drop the
  prefix (`gpt-5.4`); others need it (`anthropic/claude-sonnet-4-6`,
  `gemini/gemini-3-flash-preview`).
- **LLM API key** — hidden input; if you provide one it's written to `.env` with
  `0600` permissions. Press Enter to skip and set it later.
- **Language** — the output language for your wiki, chosen from the list:
  `en` (English), `ru` (Russian).

Skip the prompts entirely with flags — handy in scripts:

```bash
openkb init --model anthropic/claude-sonnet-4-6 --language en
openkb init -m gpt-5.4 -l ru
```

> **Non-interactive (pipes/CI):** when stdin isn't a terminal, `init` does not ask
> for the model or the language. It still asks for the API key and reads one line
> for it. So give the model and the language as flags, and an empty line for the
> key: `echo | openkb init -m gpt-5.4 -l en`
>
> Do not pipe a model name or a language: a line that is read for the key question
> is saved to `.env` as `LLM_API_KEY`. If the script is started from a terminal,
> the key question is asked on that terminal and the pipe is not read: press Enter
> there to skip.

The model and language that `init` offers come from the global defaults in
`~/.config/openkb/global.yaml`, or are the built-in ones. Only a value you type or
pass as a flag is written to `.openkb/config.yaml`. The rest is left out, so a later
change of the global defaults reaches the knowledge base.

`init` creates: `raw/`, `wiki/{summaries,concepts,entities,sources/images}`,
`wiki/AGENTS.md`, `wiki/index.md`, `wiki/log.md`, `.openkb/config.yaml`, and a
`.gitignore` that keeps `.env` — where API keys and refresh tokens land — out
of version control.

---

## 2. `.openkb/config.yaml` reference

The file `init` writes is small; everything else is optional. This is the shipped
[`config.yaml.example`](../../config.yaml.example), verbatim:

```yaml
model: gpt-5.4                   # LLM model (any LiteLLM-supported provider)
language: en                     # Wiki output language (ISO 639-1 code)
pageindex_threshold: 20          # PDF pages threshold for PageIndex

# Optional: one OpenAI-compatible LLM gateway in front of every model of this
# knowledge base. See "Behind a unified LLM gateway" in examples/configuration/README.md.
# gateway_api_base: https://gateway.example.com/v1

# Optional: cap concurrent LLM calls during ingest (PageIndex indexing and
# concept/entity compilation — they never overlap, so one setting covers
# both). Lower it if you hit provider rate limits or "too many open files" on
# large PDFs. Omit to let each stage apply its own default.
# concurrency: 5

# Optional: the context length of your model, in tokens. Write here the number
# that you set on your model server, or a smaller one. This is a limit inside
# OpenKB CE only: it is never sent to the server and changes nothing there.
# Longer documents, questions and chats are refused with a message that names
# this option. At least 8192, no upper limit. Omit it for no limit; most cloud
# models do not need it. See "Context length of a local model" in
# examples/configuration/README.md.
# context_length: 65536

# Optional: whether the LLM agents (query, chat, lint, skill) may call tools
# in parallel. Leave it UNSET (commented out) to keep OpenKB's per-agent
# defaults. Setting it applies the SAME value to every agent:
#   true    allow parallel tool calls
#   false   force sequential tool calls
#   null    don't send the setting at all (use the provider default) — REQUIRED
#           for Amazon Bedrock Claude, which rejects the request when
#           parallel_tool_calls is sent at all (any value). See #175.
# parallel_tool_calls: null

# Optional: override the entity-type vocabulary used for entity pages.
# Omit this key to use the default 7 types
# (person, organization, place, product, work, event, other).
# entity_types:
#   - person
#   - organization
#   - dataset
#   - model

# Optional: LLM / LiteLLM tuning. Keys are forwarded to LiteLLM; `timeout` and
# `extra_headers` apply per request, the rest are set as litellm.<key>.
# litellm:
#   timeout: 1200          # per-request timeout (s); raise for slow local backends (Ollama)
#   drop_params: true      # let LiteLLM drop params a provider rejects (e.g. Ollama)
#   # num_retries is not a knob here: retries follow docs/llm-retry-policy.md
#   extra_headers:         # extra HTTP headers some providers need (e.g. GitHub Copilot)
#     Editor-Version: vscode/1.95.0
#     Copilot-Integration-Id: vscode-chat

# Optional: Ollama-specific tuning for local models (issue #205).
# Only applies when model is an ollama/... or ollama_chat/... model.
# ollama:
#   timeout: 300              # per-request timeout (s) for Ollama models.
#                             # Default 300. Raise for slow local hardware
#                             # (e.g. 12B models on a single GPU may take
#                             # 60-130s per tool-calling turn).
#                             # Falls back to litellm.timeout, then to 300.
#   tool_call_retries: 3      # max retries when a model hallucinates a tool
#                             # name (e.g. calls 'get_topics' instead of
#                             # 'read_file'). Default 3. Increase for very
#                             # small models that need more correction.
#
# Optional: enable detailed per-file debug logging without passing `-v` on
# every command. Each processed file gets its own log at
# logs/<file-name>.<ext>.log (created next to raw/, sources/, wiki/) with the
# full LLM request/response dump and tracebacks; the console keeps showing
# only the normal status lines and WARNING+ messages. Handy for unattended
# batch `add` runs where you only want to dig into the log after a failure.
# Credential values (API keys, Authorization headers) are redacted and the
# file is created 0600, so a kept failure log never persists secrets.
# debug: true

# Optional: raw/ inbox hygiene for `openkb add` (issue #192). When true, a
# file under raw/ is deleted after a FULLY successful add ("added") — never
# on a skip/duplicate, a partial compile or a failure; never outside raw/;
# and never the registered raw artifact the registry's raw_path points at.
# Empty directories are pruned under raw/ only (hidden ones are spared).
# Must be a real YAML bool — the string 'false' is rejected as invalid and
# treated as false (nothing is deleted).
# auto_delete_added_files: true
```

A key without a value (`language:`), with `null` or with an empty text (`""`) is not
set: the global setting counts, or the default. Only `parallel_tool_calls` differs, see
the table.

| Key | Default | What it does |
| --- | --- | --- |
| `model` | `gpt-5.4` | LLM used for all compile/query/chat work. |
| `language` | `en` | Language the wiki is written in. |
| `languages` | unset | Languages a page can be read in, for example `[en, ru]`. Without `language` the wiki is written in the first one. See [Reading in several languages](#reading-in-several-languages). |
| `pageindex_threshold` | `20` | PDFs with this many pages **or more** take the long-doc (PageIndex) path; shorter ones go through the short-doc path. To say "never", write `.inf`; the web interface shows it as 1000000000. An empty value, also `""`, is not set and does not mean never. Any other value that is no number counts as never, with a warning. See [`pageindex-cloud/`](../pageindex-cloud/). |
| `gateway_api_base` | unset | Upstream for every model of this KB, for an OpenAI-compatible gateway. Wins over `OPENAI_API_BASE` and `OLLAMA_API_BASE`. See [Behind a unified LLM gateway](#behind-a-unified-llm-gateway). |
| `concurrency` | `null` | Caps concurrent LLM calls OpenKB makes during ingest — both PageIndex's indexing of a long document and OpenKB's own concept/entity compilation. The two never run at once for the same document, so one setting covers both. Lower it if you hit provider rate limits or "too many open files" on large PDFs. `null` lets each stage apply its own default. |
| `parallel_tool_calls` | unset | Whether the LLM agents (query, chat, lint, skill) may call tools in parallel. Unset keeps OpenKB's per-agent defaults; `true`/`false` force allow/sequential for every agent; `null` omits the setting (provider default). **Amazon Bedrock needs `null`** (see below). |
| `entity_types` | 7 defaults | Custom vocabulary for entity pages, in any alphabet: letters, digits, spaces, `_`, `-` and the apostrophe (`’`, `ʼ` and `` ` `` are written as `'`, also in the answer of the model). Other characters are dropped. `other` is always kept. |
| `debug` | `false` | Enable per-file debug logging to `logs/<file>.log` (see below) without needing `-v` on every command. |
| `litellm:` | – | A pass-through block for LiteLLM. See below. |
| `ollama:` | – | `timeout` and `tool_call_retries` for `ollama/` and `ollama_chat/` models. |
| `auto_delete_added_files` | `false` | **Destructive.** `openkb add` deletes a file under `raw/` after it was added completely; never after a skip, a partial compile or a failure, and never outside `raw/`. Must be a real YAML boolean. |

### Reading in several languages

```yaml
languages: [en, ru]
```

The wiki is written in one language: `language`, or the first of `languages` when
`language` is not set. Links, search, answers and checks use that text.

Over each page the web interface shows a switch with the languages of the list. A page is
translated when somebody opens it in another language for the first time; that is one
request to the model of the knowledge base for about two pages of text, and it takes a
while. After that the translation is there at once, until the page changes. So an added
document costs nothing more, and you pay only for pages that are read. Links, code and
formulas stay as they are.

The list can also be set in the settings of the knowledge base in the web interface. Over
REST, `lang` chooses the language:

```bash
curl -X POST http://127.0.0.1:7566/api/v1/page \
  -H "Content-Type: application/json" \
  -d '{"kb": "my-kb", "path": "concepts/attention", "lang": "ru"}'
```

The answer holds the text, its `language` and all `languages` of the page. The converted
text of a document (`sources/`) is always in its own language. Only the original of a page
can be edited. Translations are kept in `.openkb/translations/`; you can delete this folder
at any time.

### Debug logging

`openkb -v <command>` and `debug: true` in `config.yaml` both turn on
OpenKB's DEBUG logging (full LLM request/response text, stage tracebacks).
They differ in scope and destination:

- `-v` is a one-off, process-wide flag for any command: DEBUG records from
  `openkb.*` loggers are printed on the console. The one exception is
  `openkb add`, which keeps the console at WARNING+ and routes the DEBUG
  detail to per-file logs instead (see the next bullet) — a batch add's
  LLM request/response dump would drown the status lines.
- `debug: true` in `.openkb/config.yaml` is sticky per-KB, and only affects
  `openkb add` (including a directory/batch add and the REST API's `/add`).
  For each file being added, OpenKB writes a fresh `logs/<file-name>.<ext>.log`
  (e.g. `logs/report.pdf.log`) next to `raw/`, `sources/`, `wiki/` — the
  console still only shows the normal `Adding: ...` / `[OK]` / `[ERROR]`
  status lines and any WARNING+ message, never the DEBUG detail. This keeps a
  large batch `openkb add some-dir/` readable while still letting you dig
  into exactly why an individual file failed afterward. The log is deleted
  automatically once the file's outcome is exactly `"added"` (a fresh,
  successful compile) or `"skipped"` (a dedup hit that never ran the
  pipeline) — both have nothing left to debug. It is kept only on `"failed"`,
  the whole point of turning this on, so you can inspect it after the batch
  finishes. The file is created owner-only (`0600`), and credential values
  (API keys, `Authorization` headers) are redacted to `***` before anything
  is written — a kept failure log never persists secrets (#242).

### Context length of a local model

A model server cuts a request that is longer than its context, often without an
error. The wiki then gets pages made from a piece of the document. To prevent
this, set the length on the server and write the same number into
`context_length`. OpenKB CE never sends the number to the server and does not
set it there.

1. Set the length on the model server:

   | Server | Where to set it | Where to check it |
   |---|---|---|
   | Ollama | The context length slider in the settings of the app, or `OLLAMA_CONTEXT_LENGTH=65536 ollama serve` | Column `CONTEXT` of `ollama ps` while the model is loaded |
   | llama.cpp | `llama-server -c 65536 ...` | `n_ctx` of a slot at `/slots`; with several slots (`-np`) a slot can have less than `-c` |
   | LM Studio | *Context Length* in the load settings of the model, or `lms load <model> --context-length 65536` | The load settings of the loaded model |

   Ollama uses only 4096 tokens by default on a graphics card with less than
   24 GiB. That is too little for OpenKB CE.

2. Write the same number into `.openkb/config.yaml`:

   ```yaml
   context_length: 65536
   ```

What the number does:

- **A document that does not fit is refused when it is added**, before any
  request to the model. The message names the size, the limit and the option. The
  file is counted as `skipped`, and nothing of it is stored. After a folder, the
  refused files are listed under the summary. The web page shows the reason under
  the name of the file.
- **What counts.** The context holds the document, the instructions around it and
  the answer. OpenKB CE keeps 4096 tokens free for the answer and the steps after
  the first one. The number of tokens is a rough estimate, because the tokenizer
  of the model is usually not available, so 10% more is kept free. With 65536 a
  document may have about 55,000 tokens, with 32768 about 26,000, with 8192 only
  about 3,700, all with the instructions (`wiki/AGENTS.md` is a part of them).
  For Llama 2 and Code Llama a document may have about a fifth less, because they
  need more tokens for the same text.
- **Counting makes no connection.** The tokens are counted on your machine with
  files that come with LiteLLM. See "Files that LiteLLM fetches on its own" below.
- **A long PDF** (`pageindex_threshold`) is not sent as a whole. PageIndex reads it
  in pieces: groups of pages of up to about 20,000 tokens, and chapters of up to 11
  pages. The PDF is refused when its largest piece does not fit, so long PDFs need
  a context of about 27,000 tokens or more. PageIndex may leave a longer chapter in
  one piece. This is seen only while it works; the PDF is then refused after the
  indexing and nothing of it is stored. With PageIndex Cloud the pieces do not
  count, because your model does not read them.
- **Documents that are already in the knowledge base** stay as they are when you set
  or lower the number. `openkb recompile` reports an error for one that no longer
  fits and keeps its pages.
- **Questions and chats** that become too long are refused with the advice to ask a
  narrower question or to start a new chat.

To add a refused document, split it, or raise the length on the server and in
`config.yaml`.

### Files that LiteLLM fetches on its own

OpenKB CE starts LiteLLM with `LITELLM_OFFLINE_MODE=true`. Requests to your model
are not affected, with the exception in the last point. LiteLLM then does not download:

- a tokenizer from huggingface.co to count tokens for Llama models and Replicate
  (it uses an estimate);
- its table of models with prices and context sizes, and its list of beta headers
  for Claude models (it uses the copies in its package, which are as old as the
  installed version);
- the file `config.json` of a `huggingface/` model from huggingface.co, which it would
  read for a token limit. OpenKB CE does not use that number; set `context_length` if
  you want a limit;
- the chat template of a model from huggingface.co, for providers that take one text
  instead of a list of messages: `replicate/`, `sagemaker/`, `petals/`, `predibase/`,
  `triton/`, `text-completion-codestral/`, `watsonx_text/` with gpt-oss and some
  `bedrock/invoke/` models. The texts of the messages are then joined with spaces, without marks for the
  roles, unless LiteLLM has a template for the model in its package (Llama 3 has one).
  Answers can be worse than with the template. Where the provider also has a chat
  interface, use that one: `watsonx/` or `sagemaker_chat/` need no template.

For most models behind `watsonx_text/`, LiteLLM builds no prompt at all, also when downloads are allowed, and would send an empty `input`. OpenKB CE then sends the texts of the messages joined with spaces, without marks for the roles. This fallback takes only text. To keep the roles of the messages, use `watsonx/` with the same model.

To allow these downloads, set `LITELLM_OFFLINE_MODE=false` in the environment of the
process before you start `openkb` or the API server. It does not work in a `.env`
file or in the `litellm:` block: both are read too late. The table of models needs a
second variable: the command line and the API server keep the packed table unless you
also set `LITELLM_LOCAL_MODEL_COST_MAP=false`. That variable alone fetches nothing.

A Python program that imports `openkb` gets both variables too, for its own use of
LiteLLM as well, unless it has set them before.

### Providers that do not use only api_base

Neither `api_base` in the `litellm:` block nor an address passed with each call
moves every request to another host. See
[Providers that do not use only api_base](../../PRIVACY.md#providers-that-do-not-use-only-api_base)
in the privacy policy for the difference between these settings and the hosts that
the providers use. To send every model call to one OpenAI-compatible gateway, set
`gateway_api_base`.

### The `litellm:` block

OpenKB forwards this block to LiteLLM so you can tune anything LiteLLM supports —
you set it, LiteLLM uses it. Two keys are special:

- `timeout` and `extra_headers` are applied **per request** (they're needed on
  every call).
- Every other key (`drop_params`, `ssl_verify`, …) is set on the
  `litellm` module as a process-wide global. When you take a key out of the block
  while `openkb watch` runs, the next batch of files uses LiteLLM's own value again.

Over REST only `timeout`, `extra_headers` and `api_base` count, because the server works
for many knowledge bases at once.

`num_retries` is the exception to "you set it, LiteLLM uses it": OpenKB's
compile calls retry under one fixed policy (3 provider calls per LLM call,
see `docs/llm-retry-policy.md`) and clear `litellm.num_retries` before
calling, because LiteLLM's own retry tier needs a package OpenKB does not
install and would turn a transient 5xx into a hard failure.

#### Slow local runtimes (Ollama, LM Studio, llama.cpp)

Local inference can be slow — on a Mac running **LM Studio**, a single compile
call can take minutes, and the **default request timeout will abort it** (this is
the usual cause of failures with local runtimes). Raise `timeout` (in seconds).

`timeout` is the longest silence, for each attempt. Compiling reads the answer
while it is written, so there an answer that keeps coming is not cut off, however
long it takes. Measured with LiteLLM 1.115.1:

| Request | Without `timeout` |
|---|---|
| Compiling a document, indexing a long PDF | 600 s |
| Question (`openkb query`) with an Ollama model | 300 s (`ollama: timeout`) |
| Question with another provider | 600 s |

A request is tried three times, and a document that failed once more from the
start. So a model server that takes requests and never answers can hold one
document for up to an hour. If your model is fast, a lower value, for example
`timeout: 120`, shows a dead server sooner. A server that is not running at all
is noticed at once.

Add `drop_params` for backends that reject OpenAI-only params (e.g. Ollama):

```yaml
model: ollama/llama3.1     # or your LM Studio / llama.cpp model id
language: en
litellm:
  drop_params: true
  timeout: 1200            # raise further (e.g. 3600) for large local models
```

#### GitHub Copilot / ChatGPT-subscription providers

These need extra headers and use OAuth (no API key):

```yaml
model: github_copilot/gpt-4o
language: en
litellm:
  extra_headers:
    Editor-Version: vscode/1.95.0
    Copilot-Integration-Id: vscode-chat
```

#### OpenRouter response caching

When your `model` is an `openrouter/*` model, you can opt into OpenRouter's
[Response Caching](https://openrouter.ai/docs/guides/features/response-caching):
identical-payload requests come back in ~80–300 ms with **zero token billing**.
That's a direct win on the compile-retry path (a failed `add` re-runs every
summary/plan/concept call with the same prompts) and on repeated `lint` / dev
iteration. Send the cache headers via `extra_headers`:

```yaml
model: openrouter/anthropic/claude-sonnet-4.5
language: en
extra_headers:                  # top-level, or nested under `litellm:` — both work
  X-OpenRouter-Cache: "true"
  X-OpenRouter-Cache-TTL: "600" # optional, 1–86400s (OpenRouter default 300)
```

It's opt-in by design: responses are stored on OpenRouter, so leave it off for
zero-data-retention / regulated content. Only `openrouter/*` models read these
headers; other providers ignore them.

---

### Models that do not receive tools

`openkb query`, `openkb chat`, the semantic lint and skills use tools to read the wiki and
to write results. Some providers receive none of these tools from LiteLLM, and the model
would answer without them. OpenKB CE stops such a request before it is sent and says
which provider it is:

- `replicate/` and `custom/`: the tools are never sent.
- Other providers: with the default settings LiteLLM refuses a request with tools to a
  model that does not support them. With `litellm: {drop_params: true}`, which OpenKB CE
  also turns on when it runs an Ollama model, LiteLLM would drop the tools instead.
  Examples are `anthropic_text/`, `perplexity/sonar-small-online`, `sagemaker/` and
  `watsonx_text/`. Whether tools are supported can depend on the model, not only on
  the provider. Use the chat interface of a provider where there is one, for example
  `anthropic/`, `sagemaker_chat/` or `watsonx/`.

Adding documents needs no tools, so `openkb add` still works with these models. For
questions and chat choose a model that supports tools, or send the request through a
unified gateway (`gateway_api_base`) whose model supports them.

## Behind a unified LLM gateway

Some deployments send every LLM call through one OpenAI-compatible gateway,
which owns routing, failover and the provider keys, with local and cloud
models behind it. OpenKB CE then needs one base URL, one key and the gateway's
model names.

`.openkb/config.yaml`:

```yaml
model: openai/local/qwen3-8b     # the gateway receives local/qwen3-8b
gateway_api_base: https://gateway.example.com/v1
```

`.env` (in the knowledge base, or `~/.config/openkb/.env`):

```bash
LLM_API_KEY=your-gateway-key
```

- Every model call goes to `gateway_api_base`, in the OpenAI protocol, whatever the model
  name starts with. The name says only what the gateway receives:

  | `model` | The gateway receives |
  |---|---|
  | `openai/local/qwen3-8b` | `local/qwen3-8b` (a leading `openai/` is removed) |
  | `anthropic/claude-sonnet`, `mistral/…`, `gemini/…`, `openrouter/…` | the full name, with the prefix |
  | `ollama/llama3` or `ollama_chat/llama3` | `ollama/llama3` |
  | `qwen3-8b`, `local/qwen3-8b` | the name as written |

  If the name on the gateway itself starts with `openai/`, write `openai/` twice.
- Calls go to `<gateway_api_base>/chat/completions`. The exception is a name that LiteLLM
  knows as a model of OpenAI's Responses API only, such as `gpt-5.4-pro`,
  `gpt-5-codex` or `o1-pro`: it goes to `<gateway_api_base>/responses`, because OpenAI does
  not serve it over chat completions. If your gateway has no such path, give the
  model a name of its own there, for example `cloud/codex`. Over REST, with
  `USE_LITELLM_PROXY` on in the environment of the server, such a name goes to
  `<gateway_api_base>/chat/completions` instead: LiteLLM would send it to its proxy.
- For a name with `huggingface/` in front, LiteLLM also reads the public model card
  from `huggingface.co`, but only with `LITELLM_OFFLINE_MODE=false`. It sends the model
  name there, no key and no text.
- To move to a cloud backend, change only the name, for example
  `model: openai/cloud/claude-sonnet`.
- `gateway_api_base` applies to this knowledge base only and wins over
  `OPENAI_API_BASE` and `OLLAMA_API_BASE` from any `.env` file or the shell.
  This includes a base saved through the REST or Workbench settings.
  In the settings of the knowledge base in Workbench, the address field then shows
  the address in force and cannot be edited; the same holds for an address of the
  `litellm:` block that counts for the model. Remove that setting from
  `.openkb/config.yaml` to edit the field again. A login in such an address, and all
  values after a `?`, are shown as `***`; with an `@` after the host only the scheme
  is shown. The requests use the full address.
  `GET /api/v1/kb/config` names the setting in `api_base_setting`. If the model does
  not use the address of the `litellm:` block, the field stays editable and the
  settings say so (`api_base_block_ignored`).
- `gateway_api_base` also wins over the settings of LiteLLM that send requests elsewhere:
  the proxy switch (`USE_LITELLM_PROXY=true` with `LITELLM_PROXY_API_BASE`, or
  `use_litellm_proxy` in the `litellm:` block) and, in the `litellm:` block,
  `model_fallbacks` and `model_alias_map`. They are ignored for this knowledge base, and
  the log says so once. Set up other models and names on the gateway. To use a LiteLLM
  proxy as the gateway, write its address into `gateway_api_base`.
- `LLM_API_KEY` is sent to `gateway_api_base` only. It is not copied to the key variables
  of other providers. Without `LLM_API_KEY` the gateway gets `OPENAI_API_KEY`.
- `gateway_api_base` must be an `http://` or `https://` URL without a user name or a
  password in it; anything else is an error.
  The host is logged once per run, with a warning if a base from the
  environment or the saved settings is being ignored.
- `api_base` inside the `litellm:` block is another setting: the address of the model's
  own provider, in the protocol of that provider. It counts on the command line and over
  REST, before the addresses in `.env` and in the environment. A few providers do not use it
  (`replicate/`, `bytez/`, `sagemaker/`, `microsoft_365_copilot/`, `github_copilot/`,
  `chatgpt/`); the command line warns then and says where the requests go. For `bedrock/`
  the variable `AWS_BEDROCK_RUNTIME_ENDPOINT` comes first.
  `gateway_api_base` wins over it. An `api_base` at the top level of
  `config.yaml` is not a setting; it is ignored with a warning that names
  `gateway_api_base`.
- Your key is sent to whatever `gateway_api_base` names. This is by design: open only
  knowledge bases you trust, and read `config.yaml` and `.env` before using one that
  someone else gave you. OpenKB CE names the host once per run and never blocks, also
  for an address from the `litellm:` block or from the `.env` of the knowledge base, and
  on the command line for a proxy and a switched-off certificate check. See
  [A knowledge base decides where your data goes](../../SECURITY.md#a-knowledge-base-decides-where-your-data-goes).

- A gateway does not stop the loggers of LiteLLM. `litellm: {success_callback:
  [langsmith]}`, and the same with `failure_callback` or `callbacks`, sends copies of
  requests and answers to the logger, on the command line. This is a feature, for example
  for your own tracing, and what is set there is your responsibility: a knowledge base
  from someone else can name a logger and, in its `.env`, the host of the logger. The
  notice names the loggers; `athina` also gets your key. The API server does not use the
  `litellm:` block, so it sends no copies.

## 3. API keys & providers

Set one universal key and OpenKB routes it to the right provider based on your
`model`. The shipped [`.env.example`](../../.env.example):

```bash
# OpenAI:    LLM_API_KEY=sk-...
# Anthropic: LLM_API_KEY=sk-ant-...
# Gemini:    LLM_API_KEY=AIza...
LLM_API_KEY=your-key-here
```

`openkb init` and the web interface write a key so that it is read back unchanged. Let them do
it if the key has other characters than letters, digits, `-` and `_`. By hand, put such a key
in single quotes, with `\'` for each single quote in it and `\\` for each backslash:

| Key | Line in `.env` |
|---|---|
| `abc #def` | `LLM_API_KEY='abc #def'` |
| `a'b` | `LLM_API_KEY='a\'b'` |
| `a\b` | `LLM_API_KEY='a\\b'` |

Without the quotes, ` #` and everything after it is lost. `'a'b'` and `'abc\'` are read as no key
at all. A key with `${NAME}` in it cannot be written to `.env`: the name is replaced, with quotes too.

- **Provider auto-detection:** `model: anthropic/claude-sonnet-4-6` → your
  `LLM_API_KEY` is exported as `ANTHROPIC_API_KEY` automatically.
- **OAuth providers** (`chatgpt/*`, `github_copilot/*`) need **no** key — OpenKB
  won't warn about a missing one.
- **PageIndex Cloud** uses a separate `PAGEINDEX_API_KEY` (see
  [`pageindex-cloud/`](../pageindex-cloud/)).
- **Amazon Bedrock** (`model: bedrock/...`) authenticates with AWS credentials,
  not `LLM_API_KEY`. Put them in `<kb>/.env` (LiteLLM/boto3 read them from the
  environment); `LLM_API_KEY` isn't needed:

  ```bash
  # <kb>/.env
  AWS_ACCESS_KEY_ID=...
  AWS_SECRET_ACCESS_KEY=...
  AWS_REGION_NAME=eu-central-1
  ```

  ```yaml
  # <kb>/.openkb/config.yaml
  model: bedrock/eu.anthropic.claude-sonnet-4-6
  parallel_tool_calls: null   # REQUIRED for Bedrock Claude: sending
                              # parallel_tool_calls at all (any value) makes
                              # LiteLLM send a malformed tool_choice that Bedrock
                              # rejects (#175). null tells OpenKB to omit it.
                              # Write it as bare `null` — not `None` or "null".
  ```

- **Local LLM auto-detect** (no key, no `OPENAI_API_BASE`): if the effective
  `model` is explicitly local (`ollama/...`, `ollama_chat/...`) — or you opt
  in with `OPENKB_LOCAL_AUTODETECT=1` — OpenKB probes `127.0.0.1` (Ollama
  `:11434`, OpenAI-compatible `:8081`/`:8080`) and uses the first server that
  answers with a valid service body. The probe never runs for cloud models
  without the opt-in, and never when a cloud credential is set anywhere —
  shell, `<kb>/.env` or the global `.env` — because a probed base is never
  paired with a cloud key (#238). The opt-in does **not** override this.
  A cloud credential is:
  - any `*_API_KEY` variable (`OPENAI_API_KEY`, `ANTHROPIC_API_KEY`,
    `LLM_API_KEY`, …), except `PAGEINDEX_API_KEY` (not an LLM key) and
    `OLLAMA_API_KEY` (the local provider's own key);
  - `AWS_SECRET_ACCESS_KEY`, `AWS_SESSION_TOKEN`, `AWS_BEARER_TOKEN_BEDROCK`,
    `AZURE_AD_TOKEN`, `AZURE_CLIENT_SECRET`, `GOOGLE_APPLICATION_CREDENTIALS`,
    `HF_TOKEN`.

  When a credential blocks a probe that a local model or the opt-in asked
  for, OpenKB logs one warning naming the variable (never its value). To use
  a local server next to cloud credentials, set `OPENAI_API_BASE` (or
  `OLLAMA_API_BASE` for Ollama models) to its address explicitly.

**Where keys are read from** (first match wins, existing env always respected):

1. your shell environment
2. `<kb>/.env`
3. `~/.config/openkb/.env` (a global key shared across all your KBs)

The command line reads no other `.env` file: not one of the current folder
outside the knowledge base, and not one near the installed package. The
libraries it uses do not read one either: OpenKB CE sets
`PYTHON_DOTENV_DISABLED=1` for itself and for the programs it starts.

The LLM endpoint (`OPENAI_API_BASE`) follows the same order, and every call
of one `openkb` command uses the one endpoint it resolves to: exporting
`OPENAI_API_BASE` in the shell overrides `<kb>/.env` for that run. For an
`ollama/...` / `ollama_chat/...` model, `OLLAMA_API_BASE` — when set in any of
the three places — wins over `OPENAI_API_BASE`; it is ignored for every other
provider.

On the command line `OPENAI_API_BASE` counts for OpenAI and Ollama models and
for a few other providers (`lm_studio/`, `litellm_proxy/`, `xinference/`,
`ai21/`). For a model such as `groq/...` or `mistral/...` no request goes to that
address, and a warning says so when the variable is in `<kb>/.env`. To send
every model to one address, set `gateway_api_base` in `config.yaml`. The REST
server uses `OPENAI_API_BASE` for every model.

The REST server (`openkb-web`) is one process for many KBs, so there the
first two swap: `<kb>/.env`, then the server's environment, then the global
`.env`. The server environment is the default and a KB's own file overrides
it for that KB.

> **Do not start the server inside the folder of a knowledge base.** The `.env` of that
> folder then is the environment of the server and counts for **all** knowledge bases:
> its key, its addresses, its proxy. The server log says so in one line at the start. See
> [SECURITY.md](../../SECURITY.md#a-knowledge-base-decides-where-your-data-goes).

The server also reads the `.env` of the folder it is started in, and no other
one: not a `.env` in a folder above it, and not one of a checkout when it is
started from another folder. A knowledge
base created in the web interface does not get a copy of that file: its own
`.env` holds only the key and endpoint typed for it, so a key changed on the
server reaches it. To use such a knowledge base from the command line too, put
the key in `~/.config/openkb/.env`. Knowledge bases made before this change
still have the copy; remove the lines you do not need from their `.env`.
Creating one in the web interface does not change the default knowledge base
of the command line, unless there was none.

OpenKB merges rotated tokens into `<kb>/.env` in place — comment lines in that
file survive the merge — and refuses values containing line breaks, because
the file is line-oriented.

---

## 4. Where is "the KB"?

Most commands need to know which KB they act on. Resolution order:

1. `--kb-dir /path/to/kb` (or `OPENKB_DIR=/path/to/kb`) — explicit override.
2. Walk up from the current directory looking for a folder with
   `.openkb/config.yaml`.
3. The global default registered by `openkb use <path>` (stored in
   `~/.config/openkb/global.yaml`).

A folder is a KB only if it has `.openkb/config.yaml`. An `.openkb/` folder
without this file does not count, so your own skills in `~/.openkb/skills/` do
not turn the home folder into a KB. `openkb init` works in such a folder, but it
refuses when the folder has a document list (`.openkb/hashes.json`) or a wiki: this
is a KB that lost its settings. Put `.openkb/config.yaml` back; an empty file is
enough.

```bash
# Run a query against a specific KB from anywhere
openkb --kb-dir ~/research-kb query "what changed in v2?"

# Make one KB the default, then forget about paths
openkb use ~/research-kb
openkb status        # now resolves ~/research-kb from any directory
```

---

Next: [`commands/`](../commands/) — the everyday ingest-and-query loop.
