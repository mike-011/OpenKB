"""Typed config value resolvers and the per-request credential bundle.

Split from openkb/config.py to keep modules focused and under the 800-line limit
(docs/golden-principles.md#file-size).
"""

from __future__ import annotations

import logging
import math
import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .constants import (
    DEFAULT_ENTITY_TYPES,
)

logger = logging.getLogger(__name__)


def resolve_entity_types(config: dict, *, warn: bool = True) -> list[str]:
    """Resolve the effective entity-type list from a loaded config dict.

    If ``config["entity_types"]`` is a non-empty list, each string item is
    cleaned (lowercased, trimmed, restricted to ``[a-z0-9 _-]`` so a stray
    brace/punctuation can't leak into a prompt template or frontmatter value);
    non-string items (YAML nulls, numbers) are skipped. The cleaned list is
    de-duped (order preserving) and ``"other"`` is always appended when missing
    (it is the coercion fallback). Otherwise — key absent, not a list, empty,
    or fully malformed — :data:`DEFAULT_ENTITY_TYPES` is returned, so behavior
    is byte-identical to the default.

    ``warn`` logs a warning when ``entity_types`` is present-but-malformed. It is
    ``True`` for the compile path (a real config problem the author should see)
    and passed ``False`` by the config-READ endpoints, which run on every GET and
    must not spam the log for a malformed value.
    """
    raw = config.get("entity_types")
    if raw is None:
        return list(DEFAULT_ENTITY_TYPES)
    if not isinstance(raw, list):
        if warn:
            logger.warning(
                "config: 'entity_types' must be a list of strings, got %s — "
                "falling back to the default entity types.",
                type(raw).__name__,
            )
        return list(DEFAULT_ENTITY_TYPES)
    cleaned: list[str] = []
    for x in raw:
        if not isinstance(x, str):
            continue  # skip YAML nulls/numbers (str(None) would become "none")
        s = re.sub(r"[^a-z0-9 _-]+", "", x.strip().lower()).strip()
        if s and s not in cleaned:
            cleaned.append(s)
    if not cleaned:
        if warn:
            logger.warning(
                "config: 'entity_types' was present but yielded no usable values — "
                "falling back to the default entity types.",
            )
        return list(DEFAULT_ENTITY_TYPES)
    if "other" not in cleaned:
        cleaned.append("other")
    return cleaned


def resolve_extra_headers(config: dict) -> dict[str, str]:
    """Resolve the optional ``extra_headers:`` config key into a str→str dict.

    Some LiteLLM providers need extra HTTP headers on every request (e.g.
    GitHub Copilot's ``Editor-Version`` IDE-auth headers). Users opt in via
    an ``extra_headers:`` mapping in config.yaml; the result is forwarded to
    LiteLLM's ``extra_headers`` parameter on all LLM calls.

    Values are stringified (YAML may parse version-like values as numbers).
    Entries with a non-string/empty key or a non-scalar value are skipped.
    A non-mapping ``extra_headers`` is ignored entirely. Warnings are logged
    only when the key was present but malformed.
    """
    raw = config.get("extra_headers")
    if raw is None:
        return {}
    if not isinstance(raw, dict):
        logger.warning(
            "config: 'extra_headers' must be a mapping of header name to "
            "value, got %s — ignoring it.",
            type(raw).__name__,
        )
        return {}
    headers: dict[str, str] = {}
    for key, value in raw.items():
        if not isinstance(key, str) or not key.strip():
            logger.warning(
                "config: skipping 'extra_headers' entry with non-string or empty key: %r",
                key,
            )
            continue
        if value is None or not isinstance(value, (str, int, float, bool)):
            logger.warning(
                "config: skipping 'extra_headers' entry %r with non-scalar value: %r",
                key,
                value,
            )
            continue
        headers[key.strip()] = str(value)
    return headers


def resolve_parallel_tool_calls(config: dict) -> tuple[bool | None, bool]:
    """Resolve the optional ``parallel_tool_calls:`` key to ``(value, was_explicit)``.

    Absent → ``(None, False)`` so each agent applies its own default (see
    ``resolve_model_settings``). ``true``/``false`` → that bool; explicit
    ``null`` → ``None`` (omit — the Amazon Bedrock #175 escape hatch); both with
    ``was_explicit=True`` so they override every agent uniformly. An invalid
    value degrades to omit (never breaks a provider), with a warning.
    """
    if "parallel_tool_calls" not in config:
        return None, False
    value = config["parallel_tool_calls"]
    if value is None:
        return None, True
    if isinstance(value, bool):
        return value, True
    logger.warning(
        "config: 'parallel_tool_calls' must be true, false, or null, got %r "
        "— omitting the setting.",
        value,
    )
    return None, True


def resolve_timeout(config: dict) -> float | None:
    """Resolve the optional ``timeout:`` key to a finite positive number of seconds.

    Returns ``None`` (use LiteLLM's default) when absent or invalid; rejects
    bools and ``nan``/``inf``, warning when present but unusable.
    """
    raw = config.get("timeout")
    if raw is None:
        return None
    if isinstance(raw, bool) or not isinstance(raw, (int, float, str)):
        logger.warning(
            "config: 'timeout' must be a positive number of seconds, got %s — ignoring it.",
            type(raw).__name__,
        )
        return None
    try:
        value = float(raw)
    except (TypeError, ValueError):
        logger.warning(
            "config: 'timeout' must be a positive number of seconds, got %r — ignoring it.",
            raw,
        )
        return None
    if not math.isfinite(value) or value <= 0:
        logger.warning(
            "config: 'timeout' must be a finite positive number of seconds, got %s — ignoring it.",
            value,
        )
        return None
    return value


def resolve_concurrency(config: dict) -> int | None:
    """Resolve the optional ``concurrency:`` key — the cap on concurrent LLM
    calls OpenKB makes during ingest (PageIndex indexing and concept/entity
    compilation alike; they never run at the same time for one document, so
    one setting covers both).

    Returns ``None`` when absent, explicitly ``null``, or invalid (rejecting
    bools and non-positive values with a warning when present but unusable —
    an explicit ``null``/absent key is the normal "unset" case and stays
    silent, matching ``resolve_timeout``). Callers apply their own default (or
    omit the setting entirely) when this returns ``None``.
    """
    value = config.get("concurrency")
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        logger.warning(
            "config: 'concurrency' must be a positive integer, got %r — ignoring it.",
            value,
        )
        return None
    return value


def resolve_litellm_settings(config: dict) -> dict[str, Any]:
    """Resolve the optional ``litellm:`` mapping of LiteLLM module settings.

    Values are forwarded verbatim (the user owns them); only the container shape
    is enforced — returns ``{}`` if absent or not a mapping, and drops non-string
    keys. ``cli._apply_litellm_settings`` applies them.
    """
    raw = config.get("litellm")
    if raw is None:
        return {}
    if not isinstance(raw, dict):
        logger.warning(
            "config: 'litellm' must be a mapping of LiteLLM settings, got %s — ignoring it.",
            type(raw).__name__,
        )
        return {}
    settings: dict[str, Any] = {}
    for key, value in raw.items():
        if not isinstance(key, str):
            logger.warning("config: skipping 'litellm' entry with non-string key %r.", key)
            continue
        settings[key] = value
    return settings


# Shared by cli._setup_llm_key and resolve_credential_bundle so the CLI and
# REST paths apply identical litellm.* override semantics.
def resolve_per_request_overrides(
    config: dict[str, Any],
) -> tuple[dict[str, str], float | None, dict[str, Any]]:
    """Resolve extra_headers / timeout / litellm_settings with litellm.* overrides.

    ``litellm.extra_headers`` / ``litellm.timeout`` override the top-level
    ``extra_headers`` / ``timeout`` keys (matching legacy precedence), and are
    popped from the returned ``litellm_settings`` so they are not also applied
    as process-wide litellm module settings.
    """
    extra_headers = resolve_extra_headers(config)
    timeout = resolve_timeout(config)
    litellm_settings = resolve_litellm_settings(config)
    if "extra_headers" in litellm_settings:
        extra_headers = resolve_extra_headers(
            {"extra_headers": litellm_settings.pop("extra_headers")}
        )
    if "timeout" in litellm_settings:
        timeout = resolve_timeout({"timeout": litellm_settings.pop("timeout")})
    return extra_headers, timeout, litellm_settings


@dataclass(frozen=True)
class LlmCredentialBundle:
    """Immutable per-request LLM credential + config bundle.

    Resolved once from a KB's ``.env`` and ``config.yaml`` via
    :func:`resolve_credential_bundle`, then threaded through to LLM call sites
    so concurrent requests on a shared event-loop thread never see each other's
    key/headers/timeout (unlike the process-wide globals in
    :func:`openkb.config.runtime.set_extra_headers` / :func:`openkb.config.runtime.set_timeout`).
    """

    api_key: str | None = None
    base_url: str | None = None
    extra_headers: dict[str, str] = field(default_factory=dict)
    timeout: float | None = None
    parallel_tool_calls: bool | None = None
    parallel_tool_calls_explicit: bool = False


def resolve_credential_bundle(kb_dir: Path) -> LlmCredentialBundle:
    """Build an :class:`LlmCredentialBundle` from a KB's config, purely.

    Resolves ``LLM_API_KEY`` / ``OPENAI_API_BASE`` with per-KB precedence — the
    KB's own ``.env`` first, then the process environment, then the global
    ``~/.config/openkb/.env`` — and reads the KB's ``config.yaml`` for
    ``extra_headers`` / ``timeout`` / ``litellm``. This honors the same sources
    as ``cli._setup_llm_key`` (so a server configured via a process env var or
    the global ``.env`` keeps working) but is side-effect-free: ``os.environ``
    is never written, so concurrent requests for different KBs cannot see each
    other's key.
    """
    # Local imports to avoid circular dependency with main.py
    from .main import load_config

    kb_values: dict[str, str | None] = {}
    kb_env = kb_dir / ".env"
    if kb_env.exists():
        from dotenv import dotenv_values

        kb_values = dict(dotenv_values(str(kb_env)))

    global_values: dict[str, str | None] = {}
    # Access the public API's GLOBAL_CONFIG_DIR at runtime so test monkeypatches
    # on openkb.config.GLOBAL_CONFIG_DIR are honored. Import inside the function
    # to avoid a circular import (resolvers -> __init__ -> main -> resolvers).
    import openkb.config as _public_config

    global_env = _public_config.GLOBAL_CONFIG_DIR / ".env"
    if global_env.exists():
        from dotenv import dotenv_values

        global_values = dict(dotenv_values(str(global_env)))

    def _resolve_env(key: str) -> str | None:
        # KB-local .env wins, then the process environment, then the global
        # .env; empty values are treated as unset so they fall through.
        return kb_values.get(key) or os.environ.get(key) or global_values.get(key) or None

    api_key = _resolve_env("LLM_API_KEY")
    base_url = _resolve_env("OPENAI_API_BASE")

    # Local-first convenience (#49): when nothing is configured at all,
    # probe once per process for a local LLM server. Cloud users (any key
    # or base set) never pay the probe.
    if api_key is None and base_url is None:
        from openkb.local_server import detect_local_api_base

        base_url = detect_local_api_base()

    extra_headers: dict[str, str] = {}
    timeout: float | None = None
    parallel_tool_calls: bool | None = None
    parallel_tool_calls_explicit = False
    config_path = kb_dir / ".openkb" / "config.yaml"
    if config_path.exists():
        config = load_config(config_path)
        # Shared resolver so CLI and REST apply identical litellm.* override
        # semantics. litellm module-level settings (drop_params etc.) are
        # process globals and intentionally not carried per-request: the REST
        # server runs multiple KBs in one process, so they cannot be isolated.
        extra_headers, timeout, _ = resolve_per_request_overrides(config)
        parallel_tool_calls, parallel_tool_calls_explicit = resolve_parallel_tool_calls(config)

    return LlmCredentialBundle(
        api_key=api_key,
        base_url=base_url,
        extra_headers=extra_headers,
        timeout=timeout,
        parallel_tool_calls=parallel_tool_calls,
        parallel_tool_calls_explicit=parallel_tool_calls_explicit,
    )


def resolve_model_settings(*, default_parallel_tool_calls: bool | None = False) -> dict[str, Any]:
    """Assemble the agents-SDK ``ModelSettings`` kwargs from the process-wide LLM
    runtime settings — the single place tool-using agent builders wire them in.

    ``default_parallel_tool_calls`` (the caller's own historical default) is used
    only when config didn't set ``parallel_tool_calls``; an explicit value always
    wins. Tool-less agents (skill-eval graders) skip this and omit the setting —
    the SDK forwards an explicit ``False`` even without tools, which strict
    OpenAI-compatible endpoints reject.
    """
    from .runtime import get_extra_headers, get_parallel_tool_calls, get_timeout_extra_args

    value, was_explicit = get_parallel_tool_calls()
    parallel_tool_calls = value if was_explicit else default_parallel_tool_calls
    return {
        "extra_headers": get_extra_headers() or None,
        "extra_args": get_timeout_extra_args(),
        "parallel_tool_calls": parallel_tool_calls,
    }
