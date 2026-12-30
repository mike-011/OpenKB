# OneDrive live-tenant smoke test (owner runbook)

This test has never been run against a real Microsoft tenant (#174). A person
runs it, not an agent. It takes a Microsoft account, one small document in
OneDrive and a knowledge base with a working LLM (sync compiles the document).

## Secret handling — read first

- The client secret and the refresh token live only in `<kb>/.env`. The same
  file may hold your LLM API key.
- Never commit that file, never paste its content into an issue, pull request,
  card, chat or log excerpt.
- Do not type a secret as a command argument or `export` it: shell history and
  the process list would keep it. Enter it with a text editor.
- When reporting, give the step number, pass/fail, the `Error:` line from the
  terminal and, if Microsoft's error page shows one, the `AADSTS` code (OpenKB
  itself does not print it). Do not
  copy the sign-in URL, the browser address bar, screenshots that show IDs, or
  the Directory (tenant) ID and Application (client) ID.

## Record sheet

| Step | Observe | Result |
|---|---|---|
| 1 | app registration saved | pass / fail |
| 1a | **checkpoint:** the portal accepts `http://localhost:7567/callback` under **Web** | accepted as typed / changed / refused |
| 2 | client secret created, value copied | pass / fail |
| 3 | `.env` in place, not tracked by git | pass / fail |
| 4 | browser sign-in and consent | pass / fail, `Error:` line, `AADSTS` code |
| 5 | first sync | the summary line |
| 6 | second sync skips the unchanged file | the summary line |
| 7 | cleanup done | pass / fail |

## 1. Register the app

Portal labels may have moved since this was written; report it if they have.

1. Open <https://portal.azure.com> → **App registrations** → **New registration**.
2. Name: anything, for example `openkb-smoke-test`.
3. **Supported account types:** choose **Accounts in any organizational
   directory and personal Microsoft accounts**. OpenKB signs in through the
   `common` endpoint, so a single-tenant registration is expected to be refused,
   and a registration without personal accounts cannot test a personal OneDrive.
4. **Redirect URI:** platform **Web**, value `http://localhost:7567/callback`.
5. **Register**.

**Checkpoint 1a.** Open **Authentication** and look at the **Web** platform.
Record whether the URI is listed exactly as typed, and whether the portal showed
a warning or refused it. This is the one claim of #257 that nobody could verify.
Do not add a `http://127.0.0.1` URI: OpenKB sends the `localhost` form.

## 2. Create a client secret

**Certificates & secrets** → **Client secrets** → **New client secret**. Pick the
shortest expiry offered. Copy the **Value** column (not **Secret ID**)
immediately: the portal shows it only once. Copy the Application (client) ID
from **Overview**.

## 3. Configure the knowledge base

Use a throw-away knowledge base (`openkb init` in an empty directory outside any
git repository), with an LLM configured as in the README.

The line below is for testing a branch. It gives **no web interface**, and on an
install from a release file it removes the one that is there.

```bash
pip install "openkb[onedrive] @ git+https://github.com/mike-011/OpenKB.git@dev"
cd <kb>
touch .env && chmod 600 .env
```

In a text editor, add two lines to `<kb>/.env`, one per variable, each followed
by `=` and the value from the portal:

- `OPENKB_ONEDRIVE_CLIENT_ID`
- `OPENKB_ONEDRIVE_CLIENT_SECRET`

If the knowledge base is inside a git repository, `git check-ignore .env` must
print `.env` before you continue.

## 4. Sign in

In OneDrive, create a **new** folder `Documents/Papers` holding exactly one
small non-sensitive `.md` or `.pdf` file and no subfolders: everything in it is
downloaded and sent to the LLM. If the folder already exists, create another
empty one and use its path in `--path`.

Other settings can override `<kb>/.env`. Both commands must print nothing:

```bash
env | cut -d= -f1 | grep '^OPENKB_'
grep -o 'OPENKB_ONEDRIVE_[A-Z_]*' ~/.config/openkb/.env 2>/dev/null
```

Then, from the knowledge base directory:

```bash
openkb source add onedrive --name papers --path "Documents/Papers"
```

Expected, in order:

1. `Open this URL to sign in:` followed by a URL, and a browser opens.
2. Microsoft sign-in, then a consent screen asking to read your files.
3. The browser is sent to `localhost:7567/callback` and shows
   `OpenKB sign-in complete. You can close this window.` This page also appears
   when consent is refused, so it proves only that the redirect arrived.
4. The terminal prints
   ``Binding `papers` saved (onedrive://Documents/Papers/).`` This line decides
   the step.

The browser must run on the same machine: OpenKB listens on `127.0.0.1` port
7567 only, and waits 300 seconds. `Sign-in port 7567 is already in use` means
another sign-in is still running. An error page from Microsoft instead of the
consent screen carries an `AADSTS` code: record the code only. If a network
failure prints a traceback, report only its last line.

## 5. Sync

```bash
openkb source sync papers
```

Expected: `papers: added 1, skipped 0, updated 0, failed 0, removed 0`.

## 6. Sync again

Run the same command. Expected: `added 0, skipped 1`. This also exercises the
stored refresh token: no browser must open.

## 7. Clean up

1. `openkb source remove papers`
2. Delete the client secret, or the whole app registration, in the portal.
3. Revoke the app's access to your account (personal account: account settings →
   apps with access; work account: **My Apps**).
4. Delete `<kb>/.env`. It also holds the refresh token written by step 4.
5. Remove any editor backup of `.env`, and clear the `localhost:7567/callback`
   entry from the browser history.

## Reporting

Post the record sheet as a comment on #174. On failure add the command, the
`AADSTS` code if Microsoft's page showed one, and the last error line **after reading it**: remove anything that
looks like an ID, token, code or URL with a query string.
