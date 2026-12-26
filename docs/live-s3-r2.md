# Live S3 test against Cloudflare R2

`tests/live/test_s3_r2_live.py` checks the S3 connector against a real
Cloudflare R2 bucket (#39, #601). It binds the bucket through the real CLI
(`openkb source add s3 --endpoint-url ... --prefix test-data/`) and runs the
real `sync_bindings` and `S3Backend` twice. Only the compile step, which needs
an LLM, is replaced by a stub that keeps the downloaded bytes. The token is
read-only: the test lists and downloads, it never writes to the bucket.

## When it runs

- The `live` pytest marker keeps it out of every normal run:
  `pyproject.toml` sets `addopts = "-m 'not live'"`, so plain `pytest` and the
  `check` job deselect it. `pytest -m live tests/live` selects it.
- `.github/workflows/live-s3-r2.yml` runs it on pull requests to `dev` that
  touch the connectors, the live tests, the workflow, `pyproject.toml` or
  `uv.lock`; by hand (`workflow_dispatch`); and weekly on `dev` once the
  workflow file is on `main`.
- Without the settings below (a fork pull request gets no secrets) the job
  prints a note and skips; the test itself skips too.

## Settings

All four are repository **secrets**, never Actions variables: a variable is
printed in the public job log.

| Repository secret | Environment variable of the test |
| --- | --- |
| `OPENKB_CLOUDFLARE_S3_ACCESS_KEY_ID` | `OPENKB_S3_ACCESS_KEY_ID` |
| `OPENKB_CLOUDFLARE_S3_SECRET_ACCESS_KEY` | `OPENKB_S3_SECRET_ACCESS_KEY` |
| `OPENKB_CLOUDFLARE_R2_ENDPOINT` | `OPENKB_S3_ENDPOINT_URL` |
| `OPENKB_CLOUDFLARE_R2_BUCKET` | `OPENKB_S3_BUCKET` |

The R2 API token needs only **Object Read only** on that one bucket. The
endpoint is `https://<ACCOUNT_ID>.r2.cloudflarestorage.com`; a trailing slash
is accepted.

## Test data in the bucket

The objects live under the prefix `test-data/` and must match `MANIFEST` in
the test (path below the prefix → size in bytes) exactly:

- `examples/docs/attention-is-all-you-need.pdf` (2,215,244 bytes, from this repository);
- the five UNLP 2026 PDFs and the `rag-multi-corpus` files from #473
  (`LICENSE` there has no supported extension and is counted as skipped).

**Any change under `test-data/` needs the same change in `MANIFEST`.** An
extra, missing or resized object turns three tests red (first sync, sizes,
second sync). Objects outside `test-data/` are not read.

## What it does not cover

Every object is below boto3's 8 MB multipart threshold, so the ranged
(multipart) download path is **not** tested against R2. It was checked once by
hand against a local MinIO with a 12 MB object (#527); no automated test
covers it. A file over 8 MB under `test-data/` (with its `MANIFEST` line)
would bring it back.

## Run it locally

```
uv sync --extra dev --extra api --extra s3 --python 3.12
OPENKB_S3_ACCESS_KEY_ID=... OPENKB_S3_SECRET_ACCESS_KEY=... \
OPENKB_S3_ENDPOINT_URL=https://<ACCOUNT_ID>.r2.cloudflarestorage.com \
OPENKB_S3_BUCKET=<bucket> uv run --no-sync pytest -m live tests/live -v
```
