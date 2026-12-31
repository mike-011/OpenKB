# Dependency pins — why each `web` extra entry is exact

`AGENTS.md` requires exact pins ("Deps are pinned **exactly** … Vet before
bumping"). `pyproject.toml` already pins every core dependency; the `web` extra
(the FastAPI server behind the Workbench UI) was the one exception, and that
exception broke CI on 2026-12-04.

## Why the extra must be pinned

Two CI jobs install the **built wheel** and deliberately ignore `uv.lock`:

- `container-smoke` — `pip install "${WHL}[web,api,s3,gdrive,onedrive]"`
- `web-e2e` — `pip install "${WHL}[web,api]"`

`WHL` is the path of the wheel. The name of the package is left out on purpose: after a
rename of the package pip would refuse a line with the old name (#995).

Both use the public index and resolve every unpinned entry afresh, so the
"locked" `check` job kept passing while the boot jobs tested whatever PyPI
published that hour.

## Incident (2026-12-04)

`feat/ru-ui-locale` run 47404425220: `check` and `web` green, `container-smoke`
and `web-e2e` red. Every ASGI request raised, with the traceback entirely inside
`site-packages`:

```
fastapi/applications.py:1229  await self._native_telemetry(...)
fastapi/telemetry/_asgi.py:332  logger=_logs.get_logger("fastapi", ..., schema_url=_SCHEMA_URL)
TypeError: get_logger() takes 1 positional argument but 3 positional arguments
(and 1 keyword-only argument) were given
```

Root cause, verified by inspecting the installed distributions:

| Component | Resolution on 2026-12-04 | Behaviour |
| --- | --- | --- |
| `fastapi` 0.165.1 | newest | calls `opentelemetry._logs.get_logger(name, version, provider, schema_url=…)` positionally from `FastAPI.__call__` |
| `opentelemetry-api` 1.46.0 | newest | `get_logger(name, *, version=None, schema_url=None, attributes=None, logger_provider=None)` — parameters became keyword-only, and `opentelemetry._logs` is deprecated in favour of `opentelemetry.logs` |
| `opentelemetry-api` 1.45.2 | what `uv.lock` resolves (via `google-api-core`) | `get_logger(instrumenting_module_name, instrumenting_library_version="", logger_provider=None, schema_url=None, attributes=None)` — accepts the positional call |

The `fastapi` side declared only `opentelemetry-api>=1.44.0`, so the resolver was
free to take the incompatible release.

## What is pinned now, and why

All values are the versions `uv.lock` resolves for the `api` extra, so the
pip-based boot jobs test the same runtime as the locked `check` job. The versions
stand only in `pyproject.toml`, so that an update changes one place. The reasons,
as of 2026-12-27:

- `fastapi` — it has the `_native_telemetry` hook, which `fastapi` got
  in 0.142.0. The hook sends nothing by default, see
  [Telemetry in `fastapi`](#telemetry-in-fastapi). The crash above cannot come
  back with this pair: `fastapi` 0.165.2 fixed its side, and
  `opentelemetry-api` 1.46.2 accepts the old call too.
- `starlette` — `fastapi` 0.168.4 asks only for `starlette>=1.6.0`, so
  without a pin every install could get another version. Since 1.10.0 its
  `TestClient` prefers `httpx2`; with `httpx`, which the container boot smoke
  installs, it still works and prints a `StarletteDeprecationWarning`.
- `uvicorn`, `python-multipart` — the lock versions; pinned
  because the boot jobs resolve independently of the lock.
- `opentelemetry-api` — `fastapi` imports it and asks only for
  `opentelemetry-api>=1.44.0`; `google-api-core` needs it too. The first pin was
  1.45.2, because `get_logger()` of 1.46.0 refused the positional call of
  `fastapi` 0.165.1. That reason is gone. It stays pinned so that `fastapi` does
  not meet an unchecked release such as 1.46.0.

The set as first pinned on 2026-12-04 was `fastapi` 0.139.0, `starlette` 1.0.0,
`uvicorn` 0.47.0, `python-multipart` 0.0.29 and `opentelemetry-api` 1.45.2. The
dependency group of 2026-12-24 moved all of them except `fastapi`, which moved to
0.168.4 on 2026-12-27 (#928).
**Before `fastapi` is bumped, repeat the boot check** (see "Bumping any of
these").

## Telemetry in `fastapi`

Checked for 0.168.4 on 2026-12-27, in the code of the wheel and by running the
OpenKB CE server (#928).

- **By default nothing is recorded and nothing is sent.** OpenKB CE switches the
  hook off in `create_app` (`openkb/api_telemetry.py`, #945): spans, metrics,
  logs and the automatic setup. It stays off when another library sets up an
  OpenTelemetry provider, and when `FASTAPI_OTEL_AUTO_CONFIGURE=true` is set.
- **Without that switch, others could turn it on.** The hook of `fastapi` works
  as soon as any code in the process sets up a provider. LiteLLM does that with
  `callbacks: [otel]`: the paths of API requests were then sent together with
  the data of LiteLLM.
- **There is no built-in address.** `fastapi` has no server of its own for this
  data. It goes only to the address in the `OTEL_EXPORTER_OTLP_*` variables, or
  to the provider that somebody set up.
- **To turn it on**, set `OPENKB_API_TELEMETRY=1` (also `true`, `yes` or `on`)
  in the environment of the server or in the `.env` of the folder it starts in.
  Then install `fastapi[opentelemetry]` and set such an address.
  `FASTAPI_OTEL_AUTO_CONFIGURE` is not needed.
- **What it then sends:** the method, path, query string, status and time of each
  request, the server address, the names of the steps inside a request, and the
  text and stack trace of unhandled exceptions. Paths and query strings can hold
  names of knowledge bases and pages. Request bodies are not sent.
- **To turn it off again**, remove `OPENKB_API_TELEMETRY`.
  `OTEL_SDK_DISABLED=true` stops everything that uses the OpenTelemetry SDK in
  the process, LiteLLM too. The switch of OpenKB CE is only about `fastapi`: with
  `callbacks: [otel]`, LiteLLM still sends its own data about model requests.

The run for 0.168.4 (#928): `openkb` with all extras on Python 3.11 and 3.12, every outgoing
connection of the process recorded, a local collector as the address. Without variables, and
with the address alone, there was no connection, also with the OpenTelemetry SDK
and exporter installed (3.12). With the switch of `fastapi` and all else in place
the collector received traces, metrics and logs, so the test does see the data
when it is sent.

The run for the switch of OpenKB CE (#945, Python 3.12, SDK and exporter 1.46.2,
a local collector):

| What turned it on | Before | Now | Now, with `OPENKB_API_TELEMETRY=1` |
| --- | --- | --- | --- |
| `FASTAPI_OTEL_AUTO_CONFIGURE=true` and an address | traces, metrics, logs | nothing | traces, metrics, logs |
| a provider for traces set up by other code | traces | nothing | traces, metrics, logs |
| the OpenTelemetry callback of LiteLLM | traces | nothing | traces, metrics, logs |

`tests/test_api_telemetry.py` checks the switch in CI, with stand-ins for the
providers and the collector.

Sources: `fastapi/telemetry/_runtime.py` and `_asgi.py` in the wheel, and the
[release notes](https://fastapi.tiangolo.com/release-notes/) of 0.142.0, 0.143.0
and 0.165.2.

## Verification performed for this pin set

The table is about the set as first pinned (2026-12-04). Reproduction and fix were both run against a wheel built from `main` (b3e7884)
and installed into fresh virtualenvs with the CI extras, then boot-smoked with
the CI script (`.github/scripts/boot_smoke.py`) and exercised over HTTP through a
live uvicorn server.

| Install set | Python | `boot_smoke.py` | live `GET /api/v1/kbs` |
| --- | --- | --- | --- |
| unpinned: fastapi 0.165.1, starlette 1.10.0, uvicorn 0.55.0, otel-api 1.46.0 | 3.11 | `TypeError: get_logger() …` (matches CI) | n/a — every request raises |
| first pinned set | 3.11 | `boot smoke ok: 404` | 200 |
| first pinned set | 3.14 | `boot smoke ok: 404` | 200 |

`GET /` returns 404 in the smoke because the SPA bundle is not built in that
install; the smoke only asserted `< 500` then. Since #930 it asks `GET /api/v1/kbs`
and `GET /openapi.json` and expects 200 from both, and 400 for a foreign host name.

For `fastapi` 0.168.4 (2026-12-27) the same check was run on a wheel with all
extras, on Python 3.11 and 3.12: `boot_smoke.py` passes, and a live
`GET /api/v1/kbs` answers 200. It answers 200 with the telemetry turned on, too
(3.12).

For the first set, `uv lock` was regenerated with the uv version CI pins
(0.10.2); the lock diff is metadata only (the extra's specifiers), no resolved
version changes, so `uv sync --locked` in the `check` job is unaffected.

## Bumping any of these

1. Bump in a branch that also runs `container-smoke` and `web-e2e`.
2. Confirm the pair `fastapi` ↔ `opentelemetry-api` on a fresh install **with
   all extras**, on the Python versions CI uses (3.11 in `container-smoke`, 3.12
   in `web-e2e`).
3. For `fastapi`, check that its telemetry is still off by default, and that
   `openkb/api_telemetry.py` names every switch of the new version (see
   [Telemetry in `fastapi`](#telemetry-in-fastapi)).
4. Re-run `uv lock` with the uv version from `.github/workflows/ci.yml`, commit
   the lockfile, and keep the pip-based jobs and the lock on the same versions.

## Enforcement

`tests/test_dependency_policy.py` makes the exact-pin rule mechanical for every
install-time requirement: each entry of `project.dependencies` and
`project.optional-dependencies` must carry a single `==<version>` clause. The
self-referential `openkb[web]` alias (the `api` extra pointing at the `web`
extra) is the only exemption. A range or a bare name fails the gate before it
can reach CI. `[build-system] requires` is outside the gate's scope.

## Frontend (npm): pins and lock entries raised by hand

`frontend/package.json` pins every direct dependency exactly
(`tests/test_dependency_policy.py`), and CI fails on any production advisory
(`npm audit --omit=dev` in the `web` job). The versions below were raised by a
person, not by a resolver or a Dependabot pull request, so the reason is
recorded here rather than only in a commit message. The advisory identifiers
are the ones the pull request states; where it gives a count instead of
identifiers, the count is repeated as is.

### Production pins raised in #265 (commit `bc9476a`)

That change is titled "exact-pin dependencies and add production audit gate".
Sixty-seven of its pins only replace a range with the version the lockfile
already resolved. Four move a version, each for an advisory that
`npm audit --omit=dev` reported:

| Package | From | To | Reason given in #265 |
| --- | --- | --- | --- |
| `katex` | 0.18.1 | 0.18.2 | GHSA-238p-pmpm-9mq7 |
| `mermaid` | 11.16.0 | 11.17.2 | five advisories of its own, fixed in 11.16.1 and later (identifiers not listed in the pull request); 11.17.2 is the fix `npm audit` computed for the katex chain |
| `react-router` | 7.18.1 | 7.18.5 | seven advisories (identifiers not listed in the pull request) |
| `zod` | 4.4.3 | 4.6.6 | GHSA-mrhx-c7xc-m3w5 |

The same change moved the transitive `dompurify` from 3.4.12 to 3.5.1
(GHSA-hrxw-jjj6-2g2j).

### The override: `overrides.mermaid.katex`

`package.json` carries one `overrides` entry, `mermaid` -> `katex: "$katex"`.
mermaid 11.x declares `katex: ^0.16.47`; the 0.16.x line ends at 0.16.47,
which is vulnerable, and GHSA-238p-pmpm-9mq7 is patched only from 0.18.2. No
mermaid 11.x can therefore resolve a clean katex on its own. The override
points mermaid's nested katex at the application's own pin (`$katex`, 0.18.2
today), which also leaves a single katex install. The alternative `npm audit`
suggested was a breaking move to mermaid 12.

#265 reports a clean `npm ci && npm run build` and a green browser suite, and
states that KaTeX's `renderToString` API is unchanged across these lines. The
independent re-review (#387) notes that rendering under the override was not
tested: mermaid runs here on a katex major it does not declare. When either
pin moves, render a diagram that contains a formula before merging. The
override goes away when mermaid declares a katex range that contains a fixed
version.

`tests/test_dependency_policy.py` requires every `overrides` entry to be named
in this file.

### Lock-only: `es-toolkit` 1.49.0 -> 1.53.1 (commit `a7fbea0`)

Advisory GHSA-mc5p-3gj7-h877 was published after #265 and turned the audit
gate red. `es-toolkit` is not a direct dependency: mermaid asks for
`^1.45.1`, so there is no pin in `package.json` to raise. 1.53.1 is the first
fixed version and satisfies that range, so only the lock entry
`node_modules/es-toolkit` in `frontend/package-lock.json` was changed - by
hand, without running npm.

Because no resolver wrote that entry, it was compared with the registry
(#389): `version`, `resolved` and `integrity` match the published 1.53.1
tarball (the sha512 of the downloaded tarball equals the lock's `integrity`),
and `workspaces` - first left at the 1.49.0 value - now equals the 1.53.1
manifest (`docs`, `benchmarks`, `tests/types`, `tests/browser-compat`). The
next `npm install` that re-resolves this package replaces the entry anyway;
until then it is a hand-made record and this paragraph is its provenance.

## Python: `python-calamine`, checked and not taken (#948)

`openkb/excel.py` reads `.xls` files with the `xlrd` engine of pandas. pandas 3.1
deprecates that engine and names `calamine` as the replacement. The package
`python-calamine` was checked on 2026-12-29. The package itself is in order, but it
reads some `.xls` files wrong without an error. So `xlrd` stays the reader and
`python-calamine` is not a dependency.

| Case | `xlrd` 2.0.2 | `python-calamine` 0.11.0 and 0.12.0 |
| --- | --- | --- |
| Plain number in an Excel 95 file that names the format `General` | the number | **a date** (`45000` becomes `2023-03-15`) |
| Formula stored with the record number `0x0406` | the result | **the cell is missing**; a text result can land in another cell and overwrite its value |
| Excel 2 file, or an Excel 95 file without the OLE container | read | refused |
| Some damaged files | an ordinary exception | also `PanicException`, which `except Exception` does not catch |
| One used cell in the last corner of a sheet (#588) | 7 s, 424 MB | 8.5 s, 1.4 GB |

- **Do not move to a pandas without the `xlrd` engine** while `.xls` files are read
  through pandas. `tests/test_xls_reader.py` fails then. No real `.xls` file could be
  added: MarkItDown uses the same engine.
- **`xlrd` cannot leave the dependencies.** It comes with `markitdown[xls]`, whose
  converter calls the same engine.
- **When to look again:** both versions are built on the Rust crate `calamine` 0.40.0.
  The date fault is fixed in crate 0.41.0. The formula fault is still open there
  (tafia/calamine#901). A new reader has to pass `tests/test_xls_formats.py`, and the
  code has to catch `BaseException` and compare the name of its type with
  `PanicException`: the class cannot be imported.
- The lowest version that pandas 3.1.2 accepts is 0.4.0.

## Python: lock entries raised by hand

`pyproject.toml` pins only the direct dependencies. A transitive package with an
advisory is raised in `uv.lock` alone, with `uv lock -P <package>`.

### Seven packages raised in #724

| Package | From | To |
| --- | --- | --- |
| `cryptography` | 48.0.0 | 51.0.1 |
| `filelock` | 3.29.0 | 4.7.0 |
| `fsspec` | 2026.4.0 | 2026.9.0 |
| `multidict` | 6.7.1 | 7.3.0 |
| `pillow` | 12.2.0 | 13.0.0 |
| `pydantic-settings` | 2.14.1 | 2.16.4 |
| `soupsieve` | 2.8.3 | 4.1.6, and 2.10 for Python below 3.11.5 |

- The lock protects `uv sync` only. A `pip install` resolves these packages
  afresh.
- `cryptography` 49 and later has no wheels for macOS on Intel or for 32-bit
  Windows. `uv sync` on such a system builds it from source, which needs Rust.
- Alerts that stay open: `pypdf2` and one `pillow` advisory have no fixed
  version, and `soupsieve` 2.10 stays for Python below 3.11.5.

## Packages that LiteLLM installs by itself

`sentry`, `slack` and `supabase` are loggers of the `litellm:` block; they need the packages
`sentry_sdk`, `slack_bolt` and `supabase`. LiteLLM 1.115.1 installs a missing package itself
at the first model request: `python -m pip install <package>`, without a version. The newest
release is taken then — outside `uv.lock` and outside the pins above — so a new release can
change or break the logger at any time, untested with this version of OpenKB CE. In an
environment without `pip` (made by `uv`) the request fails instead.

LiteLLM pins only one of them: `sentry-sdk==2.21.0` in its own `proxy-dev` group and
`sentry-sdk>=2.21.0,<3.0` in its `proxy-runtime` extra. For `slack_bolt` and `supabase` it
tests and pins no version.

OpenKB CE does not install these packages and does not block the request (#972): `SECURITY.md`
tells the user. To keep the version under control, install the package by hand in your
environment and pin it there.
