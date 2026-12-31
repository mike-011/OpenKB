"""Read/patch helpers for the ``GET``/``PATCH /api/v1/kb/config`` endpoints.

Kept out of ``api.py`` so that module stays under the per-file line limit
(``tests/test_file_size.py``). ``apply_kb_config_patch`` performs a
read-modify-write over both ``config.yaml`` and ``.env``; its caller (the PATCH
endpoint) MUST hold the per-KB mutation lock.
"""

from __future__ import annotations

import logging
import os
from pathlib import Path
from typing import Literal

from fastapi import HTTPException
from pydantic import ValidationError

from openkb import config as _config_module
from openkb.api_models import (
    _KB_CONFIG_WRITABLE_KEYS,
    GlobalConfigPatchRequest,
    GlobalConfigResponse,
    GlobalConfigValues,
    KbConfigPatchRequest,
    KbConfigResponse,
    _KbConfigWritable,
)
from openkb.api_values import check_credential, check_kb_root, invalid_setting, shown, shown_address
from openkb.block_address import block_address
from openkb.config import (
    DEFAULT_CONFIG,
    _atomic_yaml_dump,
    _load_global_config_unlocked,
    _with_global_config_lock,
    load_global_config,
    resolve_credential_bundle,
    resolve_effective_config,
    resolve_entity_types,
    save_config,
)
from openkb.config_files import UnusableModelError, read_mapping
from openkb.envfile import merge_env_file
from openkb.page_languages import page_languages
from openkb.stored_settings import is_text

logger = logging.getLogger(__name__)


# `languages` belongs to one knowledge base.
_GLOBAL_CONFIG_WRITABLE_KEYS = _KB_CONFIG_WRITABLE_KEYS - {"languages"}


def _unknown_fields(names: set[str], writable: set[str]) -> str:
    """A name can be a key that was sent in the wrong place (#968)."""
    unknown = ", ".join(sorted(map(shown, names)))
    known = ", ".join(sorted(writable))
    return f"Unknown config field(s): {unknown}. Known fields: {known}"


def _reject_bad_credentials(
    request: KbConfigPatchRequest | GlobalConfigPatchRequest,
) -> None:
    """Reject a credential value that ``.env`` cannot hold BEFORE it gets there.

    ``.env`` is line-oriented (``KEY=VALUE\\n``), so an ``api_key`` or
    ``openai_api_base`` containing any character the ``.env`` parser splits on
    (see :func:`openkb.api_values.check_credential`) would inject extra KEY=VALUE
    lines. Raise a 400 naming the offending field (the value is never logged). Merge-patch
    semantics: only fields the client actually sent are checked
    (``model_fields_set``); an explicit ``null`` (clear) carries no value.
    """
    secret = request.api_key
    values = {
        "api_key": None if secret is None else secret.get_secret_value(),
        "openai_api_base": request.openai_api_base,
    }
    for name, value in values.items():
        if name in request.model_fields_set and value is not None:
            try:
                check_credential(name, value)
            except ValueError as exc:
                raise HTTPException(status_code=400, detail=str(exc)) from exc


def _merge_patch_env(env_path: Path, updates: dict[str, str | None]) -> None:
    """Securely merge-patch a ``.env`` credential file (shared KB/global writer).

    Callers MUST hold the relevant write lock. The bytes and the ``0600`` mode
    are :func:`openkb.envfile.merge_env_file`.
    """
    merge_env_file(env_path, updates)


def read_kb_config(kb_dir: Path) -> KbConfigResponse:
    """Build the config response for a KB.

    Reports the EFFECTIVE scalar values (DEFAULT -> global.yaml -> KB config.yaml
    via resolve_effective_config), plus per-field ``sources`` and the raw
    ``global_values`` so the UI can render 继承(全局/默认) vs 本库覆盖. Credentials
    (openai_api_base plaintext + has_api_key presence flag) are bundle-resolved
    and unchanged; the API key value is NEVER exposed.
    """
    effective, sources = resolve_effective_config(kb_dir)
    bundle = resolve_credential_bundle(kb_dir)
    global_config = load_global_config()
    global_model = global_config.get("model")
    block = effective.get("litellm")
    written = block.get("api_base") if isinstance(block, dict) else None
    used = block_address(effective)
    setting: Literal["gateway_api_base", "litellm: api_base"] | None = None
    if bundle.gateway:
        setting = "gateway_api_base"
    elif used:
        setting = "litellm: api_base"
    return KbConfigResponse(
        model=effective["model"],
        language=effective["language"],
        languages=page_languages(effective, "index.md"),
        pageindex_threshold=effective["pageindex_threshold"],
        # Cleaned effective list (what the compiler will use), not the raw stored
        # value — resolve_entity_types defaults + dedupes + ensures "other".
        entity_types=resolve_entity_types(effective, warn=False),
        # An address of config.yaml cannot be edited on the page, so its login is hidden
        # (#1133). One from .env is shown as it is: the page would save the stars.
        openai_api_base=(
            shown_address(bundle.base_url) if setting and bundle.base_url else bundle.base_url
        ),
        api_base_setting=setting,
        api_base_block_ignored=bool(
            not bundle.gateway and isinstance(written, str) and written.strip() and not used
        ),
        has_api_key=bundle.api_key is not None,
        sources=sources,
        global_values=GlobalConfigValues(
            model=global_model if is_text(global_model) else None,
            language=global_config.get("language"),
            pageindex_threshold=global_config.get("pageindex_threshold"),
            entity_types=global_config.get("entity_types"),
        ),
    )


def _inherit_the_language(config: dict) -> None:
    """The first of ``languages`` decides without ``language``, so it follows as well."""
    if isinstance(config.get("languages"), list):
        inherited = load_global_config().get("language") or DEFAULT_CONFIG["language"]
        rest = [name for name in config["languages"] if name != inherited]
        config["languages"] = [inherited, *rest]


def apply_kb_config_patch(kb_dir: Path, request: KbConfigPatchRequest) -> None:
    """Apply a JSON Merge Patch (RFC 7386) to a KB's ``config.yaml`` and ``.env``.

    The caller MUST hold the per-KB mutation lock: this is a read-modify-write
    over both files, so two concurrent patches without the lock would silently
    drop one's fields. Merge-patch semantics rely on ``model_fields_set`` so an
    ABSENT field is left unchanged while an explicit ``null`` CLEARS it — a plain
    ``is None`` check cannot tell the two apart. An unknown ``config`` key is a
    400 (not a silent no-op). Credential values are never logged.
    """
    fields_set = request.model_fields_set
    # First of all: a refused request must not change half of the settings.
    _reject_bad_credentials(request)

    if request.config is not None:
        unknown = set(request.config) - _KB_CONFIG_WRITABLE_KEYS
        if unknown:
            raise HTTPException(
                status_code=400,
                detail=_unknown_fields(unknown, _KB_CONFIG_WRITABLE_KEYS),
            )
        # Validate VALUE types before touching disk: a wrong-typed value is a
        # client error (400), and persisting it would 500 every future GET.
        try:
            validated = _KbConfigWritable.model_validate(request.config)
        except ValidationError as exc:
            raise HTTPException(status_code=400, detail=invalid_setting(exc)) from exc
        config_path = kb_dir / ".openkb" / "config.yaml"
        # RAW read of the KB's own config.yaml — NOT load_config(), which
        # merges in DEFAULT_CONFIG. Merging defaults here would materialize
        # every default key (model/language/pageindex_threshold/...) into
        # config.yaml on the very next save_config() below, permanently
        # KB-pinning them to their default values and breaking
        # resolve_effective_config's global/default inheritance for every
        # scalar the client didn't ask to change (see resolve_effective_config
        # in config.py, which does the same raw read for its null-inherit gate).
        if config_path.exists():
            config = read_mapping(config_path)
        else:
            config = {}
        # Persist the VALIDATED/coerced values (e.g. "20"→20), not the raw dict:
        # a coercible-but-wrong-typed value (numeric string, bool) would otherwise
        # land on disk verbatim and crash downstream int comparisons. exclude_unset
        # keeps merge-patch semantics — only the keys the client sent get touched.
        # RFC 7386: an explicit null REMOVES the key (revert to inherited),
        # while an absent field is left unchanged. model_fields_set (via
        # exclude_unset) distinguishes the two; a None value = explicit null.
        dumped = validated.model_dump(exclude_unset=True)
        for key, value in dumped.items():
            if value is None:
                config.pop(key, None)
            else:
                config[key] = value
        if "language" in dumped and dumped["language"] is None and "languages" not in dumped:
            _inherit_the_language(config)
        save_config(config_path, config)

    if "api_key" in fields_set or "openai_api_base" in fields_set:
        # The shared writer does the secure atomic 0o600 write.
        updates: dict[str, str | None] = {}
        if "api_key" in fields_set:
            updates["LLM_API_KEY"] = (
                None if request.api_key is None else request.api_key.get_secret_value()
            )
        if "openai_api_base" in fields_set:
            updates["OPENAI_API_BASE"] = request.openai_api_base
        _merge_patch_env(kb_dir / ".env", updates)
        logger.info(
            "kb/config credential rotation: kb=%s fields=%s",
            request.kb,
            sorted(f for f in ("api_key", "openai_api_base") if f in fields_set),
        )


def read_global_config() -> GlobalConfigResponse:
    """The global default scalars, DEFAULT_CONFIG-filled where global.yaml is
    silent, plus the global-default credentials read from the global ``.env``.

    Credentials come from ``GLOBAL_CONFIG_DIR / ".env"`` (the lowest-precedence
    source in ``resolve_credential_bundle``): ``openai_api_base`` is reported
    plaintext, ``has_api_key`` is a presence flag only — the key value is NEVER
    exposed. An empty string in the ``.env`` counts as unset.
    """
    from dotenv import dotenv_values

    gc = load_global_config()
    if not is_text(gc.get("model", "")):
        raise UnusableModelError(_config_module.GLOBAL_CONFIG_PATH)
    # GLOBAL_CONFIG_DIR is read through the module object (not imported by name)
    # because tests monkeypatch openkb.config.GLOBAL_CONFIG_DIR per test.
    env_path = _config_module.GLOBAL_CONFIG_DIR / ".env"
    env_values: dict[str, str | None] = {}
    if env_path.exists():
        env_values = dict(dotenv_values(str(env_path)))
    return GlobalConfigResponse(
        model=gc.get("model", DEFAULT_CONFIG["model"]),
        language=gc.get("language", DEFAULT_CONFIG["language"]),
        pageindex_threshold=gc.get("pageindex_threshold", DEFAULT_CONFIG["pageindex_threshold"]),
        # Effective global vocabulary (cleaned; defaults to DEFAULT_ENTITY_TYPES).
        entity_types=resolve_entity_types(gc, warn=False),
        # Report the EFFECTIVE root (env > global.yaml kb_root > default) via the
        # module object so a test-monkeypatched GLOBAL_CONFIG_DIR is honored.
        kb_root=str(_config_module.kb_root_dir()),
        kb_root_env_pinned=bool(os.environ.get("OPENKB_KB_ROOT")),
        openai_api_base=(env_values.get("OPENAI_API_BASE") or None),
        has_api_key=bool(env_values.get("LLM_API_KEY")),
    )


def apply_global_config_patch(request: GlobalConfigPatchRequest) -> None:
    """Apply an RFC 7386 merge-patch to the whitelisted scalar keys of
    global.yaml. Reuses _KbConfigWritable for VALUE-type validation (a wrong
    type is a 400, never persisted) and MUST preserve the non-scalar global keys
    (known_kbs / kb_aliases / default_kb) by merging into the loaded dict.

    The read-modify-write is done under config._with_global_config_lock() held
    across the ENTIRE section — not just the write — mirroring exactly how
    config.register_kb/register_kb_alias mutate global.yaml: load via the
    UNLOCKED _load_global_config_unlocked() and write DIRECTLY with
    _atomic_yaml_dump while still holding the lock. Without this, a concurrent
    registry mutation (e.g. ``openkb kb add`` -> register_kb, or another PATCH)
    landing between an unlocked read and a separately-locked save would be
    silently clobbered by this endpoint's stale in-memory dict, wiping the KB
    registry. This deliberately does NOT call load_global_config()/
    save_global_config() here: save_global_config() re-acquires the same
    (non-reentrant, flock-based) lock internally, which would deadlock if
    invoked from inside a lock we're already holding.

    The optional top-level ``kb_root`` field is merged into the SAME global.yaml
    write (it is a plain registry-style key, not a scalar in ``config`` and not a
    credential): a string sets it, an explicit null removes it (revert to the
    default root), an absent field leaves it unchanged.

    Credentials (``api_key`` / ``openai_api_base``) are written to the global
    ``.env`` (``GLOBAL_CONFIG_DIR / ".env"``) with the SAME secure, atomic,
    0o600 read-modify-write ``apply_kb_config_patch`` uses for a KB's ``.env``,
    also under the global lock so a concurrent registry mutation cannot race.
    The api_key value is never returned or logged.

    Validation happens BEFORE the lock is touched, so a bad request still
    returns 400 without acquiring the lock or reading/writing disk.
    """
    fields_set = request.model_fields_set
    write_env = "api_key" in fields_set or "openai_api_base" in fields_set
    write_kb_root = "kb_root" in fields_set

    # Reject newline/CR injection in credential VALUES before the lock is touched
    # (a bad value is a 400 that never acquires the lock or writes disk).
    if write_env:
        _reject_bad_credentials(request)

    # A non-empty kb_root MUST be absolute — mirrors resolve_init_kb_dir / the
    # /init `path` guard. A relative root would resolve against the server's cwd
    # (unstable), so reject it with a 400 before the lock. Empty/whitespace (and
    # explicit null) still clear it (handled in the write section below).
    if write_kb_root and request.kb_root is not None and request.kb_root.strip():
        try:
            check_kb_root(request.kb_root)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    # Validate scalar VALUE types before touching disk (a wrong type is a 400,
    # never persisted). Done outside the lock.
    dumped: dict[str, object] | None = None
    if request.config is not None:
        unknown = set(request.config) - _GLOBAL_CONFIG_WRITABLE_KEYS
        if unknown:
            raise HTTPException(
                status_code=400,
                detail=_unknown_fields(unknown, _GLOBAL_CONFIG_WRITABLE_KEYS),
            )
        try:
            validated = _KbConfigWritable.model_validate(request.config)
        except ValidationError as exc:
            raise HTTPException(status_code=400, detail=invalid_setting(exc)) from exc
        dumped = validated.model_dump(exclude_unset=True)

    if dumped is None and not write_env and not write_kb_root:
        return

    with _with_global_config_lock():
        if dumped is not None or write_kb_root:
            gc = _load_global_config_unlocked()
            if dumped is not None:
                for key, value in dumped.items():
                    if value is None:
                        gc.pop(key, None)  # RFC 7386 removal -> back to DEFAULT_CONFIG
                    else:
                        gc[key] = value
            if write_kb_root:
                # kb_root is a plain global.yaml key (like known_kbs), NOT a
                # scalar in `config` and NOT a credential — it is merged directly
                # into the loaded dict, never routed to the .env. RFC 7386:
                # explicit null (or an empty/whitespace string) removes it
                # (revert to the default root), a non-empty absolute string sets
                # it. Env OPENKB_KB_ROOT still overrides it at runtime.
                if request.kb_root is None or not request.kb_root.strip():
                    gc.pop("kb_root", None)
                else:
                    gc["kb_root"] = request.kb_root
            # GLOBAL_CONFIG_PATH is read through the module object (not imported
            # by name) because tests monkeypatch openkb.config.GLOBAL_CONFIG_PATH
            # per test; a `from openkb.config import GLOBAL_CONFIG_PATH` would
            # freeze a stale Path captured at first import.
            _atomic_yaml_dump(_config_module.GLOBAL_CONFIG_PATH, gc)
        if write_env:
            _write_global_env(request, fields_set)


def _write_global_env(request: GlobalConfigPatchRequest, fields_set: set[str]) -> None:
    """Read-modify-write the global ``.env`` credential file, mirroring the
    per-KB ``.env`` write in ``apply_kb_config_patch``.

    MUST be called while holding ``_with_global_config_lock()`` (a
    read-modify-write). RFC 7386: an explicit ``null`` removes the key while an
    absent field is left unchanged (``model_fields_set`` distinguishes them).
    Newline rejection has already happened at the request-validation layer
    (:func:`_reject_bad_credentials`, before the lock). The shared writer
    does the secure atomic 0o600 write; the key VALUE is never logged.
    """
    updates: dict[str, str | None] = {}
    if "api_key" in fields_set:
        updates["LLM_API_KEY"] = (
            None if request.api_key is None else request.api_key.get_secret_value()
        )
    if "openai_api_base" in fields_set:
        updates["OPENAI_API_BASE"] = request.openai_api_base
    # Module object, not a by-name import: tests monkeypatch GLOBAL_CONFIG_DIR.
    _merge_patch_env(_config_module.GLOBAL_CONFIG_DIR / ".env", updates)
    logger.info(
        "global/config credential rotation: fields=%s",
        sorted(f for f in ("api_key", "openai_api_base") if f in fields_set),
    )
