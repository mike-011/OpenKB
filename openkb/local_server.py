"""Auto-detect a local OpenAI-compatible or Ollama LLM server.

Last-resort LLM ``api_base`` for local-first setups (#49): lets ``openkb`` work
out of the box against a local Ollama without any env setup.

Hardened for #238 — the probe is not a free-for-all:

- It runs only for an evidently local setup: an explicitly local model
  (``ollama/...`` / ``ollama_chat/...``, see
  :func:`openkb.agent.ollama_adapter.is_ollama_backend`) or an explicit
  ``OPENKB_LOCAL_AUTODETECT`` opt-in (truthy: ``1`` / ``true`` / ``yes`` /
  ``on``; anything else fails closed).
- It never runs alongside a cloud credential resolving non-empty in the KB
  ``.env``, the process environment, or the global ``.env``: a probed base
  must never be paired with a cloud key, since LiteLLM picks provider keys
  from the environment at call time and would send them — with document
  text — to whatever answered the probe. A cloud credential is any variable
  named ``*_API_KEY`` except :data:`NON_CLOUD_API_KEYS`, plus the well-known
  secrets in :data:`CLOUD_CREDENTIAL_VARS`. The opt-in does not override
  this; a blocked probe is logged once (variable names only) with the way
  out: point ``OPENAI_API_BASE`` at the local server explicitly.
- A probe response body must validate as the probed service's shape; a bare
  HTTP 200 from an unrelated local process is not accepted. This is a shape
  check, not authentication — a local process can still fake the shape, so
  the gate above (who may probe at all) is the real guard.

Probes (localhost only, sub-second timeout, bounded body read):

- http://127.0.0.1:11434  (Ollama, /api/version -> ``{"version": ...}``)
- http://127.0.0.1:8081   (OpenAI-compatible facade, /v1/models -> ``{"data": [...]}``)
- http://127.0.0.1:8080   (llama.cpp server default, /v1/models -> ``{"data": [...]}``)
"""

from __future__ import annotations

import http.client
import json
import logging
import urllib.error
import urllib.request
from collections.abc import Mapping

PROBES: tuple[tuple[str, str, str], ...] = (
    ("http://127.0.0.1:11434", "/api/version", "ollama-version"),
    ("http://127.0.0.1:8081", "/v1/models", "openai-models"),
    ("http://127.0.0.1:8080", "/v1/models", "openai-models"),
)

# Probe bodies are tiny (a version string or a handful of local model names);
# the cap keeps a hostile listener from streaming unbounded data at us. An
# over-long body is truncated and then fails shape validation.
_MAX_PROBE_BODY = 262_144

AUTODETECT_ENV = "OPENKB_LOCAL_AUTODETECT"
_TRUTHY_FLAGS: frozenset[str] = frozenset({"1", "true", "yes", "on"})

# ``*_API_KEY`` names that are NOT a cloud LLM credential and therefore do not
# suppress the probe. Keep this list explicit and short:
# - PAGEINDEX_API_KEY: OpenKB's own long-document indexing service
#   (``openkb.indexer``); it is handed to the PageIndex client only and never
#   travels with an LLM call.
# - OLLAMA_API_KEY: the key of the local provider itself — it is meant for
#   the Ollama server the probe looks for.
# ``LLM_API_KEY`` is deliberately absent: it is the user's real provider key.
NON_CLOUD_API_KEYS: frozenset[str] = frozenset({"PAGEINDEX_API_KEY", "OLLAMA_API_KEY"})

# Well-known cloud credentials that do not follow the ``*_API_KEY`` naming and
# suppress the probe all the same. ``AWS_ACCESS_KEY_ID`` is an identifier,
# not a secret, and is not listed.
CLOUD_CREDENTIAL_VARS: frozenset[str] = frozenset(
    {
        "AWS_SECRET_ACCESS_KEY",
        "AWS_SESSION_TOKEN",
        "AWS_BEARER_TOKEN_BEDROCK",
        "AZURE_AD_TOKEN",
        "AZURE_CLIENT_SECRET",
        "GOOGLE_APPLICATION_CREDENTIALS",
        "HF_TOKEN",
    }
)

logger = logging.getLogger(__name__)

_PROBE_CACHE: dict[str, str | None] = {}
_LOGGED_BLOCKS: set[tuple[tuple[str, ...], bool]] = set()


def _truthy_flag(value: str | None) -> bool:
    return value is not None and value.strip().lower() in _TRUTHY_FLAGS


def blocking_credentials(env_sources: tuple[Mapping[str, str | None], ...]) -> list[str]:
    """Sorted names of the cloud credentials that resolve non-empty in any source.

    Empty values count as unset (mirrors ``resolve_credential_bundle``'s
    precedence helper). Counted: every ``*_API_KEY`` not listed in
    :data:`NON_CLOUD_API_KEYS`, and :data:`CLOUD_CREDENTIAL_VARS`. Other
    variables (``OPENKB_API_TOKEN``, ``AWS_ACCESS_KEY_ID``) do not count.
    Only names are returned — never a value.
    """
    return sorted(
        {
            name
            for source in env_sources
            for name, value in source.items()
            if value
            and (
                name in CLOUD_CREDENTIAL_VARS
                or (name.endswith("_API_KEY") and name not in NON_CLOUD_API_KEYS)
            )
        }
    )


def _probe_wanted(model: str | None, autodetect: str | None) -> bool:
    """An evidently local setup: the opt-in, or an explicitly local model."""
    if _truthy_flag(autodetect):
        return True
    from openkb.agent.ollama_adapter import is_ollama_backend

    return is_ollama_backend(model or "")


def probe_allowed(
    model: str | None,
    autodetect: str | None,
    env_sources: tuple[Mapping[str, str | None], ...],
) -> bool:
    """Policy gate for the local auto-detect probe (#238).

    True only for an evidently local setup — an explicitly local *model* or
    the ``OPENKB_LOCAL_AUTODETECT`` opt-in (*autodetect*) — and never when a
    cloud credential (:func:`blocking_credentials`) is present in
    *env_sources* (KB ``.env``, process environment, global ``.env``): a
    probed base must never be paired with a cloud key, opt-in or not.
    """
    if blocking_credentials(env_sources):
        return False
    return _probe_wanted(model, autodetect)


def _log_blocked_probe(names: list[str], *, opted_in: bool) -> None:
    """Tell the user, once per process, why the local server was not looked for."""
    key = (tuple(names), opted_in)
    if key in _LOGGED_BLOCKS:
        return
    _LOGGED_BLOCKS.add(key)
    opt_in_note = f" {AUTODETECT_ENV} does not override this." if opted_in else ""
    logger.warning(
        "Local LLM auto-detect skipped: %s is set, and a probed local server is "
        "never paired with a cloud credential.%s To use a local server, set "
        "OPENAI_API_BASE to its address (OLLAMA_API_BASE for Ollama models) "
        "or unset the variable.",
        ", ".join(names),
        opt_in_note,
    )


def detect_local_api_base_if_allowed(
    *,
    model: str | None,
    autodetect: str | None,
    env_sources: tuple[Mapping[str, str | None], ...],
    timeout: float = 0.5,
    use_cache: bool = True,
) -> str | None:
    """Run :func:`detect_local_api_base`, but only when :func:`probe_allowed`
    approves; otherwise return None without any network access.

    When a probe was wanted (local model or opt-in) but a cloud credential
    blocks it, one warning names the blocking variable(s) — the setup would
    otherwise fail with nothing but "model not found".
    """
    if not _probe_wanted(model, autodetect):
        return None
    blocked = blocking_credentials(env_sources)
    if blocked:
        _log_blocked_probe(blocked, opted_in=_truthy_flag(autodetect))
        return None
    return detect_local_api_base(timeout=timeout, use_cache=use_cache)


def _body_matches(kind: str, raw: bytes) -> bool:
    """Validate a probe response body against the probed service's shape.

    ``"ollama-version"`` must parse as Ollama's ``/api/version`` JSON object
    with a non-empty ``version`` string; ``"openai-models"`` as an OpenAI-style
    model list whose ``data`` is a non-empty array of entries with string
    ``id``. Anything else — HTML, non-dict JSON, another service's shape —
    fails, so a random local process cannot pass by merely answering 200.
    """
    try:
        data = json.loads(raw)
    except ValueError:
        return False
    if not isinstance(data, dict):
        return False
    if kind == "ollama-version":
        version = data.get("version")
        return isinstance(version, str) and bool(version.strip())
    models = data.get("data")
    if not isinstance(models, list) or not models:
        return False
    return all(
        isinstance(entry, dict) and isinstance(entry.get("id"), str) and bool(entry["id"].strip())
        for entry in models
    )


def detect_local_api_base(timeout: float = 0.5, use_cache: bool = True) -> str | None:
    """Return the first local LLM server base whose probe answers 200 *with* a
    validated service body, else None."""
    cache_key = f"t:{timeout}"
    if use_cache and cache_key in _PROBE_CACHE:
        return _PROBE_CACHE[cache_key]

    found: str | None = None
    for base, path, kind in PROBES:
        try:
            with urllib.request.urlopen(base + path, timeout=timeout) as resp:
                if getattr(resp, "status", 200) != 200:
                    continue
                if _body_matches(kind, resp.read(_MAX_PROBE_BODY)):
                    found = base
                    break
        except (urllib.error.URLError, OSError, ValueError, http.client.HTTPException):
            continue

    if use_cache:
        _PROBE_CACHE[cache_key] = found
    return found
