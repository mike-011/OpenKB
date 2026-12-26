# Contract tests against the pinned dependencies

Mock-only tests cannot see a contract break at a dependency boundary: the QA
investigation for #227 proved three such breaks (a renamed `pageindex` kwarg,
an inverted `litellm` stream-chunk guard, a renamed `boto3` credential kwarg)
survive the whole suite, because tests patch the dependency wholesale or
inject fakes. `tests/contract/` closes that gap: it exercises the REAL pinned
packages (offline, no network, no real credentials) at the exact call surface
production code uses.

## Layout

| File | Boundary |
|---|---|
| `tests/contract/test_pageindex_contract.py` | `pageindex` — `PageIndexClient` kwargs, `Collection.get_document`/`get_page_content`/`add`, `IndexConfig` fields, plus an AST audit of `openkb/indexer.py` call-site keywords against the real signatures |
| `tests/contract/test_litellm_stream_contract.py` | `litellm` stream chunks — real `ModelResponseStream`/`StreamingChoices` through `openkb.agent.compiler._merge_stream_chunks` |
| `tests/contract/test_connector_sdk_contract.py` | connector SDKs — `boto3` (`S3Backend._s3`), `googleapiclient` (`_GoogleClient` + real request build), `msal` (`_GraphClient` / `_load_msal`) |
| `tests/contract/test_llm_gateway.py` | LLM gateway — the real `litellm` and Agents SDK against an HTTP stub of one OpenAI-compatible gateway: where each request goes and which model id it carries |
| `tests/contract/contract_utils.py` | reusable helpers: the call-site kwarg audit and `require_sdk` |

All modules carry the `contract` marker (registered in `pyproject.toml`).

## Running

```bash
uv sync --locked --extra dev --extra api        # `check` job env
uv run --no-sync pytest -m contract             # selects exactly tests/contract

uv sync --locked --extra dev --extra api --extra gdrive --extra onedrive
uv run --no-sync pytest -m contract             # gdrive/onedrive halves EXECUTE
```

The s3/pageindex/litellm halves run in the `check` job today (their deps ship
with `dev`/`api`). The gdrive/onedrive halves need the connector extras: in the
`check` env they skip via `contract_utils.require_sdk` (importorskip), and the
`contract-extras` CI job installs `--extra gdrive --extra onedrive` and sets
`OPENKB_CONTRACT_EXTRAS_REQUIRED=1`, which turns a missing SDK into a RED test
instead of a silent skip — so that boundary cannot quietly revert to
mock-only coverage.

`msal.ConfidentialClientApplication` construction performs authority instance
discovery over the network, so it is deliberately NOT part of the offline
contract surface (only the `_load_msal()` boundary is pinned).

## Verified counts (2026-12-14, `uv sync --locked` on the #227 branch)

- `pytest -m contract`, dev+api env: `10 passed, 2 skipped` (2.03 s)
- `pytest -m contract`, dev+api+gdrive+onedrive env, extras required:
  `12 passed, 1638 deselected` (6.09 s) — both SDK tests executed
- full suite, dev+api env: `1647 passed, 3 skipped` (18.38 s)
