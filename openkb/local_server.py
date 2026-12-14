"""Auto-detect a local OpenAI-compatible or Ollama LLM server.

Last-resort LLM ``api_base`` for local-first setups (#49): lets ``openkb`` work
out of the box against a local Ollama without any env setup.

Hardened for #238 — the probe is not a free-for-all:

- It runs only for an evidently local setup: an explicitly local model
  (``ollama/...`` / ``ollama_chat/...``, see
  :func:`openkb.agent.ollama_adapter.is_ollama_backend`) or an explicit
  ``OPENKB_LOCAL_AUTODETECT`` opt-in (truthy: ``1`` / ``true`` / ``yes`` /
  ``on``; anything else fails closed).
- It never runs alongside a cloud credential (any env var name ending in
  ``*_API_KEY`` resolving non-empty in the KB ``.env``, the process
  environment, or the global ``.env``): a probed base must never be paired
  with a cloud key, since LiteLLM picks provider keys from the environment at
  call time and would send them — with document text — to whatever answered
  the probe.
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

_PROBE_CACHE: dict[str, str | None] = {}


def _truthy_flag(value: str | None) -> bool:
    return value is not None and value.strip().lower() in _TRUTHY_FLAGS


def _has_cloud_credentials(env_sources: tuple[Mapping[str, str | None], ...]) -> bool:
    """True when any ``*_API_KEY`` credential resolves non-empty in any source.

    Empty values count as unset (mirrors ``resolve_credential_bundle``'s
    precedence helper); non-key vars (``OPENKB_API_TOKEN``,
    ``AWS_ACCESS_KEY_ID``) do not count.
    """
    return any(
        value
        for source in env_sources
        for name, value in source.items()
        if name.endswith("_API_KEY") and value
    )


def probe_allowed(
    model: str | None,
    autodetect: str | None,
    env_sources: tuple[Mapping[str, str | None], ...],
) -> bool:
    """Policy gate for the local auto-detect probe (#238).

    True only for an evidently local setup — an explicitly local *model* or
    the ``OPENKB_LOCAL_AUTODETECT`` opt-in (*autodetect*) — and never when a
    cloud credential is present in *env_sources* (KB ``.env``, process
    environment, global ``.env``): a probed base must never be paired with a
    cloud key.
    """
    if _has_cloud_credentials(env_sources):
        return False
    if _truthy_flag(autodetect):
        return True
    from openkb.agent.ollama_adapter import is_ollama_backend

    return is_ollama_backend(model or "")


def detect_local_api_base_if_allowed(
    *,
    model: str | None,
    autodetect: str | None,
    env_sources: tuple[Mapping[str, str | None], ...],
    timeout: float = 0.5,
    use_cache: bool = True,
) -> str | None:
    """Run :func:`detect_local_api_base`, but only when :func:`probe_allowed`
    approves; otherwise return None without any network access."""
    if not probe_allowed(model, autodetect, env_sources):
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
