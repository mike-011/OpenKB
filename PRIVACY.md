# OpenKB CE by sysadmins — Privacy Policy

Effective date: 27 December 2026. Changes to this policy are made through pull requests in this repository, so the history of this file is the history of the policy.

OpenKB CE by sysadmins ("OpenKB CE") is open-source software that you run on your own computer or server. The OpenKB CE project does not run a service and has no servers that receive your data. The software collects no analytics or telemetry, and the tracing of the OpenAI Agents SDK is switched off (`set_tracing_disabled(True)` in `openkb/cli.py` and `openkb/api.py`).

## Which OAuth app this policy covers

Google Drive and OneDrive work through an OAuth app whose client id and secret are set in `OPENKB_GDRIVE_CLIENT_ID` / `OPENKB_GDRIVE_CLIENT_SECRET` (Google) or `OPENKB_ONEDRIVE_CLIENT_ID` / `OPENKB_ONEDRIVE_CLIENT_SECRET` (OneDrive). This policy covers the OAuth app registered by the OpenKB CE maintainers under the name "OpenKB CE by sysadmins", and describes what the software does with any client. If you register your own OAuth client (the README explains how), you are the operator of that app; the software behaves as described here.

## What the cloud connectors access

**Google Drive.** OpenKB CE asks for the scope `https://www.googleapis.com/auth/drive.readonly` (`GDRIVE_SCOPE` in `openkb/connectors/gdrive.py`). This scope lets the token read **every file in your Google Drive**, not only one folder. The software itself lists and downloads only the folder you bind with `openkb source add gdrive`, and never creates, changes, deletes or shares files in your Drive.

**Microsoft OneDrive.** OpenKB CE asks for `Files.Read` and `offline_access` (`ONEDRIVE_SCOPE` in `openkb/connectors/onedrive.py`). `Files.Read` lets the token read **every file in your OneDrive**; the software lists and downloads only the path you bind, and never changes, deletes or shares files.

**Amazon S3 and S3-compatible storage** (Cloudflare R2, MinIO and others). OpenKB CE lists and downloads the bucket prefix you bind, with the access keys you give it. It uses Amazon S3, or the server whose address you give with `--endpoint-url`. It never writes to the bucket. With an `http` address the documents travel unencrypted; the command warns about it when the address is not in your own network.

## Where tokens and keys are kept

- After you sign in, the Google or OneDrive refresh token is written to `<kb>/.env` (`OPENKB_GDRIVE_REFRESH_TOKEN`, `OPENKB_ONEDRIVE_REFRESH_TOKEN`) with file mode `0600`. On Windows this file mode does not restrict who can read the file.
- Connector tokens, OAuth client secrets and S3 keys are **read** from three places, in this order: the process environment, `<kb>/.env`, and `~/.config/openkb/.env` (`openkb/connectors/credentials.py`). Whatever you put in any of them is used.
- A model API key that you enter in `openkb init` or in the web interface is stored in `<kb>/.env` or `~/.config/openkb/.env`.
- The software does not write connector tokens or keys into the knowledge base settings or the sync status file, and no token or key is sent to the OpenKB CE maintainers.
- The web interface keeps the server address, its API token and display settings in your browser.

## What is stored on your machine

Documents that you add or sync stay on your machine with no time limit. The knowledge base folder can hold:

- a copy of each original file in `raw/`;
- its converted text and extracted images in `wiki/sources/`;
- summary, concept and entity pages built from it, the page list and the operations log with file names (`wiki/log.md`);
- saved chats and typed chat lines (`.openkb/chats/`, `.openkb/chat_history`), saved answers (`wiki/explorations/`) and lint reports (`wiki/reports/`);
- skills and decks that you generate (`output/`);
- the document registry, the sync status and a search index with a copy of the wiki text (`.openkb/`);
- in a knowledge base that an earlier version made, for a long PDF indexed on your machine: a second full copy in `.openkb/files/` and data in `.openkb/pageindex.db`;
- debug logs in `logs/`, if you switch debugging on. API keys are masked in them.

## What is sent to other services

Your documents and questions go only to services that **you** configure. Their own privacy policies apply to that data. Some model providers also use fixed addresses of their own service; see [Providers that do not use only api_base](#providers-that-do-not-use-only-api_base).

- **The language model provider** you configure (for example OpenAI, Anthropic, or a local Ollama, which sends nothing off your machine):
  - when a document is added or recompiled: its converted text and the wiki pages it is merged with. For a long PDF indexed on your machine, the indexer sends the text too;
  - when you ask a question (`openkb query`, `openkb chat`, the web interface): your question, in a chat also the earlier conversation, and the wiki pages, pages of source documents and **page images** that the model opens to answer;
  - other commands that use the model, such as `openkb lint`, `openkb skill` and `openkb deck`, send wiki content in the same way, sometimes with images.
- **PageIndex Cloud** (`api.pageindex.ai`), only if `PAGEINDEX_API_KEY` is set: a long PDF (at least `pageindex_threshold` pages, 20 by default) is uploaded **as a whole file** to that third-party service for indexing. OpenKB CE deletes the copies that it uploaded: when you remove a document or delete a knowledge base (on the command line or in the web interface), and when an add replaces a document or fails. A document that you imported by its id stays in your account. If a deletion fails, a warning names the document id; delete it in your PageIndex account. An add that is killed can leave its upload there.
- **Google, Microsoft, or your S3 provider**: the requests needed to sign in, to list and download the bound files and to renew tokens.
- **A website**, when you give its address to `openkb add`: the software downloads the page from it.
- **GitHub**, when you run `openkb feedback`: it opens a new-issue page in your browser, filled with your message, the software and Python versions and the operating system.

Counting the tokens of a text or a request makes no connection: it is done on your machine. LiteLLM, the library that talks to the language model, does not download a tokenizer from `huggingface.co`, nor its model table and its list of headers for Claude from `raw.githubusercontent.com`. It uses the copies in its package or an estimate. Reading the data of a model, such as its token limits, makes no connection to a host that you did not configure either: for a `huggingface/` model LiteLLM does not download its `config.json` from `huggingface.co`. Building a request makes no such connection: LiteLLM does not download the chat template of a model from `huggingface.co`. LiteLLM downloads the files named here only if you set `LITELLM_OFFLINE_MODE=false` in the environment before the start; for the model table you must also set `LITELLM_LOCAL_MODEL_COST_MAP=false`. For the data of an Ollama or Lemonade model it asks your own model server.

If you connect another AI program with `openkb mcp`, the wiki pages, pages of documents and images that it reads go to the model provider of that program.

OpenKB CE does not use your data to train AI models. Whether a language model provider may do so is set by that provider's terms and your account settings with it.

OpenKB CE's use and transfer of information received from Google APIs adheres to the [Google API Services User Data Policy](https://developers.google.com/terms/api-services-user-data-policy), including the Limited Use requirements.

### Providers that do not use only api_base

There are three ways to name another address for a model, and providers treat them differently:

- **`api_base` in the `litellm:` block** of the configuration goes to LiteLLM with each call, on the command line and over the API server. Most providers use it. `github_copilot/` and `chatgpt/` do not, and send the text to their own service without a warning. The other providers of the first table below do not use it either; the command line warns about them.
- **An address in `OPENAI_API_BASE`** depends on how OpenKB CE runs. Over the API server it goes to LiteLLM with each call. On the command line it counts for OpenAI and Ollama models and a few other providers, also for long PDFs. Many other providers do not use it and send the text to their own service, among them `groq/`, `deepseek/`, `mistral/`, `gigachat/`, `github_copilot/` and `bedrock/`. The command line warns about this when the variable is in the `.env` of the knowledge base. `watsonx/` and `watsonx_text/` send no text there unless their own address is set.
- **An address that the caller passes with the request** reaches LiteLLM together with each call. With such an address, or with `OPENAI_API_BASE` over the API server, `gigachat/`, `github_copilot/` and `watsonx/` send the text there after a successful sign-in. The fixed hosts in the tables below receive requests also with this address.

The choice of the provider is yours: if nothing may go to the provider's public service, use another provider or set `gateway_api_base` (below).

These providers send the text itself to their own host, whichever of the three ways names another address:

| Provider | Where the text goes |
|---|---|
| `replicate/` | `api.replicate.com` |
| `bytez/` | `api.bytez.com` |
| `sagemaker/`, `sagemaker_chat/`, `sagemaker_nova/` | `runtime.sagemaker.<region>.amazonaws.com`; `sagemaker/` takes the AWS endpoint in the region of `AWS_REGION_NAME` or `AWS_REGION`, and `us-west-2` when neither is set |
| `microsoft_365_copilot/` | `graph.microsoft.com` |
| `bedrock/agentcore/` | `bedrock-agentcore.<region>.amazonaws.com`; the region is the one in the ARN of the model name |
| `chatgpt/` | `chatgpt.com`, with a saved sign-in and no API key; also with an API key when only the `litellm:` block sets `api_base` |

These providers sign in at another host, also with your `api_base`. The sign-in itself carries no document text; it may carry the key or token of the provider.

| Provider | Where the sign-in goes |
|---|---|
| `gigachat/` | `ngw.devices.sberbank.ru`, unless `GIGACHAT_AUTH_URL` names another address |
| `github_copilot/` | `github.com` for the first sign-in, and `api.github.com` to look up the service of the account |
| `chatgpt/` | `auth.openai.com`, when no token is given or saved |
| `watsonx/`, `watsonx_text/` | `iam.cloud.ibm.com`, unless `WATSONX_TOKEN` holds a token already |
| `bedrock/`, `bedrock_mantle/`, `sagemaker/`, `sagemaker_chat/`, `sagemaker_nova/` | `169.254.169.254`, the metadata service of a cloud machine, when no AWS credentials are set elsewhere |

To send every model call to one OpenAI-compatible gateway, set `gateway_api_base`: OpenKB CE then speaks the OpenAI protocol to that gateway, whatever prefix the model name has.

## Revoking access and deleting data

Revoking access stops future syncs. **It does not delete anything that was already copied into your knowledge base.** To remove data:

- **One document:** `openkb remove <file>` deletes its copy in `raw/`, its source text, images and summary, its pages in the search index `.openkb/fts.db` (the freed space is overwritten), the concept and entity pages built from this document alone, and the cloud copy described above. For a long PDF of an earlier version it also deletes the copy in `.openkb/files/` and the data in `.openkb/pageindex.db`. It does **not** erase everything that came from the document:
  - pages built from several documents keep the text written from this one; only the reference to it is removed;
  - saved chats, saved answers, lint reports, skills, decks and debug logs are not changed;
  - the file name stays in `wiki/log.md`;
  - if a database file cannot be cleared, for example because another process uses it, the command warns, and pieces of the text stay in that file;
  - a knowledge base that had documents removed by an earlier version can still hold pieces of their text in `.openkb/fts.db` and `.openkb/pageindex.db`;
  - deleted data is not wiped from the disk itself.
- **A whole knowledge base:** `openkb delete-kb <name>` deletes its folder with everything in it. This is the way to remove everything the knowledge base holds from a document. It does not delete `~/.config/openkb/.env` or anything held by other services.
- **A binding:** `openkb source remove <name>` stops syncing that location but **keeps** what was already compiled from it. While the binding exists, a file that is deleted at the source is removed at the next sync, in the same way as by `openkb remove`.
- **Tokens:** delete the `OPENKB_*_REFRESH_TOKEN` lines from `<kb>/.env` (and from the environment or `~/.config/openkb/.env` if you put them there).

To revoke the app's access at the provider:

- Google: <https://myaccount.google.com/permissions>
- Microsoft personal account: <https://account.live.com/consent/Manage>
- Microsoft work or school account: <https://myapps.microsoft.com> (or ask your administrator)

## Contact

Questions about this policy: open an issue at <https://github.com/mike-011/OpenKB/issues>. For anything you do not want to post publicly, use the private form described in [SECURITY.md](SECURITY.md) (Security tab → Report a vulnerability).
