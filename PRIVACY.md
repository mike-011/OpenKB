# OpenKB CE by sysadmins — Privacy Policy

Effective date: 26 December 2026. Changes to this policy are made through pull requests in this repository, so the history of this file is the history of the policy.

OpenKB CE by sysadmins ("OpenKB CE") is open-source software that you run on your own computer or server. The OpenKB CE project does not run a service and has no servers that receive your data. The software collects no analytics or telemetry, and the tracing of the OpenAI Agents SDK is switched off (`set_tracing_disabled(True)` in `openkb/cli.py` and `openkb/api.py`).

## Which OAuth app this policy covers

Google Drive and OneDrive work through an OAuth app whose client id and secret are set in `OPENKB_GDRIVE_CLIENT_ID` / `OPENKB_GDRIVE_CLIENT_SECRET` (Google) or `OPENKB_ONEDRIVE_CLIENT_ID` / `OPENKB_ONEDRIVE_CLIENT_SECRET` (OneDrive). This policy covers the OAuth app registered by the OpenKB CE maintainers under the name "OpenKB CE by sysadmins", and describes what the software does with any client. If you register your own OAuth client (the README explains how), you are the operator of that app; the software behaves as described here.

## What the cloud connectors access

**Google Drive.** OpenKB CE asks for the scope `https://www.googleapis.com/auth/drive.readonly` (`GDRIVE_SCOPE` in `openkb/connectors/gdrive.py`). This scope lets the token read **every file in your Google Drive**, not only one folder. The software itself lists and downloads only the folder you bind with `openkb source add gdrive`, and never creates, changes, deletes or shares files in your Drive.

**Microsoft OneDrive.** OpenKB CE asks for `Files.Read` and `offline_access` (`ONEDRIVE_SCOPE` in `openkb/connectors/onedrive.py`). `Files.Read` lets the token read **every file in your OneDrive**; the software lists and downloads only the path you bind, and never changes, deletes or shares files.

**Amazon S3 and S3-compatible storage** (Cloudflare R2, MinIO and others). OpenKB CE lists and downloads the bucket prefix you bind, with the access keys you give it. It never writes to the bucket.

## Where tokens and keys are kept

- After you sign in, the Google or OneDrive refresh token is written to `<kb>/.env` with file mode `0600` (`OPENKB_GDRIVE_REFRESH_TOKEN`, `OPENKB_ONEDRIVE_REFRESH_TOKEN`).
- Tokens, OAuth client secrets and S3 keys are **read** from three places, in this order: the process environment, `<kb>/.env`, and `~/.config/openkb/.env` (`openkb/connectors/credentials.py`). Whatever you put in any of them is used.
- No token or key is written to the knowledge base settings or to the sync status file, and none is sent to the OpenKB CE maintainers.

## What is stored on your machine

A synced file becomes part of your local knowledge base, with no time limit:

- a copy of the original file in `raw/`;
- its converted text and extracted images in `wiki/sources/`;
- a summary page, and concept and entity pages built from it, in `wiki/`;
- registry entries, sync status and chat sessions in `.openkb/`.

## What is sent to other services

OpenKB CE sends your data only to services that **you** configure. Their own privacy policies apply to that data.

- **The language model provider** you configure (for example OpenAI, Anthropic, or a local Ollama, which sends nothing off your machine):
  - when a document is compiled: its converted text;
  - when you ask a question (`openkb query`, `openkb chat`, the web interface): the compiled wiki pages the agent reads, and **page images** from `wiki/sources/` that it opens for the question. This happens again on every question, not only at compile time.
- **PageIndex Cloud** (`api.pageindex.ai`), only if `PAGEINDEX_API_KEY` is set: a long PDF (at least `pageindex_threshold` pages, 20 by default) is uploaded **as a whole file** to that third-party service for indexing. `openkb remove` does not yet delete that cloud copy (#715; a fix is proposed in #714). Delete it in your PageIndex account if needed.
- **Google, Microsoft or your S3 provider**: the requests needed to list and download the bound files and to renew tokens.

OpenKB CE does not use your data to train AI models. Whether a language model provider may do so is set by that provider's terms and your account settings with it.

OpenKB CE's use and transfer of information received from Google APIs adheres to the [Google API Services User Data Policy](https://developers.google.com/terms/api-services-user-data-policy), including the Limited Use requirements.

## Revoking access and deleting data

Revoking access stops future syncs. **It does not delete anything that was already copied into your knowledge base.** To remove data:

- one document: `openkb remove <file>` deletes its copy in `raw/`, its source text, images and summary, and removes it from concept and entity pages (see the PageIndex Cloud note above);
- a whole knowledge base: `openkb delete-kb <name>`, or delete its folder;
- a binding: `openkb source remove <name>` stops syncing that location but **keeps** the pages already compiled from it; a file deleted at the source is removed from the wiki at the next sync, while the binding still exists;
- tokens: delete the `OPENKB_*_REFRESH_TOKEN` lines from `<kb>/.env` (and from the environment or `~/.config/openkb/.env` if you put them there).

To revoke the app's access at the provider:

- Google: <https://myaccount.google.com/permissions>
- Microsoft personal account: <https://account.live.com/consent/Manage>
- Microsoft work or school account: <https://myapps.microsoft.com> (or ask your administrator)

## Contact

Questions about this policy: open an issue at <https://github.com/mike-011/OpenKB/issues>. For anything you do not want to post publicly, use the private form described in [SECURITY.md](SECURITY.md) (Security tab → Report a vulnerability).
