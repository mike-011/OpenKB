# Dependency pins — why each `web` extra entry is exact

`AGENTS.md` requires exact pins ("Deps are pinned **exactly** … Vet before
bumping"). `pyproject.toml` already pins every core dependency; the `web` extra
(the FastAPI server behind the Workbench UI) was the one exception, and that
exception broke CI on 2026-12-04.

## Why the extra must be pinned

Two CI jobs install the **built wheel** and deliberately ignore `uv.lock`:

- `container-smoke` — `pip install "openkb[web,api,s3,gdrive,onedrive] @ file:///dist/openkb-*.whl"`
- `web-e2e` — `pip install "openkb[web,api] @ file:///dist/openkb-*.whl"`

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

All values are the versions `uv.lock` already resolves for the `api` extra, so
the pip-based boot jobs now test the same runtime the locked `check` job tests —
no version bump is introduced by this change.

- `fastapi==0.139.0` — its `FastAPI.__call__` has no `_native_telemetry` hook at
  all (checked on the installed wheel), so the otel signature mismatch has no
  code path on this line.
- `starlette==1.0.0` — the version `fastapi` 0.139.0 is locked against.
  `starlette` 1.10.0 emits a `StarletteDeprecationWarning` for `httpx` in
  `TestClient` and asks for `httpx2`, which the container boot smoke does not
  install; leaving it floating would re-break `container-smoke` on a different
  axis.
- `uvicorn==0.47.0`, `python-multipart==0.0.29` — lock versions, unchanged;
  pinned because the boot jobs resolve independently of the lock.
- `opentelemetry-api==1.45.2` — the last release whose `get_logger()` still
  accepts the positional call `fastapi`'s telemetry makes, and already the
  resolved version in `uv.lock`. It arrives transitively in the all-extras
  install through `google-api-core`; pinning it explicitly keeps a future
  `fastapi` bump into the telemetry line from reintroducing the crash.

## Verification performed for this pin set

Reproduction and fix were both run against a wheel built from `main` (b3e7884)
and installed into fresh virtualenvs with the CI extras, then boot-smoked with
the CI script (`.github/scripts/boot_smoke.py`) and exercised over HTTP through a
live uvicorn server.

| Install set | Python | `boot_smoke.py` | live `GET /api/v1/kbs` |
| --- | --- | --- | --- |
| unpinned: fastapi 0.165.1, starlette 1.10.0, uvicorn 0.55.0, otel-api 1.46.0 | 3.11 | `TypeError: get_logger() …` (matches CI) | n/a — every request raises |
| pinned set above | 3.11 | `boot smoke ok: 404` | 200 |
| pinned set above | 3.14 | `boot smoke ok: 404` | 200 |

`GET /` returns 404 in the smoke because the SPA bundle is not built in that
install; the smoke only asserts `< 500`, as before.

`uv lock` was regenerated with the uv version CI pins (0.10.2); the lock diff is
metadata only (the extra's specifiers), no resolved version changes, so
`uv sync --locked` in the `check` job is unaffected.

## Bumping any of these

1. Bump in a branch that also runs `container-smoke` and `web-e2e`.
2. Confirm the pair `fastapi` ↔ `opentelemetry-api` on a fresh install **with
   all extras** (the telemetry path only exists once otel-api is installed),
   on the Python versions CI uses (3.11 container, 3.14 runner).
3. Re-run `uv lock` with the uv version from `.github/workflows/ci.yml`, commit
   the lockfile, and keep the pip-based jobs and the lock on the same versions.

## Enforcement

`tests/test_dependency_pins.py` makes the exact-pin rule mechanical for every
install-time requirement: each entry of `project.dependencies` and
`project.optional-dependencies` must carry a single `==<version>` clause. The
self-referential `openkb[web]` alias (the `api` extra pointing at the `web`
extra) is the only exemption. A range or a bare name fails the gate before it
can reach CI. `[build-system] requires` is outside the gate's scope.
