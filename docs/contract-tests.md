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
| `tests/contract/test_pageindex_contract.py` | `pageindex` — the arguments and answers of `PageIndexLocalClient` and `PageIndexCloudClient` that OpenKB CE uses, plus an AST audit of `openkb/indexer.py` call-site keywords against the real signatures |
| `tests/contract/test_pageindex_credentials.py` | `pageindex` — the client starts with a key forwarded in `llm_params` when the environment holds no provider key (#201) |
| `tests/contract/test_pageindex_page_limit.py` | `pageindex` — the most pages the client allows in one request is the window in which OpenKB CE reads a cloud document (#945) |
| `tests/contract/test_litellm_client_cache_contract.py` | `litellm` client cache — the private internals `openkb/agent/llm_clients.py` reads to close the clients of one event loop (#833) |
| `tests/contract/test_error_logins_contract.py` | a request or an import that fails at an address with a login in it (proxy, model address, gateway; in the `.env` or in the shell): no output, log or file of the real `litellm` error shows a part of the login (#950) |
| `tests/contract/test_dotenv_switch_contract.py` | `python-dotenv`, `litellm`, `pageindex`, `agents` — with the switch set in `openkb/__init__.py` none of them opens a `.env` file (#672) |
| `tests/contract/test_pdfium_lock_contract.py` | `pageindex`, `litellm` — PageIndex reads the whole PDF with PDFium before its first request, and LiteLLM calls `log_pre_api_call` of a callback before every request, also with the Responses API (#911, #877) |
| `tests/contract/test_litellm_stream_contract.py` | `litellm` stream chunks — real `ModelResponseStream`/`StreamingChoices` through `openkb.agent.compiler._merge_stream_chunks` |
| `tests/contract/test_llm_stream_closed_contract.py` | `litellm` and `httpcore` — the HTTP response of a Responses API answer is closed after use, also when the answer is broken or the model fails, so a garbage collection under the lock of the connection pool does not stop the thread (#985) |
| `tests/contract/test_connector_sdk_contract.py` | connector SDKs — `boto3` (`S3Backend._s3`), `googleapiclient` (`_GoogleClient` + real request build), `msal` (`_GraphClient` / `_load_msal`) |
| `tests/contract/test_llm_gateway.py` | LLM gateway — the real `litellm` and Agents SDK against an HTTP stub of one OpenAI-compatible gateway: where each request goes and which model id it carries |
| `tests/contract/test_llm_gateway_reroutes.py` | the settings of LiteLLM that send a request elsewhere (`USE_LITELLM_PROXY`, `model_fallbacks`, `model_alias_map`): with a gateway set, the proxy and the provider get nothing, on the command line and over REST (#944) |
| `tests/contract/test_llm_gateway_hosts.py` | the same for the command line as a process of its own, with a second stub for a provider: every command and every provider prefix asks the gateway and no other host |
| `tests/contract/test_host_notice_requests.py` | a knowledge base that names a host in `config.yaml`, in the `litellm:` block or in its `.env`: the request arrives there, the notice names the host once, nothing waits for input (#932) |
| `tests/contract/test_host_notice_proxy.py` | a knowledge base that brings a proxy, a switched-off certificate check or `USE_LITELLM_PROXY`: a local proxy reads the request with the key, and the notice names every host that got a request (#937) |
| `tests/contract/test_logger_notice_requests.py` | a knowledge base that switches on a logger of LiteLLM: a stub in place of the logger gets the texts when the notice names it, and nothing when it does not; over REST no logger of a knowledge base is used (#951) |
| `tests/contract/test_logger_installs_requests.py` | the loggers for which LiteLLM runs `pip install`: a stand-in for `pip` is never started, the command goes on without the logger, and with the package in place the logger works (#972) |
| `tests/contract/test_server_credentials.py` | `litellm`, the Agents SDK and `pageindex` in one API server with three knowledge bases — every REST action that asks a model sends the request to the address, with the key and the headers, of its own knowledge base and changes no setting of the process (#909) |
| `tests/contract/server_of_many.py` | the server process of that test, with a stub for every address |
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

## Checked run (2026-12-26)

`pytest -m contract` with the extras `dev` and `api`: `25 passed, 2 skipped`.
The two skipped tests are the ones for `googleapiclient` and `msal`; the CI job
`contract-extras` runs them. The number grows with every new contract test, so
compare it with the date above and not with today's run.
