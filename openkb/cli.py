"""OpenKB CLI — command-line interface for the knowledge base workflow."""

from __future__ import annotations

# Silence import-time warnings (e.g. pydub's missing-ffmpeg warning emitted
# when markitdown pulls it in). markitdown later clobbers the filters during
# its own import, so we re-apply after all imports below.
import warnings

warnings.filterwarnings("ignore")

import asyncio
import copy
import json
import logging
from dataclasses import dataclass, field
import shutil
import sys
import time
import uuid
from functools import wraps
from pathlib import Path
from typing import Any, Literal

import os

from agents import set_tracing_disabled

set_tracing_disabled(True)

import click


# Silence LiteLLM's "could not pre-load <aws-service> response stream
# shape" warnings — they fire at import time when ``botocore`` isn't
# installed, but botocore is only needed for AWS Bedrock / SageMaker
# users. Filter must be attached before ``import litellm`` runs.
class _SuppressLiteLLMPreloadWarnings(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        return "could not pre-load" not in record.getMessage()


logging.getLogger("LiteLLM").addFilter(_SuppressLiteLLMPreloadWarnings())

import litellm

litellm.suppress_debug_info = True

from openkb import doc_names
from openkb.add_failure import (
    add_warning,
    failure_code,
    failure_message,
    forget_failure,
    note_failure,
    reason_details,
    refused_by,
    raw_is_linked,
    refused_server,
    skip_code,
    skip_message,
    stop_text,
    too_long_text,
    with_kept,
)
from openkb.error_logins import install_log_filter, shown_error
from openkb.agent import retry_policy
from openkb.agent.compiler import DEFAULT_COMPILE_CONCURRENCY, CompileOutcome, compile_long_doc
from openkb.agent.ollama_adapter import rewrite_ollama_model
from openkb.add_failure import error_text
from openkb.config import (
    DEFAULT_CONFIG,
    resolve_effective_config,
    save_config,
    load_global_config,
    register_kb,
    resolve_auto_delete_added_files,
    resolve_concurrency,
    set_extra_headers,
    resolve_parallel_tool_calls,
    set_parallel_tool_calls,
    set_timeout,
    resolve_per_request_overrides,
)
from openkb.context_length import (
    refuse_cut_requests,
    refuse_long_pdf,
    resolve_context_length,
    set_context_length,
    watch_requests,
)
from openkb.debug_log import debug_requested
from openkb.debug_log import per_file_debug_log as _per_file_debug_log
from openkb.add_coordinator import _cleanup_staging_dirs
from openkb.converter import (
    NoTextError,
    _registry_path,
    _sanitize_stem,
    convert_document,
    is_empty_file,
    publish_raw_copy,
    resolve_doc_name_from_key,
    source_key,
)
from openkb.envfile import check_env_value, load_env_file, merge_env_file
from openkb.host_notice import announce_process_host, remember_kb_env
from openkb.indexer import (
    _cloud_display_stem,
    _write_long_doc_artifacts,
    prepare_cloud_import,
)
from openkb.locks import atomic_write_json, atomic_write_text, kb_ingest_lock, kb_read_lock
from openkb.log import append_log
from openkb.logger_notice import forget_loggers
from openkb.mutation import publish_staged_tree
from openkb.raw_guard import RawEditedError, is_edited, overwriting_raw, refuse_if_edited
from openkb.schema import AGENTS_MD, INDEX_SEED, PAGE_CONTENT_DIRS
from openkb.script_pages import index_long_script
from openkb.script_text import SCRIPT_LANGUAGES
from openkb.stored_settings import check_text

# Suppress warnings after all imports — markitdown overrides filters at import time
import warnings

warnings.filterwarnings("ignore")

logger = logging.getLogger(__name__)


def _configure_console_logging(console_level: int = logging.WARNING) -> None:
    """Set up root logging with the console handler pinned to ``console_level``.

    The default (WARNING) means the console only ever shows WARNING+
    messages. Historically ``-v``/``--verbose`` raised the ``openkb`` logger
    to DEBUG *and* let that flow straight to the console via the root handler
    ``logging.basicConfig`` installs, which is unusable for a batch ``add``
    over many files (the request/response dump for every LLM call would
    scroll past). DEBUG detail for ``add`` is instead captured per file by
    ``_per_file_debug_log`` into ``logs/<file>.log`` — and the ``add`` command
    keeps the console at the WARNING default even under ``-v``. Every other
    command passes ``console_level=logging.DEBUG`` under ``-v`` so verbose
    logging is actually visible on the console. The root logger itself always
    stays at WARNING, so third-party DEBUG/INFO noise (LiteLLM & co.) is
    filtered before it reaches any handler regardless of ``console_level``.
    """
    root_logger = logging.getLogger()
    if not root_logger.handlers:
        handler = logging.StreamHandler()
        handler.setFormatter(logging.Formatter("%(name)s %(levelname)s: %(message)s"))
        root_logger.addHandler(handler)
    for existing_handler in root_logger.handlers:
        existing_handler.setLevel(console_level)
    root_logger.setLevel(logging.WARNING)


_KNOWN_PROVIDER_KEYS = (
    "OPENAI_API_KEY",
    "ANTHROPIC_API_KEY",
    "GEMINI_API_KEY",
    "DEEPSEEK_API_KEY",
    "MISTRAL_API_KEY",
    "MOONSHOT_API_KEY",
    "ZHIPUAI_API_KEY",
    "DASHSCOPE_API_KEY",
)

# Providers that authenticate via OAuth device flow (subscription login
# handled by LiteLLM itself) — no API key env var is needed, so the
# missing-key warning would be a false alarm for them.
_OAUTH_PROVIDERS = {"chatgpt", "github_copilot"}

# A local server, or the cloud's own credentials: no API key either.
_KEYLESS_PROVIDERS = {"ollama", "ollama_chat", "bedrock", "bedrock_converse", "vertex_ai"}

# Other variables LiteLLM accepts instead of ``<PROVIDER>_API_KEY``.
_OTHER_KEY_NAMES = {"gemini": ("GOOGLE_API_KEY",)}


def _extract_provider(model: str) -> str | None:
    """Extract the LiteLLM provider name from a model string.

    ``model`` uses ``provider/model`` LiteLLM format.
    OpenAI models can omit the prefix; default to ``"openai"``.
    """
    model = model.strip()
    if not model:
        return None
    if "/" in model:
        return model.split("/")[0].lower()
    return "openai"


# What LiteLLM had before the config set it, by key.
_litellm_before: dict[str, object] = {}


def _apply_litellm_settings(settings: dict) -> None:
    """Set each ``litellm:`` key verbatim onto the litellm module (process-wide
    globals, so they reach every LiteLLM call). Skips with a warning a key the
    installed litellm doesn't define, or one that is a litellm function (e.g.
    ``completion``) since overwriting it would break later calls. A key that an
    earlier call set and that is gone now gets its old value back.
    """
    forget_loggers(settings)
    for key in _litellm_before.keys() - settings.keys():
        setattr(litellm, key, _litellm_before.pop(key))
    for key, value in settings.items():
        if not hasattr(litellm, key):
            logger.warning(
                "config: LiteLLM has no setting %r — ignoring it "
                "(check the spelling or your installed litellm version).",
                key,
            )
            continue
        if callable(getattr(litellm, key)):
            logger.warning(
                "config: 'litellm.%s' is a LiteLLM function, not a setting — "
                "refusing to overwrite it from the litellm: config block.",
                key,
            )
            continue
        # A copy: LiteLLM adds to its lists.
        _litellm_before.setdefault(key, copy.copy(getattr(litellm, key)))
        setattr(litellm, key, value)


def _setup_llm_key(kb_dir: Path | None = None) -> None:
    """Set LiteLLM API key from LLM_API_KEY env var if present.

    Load order (override=False, so first one wins):
    1. System environment variables (already set)
    2. KB-local .env  (kb_dir/.env)
    3. Global .env    (~/.config/openkb/.env)

    Also propagates to provider-specific env vars (OPENAI_API_KEY, etc.)
    so that the Agents SDK litellm provider can pick them up.
    Provider is auto-detected from the KB config when available; otherwise
    a common provider set is used as a fallback.
    """
    from openkb.block_address import process_address, use_block_address, warn_unused_variable
    from openkb.llm_endpoint import (
        PROCESS_FIRST,
        configured_gateway_api_base,
        resolve_llm_endpoint,
        switch_off_reroutes,
        use_gateway,
        warn_ignored_addresses,
    )

    # First, so that a wrong ``gateway_api_base`` stops here with nothing changed. A gateway
    # that is gone from the config must not hide an address in a .env file.
    # Its host is named further down, together with a proxy from the .env (#937).
    gateway = configured_gateway_api_base(kb_dir, announce=False)
    if gateway is None:
        use_gateway(None)

    if kb_dir is not None:
        env_file = kb_dir / ".env"
        if env_file.exists():
            before = set(os.environ)
            load_env_file(env_file)
            remember_kb_env(kb_dir, before)

    from openkb.config import GLOBAL_CONFIG_DIR

    global_env = GLOBAL_CONFIG_DIR / ".env"
    if global_env.exists():
        load_env_file(global_env)

    api_key = os.environ.get("LLM_API_KEY", "")

    # Try to resolve the active provider, extra headers, and request timeout
    # from the KB config
    provider: str | None = None
    extra_headers: dict[str, str] = {}
    timeout: float | None = None
    parallel_tool_calls: bool | None = None
    parallel_tool_calls_explicit = False
    context_length: int | None = None
    litellm_settings: dict = {}
    if kb_dir is not None:
        # Resolve model the same way the command bodies do (DEFAULT -> global.yaml
        # -> KB config.yaml) so provider extraction sees the effective, global-
        # layered model. Reading KB config.yaml alone would miss a global-only
        # default model (or fall back to DEFAULT_CONFIG's model) and derive the
        # wrong provider. resolve_effective_config handles a missing config.yaml
        # internally, so no config_path.exists() gate is needed.
        config = resolve_effective_config(kb_dir)[0]
        model = rewrite_ollama_model(config.get("model", DEFAULT_CONFIG["model"]))
        # A gateway speaks the OpenAI protocol for every model (#423).
        provider = "openai" if gateway else _extract_provider(str(model))
        extra_headers, timeout, litellm_settings = resolve_per_request_overrides(config)
        parallel_tool_calls, parallel_tool_calls_explicit = resolve_parallel_tool_calls(config)
        context_length = resolve_context_length(config)
    set_extra_headers(extra_headers)
    set_timeout(timeout)
    set_context_length(context_length)
    set_parallel_tool_calls(parallel_tool_calls, parallel_tool_calls_explicit)
    if gateway:
        switch_off_reroutes(kb_dir, litellm_settings)
    _apply_litellm_settings(litellm_settings)

    if not api_key:
        # Check if any provider key is already set. OAuth-based providers
        # (ChatGPT subscription, GitHub Copilot) don't use API keys at all,
        # so the warning is skipped for them.
        check_keys: tuple[str, ...] = _KNOWN_PROVIDER_KEYS
        if provider:
            check_keys = (f"{provider.upper()}_API_KEY", *_OTHER_KEY_NAMES.get(provider, ()))
        has_key = any(os.environ.get(k) for k in check_keys)
        if not has_key and provider not in _OAUTH_PROVIDERS | _KEYLESS_PROVIDERS:
            click.echo(
                "Warning: No LLM API key found. Set one of:\n"
                f"  1. {kb_dir / '.env' if kb_dir else '<kb_dir>/.env'} — LLM_API_KEY=sk-...\n"
                f"  2. {GLOBAL_CONFIG_DIR / '.env'} — LLM_API_KEY=sk-...\n"
                "  3. Export LLM_API_KEY in your shell profile"
            )
    else:
        litellm.api_key = api_key

        # Dynamically set the provider-specific env var when possible
        if provider:
            provider_env = f"{provider.upper()}_API_KEY"
            if not os.environ.get(provider_env):
                os.environ[provider_env] = api_key

        # Fallback: also set common provider keys so multi-provider
        # configs (e.g. PageIndex Cloud) still work. Never the key of a
        # gateway: it must not reach the host of a provider (#423).
        for env_var in () if gateway else _KNOWN_PROVIDER_KEYS:
            if not os.environ.get(env_var):
                os.environ[env_var] = api_key

    # The endpoint is decided in one pure place (#222) and applied here: a CLI
    # run serves a single KB, so process-wide state is the contract. This
    # replaces the old import-time mutation in agent.ollama_adapter, whose
    # effect depended on whether the adapter happened to be imported before or
    # after the .env loading above. An explicit OLLAMA_API_BASE always wins.
    # PROCESS_FIRST is the same order as the load_dotenv calls above (#389).
    if kb_dir is not None:
        use_block_address(None if gateway else config)
        if not gateway:
            warn_unused_variable(kb_dir, str(model))
    if kb_dir is not None and announce_process_host(kb_dir, str(model), gateway) and gateway:
        warn_ignored_addresses(kb_dir, gateway)
    use_gateway(gateway)
    endpoint = resolve_llm_endpoint(kb_dir, precedence=PROCESS_FIRST)
    # The address of the ``litellm:`` block goes with each request; a variable would outlive it.
    if endpoint and not process_address():
        # Ollama-scoped only: a process-global ``litellm.api_base`` would
        # reroute every provider's requests, so it is never written (#243).
        if not os.environ.get("OLLAMA_API_BASE"):
            os.environ["OLLAMA_API_BASE"] = endpoint


# Supported document extensions for the `add` command
SUPPORTED_EXTENSIONS = {
    ".pdf",
    ".md",
    ".markdown",
    ".docx",
    ".pptx",
    ".xlsx",
    ".xls",
    ".html",
    ".htm",
    ".txt",
    ".csv",
    ".sh",
    ".bat",
    ".cmd",
    ".ps1",
    ".py",
}

# Map raw doc types to display types
_TYPE_DISPLAY_MAP = {
    "long_pdf": "pageindex",
    "long_script": "pageindex",
    "pageindex_cloud": "pageindex",
}

# Outcome of a single-document add/import. "added_partial" means the document
# was ingested and every concept/entity that *did* generate was written, but
# one or more planned concept/entity updates were unrecoverable (even after
# the in-process retry sweep in ``_compile_concepts``). The source hash is
# registered carrying the ``partial`` state (#224 — ``status: "partial"`` plus
# the missing slugs) so the document stays visible to list/remove/recompile
# and a targeted retry (re-add the file, or ``openkb recompile``) converges it.
AddStatus = Literal["added", "added_partial", "skipped", "failed"]

# Registry types that were compiled via the long-doc pipeline (tree + per-page
# JSON source), as opposed to short docs (markdown source). Both the local
# long-PDF type and cloud imports belong here — they share the long-doc
# summary/source layout and recompile path.
_LONG_DOC_TYPES = {"long_pdf", "long_script", "pageindex_cloud"}


def _is_long_doc(meta: dict) -> bool:
    return meta.get("type") in _LONG_DOC_TYPES


_SHORT_DOC_TYPES = {
    "pdf",
    "docx",
    "md",
    "markdown",
    "html",
    "htm",
    "txt",
    "csv",
    "pptx",
    "xlsx",
    "xls",
}


def _display_type(raw_type: str) -> str:
    """Map a raw stored doc type to a display type string."""
    if raw_type in _TYPE_DISPLAY_MAP:
        return _TYPE_DISPLAY_MAP[raw_type]
    if raw_type in _SHORT_DOC_TYPES:
        return "short"
    return raw_type


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _has_kb_settings(folder: Path) -> bool:
    """Whether ``folder`` is a knowledge base: ``.openkb`` with its settings file.

    The folder name alone is not enough: ``~/.openkb/skills/`` holds the user's
    own skills and must not turn the home folder into a knowledge base (#567).
    """
    return (folder / ".openkb" / "config.yaml").is_file()


def _init_refusal(folder: Path) -> str | None:
    """Why ``folder`` must not be initialized, or None if it may be."""
    if _has_kb_settings(folder):
        return "Knowledge base already initialized"
    if not (folder / ".openkb").exists():
        return None
    # A knowledge base that lost its settings: init would write empty files over these.
    for name in (".openkb/hashes.json", "wiki/index.md", "wiki/log.md", "wiki/AGENTS.md"):
        if (folder / name).exists():
            return (
                f"The folder has {name}, but .openkb/config.yaml is missing; "
                "put it back (an empty file is enough)"
            )
    return None


class InitRefusedError(FileExistsError):
    """``initialize_kb`` changed nothing; ``reason`` holds no path of the server."""

    def __init__(self, reason: str, folder: Path) -> None:
        super().__init__(f"{reason}: {folder}")
        self.reason = reason


def _warn_lost_settings(folder: Path) -> None:
    """Say, once in a command, why ``folder`` with a document list is passed over (#877)."""
    if not (folder / ".openkb" / "hashes.json").is_file():
        return
    ctx = click.get_current_context(silent=True)
    told = ctx.meta.setdefault("openkb.lost_settings", set()) if ctx else set()
    if folder not in told:
        told.add(folder)
        click.echo(f"[WARN] {folder} is not used: {_init_refusal(folder)}.", err=True)


def _find_kb_dir(override: Path | None = None) -> Path | None:
    """Find the KB root: explicit override → walk up from cwd → global default_kb."""
    # 0. Explicit override (--kb-dir or OPENKB_DIR)
    if override is not None:
        if _has_kb_settings(override):
            return override
        _warn_lost_settings(override)
        return None
    # 1. Walk up from cwd
    current = Path.cwd().resolve()
    while True:
        if _has_kb_settings(current):
            return current
        _warn_lost_settings(current)
        parent = current.parent
        if parent == current:
            break
        current = parent
    # 2. Fall back to global config default_kb
    gc = load_global_config()
    default = gc.get("default_kb")
    if default:
        p = Path(default)
        if _has_kb_settings(p):
            return p
        _warn_lost_settings(p)
    return None


def _validate_skill_name(name: str) -> str | None:
    """Validate a skill slug. Returns None if OK, an error message if not.

    Rules: lowercase ``[a-z0-9-]``, no leading/trailing dash, no consecutive
    dashes, 1-64 characters. This matches the directory name we'll create
    under ``<kb>/output/skills/`` and the ``name:`` frontmatter field.
    """
    if not name:
        return "Skill name must not be empty."
    if len(name) > 64:
        return "Skill name must be at most 64 characters."
    if not all(("a" <= c <= "z") or ("0" <= c <= "9") or c == "-" for c in name):
        return "Skill name must contain only lowercase letters, digits, and dashes."
    if name.startswith("-"):
        return "Skill name must not have a leading dash."
    if name.endswith("-"):
        return "Skill name must not have a trailing dash."
    if "--" in name:
        return "Skill name must not contain consecutive dashes."
    if name.endswith("-workspace"):
        return "Skill name must not end in '-workspace': that folder holds the saved versions."
    return None


def _preflight_skill_new(kb_dir: Path, name: str) -> str | None:
    """Run shared safety gates for ``openkb skill new`` / ``/skill new``.

    Checks (in order):
      * skill name is a valid kebab-case slug
      * ``<kb>/wiki`` exists
      * any of ``<kb>/wiki/{summaries,concepts,entities}`` has at least
        one file (i.e. some document has been ingested + compiled)

    Returns ``None`` if all gates pass, else a single-line error message
    suitable to print to the user.

    Overwrite handling is NOT done here — the CLI handles it with
    ``-y`` + ``click.confirm``; chat refuses overwrite outright.
    """
    err = _validate_skill_name(name)
    if err:
        return err

    wiki = kb_dir / "wiki"
    if not wiki.is_dir():
        return "No wiki found in this KB. Run `openkb add <source>` to ingest documents first."

    has_content = any(
        (wiki / sub).is_dir() and any((wiki / sub).iterdir()) for sub in PAGE_CONTENT_DIRS
    )
    if not has_content:
        return (
            "Wiki has no compiled content yet. Ingest at least one "
            "document with `openkb add` first."
        )

    return None


def _staging_dir_for(kb_dir: Path, file_path: Path) -> Path:
    safe = _sanitize_stem(file_path.stem)
    path = kb_dir / ".openkb" / "staging" / f"add-{safe}-{uuid.uuid4().hex[:8]}"
    path.mkdir(parents=True, exist_ok=False)
    return path


def _final_artifact_paths(result, kb_dir: Path) -> tuple[Path | None, Path | None]:
    final_raw = None
    final_source = None
    if result.raw_path is not None:
        final_raw = kb_dir / "raw" / result.raw_path.name
    if result.source_path is not None:
        final_source = kb_dir / "wiki" / "sources" / result.source_path.name
    return final_raw, final_source


def _remove_old_version(kb_dir: Path, doc_name: str, is_long_doc: bool, staged: bool) -> None:
    """Delete what the new version of a document does not overwrite.

    A long document is ``<doc_name>.json``, a short one ``<doc_name>.md``, so the
    file of the other kind goes. So do the pictures; the new version brings its
    own. Without staging those are in place already and nothing is removed.
    """
    sources = kb_dir / "wiki" / "sources"
    (sources / f"{doc_name}{'.md' if is_long_doc else '.json'}").unlink(missing_ok=True)
    if staged and (sources / "images" / doc_name).is_dir():
        shutil.rmtree(sources / "images" / doc_name)


def _snapshot_add_paths(
    kb_dir: Path,
    doc_name: str,
    final_raw: Path | None,
    final_source: Path | None,
) -> list[Path]:
    # NOTE: .openkb/files (the PageIndex blob store) is intentionally NOT
    # snapshotted here. It is append-only by {doc_id}, and the doc_id is only
    # assigned during indexing (after this snapshot). Eagerly snapshotting the
    # whole tree cost one os.link per existing blob on every add; instead the
    # long-doc add path registers just the new blob via snapshot.track_new()
    # once indexing has run.
    paths = [
        kb_dir / ".openkb" / "hashes.json",
        kb_dir / ".openkb" / "pageindex.db",
        kb_dir / ".openkb" / "pageindex.db-wal",
        kb_dir / ".openkb" / "pageindex.db-shm",
        kb_dir / ".openkb" / "pageindex.db-journal",
        kb_dir / "wiki" / "summaries" / f"{doc_name}.md",
        kb_dir / "wiki" / "sources" / f"{doc_name}.json",
        kb_dir / "wiki" / "sources" / f"{doc_name}.md",
        kb_dir / "wiki" / "sources" / "images" / doc_name,
        kb_dir / "wiki" / "concepts",
        kb_dir / "wiki" / "entities",
        kb_dir / "wiki" / "index.md",
        kb_dir / "wiki" / "log.md",
    ]
    if final_raw is not None:
        paths.append(final_raw)
    if final_source is not None:
        paths.append(final_source)
    return paths


def _run_compile_with_retry(coro_factory, label: str) -> "CompileOutcome":
    """Run a compile coroutine factory, retrying once on a transient exception.

    Returns the normalized :class:`CompileOutcome` of the compile coroutine
    (``complete=True`` = every planned concept/entity update was written,
    ``False`` = partial — see ``compile_short_doc``/``compile_long_doc``).
    A ``None`` result (e.g. from a test double that predates this contract,
    or the unprocessable-stub paths) is treated as full success, matching the
    old implicit "no exception raised = done" behavior.

    This is the wholesale tier of the one retry policy
    (``openkb/agent/retry_policy.py``): a *raised* exception here means the
    whole compile step blew up (plan call failed after its own attempt
    budget, etc.) and is retried once — only when the policy's isinstance
    classifier marks it transient, and after the one backoff. An incomplete
    outcome means the compile finished but some individual concept/entity
    generations were unrecoverable even after their own deferred
    regeneration sweep.
    """
    click.echo(f"  {label}...")
    for attempt in range(2):
        try:
            result = asyncio.run(coro_factory())
            return _normalize_compile_outcome(result)
        except Exception as exc:
            if attempt == 0 and retry_policy.is_retryable(exc):
                delay = retry_policy.backoff_seconds(1)
                click.echo(f"  Retrying compilation in {delay:.0f}s...")
                time.sleep(delay)
            else:
                click.echo(f"  [ERROR] Compilation failed: {shown_error(exc)}")
                logger.debug("Compilation traceback:", exc_info=True)
                raise
    return _normalize_compile_outcome(False)  # pragma: no cover - unreachable


def _normalize_compile_outcome(result) -> CompileOutcome:
    """Coerce a compile call's return value into a :class:`CompileOutcome`.

    ``CompileOutcome`` passes through; ``None`` (unprocessable-stub paths,
    legacy test doubles) means complete. Any other truthy/falsy value (bare
    ``bool`` test doubles, ``MagicMock`` returns) is wrapped with empty slug
    lists, since it carries no missing-slug detail.
    """
    if isinstance(result, CompileOutcome):
        return result
    if result is None:
        return CompileOutcome(True, [], [])
    return CompileOutcome(bool(result), [], [])


def _apply_outcome_to_meta(meta: dict, outcome: CompileOutcome) -> None:
    """Record the compile state on a registry entry's metadata, in place (#224).

    A complete compile leaves no marker (backward compatible with pre-#224
    entries — "complete" is the absence of the state); a partial one carries
    ``status: "partial"`` plus the slugs of the planned concept/entity
    updates that are still missing. Clearing is included: a later complete
    compile strips a stale marker.
    """
    if outcome.complete:
        meta.pop("status", None)
        meta.pop("missing_concepts", None)
        meta.pop("missing_entities", None)
    else:
        meta["status"] = "partial"
        meta["missing_concepts"] = list(outcome.missing_concepts)
        meta["missing_entities"] = list(outcome.missing_entities)


def _record_compile_outcome(registry, file_hash: str, meta: dict, outcome: CompileOutcome) -> None:
    """Persist ``outcome`` on the registry entry ``file_hash`` -> ``meta``."""
    from openkb.removed_text import sync_search_index

    _apply_outcome_to_meta(meta, outcome)
    registry.add(file_hash, meta)
    # A compile has rewritten pages: <kb>/.openkb/hashes.json names the KB.
    sync_search_index(registry._path.parents[1])


def _is_refused(name: str, page: Path, kb_dir: Path, config: dict, model: str) -> bool:
    """Say so and return True when the document does not fit ``context_length`` (#708).

    *page* is the converted text, the summary page of a long document, or a
    long PDF itself.
    """
    from openkb.agent.compiler import refuse_too_long

    length = resolve_context_length(config)
    try:
        if page.suffix.lower() == ".pdf":
            # With a cloud key PageIndex Cloud reads the PDF, not this model.
            if not os.environ.get("PAGEINDEX_API_KEY"):
                refuse_long_pdf(name, page, length, model)
        else:
            refuse_too_long(name, page, kb_dir, model, length)
    except litellm.ContextWindowExceededError as exc:
        click.echo(f"  [SKIP] {exc.message}")
        note_failure(exc)
        return True
    return False


def _retry_partial_doc(
    kb_dir: Path,
    file_hash: str,
    meta: dict,
    config: dict,
    model: str,
) -> AddStatus:
    """Targeted retry for a document registered with the ``partial`` state (#224).

    Re-runs only the compile step — no re-conversion, no PageIndex re-index —
    from the document's on-disk artifacts (the same inputs ``openkb
    recompile`` uses), then records the resulting state on the registry
    entry, converging it to a plain registration when a compile pass
    completes. This is "a targeted retry" in the #224 sense: the retry
    targets one registered document's compile (whose missing concept/entity
    updates are what it owes and recovers), instead of the pre-#224 blunt
    mechanism (hash left unregistered → the whole file re-ingested wholesale
    on every ``add``).

    Callers must hold the KB ingest lock — this runs inside
    ``add_single_file``'s lock and the cloud-import checks — so no locking is
    done here (mirroring how the ``recompile`` command compiles under its
    lock). Registry write is the last step so a crashed retry keeps the entry
    retryable.
    """
    from openkb.agent.compiler import compile_short_doc

    openkb_dir = kb_dir / ".openkb"
    wiki_dir = kb_dir / "wiki"
    doc_name = meta.get("doc_name") or Path(meta.get("name", "")).stem
    display = meta.get("name", doc_name)
    click.echo(
        f"  [RETRY] {display} is registered as partial — retrying its compile to "
        "recover the missing concept/entity updates."
    )

    page = wiki_dir / ("summaries" if _is_long_doc(meta) else "sources") / f"{doc_name}.md"
    if page.exists() and _is_refused(display, page, kb_dir, config, model):
        return "skipped"

    if _is_long_doc(meta):
        doc_id = meta.get("doc_id")
        summary_path = wiki_dir / "summaries" / f"{doc_name}.md"
        if not doc_id:
            click.echo(
                f"  [ERROR] Cannot retry {display}: its registry entry has no "
                f"doc_id. Run `openkb remove {display}` and add the document again."
            )
            return "failed"
        if not summary_path.exists():
            click.echo(
                f"  [ERROR] Cannot retry {display}: wiki/summaries/{doc_name}.md is "
                f"missing. Run `openkb remove {display}` and add the document again."
            )
            return "failed"
        outcome = _run_compile_with_retry(
            lambda: compile_long_doc(
                doc_name,
                summary_path,
                doc_id,
                kb_dir,
                model,
                max_concurrency=resolve_concurrency(config) or DEFAULT_COMPILE_CONCURRENCY,
            ),
            label=f"Retrying long doc (doc_id={doc_id})",
        )
    else:
        source_path = wiki_dir / "sources" / f"{doc_name}.md"
        if not source_path.exists():
            click.echo(
                f"  [ERROR] Cannot retry {display}: wiki/sources/{doc_name}.md is missing. "
                f"Run `openkb remove {display}` and add the document again."
            )
            return "failed"
        outcome = _run_compile_with_retry(
            lambda: compile_short_doc(
                doc_name,
                source_path,
                kb_dir,
                model,
                max_concurrency=resolve_concurrency(config) or DEFAULT_COMPILE_CONCURRENCY,
            ),
            label=f"Retrying short doc {doc_name}",
        )

    from openkb.state import HashRegistry

    _record_compile_outcome(HashRegistry(openkb_dir / "hashes.json"), file_hash, meta, outcome)
    if outcome.complete:
        click.echo(f"  [OK] {display} complete — the partial marker is cleared.")
        return "added"
    click.echo(
        f"  [WARN] {display} still has concept/entity updates missing after the retry "
        "(see warnings above)."
    )
    return "added_partial"


def add_single_file(
    file_path: Path,
    kb_dir: Path,
    *,
    stage: bool = True,
    bundle=None,
    identity: str | None = None,
) -> AddStatus:
    """Convert, index, and compile a single document under the KB mutation lock.

    ``identity`` is a stable registry key for a remote object (for example
    ``s3://bucket/key``). Local adds leave it unset and keep using the file path.
    """
    with kb_ingest_lock(kb_dir / ".openkb"):
        return _add_single_file_locked(
            file_path, kb_dir, stage=stage, bundle=bundle, identity=identity
        )


def _raw_name_note(name: str, doc_name: str, raw_file: Path | None) -> str | None:
    """Say which file in raw/ kept its name, so that the copy got another one (#709)."""
    if raw_file is None:
        return None
    other = raw_file.with_name(f"{doc_name}{raw_file.suffix}")
    if other == raw_file or not os.path.lexists(other):
        return None
    return f"raw/{other.name} stays as it is; the copy of {name} is raw/{raw_file.name}."


def _raw_name_note_of(file_path: Path, kb_dir: Path) -> str | None:
    """:func:`_raw_name_note` for a file that has just been added."""
    from openkb.state import HashRegistry

    if not file_path.is_file():
        return None
    registry = HashRegistry(kb_dir / ".openkb" / "hashes.json")
    meta = registry.get(HashRegistry.hash_file(file_path)) or {}
    if not meta.get("raw_path"):
        return None
    return _raw_name_note(file_path.name, meta["doc_name"], kb_dir / meta["raw_path"])


def _is_registered_raw_artifact(file_path: Path, kb_dir: Path) -> bool:
    """True when a registry entry records ``file_path`` as its raw artifact (#192).

    ``raw_path`` points at the canonical raw copy that ``openkb remove`` and
    the lint rely on; deleting it would leave a dangling registry entry. Both
    a dedup hit and a fresh in-place publish can make a processed file BE
    that artifact, so every deletion (auto-delete and the URL-ingest dedup
    cleanup) consults this guard first.
    """
    from openkb.state import HashRegistry

    registry = HashRegistry(kb_dir / ".openkb" / "hashes.json")
    try:
        target = file_path.resolve()
    except OSError:
        return False
    records = [r for meta in registry.all_entries().values() for r in doc_names.all_names(meta)]
    for record in records:
        raw = record.get("raw_path")
        if not raw:
            continue
        candidate = Path(raw)
        if not candidate.is_absolute():
            candidate = kb_dir / candidate
        try:
            if candidate.resolve() == target:
                return True
        except OSError:
            continue
    return False


def _is_kb_internal_path(file_path: Path, kb_dir: Path) -> bool:
    """True for paths inside the KB's own ``wiki/``, ``.openkb/`` or ``output/`` (#192, #670).

    A directory ingest that covers the KB itself (``openkb add <kb_dir>``)
    must never treat wiki/ pages, .openkb/ internals or the generated skills
    and decks in output/ as source documents.
    """
    try:
        resolved = file_path.resolve()
        roots = [(kb_dir / name).resolve() for name in ("wiki", ".openkb", "output")]
    except OSError:
        return False
    return any(resolved == root or resolved.is_relative_to(root) for root in roots)


def _delete_if_auto_cleanup_enabled(
    file_path: Path, status: AddStatus, config: dict, kb_dir: Path
) -> bool:
    """Delete a consumed raw/ inbox leftover after a fully successful add (#192).

    ``auto_delete_added_files`` is raw/ inbox hygiene and nothing else. It
    fires only when ALL of these hold:

    - the flag resolves to a strict ``True``
      (:func:`openkb.config.resolve_auto_delete_added_files` — the YAML
      string ``'false'`` must never enable deletion);
    - the outcome is exactly ``"added"`` — never ``"skipped"`` (a dedup hit
      may be the user's only copy), ``"added_partial"`` or ``"failed"``
      (retry material);
    - the file lives under ``kb_dir/raw`` — originals anywhere else belong
      to the user and are never touched;
    - the file is NOT a registered raw artifact (see
      :func:`_is_registered_raw_artifact`) — deleting that would leave the
      registry's ``raw_path`` dangling.

    Args:
        file_path: Path to the file to potentially delete.
        status: Result status from add_single_file ("added", "added_partial",
            "skipped", or "failed").
        config: Configuration dict (typically from resolve_effective_config).
        kb_dir: The knowledge base root.

    Returns:
        True if file was deleted, False otherwise.
    """
    if status != "added":
        return False
    if not resolve_auto_delete_added_files(config):
        return False
    try:
        resolved = file_path.resolve()
        raw_dir = (kb_dir / "raw").resolve()
    except OSError:
        return False
    if not resolved.is_relative_to(raw_dir):
        return False
    # `openkb add` already holds this lock; the chat does not. The file must not
    # become a registered artifact between the check and the delete.
    with kb_ingest_lock(kb_dir / ".openkb"):
        if _is_registered_raw_artifact(file_path, kb_dir):
            return False
        try:
            file_path.unlink(missing_ok=True)
            return True
        except Exception as exc:
            logger.warning(f"Failed to delete {file_path.name}: {exc}")
            return False


def _files_to_add(folder: Path, kb_dir: Path) -> tuple[list[Path], list[Path]]:
    """Return the documents that an add of ``folder`` takes, and the hidden ones it skips.

    Never the KB's own wiki/ pages, .openkb/ internals or output/ (#192, #561, #670).
    Hidden is what ``openkb watch`` calls hidden (#857). Both lists are sorted.
    """
    from openkb.watcher import is_hidden

    files: list[Path] = []
    hidden: list[Path] = []
    for f in sorted(folder.rglob("*")):
        if (
            f.is_file()
            and f.suffix.lower() in SUPPORTED_EXTENSIONS
            and not _is_kb_internal_path(f, kb_dir)
        ):
            (hidden if is_hidden(f, folder) else files).append(f)
    return files, hidden


def _hidden_note(hidden: list[Path], names: bool = False) -> str:
    """Say how many hidden files a folder add skipped, with their ``names`` if asked."""
    note = f"Skipped {len(hidden)} hidden file(s): the name of the file or its folder starts with a dot."
    # A name need not be valid text, and then it cannot be printed as it is (#877).
    return note + "".join(f"\n  - {click.format_filename(p)}" for p in hidden) if names else note


@dataclass
class _FolderAdd:
    """Counts and clean-up of one folder add, for ``openkb add`` and ``/add`` (#561)."""

    kb_dir: Path
    config: dict
    added: int = 0
    skipped: int = 0
    failed: int = 0
    deleted: int = 0
    empty: list[Path] = field(default_factory=list)
    too_long: list[str] = field(default_factory=list)
    stop: str = ""  # why the rest was not tried

    def record(self, file_path: Path, outcome: AddStatus, too_long: str | None = None) -> None:
        """Count one outcome and delete the file if ``auto_delete_added_files`` says so.

        ``too_long`` is ``too_long_text()`` of the thread that ran the add.
        """
        if outcome == "added":
            self.added += 1
        elif outcome == "skipped":
            self.skipped += 1
            # Not skip_code(): the chat runs the add in another thread.
            if is_empty_file(file_path):
                self.empty.append(file_path)
            elif too_long:
                self.too_long.append(f"{file_path}: {too_long}")
        else:
            self.failed += 1
        if _delete_if_auto_cleanup_enabled(file_path, outcome, self.config, self.kb_dir):
            self.deleted += 1

    def stops(self, refused: str | None, rest: int) -> bool:
        """Whether to leave out the ``rest`` files, because nothing answers there (#1045).

        ``refused`` is ``refused_server()`` of the thread that ran the add.
        """
        self.stop = stop_text(refused, rest)
        return bool(self.stop)

    def finish(self) -> str:
        """Clean up empty folders under raw/ if enabled, and return the summary."""
        summary = (
            f"Added: {self.added}, Skipped: {self.skipped}, "
            f"Failed: {self.failed}, Deleted: {self.deleted}"
        )
        if resolve_auto_delete_added_files(self.config):
            with kb_ingest_lock(self.kb_dir / ".openkb"):
                dirs_deleted = _cleanup_empty_directories(self.kb_dir / "raw")
            if dirs_deleted > 0:
                summary += f", Empty dirs cleaned: {dirs_deleted}"
        if self.empty:
            summary += f"\nEmpty files, not processed ({len(self.empty)}):"
            summary += "".join(f"\n  - {path}" for path in self.empty)
        if self.too_long:
            summary += f"\nToo long for the model, not processed ({len(self.too_long)}):"
            summary += "".join(f"\n  - {line}" for line in self.too_long)
        if self.stop:
            summary += f"\n{self.stop}"
        return f"Summary: {summary}"


def _cleanup_empty_directories(start_dir: Path) -> int:
    """Recursively delete empty directories under ``start_dir`` (#192).

    Callers pass the KB's ``raw/`` inbox and nothing else — cleanup must
    never run over a user's directory tree (it used to prune ``.git``
    internals that way). Hidden directories (dot names) are never pruned,
    at any depth.

    Walks from deepest subdirectories up, deleting directories that become
    empty after file cleanup.

    Args:
        start_dir: Root directory to clean up (only ever kb_dir / "raw").

    Returns:
        Number of directories deleted.
    """
    deleted_count = 0
    try:
        for directory in sorted(start_dir.rglob("*"), key=lambda p: len(p.parts), reverse=True):
            if directory.is_dir() and directory != start_dir:
                if any(part.startswith(".") for part in directory.relative_to(start_dir).parts):
                    continue
                try:
                    if not list(directory.iterdir()):
                        directory.rmdir()
                        deleted_count += 1
                except OSError:
                    pass
    except Exception as exc:
        logger.warning(f"Error during directory cleanup: {exc}")
    return deleted_count


def _add_single_file_locked(
    file_path: Path,
    kb_dir: Path,
    *,
    stage: bool = True,
    bundle=None,
    identity: str | None = None,
) -> AddStatus:
    """Resolve per-file debug logging, then run the add pipeline (#58).

    Debug logging is enabled by ``-v``/``--verbose`` (process-wide, checked
    via the ``openkb`` logger's effective level) or the KB's ``debug: true``
    config key; either source routes this file's DEBUG detail to
    ``logs/<file_path.name>.log`` instead of the console — see
    ``_per_file_debug_log``. The actual conversion/index/compile pipeline is
    in ``_add_single_file_locked_impl``.

    The log is deleted once the outcome is known, but ONLY on an exact
    ``"added"``/``"skipped"`` match — not e.g. ``!= "failed"`` — so a future
    third outcome (say, a partial/degraded success) can be added later
    without silently inheriting delete-on-success just because it isn't
    "failed". Both deleted outcomes have nothing new left to debug: "added"
    is a successful fresh compile, and "skipped" is a dedup hit that never
    even ran the pipeline. Only "failed" keeps its log — the whole point of
    turning debug logging on. Our ``"added_partial"`` also keeps its log
    (not an exact match) — partial compiles deserve debugging.
    """
    config = resolve_effective_config(kb_dir)[0]
    debug_enabled = bool(config.get("debug")) or debug_requested()
    with _per_file_debug_log(kb_dir, file_path, enabled=debug_enabled) as log_path:
        outcome = _add_single_file_locked_impl(
            file_path, kb_dir, config, stage=stage, bundle=bundle, identity=identity
        )
    if log_path is not None and outcome in ("added", "skipped"):
        log_path.unlink(missing_ok=True)
    return outcome


def _add_single_file_locked_impl(
    file_path: Path,
    kb_dir: Path,
    config: dict,
    *,
    stage: bool = True,
    bundle=None,
    identity: str | None = None,
) -> AddStatus:
    """Convert, index, and compile a single document into the knowledge base.

    Steps:
    1. Load config to get the model name.
    2. Convert the document (hash-check; skip if already known).
    3. If long doc: run PageIndex then compile_long_doc.
    4. Else: compile_short_doc.

    Returns:
        ``"added"`` on full success, ``"added_partial"`` when the document was
        ingested but one or more planned concept/entity updates are still
        missing (the hash is registered with the ``partial`` state and the
        missing slugs — #224 — so a re-add of this file runs a targeted retry
        and ``openkb recompile`` can converge it), ``"skipped"`` when the
        file's hash is already in the registry (dedup of a complete entry) or
        the file is empty, has no text or is too long (``skip_code()`` says which, #680),
        or ``"failed"`` when any pipeline stage raised. URL-ingest
        distinguishes these so it can unlink the just-downloaded raw file on
        dedup (it would otherwise be an orphan) while preserving it on
        failure/partial success so the user can retry without re-downloading.
    """
    from openkb.agent.compiler import compile_long_doc, compile_short_doc
    from openkb.state import HashRegistry

    openkb_dir = kb_dir / ".openkb"
    forget_failure()
    # The REST API passes a per-KB credential bundle so it never pollutes
    # process-wide state; only the CLI path needs the legacy global setup.
    if bundle is None:
        _setup_llm_key(kb_dir)
    model: str = rewrite_ollama_model(config.get("model", DEFAULT_CONFIG["model"]))

    staging_dir = _staging_dir_for(kb_dir, file_path) if stage else None

    # 2. Convert document into staging when possible.
    click.echo(f"Adding: {file_path.name}")
    try:
        if is_empty_file(file_path):
            click.echo(f"  [SKIP] {file_path.name} is empty and will not be processed.")
            note_failure("empty")
            _cleanup_staging_dirs([staging_dir])
            return "skipped"
        # Omit the keyword when unset so local adds keep the historical call.
        if identity is None:
            result = convert_document(file_path, kb_dir, staging_dir=staging_dir)
        else:
            result = convert_document(file_path, kb_dir, staging_dir=staging_dir, identity=identity)
    except NoTextError as exc:
        click.echo(f"  [SKIP] {exc}")
        note_failure("no_text")
        _cleanup_staging_dirs([staging_dir])
        return "skipped"
    except RawEditedError as exc:
        click.echo(f"  [ERROR] {file_path.name} was not updated: {exc}")
        note_failure(exc)
        _cleanup_staging_dirs([staging_dir])
        return "failed"
    except Exception as exc:
        click.echo(f"  [ERROR] Conversion failed: {shown_error(exc)}")
        note_failure(exc, reading=True)
        if file_path.suffix.lower() == ".xls" and failure_code() == "unreadable":
            note_failure("xls_unreadable")
            click.echo(f"  {failure_message(file_path.name)}.")
        logger.debug("Conversion traceback:", exc_info=True)
        _cleanup_staging_dirs([staging_dir])
        return "failed"

    if result.skipped:
        file_hash = result.file_hash
        registry = HashRegistry(openkb_dir / "hashes.json")
        key = identity or source_key(file_path, kb_dir, registry)
        if file_hash and not doc_names.add_name(file_path, kb_dir, file_hash, key, staging_dir):
            _cleanup_staging_dirs([staging_dir])
            return "failed"
        registry = HashRegistry(openkb_dir / "hashes.json")
        stored = registry.get(file_hash) if file_hash else None
        if file_hash and stored is not None and stored.get("status") == "partial":
            # Targeted retry (#224): this content is already ingested, only
            # its compile is partial — converge it instead of a blind skip.
            _cleanup_staging_dirs([staging_dir])
            try:
                outcome = _retry_partial_doc(kb_dir, file_hash, stored, config, model)
            except Exception as exc:
                logger.debug("Retry traceback:", exc_info=True)
                note_failure(exc)
                return "failed"
            if outcome == "failed":
                note_failure("partial")
            return outcome
        click.echo(f"  [SKIP] Already in knowledge base: {file_path.name}")
        _cleanup_staging_dirs([staging_dir])
        return "skipped"

    doc_name = result.doc_name or file_path.stem
    context_length = resolve_context_length(config)
    page = result.raw_path if result.is_long_doc else result.source_path
    if page is not None and _is_refused(file_path.name, page, kb_dir, config, model):
        _cleanup_staging_dirs([staging_dir])
        return "skipped"
    index_result = None  # populated only on the long-doc branch
    # Normalized compile state; .complete is False if any planned
    # concept/entity update is missing.
    compile_outcome = _normalize_compile_outcome(True)

    final_raw, final_source = _final_artifact_paths(result, kb_dir)
    changed_raw = final_raw
    raw_to_write: Path | None = None  # staged copy
    if staging_dir is not None and final_raw is not None:
        staged_raw = staging_dir / "raw" / final_raw.name
        if final_raw.resolve() == file_path.resolve() and not final_raw.is_symlink():
            # The file is already in its place. Writing it again, here or in a
            # rollback, would make a running watch start the next add (#687).
            staged_raw.unlink(missing_ok=True)
            changed_raw = None
        elif staged_raw.is_file():
            raw_to_write = staged_raw
            if not result.replaces_raw:
                # Not in the snapshot: a rollback would delete or rewrite a file that
                # the user puts there. It is tracked once it is written (#712).
                changed_raw = None

    def write_raw(snapshot) -> None:
        nonlocal final_raw
        if raw_to_write is None or final_raw is None:
            return
        raw_hash = HashRegistry.hash_file(raw_to_write)
        created = False
        if not result.replaces_raw:
            final_raw, created = publish_raw_copy(
                raw_to_write, raw_hash, doc_name, file_path, identity, kb_dir
            )
        if created or result.replaces_raw:  # a new version is written by publish_staged_tree
            snapshot.note_written(final_raw, raw_hash)
        if result.replaces_raw:  # the conversion can take minutes: look again
            refuse_if_edited(final_raw, kb_dir, *result.old_raw_hashes, raw_hash)

    is_script = file_path.suffix.lower() in SCRIPT_LANGUAGES

    def commit_body(snapshot) -> None:
        write_raw(snapshot)
        nonlocal index_result, compile_outcome
        _remove_old_version(kb_dir, doc_name, result.is_long_doc, staging_dir is not None)
        publish_staged_tree(staging_dir, kb_dir)
        if final_raw is not None:
            result.raw_path = final_raw
        if final_source is not None:
            result.source_path = final_source

        if result.is_long_doc:
            if result.raw_path is None:
                raise RuntimeError(f"Converted long document has no raw artifact: {file_path.name}")
            how = "splitting it at its functions" if is_script else "indexing with PageIndex"
            click.echo(f"  Long document detected — {how}...")
            # PageIndex content-dedups: if the same content is already indexed
            # (e.g. hashes.json and pageindex.db diverged after a remove whose
            # PageIndex cleanup failed), col.add() returns the EXISTING doc_id
            # and writes no new blob. Capture the blob set *before* indexing so
            # we register only blobs THIS add actually created — otherwise
            # rollback would delete a prior document's blob.
            files_root = kb_dir / ".openkb" / "files"
            blobs_before = set(files_root.glob("*/*")) if files_root.exists() else set()
            watch_requests(context_length)
            try:
                if is_script:
                    index_result = index_long_script(result.raw_path, kb_dir, doc_name)
                else:
                    from openkb.indexer import index_long_document

                    index_result = index_long_document(result.raw_path, kb_dir, doc_name=doc_name)
            except Exception as exc:
                click.echo(f"  [ERROR] Indexing failed: {shown_error(exc)}")
                logger.debug("Indexing traceback:", exc_info=True)
                raise

            # Register only the newly-created blob artifacts for this doc (the
            # {doc_id} file + its images dir) — the append-only store means the
            # name isn't known until now — so rollback + crash recovery remove
            # exactly this add's blob, never a pre-existing one, instead of
            # snapshotting the whole store up front. The doc_id guard + the
            # blobs_before diff keep a dedup hit (or an unexpected empty doc_id)
            # from registering — and later deleting — existing blobs.
            if index_result.doc_id and files_root.exists():
                snapshot.track_new(
                    [
                        p
                        for p in files_root.glob(f"*/{index_result.doc_id}*")
                        if p not in blobs_before
                    ]
                )

            refuse_cut_requests(file_path.name, context_length, model)
            summary_path = kb_dir / "wiki" / "summaries" / f"{doc_name}.md"
            compile_outcome = _run_compile_with_retry(
                lambda: compile_long_doc(
                    doc_name,
                    summary_path,
                    index_result.doc_id,
                    kb_dir,
                    model,
                    doc_description=index_result.description,
                    max_concurrency=resolve_concurrency(config) or DEFAULT_COMPILE_CONCURRENCY,
                    bundle=bundle,
                ),
                label=f"Compiling long doc (doc_id={index_result.doc_id})",
            )
        else:
            if result.source_path is None:
                raise RuntimeError(f"Converted document has no source artifact: {file_path.name}")
            source_path = result.source_path
            compile_outcome = _run_compile_with_retry(
                lambda: compile_short_doc(
                    doc_name,
                    source_path,
                    kb_dir,
                    model,
                    max_concurrency=resolve_concurrency(config) or DEFAULT_COMPILE_CONCURRENCY,
                    bundle=bundle,
                ),
                label="Compiling short doc",
            )

        # Register the hash after the compile, carrying the compile's state
        # (#224). A partial compile (some planned concept/entity update still
        # missing after the in-process retry sweep) registers with the
        # ``partial`` marker and the missing slugs, so the document stays
        # visible to list/remove/recompile and a targeted retry converges it.
        if result.file_hash:
            registry = HashRegistry(openkb_dir / "hashes.json")
            doc_type = file_path.suffix.lstrip(".")
            if result.is_long_doc:
                doc_type = "long_script" if is_script else "long_pdf"
            meta = {
                "name": file_path.name,
                "doc_name": doc_name,
                "type": doc_type,
                "path": identity if identity else source_key(file_path, kb_dir, registry),
            }
            if result.raw_path is not None:
                meta["raw_path"] = _registry_path(result.raw_path, kb_dir)
            if result.source_path is not None:
                meta["source_path"] = _registry_path(result.source_path, kb_dir)
            if index_result is not None:
                if index_result.in_cloud:
                    meta["pageindex"] = "cloud"
                meta["doc_id"] = index_result.doc_id
            meta.update(registry.kept_original(meta["path"]))
            _apply_outcome_to_meta(meta, compile_outcome)
            registry.remove_by_doc_name(doc_name)
            for existing_hash, existing_meta in list(registry.all_entries().items()):
                if (
                    existing_hash != result.file_hash
                    and not existing_meta.get("doc_name")
                    and existing_meta.get("name") == file_path.name
                ):
                    registry.remove_by_hash(existing_hash)
            key = identity or source_key(file_path, kb_dir, registry)
            doc_names.release_name(registry, key, result.file_hash, local=identity is None)
            registry.add(result.file_hash, meta)

    def append_ingest_log() -> None:
        append_log(kb_dir / "wiki", "ingest", file_path.name)

    from openkb.indexer import release_cloud_documents, uploaded_documents

    uploaded_before = uploaded_documents(kb_dir)

    def delete_replaced_cloud_document() -> None:
        release_cloud_documents(kb_dir, uploaded_before)

    def delete_failed_upload() -> None:
        if index_result is not None and index_result.in_cloud:
            release_cloud_documents(kb_dir, {index_result.doc_id})

    from openkb.add_coordinator import AddMutationPlan, run_add_mutation

    plan = AddMutationPlan(
        operation="add",
        details={
            "file_hash": result.file_hash,
            "name": file_path.name,
            "doc_name": doc_name,
        },
        touched_paths=_snapshot_add_paths(kb_dir, doc_name, changed_raw, final_source),
        body=commit_body,
        post_commit_hooks=[append_ingest_log, delete_replaced_cloud_document],
        rollback_hooks=[delete_failed_upload],
        hardlink_dirs={
            kb_dir / "wiki" / "concepts",
            kb_dir / "wiki" / "entities",
        },
        staging_dirs=[staging_dir],
    )
    if not run_add_mutation(kb_dir, plan):
        if too_long_text():
            return "skipped"  # refused after the indexing, and rolled back
        return "failed"
    if note := _raw_name_note(file_path.name, doc_name, final_raw):
        click.echo(f"  [NOTE] {note}")
    if compile_outcome.complete:
        click.echo(f"  [OK] {file_path.name} added to knowledge base.")
        return "added"
    missing_total = len(compile_outcome.missing_concepts) + len(compile_outcome.missing_entities)
    missing_note = f" ({missing_total} missing)" if missing_total else ""
    click.echo(
        f"  [WARN] {file_path.name} added with some concept/entity updates missing "
        f"(see warnings above). Registered as partial{missing_note} — re-add the "
        f"file or run `openkb recompile {doc_name}` to retry them."
    )
    return "added_partial"


@dataclass
class AddFileResult:
    """Structured add outcome for the REST API.

    Wraps the plain ``Literal`` returned by the locked ``add_single_file`` with
    the original filename and a human-readable message, which the API's
    ``/add`` endpoint surfaces per file in its JSON/SSE response.
    """

    original_name: str
    saved_path: str | None
    status: str
    message: str
    reason_code: str | None = None  # why it was not added, a key of add_failure.REASONS
    reason_details: dict[str, int] | None = None  # the numbers of ``document_too_long``
    cloud_failed: list[str] = field(default_factory=list)  # ids not deleted in the cloud
    warning_code: str | None = None  # what to check in it, a key of add_failure.WARNINGS
    warning_details: dict[str, str] | None = None  # the values for its text


def _add_for_api(
    file_path: Path, kb_dir: Path, *, bundle=None, identity: str | None = None
) -> AddFileResult:
    """Run the locked add pipeline and return a structured result for the API.

    Reuses the upstream ``add_single_file`` (which already holds the ingest
    lock and handles cloud import / registry dedup) so the API and CLI share a
    single ingest code path. Maps the ``Literal`` status to a message-bearing
    ``AddFileResult``; on ``skipped`` the caller (api._add_saved_file) deletes
    the freshly uploaded raw copy to avoid orphaning it, unless a running watch
    has registered that file as the document's original.
    """
    from openkb.indexer import failed_cloud_deletes

    with failed_cloud_deletes() as cloud_failed:
        try:
            status_str = add_single_file(file_path, kb_dir, bundle=bundle, identity=identity)
        except Exception as exc:
            if not cloud_failed:
                raise
            # An error answer has no place for the ids, and nobody else has them (#877).
            logging.getLogger(__name__).error("Adding %s failed", file_path, exc_info=exc)
            note_failure(exc)
            status_str = "failed"
    not_processed = skip_code() if status_str == "skipped" else None
    if not_processed:
        message = skip_message(file_path.name, not_processed)
    elif status_str == "skipped":
        message = with_kept(f"Already in knowledge base: {file_path.name}")
    elif status_str == "failed":
        message = failure_message(file_path.name)
    elif status_str == "added_partial":
        message = (
            f"Added with some concept/entity updates missing: {file_path.name} "
            "(registered as partial; re-add the file or recompile the doc to retry)"
        )
    else:
        message = f"Added: {file_path.name}"
    warning = add_warning() if status_str in ("added", "added_partial") else None
    if status_str in ("added", "added_partial"):
        if warning:
            message = f"{message}. {warning.text}"
        message = " ".join(filter(None, [message, _raw_name_note_of(file_path, kb_dir)]))
    return AddFileResult(
        original_name=file_path.name,
        saved_path=str(file_path) if status_str in ("added", "added_partial") else None,
        status=status_str,
        message=message,
        reason_code=failure_code() if status_str == "failed" else not_processed,
        reason_details=reason_details() if status_str in ("failed", "skipped") else None,
        cloud_failed=cloud_failed,
        warning_code=warning.code if warning else None,
        warning_details=warning.details if warning else None,
    )


def _cleanup_failed_cloud_import(kb_dir: Path, doc_name: str) -> None:
    """Best-effort wiki cleanup after a cloud import whose compilation failed.

    import_cloud_document writes the summary + per-page JSON source before
    compile, and compile_long_doc writes concept/entity pages incrementally — so
    a compile failure (which happens before the registry entry is added) would
    otherwise strand wiki artifacts that ``openkb remove`` cannot reach. Mirror
    remove's wiki cleanup (by doc_name, idempotent) but touch neither the
    registry (no entry was added) nor PageIndex (the cloud doc is the user's).
    """
    from openkb.agent.compiler import (
        remove_doc_from_concept_pages,
        remove_doc_from_entity_pages,
        remove_doc_from_index,
    )

    wiki_dir = kb_dir / "wiki"
    (wiki_dir / "summaries" / f"{doc_name}.md").unlink(missing_ok=True)
    (wiki_dir / "sources" / f"{doc_name}.json").unlink(missing_ok=True)
    images_dir = wiki_dir / "sources" / "images" / doc_name
    if images_dir.is_dir():
        shutil.rmtree(images_dir, ignore_errors=True)
    concept_result = remove_doc_from_concept_pages(wiki_dir, doc_name, keep_empty=False)
    entity_result = remove_doc_from_entity_pages(wiki_dir, doc_name, keep_empty=False)
    remove_doc_from_index(
        wiki_dir,
        doc_name,
        concept_result["deleted"],
        entity_slugs_deleted=entity_result["deleted"],
    )


def import_from_pageindex_cloud(doc_id: str, kb_dir: Path) -> AddStatus:
    """Import an existing PageIndex Cloud document into the KB by ``doc_id``.

    Fetches structure + page content from the cloud (no local PDF), compiles
    concepts, and registers a raw-less ``pageindex_cloud`` entry. Idempotent:
    re-importing the same ``doc_id`` is skipped. The user's cloud corpus is
    never modified.
    """
    import hashlib
    from openkb.state import HashRegistry

    logger = logging.getLogger(__name__)
    openkb_dir = kb_dir / ".openkb"
    config = resolve_effective_config(kb_dir)[0]
    _setup_llm_key(kb_dir)
    model: str = rewrite_ollama_model(config.get("model", DEFAULT_CONFIG["model"]))

    path_key = f"pageindex-cloud:{doc_id}"
    synthetic_hash = hashlib.sha256(path_key.encode("utf-8")).hexdigest()

    with kb_ingest_lock(kb_dir / ".openkb"):
        registry = HashRegistry(openkb_dir / "hashes.json")
        if registry.is_known(synthetic_hash):
            stored = registry.get(synthetic_hash) or {}
            if stored.get("status") == "partial":
                return _retry_partial_doc(kb_dir, synthetic_hash, stored, config, model)
            click.echo(f"  [SKIP] Already imported from PageIndex Cloud: {doc_id}")
            return "skipped"

    click.echo(f"Importing from PageIndex Cloud: {doc_id}")
    doc_name = ""
    from openkb.add_coordinator import AddMutationPlan, DirtyRollbackError, run_add_mutation

    try:
        try:
            cloud = prepare_cloud_import(doc_id, kb_dir, path_key)
        except Exception as exc:
            click.echo(f"  [ERROR] Import failed: {shown_error(exc)}")
            logger.debug("Cloud import traceback:", exc_info=True)
            return "failed"

        with kb_ingest_lock(kb_dir / ".openkb"):
            registry = HashRegistry(openkb_dir / "hashes.json")
            if registry.is_known(synthetic_hash):
                stored = registry.get(synthetic_hash) or {}
                if stored.get("status") == "partial":
                    return _retry_partial_doc(kb_dir, synthetic_hash, stored, config, model)
                click.echo(f"  [SKIP] Already imported from PageIndex Cloud: {doc_id}")
                return "skipped"

            stem = _cloud_display_stem(cloud.cloud_name, doc_id)
            doc_name = resolve_doc_name_from_key(stem, path_key, registry)
            # Normalized compile state; .complete is False if any planned
            # concept/entity update is missing.
            compile_outcome = _normalize_compile_outcome(True)

            def commit_body(_snapshot) -> None:
                nonlocal compile_outcome
                summary_path = _write_long_doc_artifacts(
                    cloud.tree,
                    cloud.all_pages,
                    doc_name,
                    doc_id,
                    kb_dir,
                    description=cloud.description,
                )
                compile_outcome = _run_compile_with_retry(
                    lambda: compile_long_doc(
                        doc_name,
                        summary_path,
                        doc_id,
                        kb_dir,
                        model,
                        doc_description=cloud.description,
                        max_concurrency=resolve_concurrency(config) or DEFAULT_COMPILE_CONCURRENCY,
                    ),
                    label=f"Compiling imported doc (doc_id={doc_id})",
                )

                # Register the raw-less cloud entry carrying the compile's
                # state (#224): a complete compile registers plain, a partial
                # one with the ``partial`` marker + the missing slugs. The doc
                # is then visible to list/remove/recompile, and re-importing
                # the same doc_id runs the targeted retry instead of masking
                # the missing updates (the pre-#224 rationale for leaving the
                # entry unregistered on a partial compile).
                registry = HashRegistry(openkb_dir / "hashes.json")
                meta = {
                    "name": cloud.cloud_name,
                    "doc_name": doc_name,
                    "type": "pageindex_cloud",
                    "origin": "cloud",
                    "path": path_key,
                    "source_path": _registry_path(
                        kb_dir / "wiki" / "sources" / f"{doc_name}.json", kb_dir
                    ),
                    "doc_id": doc_id,
                }
                _apply_outcome_to_meta(meta, compile_outcome)
                registry.remove_by_doc_name(doc_name)
                registry.add(synthetic_hash, meta)

            def append_cloud_log() -> None:
                append_log(kb_dir / "wiki", "ingest", doc_name)

            plan = AddMutationPlan(
                operation="cloud_import",
                details={"doc_id": doc_id, "doc_name": doc_name},
                touched_paths=_snapshot_add_paths(kb_dir, doc_name, None, None),
                body=commit_body,
                post_commit_hooks=[append_cloud_log],
                # Cloud import reads from PageIndex Cloud and writes no local blob,
                # so .openkb/files is never touched — nothing to snapshot there.
                hardlink_dirs={
                    kb_dir / "wiki" / "concepts",
                    kb_dir / "wiki" / "entities",
                },
            )
            if not run_add_mutation(kb_dir, plan):
                return "skipped" if too_long_text() else "failed"
    except DirtyRollbackError:
        raise
    except Exception as exc:
        # run_add_mutation handles snapshot/body failures itself (returns False),
        # so this except only catches pre-mutation errors — surface the real cause
        # instead of the old misleading "Failed to prepare mutation snapshot" label.
        click.echo(f"  [ERROR] Cloud import failed for {doc_id}: {shown_error(exc)}")
        logger.debug("Cloud import mutation traceback:", exc_info=True)
        return "failed"

    if compile_outcome.complete:
        click.echo(f"  [OK] {doc_name} imported from PageIndex Cloud.")
        return "added"
    click.echo(
        f"  [WARN] {doc_name} imported with some concept/entity updates missing "
        "(see warnings above); registered as partial — re-running the import "
        "(or `openkb recompile`) retries them."
    )
    return "added_partial"


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


@click.group()
@click.version_option(package_name="openkb", prog_name="openkb", message="%(prog)s %(version)s")
@click.option("-v", "--verbose", is_flag=True, default=False, help="Enable verbose logging.")
@click.option(
    "--kb-dir",
    "kb_dir_override",
    default=None,
    type=click.Path(exists=True, file_okay=False, resolve_path=True),
    help="Path to a KB root directory (overrides auto-detection).",
)
@click.pass_context
def cli(ctx, verbose, kb_dir_override):
    """OpenKB — Karpathy's LLM Knowledge Base workflow, powered by PageIndex."""
    _configure_console_logging(logging.DEBUG if verbose else logging.WARNING)
    install_log_filter()
    if verbose:
        logging.getLogger("openkb").setLevel(logging.DEBUG)
    ctx.ensure_object(dict)
    ctx.obj["verbose"] = verbose
    if kb_dir_override:
        ctx.obj["kb_dir_override"] = Path(kb_dir_override)
    else:
        env_kb = os.environ.get("OPENKB_DIR")
        if env_kb:
            ctx.obj["kb_dir_override"] = Path(env_kb).resolve()
        else:
            ctx.obj["kb_dir_override"] = None


class _CommandLock:
    """The KB lock of one command; it is free while the user is being asked."""

    def __init__(self, openkb_dir: Path, *, exclusive: bool):
        self._openkb_dir = openkb_dir
        self._take = kb_ingest_lock if exclusive else kb_read_lock
        self._held = None

    def __enter__(self):
        self._held = self._take(self._openkb_dir)
        self._held.__enter__()
        return self

    def __exit__(self, *exc_info):
        held, self._held = self._held, None
        return held.__exit__(*exc_info) if held else None

    def confirm(self, text: str) -> bool:
        """Ask without the lock. The caller must read the KB again after a yes."""
        self.__exit__(None, None, None)
        if not click.confirm(text, default=False):
            return False
        if not self._openkb_dir.is_dir():
            # Taking the lock would create the folder of a deleted KB again.
            click.echo("The knowledge base was deleted while you were answering.")
            raise click.exceptions.Exit(1)
        self.__enter__()
        return True


def _with_kb_lock(*, exclusive: bool):
    """Wrap a Click command in the appropriate KB lock when a KB exists."""

    def decorator(fn):
        @wraps(fn)
        def wrapper(ctx, *args, **kwargs):
            kb_dir = _find_kb_dir(ctx.obj.get("kb_dir_override"))
            if kb_dir is None:
                return fn(ctx, *args, **kwargs)
            with _CommandLock(kb_dir / ".openkb", exclusive=exclusive) as lock:
                ctx.meta["openkb.lock"] = lock
                return fn(ctx, *args, **kwargs)

        return wrapper

    return decorator


def _typed_path(raw: str) -> Path:
    """Return the path the user typed.

    PowerShell 5 hands over a quoted folder with a trailing backslash
    (``'my docs\\'``, as tab completion writes it) with a quote in its place.
    """
    path = Path(raw)
    if raw.endswith('"') and not path.exists():
        return Path(raw[:-1])
    return path


@cli.command()
@click.argument("path", default=".")
@click.pass_context
def use(ctx, path):
    """Set PATH as the default knowledge base."""
    target = _typed_path(path).resolve()
    if not _has_kb_settings(target):
        click.echo(f"Not a knowledge base: {target}")
        ctx.exit(1)
    register_kb(target)
    click.echo(f"Default KB set to: {target}")


_LANGUAGE_MAX_LEN = 50
_MODEL_MAX_LEN = 100


def _storable(name: str, value: str) -> str:
    """Refuse what reading ``config.yaml`` would call damaged (#977)."""
    try:
        return check_text(value)
    except ValueError as exc:
        raise click.BadParameter(f"{name} {exc}", param_hint=f"'--{name}'") from None


def _coerce_language(value: str | None) -> str | None:
    """Strip a language string; treat blanks as unset; reject unsafe values.

    The language string is interpolated into LLM system prompts (see
    ``_SYSTEM_TEMPLATE`` in ``openkb/agent/compiler.py`` and the query agent's
    instructions), so values with newlines or excessive length would let an
    external caller smuggle instructions into the prompt. Capping at
    ``_LANGUAGE_MAX_LEN`` and rejecting control characters is enough to close
    that vector while still allowing common forms ("en", "ko", "Korean",
    "Simplified Chinese").

    Returns the cleaned string, or ``None`` if the input was missing or blank
    after stripping. Raises ``click.BadParameter`` on unsafe input.
    """
    if value is None:
        return None
    value = value.strip()
    if not value:
        return None
    if len(value) > _LANGUAGE_MAX_LEN or any(c in value for c in "\n\r\t"):
        raise click.BadParameter(
            f"language must be {_LANGUAGE_MAX_LEN} characters or fewer with no control characters",
            param_hint="'--language'",
        )
    return _storable("language", value)


def _language_option_callback(_ctx, _param, value):
    return _coerce_language(value)


def _coerce_model(value: str | None) -> str | None:
    """Strip a model string; treat blanks as unset; reject unsafe values.

    Mirrors ``_coerce_language``. The model string is passed to LiteLLM and
    also echoed in logs/CLI output, so embedded control characters would
    corrupt that output. Capping length keeps pathological values out of
    config.yaml.

    Returns the cleaned string, or ``None`` if the input was missing or blank
    after stripping. Raises ``click.BadParameter`` on unsafe input.
    """
    if value is None:
        return None
    value = value.strip()
    if not value:
        return None
    if len(value) > _MODEL_MAX_LEN or any(c in value for c in "\n\r\t"):
        raise click.BadParameter(
            f"model must be {_MODEL_MAX_LEN} characters or fewer with no control characters",
            param_hint="'--model'",
        )
    return _storable("model", value)


def _model_option_callback(_ctx, _param, value):
    return _coerce_model(value)


def _stdin_is_tty() -> bool:
    """Return True when stdin is a real terminal.

    Used to skip optional ``openkb init`` prompts when input is piped or
    redirected, so existing automation (e.g. ``printf '\\n\\n' | openkb init``)
    keeps working as new prompts are added. Mirrors ``_stream_to_tty`` from #45.
    """
    return sys.stdin.isatty()


def _gitignore_env(kb_dir: Path) -> None:
    """Keep ``<kb>/.env`` out of version control: credentials land there."""
    path = kb_dir / ".gitignore"
    if path.exists():
        current = path.read_text(encoding="utf-8")
        if any(line.strip() == ".env" for line in current.splitlines()):
            return
        separator = "" if not current or current.endswith("\n") else "\n"
        atomic_write_text(path, f"{current}{separator}.env\n")
    else:
        atomic_write_text(path, ".env\n")


def _create_wiki(kb_dir: Path) -> list[str]:
    """Create ``raw/`` and ``wiki/`` in ``kb_dir``; return the files kept as they are.

    The folder may already hold a wiki, for example a clone without ``.openkb/``
    (#568). Its index, log and rules must not be replaced by empty ones.
    """
    for name in ("raw", "wiki/sources/images", "wiki/summaries", "wiki/concepts", "wiki/entities"):
        (kb_dir / name).mkdir(parents=True, exist_ok=True)
    kept = []
    for name, text in (
        ("wiki/AGENTS.md", AGENTS_MD),
        ("wiki/index.md", INDEX_SEED),
        ("wiki/log.md", "# Operations Log\n\n"),
    ):
        if (kb_dir / name).exists():
            kept.append(name)
        else:
            atomic_write_text(kb_dir / name, text)
    return kept


@cli.command()
@click.option(
    "--model",
    "-m",
    "model",
    default=None,
    metavar="MODEL",
    callback=_model_option_callback,
    help=(
        "LLM in LiteLLM provider/model format "
        "(e.g. 'gpt-5.4', 'anthropic/claude-sonnet-4-6'). "
        "Skips the interactive prompt when set."
    ),
)
@click.option(
    "--language",
    "-l",
    "language",
    default=None,
    metavar="LANG",
    callback=_language_option_callback,
    help="Wiki output language (e.g. 'en', 'ko'). Skips the interactive prompt when set.",
)
@click.pass_context
def init(ctx, model, language):
    """Initialise a new knowledge base in the current directory, or in --kb-dir."""
    load_global_config()  # a broken global.yaml stops init before it writes anything
    root = ctx.obj.get("kb_dir_override") or Path.cwd()
    openkb_dir = root / ".openkb"
    if openkb_dir.exists():
        refusal = _init_refusal(openkb_dir.parent)
        if refusal:
            click.echo(f"{refusal}.")
            return

    # Offer what applies without a value of its own: the global default, else
    # the built-in one. Enter returns "", so only a real choice is stored (#572).
    defaults = resolve_effective_config(openkb_dir.parent)[0]

    # Interactive prompts
    click.echo("Pick an LLM in `provider/model` LiteLLM format:")
    click.echo("  OpenAI:    gpt-5.4, gpt-5.4-mini")
    click.echo("  Anthropic: anthropic/claude-sonnet-4-6, anthropic/claude-opus-4-6")
    click.echo("  Gemini:    gemini/gemini-3.1-pro-preview, gemini/gemini-3-flash-preview")
    click.echo("  DeepSeek:  deepseek/deepseek-v4-flash, deepseek/deepseek-v4-pro")
    click.echo("  Others:    see https://docs.litellm.ai/docs/providers")
    click.echo()
    if model is None and _stdin_is_tty():
        model = _coerce_model(
            click.prompt(
                f"Model (enter for default {defaults['model']})",
                default="",
                show_default=False,
            )
        )
    api_key = click.prompt(
        "LLM API Key (saved to .env, enter to skip)",
        default="",
        hide_input=True,
        show_default=False,
    ).strip()
    if api_key and not _stdin_is_tty():
        # A script may have meant the line as a model name (#648). Never print it.
        click.echo(
            "The line read for the key question was taken as the LLM API key. "
            "Set the model and the language with --model and --language."
        )
    try:
        check_env_value("LLM_API_KEY", api_key)
    except ValueError as exc:  # before the first file is written
        raise click.ClickException(f"{exc}. Nothing was created.") from exc
    if language is None and _stdin_is_tty():
        language = _coerce_language(
            click.prompt(
                f"Wiki language (enter for default {defaults['language']})",
                default="",
                show_default=False,
            )
        )
    kept = _create_wiki(root)
    if kept:
        click.echo(f"Already there, kept as they are: {', '.join(kept)}")

    # Create .openkb/ state directory
    openkb_dir.mkdir(exist_ok=True)
    config = {
        "model": model,
        "language": language,
    }
    # Values written here win over the global ones, so write only the chosen ones.
    save_config(openkb_dir / "config.yaml", {k: v for k, v in config.items() if v})
    atomic_write_json(openkb_dir / "hashes.json", {})

    # Keep .env out of git: API keys and refresh tokens land there
    _gitignore_env(root)

    # Write API key to KB-local .env (0600) if the user provided one
    if api_key:
        env_path = root / ".env"
        if env_path.exists():
            click.echo(".env already exists, skipping write. Add LLM_API_KEY manually if needed.")
        else:
            merge_env_file(env_path, {"LLM_API_KEY": api_key})
            click.echo("Saved LLM API key to .env.")

    # Register this KB in the global config
    register_kb(root)

    click.echo("Knowledge base initialized.")


@cli.command()
@click.argument("path", required=False)
@click.option(
    "--from-pageindex-cloud",
    "from_pageindex_cloud",
    default=None,
    metavar="DOC_ID",
    help="Import an already-indexed PageIndex Cloud document by its doc-id "
    "(no local file). Mutually exclusive with PATH.",
)
@click.option(
    "--overwrite-raw",
    is_flag=True,
    default=False,
    help="Replace the copy in raw/ also when it was edited by hand since the last add.",
)
@click.pass_context
@_with_kb_lock(exclusive=True)
def add(ctx, path, from_pageindex_cloud, overwrite_raw):
    """Add a document or directory of documents at PATH to the knowledge base.

    PATH may be a local file, a local directory (which is walked
    recursively for supported extensions), or an http(s) URL. URLs are
    fetched into ``raw/`` first: PDF responses (by Content-Type and
    magic-byte sniff) are saved as ``.pdf``; HTML responses are run
    through trafilatura's main-content extractor and saved as ``.md``.

    If PATH is omitted (and --from-pageindex-cloud is not used), the KB's
    ``raw/`` directory is used instead: all supported files under it are
    walked recursively and added, an aggregated summary (added/skipped/
    failed/deleted counts) is printed at the end, and — if
    ``auto_delete_added_files`` is enabled — now-empty subdirectories under
    ``raw/`` are cleaned up. Directory ingestion always skips the KB's own
    ``wiki/``, ``.openkb/`` and ``output/`` trees (#192, #670), hidden files
    and files in hidden folders; ``openkb -v add`` lists the hidden ones.

    Alternatively, pass --from-pageindex-cloud <DOC_ID> to import a document
    that is already indexed in PageIndex Cloud, with no local file. Requires
    the PAGEINDEX_API_KEY environment variable.

    If ``auto_delete_added_files: true`` (a real YAML bool) is set in
    config.yaml, consumed files under the KB's ``raw/`` inbox are deleted
    after a fully successful add (``"added"``) — never on skip/duplicate,
    partial or failed outcomes, never outside ``raw/``, and never the
    registered raw artifact (#192). Empty directories are pruned under
    ``raw/`` only; hidden ones are spared.

    Exit code is 0 when every file was added or skipped, and 1 when any file
    failed or was left ``added_partial`` (both count under "Failed:" in the
    batch summary), also when the rest of a folder was not tried because the
    model server refuses connections — and when a URL could not be fetched, PATH does not exist
    or a named file has an unsupported type.

    An update stops when the document's copy in ``raw/`` was edited by hand
    since the last add; ``--overwrite-raw`` replaces it.
    """
    # Keep the batch console quiet even under `-v`: DEBUG detail goes to the
    # per-file `logs/<file>.log` instead (see `_per_file_debug_log`), and the
    # LLM request/response dump per file would drown the status lines.
    _configure_console_logging()
    ctx.with_resource(overwriting_raw(overwrite_raw))
    kb_dir = _find_kb_dir(ctx.obj.get("kb_dir_override"))
    if kb_dir is None:
        click.echo("No knowledge base found. Run `openkb init` first.")
        ctx.exit(1)

    # Cloud import path — mutually exclusive with a local/URL PATH.
    if from_pageindex_cloud is not None:
        if path is not None:
            click.echo("Provide either PATH or --from-pageindex-cloud, not both.")
            ctx.exit(1)
        outcome = import_from_pageindex_cloud(from_pageindex_cloud, kb_dir)
        if outcome in ("failed", "added_partial"):
            ctx.exit(1)
        return

    config = resolve_effective_config(kb_dir)[0]

    if path is None:
        # No PATH given: default to the KB's raw/ directory (mirrors the
        # former standalone `add-all` command).
        target = kb_dir / "raw"
        if not target.is_dir():
            click.echo(f"No raw/ directory found at {target}")
            ctx.exit(1)
    else:
        # URL ingest: download into raw/ first, then call add_single_file explicitly.
        # Keep staged conversion enabled so converted source artifacts do not touch
        # the live KB before the mutation snapshot exists. The tri-state outcome
        # still lets us clean up the just-downloaded raw file on dedup.
        from openkb.url_ingest import looks_like_url, fetch_url_to_raw, hide_login

        if looks_like_url(path):
            fetched = fetch_url_to_raw(path, kb_dir)
            if fetched is None:
                ctx.exit(1)
                return  # unreachable — narrows `fetched` for type checkers
            with doc_names.given_name(doc_names.name_before_number(fetched)):
                outcome = add_single_file(fetched, kb_dir)
            # Only clean up on dedup-skip. On "failed" we keep the file so
            # the user can retry (e.g. transient LLM error during compile)
            # without re-downloading — and so they don't lose data when
            # indexing has already succeeded but compilation didn't. The
            # skipped cleanup removes THIS run's own duplicate download —
            # never user data — and never a registered raw artifact (#192).
            # A linked raw/ refuses every try, so the download goes as well (#1137).
            if outcome == "skipped" or raw_is_linked():
                if not _is_registered_raw_artifact(fetched, kb_dir):
                    fetched.unlink(missing_ok=True)
            else:
                _delete_if_auto_cleanup_enabled(fetched, outcome, config, kb_dir)
            if outcome in ("failed", "added_partial"):
                ctx.exit(1)
            return

        target = _typed_path(path)
        if not target.exists():
            click.echo(f"Path does not exist: {hide_login(path)}")
            ctx.exit(1)

    if target.is_dir():
        files, hidden = _files_to_add(target, kb_dir)
        if hidden:
            click.echo(_hidden_note(hidden, names=ctx.obj.get("verbose", False)))
        if not files:
            click.echo(f"No supported files found in {target}.")
            return
        total = len(files)
        folder_add = _FolderAdd(kb_dir, config)
        click.echo(f"Found {total} supported file(s) in {target}.")
        for i, f in enumerate(files, 1):
            click.echo(f"\n[{i}/{total}] ", nl=False)
            outcome = add_single_file(f, kb_dir)
            folder_add.record(f, outcome, too_long_text())
            if folder_add.stops(refused_server(), total - i):
                break

        click.echo(f"\n\n{folder_add.finish()}")
        # The exit code must agree with the printed summary: anything counted
        # under "Failed:" (hard failures and added_partial leftovers) is a
        # non-zero run.
        if folder_add.failed:
            ctx.exit(1)
    else:
        if target.suffix.lower() not in SUPPORTED_EXTENSIONS:
            click.echo(
                f"Unsupported file type: {target.suffix}. "
                f"Supported: {', '.join(sorted(SUPPORTED_EXTENSIONS))}"
            )
            ctx.exit(1)
        outcome = add_single_file(target, kb_dir)
        _delete_if_auto_cleanup_enabled(target, outcome, config, kb_dir)
        if outcome in ("failed", "added_partial"):
            ctx.exit(1)


def _stream_to_tty() -> bool:
    """Return True when stdout is a real terminal.

    Used to auto-disable streaming output when ``openkb query`` is piped,
    redirected to a file, or run as a subprocess — streaming output emits
    interleaved tool-call lines that are noisy for non-interactive callers,
    and the non-streaming branch returns just the final answer string.
    """
    return sys.stdout.isatty()


def save_exploration(kb_dir: Path, question: str, answer: str) -> Path | None:
    """Save a query answer to ``wiki/explorations/`` as a markdown page.

    Shared by the CLI ``query --save`` path and the REST ``/query?save`` path
    so both behave identically. Strips ghost wikilinks, generates a unique
    slug (with a CJK-safe fallback), and escapes the question for YAML
    frontmatter. A login in a link is cut out of the question and the answer.
    """
    import re
    import hashlib
    from openkb.lint import list_existing_wiki_targets, strip_ghost_wikilinks
    from openkb.login_links import without_logins

    if not answer:
        return None
    # No password in the file name, the ``query:`` field or the text (#888).
    question, answer = without_logins([question, answer])
    # Path allocation and the write share the KB mutation lock: otherwise two
    # concurrent REST saves can both select the same unused suffix and one
    # answer silently overwrites the other.
    with kb_ingest_lock(kb_dir / ".openkb"):
        explore_dir = kb_dir / "wiki" / "explorations"
        explore_dir.mkdir(parents=True, exist_ok=True)

        # Strip ghost wikilinks the agent may have emitted to non-existent
        # concept/summary pages -- the schema_md in the agent's instructions
        # encourages [[wikilinks]] but the agent's view of "which pages
        # exist" can drift from disk reality.
        known = list_existing_wiki_targets(kb_dir / "wiki")
        cleaned_answer, _ = strip_ghost_wikilinks(answer, known, wiki=kb_dir / "wiki")

        slug = re.sub(r"[^a-z0-9]+", "-", question.lower()).strip("-")[:60]
        if not slug:
            # CJK / punctuation-only questions collapse to an empty slug.
            # Fall back to a short hash so each question gets its own file.
            slug = hashlib.sha256(question.encode("utf-8")).hexdigest()[:12]
        explore_path = explore_dir / f"{slug}.md"
        # Uniquify to avoid clobbering an existing exploration with a colliding slug.
        counter = 1
        while explore_path.exists():
            explore_path = explore_dir / f"{slug}-{counter}.md"
            counter += 1

        # Escape the question for YAML frontmatter: wrap in double quotes and
        # escape backslashes and double quotes so questions containing `"` don't
        # produce invalid YAML.
        escaped = question.replace("\\", "\\\\").replace('"', '\\"')
        atomic_write_text(
            explore_path,
            f'---\nquery: "{escaped}"\n---\n\n{cleaned_answer}\n',
        )
    return explore_path


@cli.group()
def fts():
    """FTS5 full-text index (hybrid retrieval pre-filter for queries)."""


@fts.command(name="rebuild")
@click.pass_context
def fts_rebuild(ctx):
    """Rebuild the full-text index from scratch."""
    kb_dir = _find_kb_dir(ctx.obj.get("kb_dir_override"))
    if kb_dir is None:
        click.echo("No knowledge base found. Run `openkb init` first.")
        ctx.exit(1)
    from openkb.fts import rebuild_index

    t0 = time.time()
    files_seen, rows = rebuild_index(kb_dir)
    click.echo(
        f"FTS index rebuilt: {files_seen} files, {rows} rows, "
        f"{time.time() - t0:.1f}s -> {kb_dir / '.openkb' / 'fts.db'}"
    )


@fts.command(name="search")
@click.argument("fts_query")
@click.option("--limit", default=8, show_default=True, help="Max hits.")
@click.pass_context
def fts_search_cmd(ctx, fts_query, limit):
    """BM25 keyword search over the wiki (debug / quick lookup)."""
    kb_dir = _find_kb_dir(ctx.obj.get("kb_dir_override"))
    if kb_dir is None:
        click.echo("No knowledge base found. Run `openkb init` first.")
        ctx.exit(1)
    from openkb.fts import format_hits, search as fts_search

    click.echo(format_hits(fts_search(kb_dir, fts_query, limit=limit)))


@cli.command()
@click.argument("question")
@click.option("--save", is_flag=True, default=False, help="Save the answer to wiki/explorations/.")
@click.pass_context
def query(ctx, question, save):
    """Query the knowledge base with QUESTION."""
    kb_dir = _find_kb_dir(ctx.obj.get("kb_dir_override"))
    if kb_dir is None:
        click.echo("No knowledge base found. Run `openkb init` first.")
        ctx.exit(1)

    from openkb.agent.query import run_query

    config = resolve_effective_config(kb_dir)[0]
    _setup_llm_key(kb_dir)
    model: str = rewrite_ollama_model(config.get("model", DEFAULT_CONFIG["model"]))

    stream = _stream_to_tty()
    try:
        answer = asyncio.run(run_query(question, kb_dir, model, stream=stream))
        if not stream and answer:
            click.echo(answer)
    except Exception as exc:
        click.echo(f"[ERROR] Query failed: {shown_error(exc)}")
        ctx.exit(1)

    append_log(kb_dir / "wiki", "query", question)

    if save and answer:
        click.echo(f"\nSaved to {save_exploration(kb_dir, question, answer)}")


def _pageindex_files(openkb_dir: Path, doc_id: str | None) -> list[Path]:
    """The copy of the PDF and its images that an older OpenKB CE kept.

    The names are compared: ``doc_id`` can come from somebody else, and as a part of a
    pattern a path or a short id would find files of other documents (#1111).
    """
    if not doc_id:
        return []
    kept = (openkb_dir / "files").glob("*/*")
    return [path for path in kept if path.name.split(".")[0] == doc_id]


def _cleanup_pageindex(
    openkb_dir: Path,
    kb_dir: Path,
    doc_name: str,
    doc_id: str | None,
) -> tuple[bool, str]:
    """Remove what an older OpenKB kept for a long document.

    Up to PageIndex 0.3 a copy of the PDF and its images stayed under
    ``.openkb/files/<collection>/`` next to ``pageindex.db``. Since #627
    nothing is kept there: the wiki holds the result. The files of this
    document are deleted; the database itself is no longer read or written.
    Returns ``(did_cleanup, message)``.

    No-op (returns ``(False, "no PageIndex state")``) when no
    ``pageindex.db`` exists: the knowledge base never had such files.
    """
    if not (openkb_dir / "pageindex.db").exists():
        return False, "no PageIndex state"
    if not doc_id:
        return False, "no PageIndex doc to delete"

    leftovers = _pageindex_files(openkb_dir, doc_id)
    for path in leftovers:
        if path.is_dir() and not path.is_symlink():
            shutil.rmtree(path)
        else:
            path.unlink()
    if not leftovers:
        return False, "no PageIndex doc to delete"
    return True, f"deleted PageIndex doc ({doc_id[:12]}…)"


def _resolve_doc_identifier(registry, identifier: str) -> list[tuple[str, dict]]:
    """Find registry entries matching ``identifier``.

    Match precedence (returns immediately on the first non-empty bucket):
      1. The registry hash: exactly this document or nothing, since a hash
         is not part of a name.
      2. Exact match on one of the names of the document, or on the path of one.
      3. Exact match on ``metadata['doc_name']`` (the slug).
      4. Case-insensitive substring match on either field.

    Returns ``[(file_hash, metadata), ...]``. Callers handle the empty,
    single, and multi-match cases.
    """
    entries = registry.all_entries()

    if identifier in entries:
        return [(identifier, entries[identifier])]

    exact_name = [
        (h, m)
        for h, m in entries.items()
        if any(identifier in (r.get("name"), r.get("path")) for r in doc_names.all_names(m))
    ]
    if exact_name:
        return exact_name

    exact_slug = [(h, m) for h, m in entries.items() if m.get("doc_name") == identifier]
    if exact_slug:
        return exact_slug

    needle = identifier.lower()
    fuzzy = [
        (h, m)
        for h, m in entries.items()
        if any(needle in (r.get("name") or "").lower() for r in doc_names.all_names(m))
        or needle in (m.get("doc_name") or "").lower()
    ]
    return fuzzy


@dataclass
class RemoveAction:
    """One planned step surfaced in the remove preview/summary."""

    tag: str
    target: str


@dataclass
class RemovePlan:
    """Structured preview of what ``remove`` will do (no side effects yet).

    Built by ``_build_remove_plan``; consumed by the CLI (for printing the
    preview) and by ``_execute_remove_plan`` (for actually doing it).
    """

    name: str
    doc_name: str
    doc_type: str
    file_hash: str
    actions: list[RemoveAction]
    concept_deletes: list[str]
    entity_deletes: list[str]
    raw_path: Path | None
    other_raw_files: list[Path]
    cleanup_pageindex: bool
    pageindex_doc_id: str | None
    summary_path: Path
    source_md: Path
    source_json: Path
    images_dir: Path


@dataclass
class RemoveResult:
    """Outcome of executing a :class:`RemovePlan`.

    ``status="partial"`` means PageIndex cleanup raised and the registry
    entry was deliberately kept so the user can retry — mirroring the CLI.
    """

    status: Literal["removed", "partial"]
    name: str
    doc_name: str
    actions: list[RemoveAction]
    concepts_deleted: list[str]
    entities_deleted: list[str]
    lint_files_changed: int
    lint_ghosts_removed: int
    pageindex_message: str | None
    pageindex_error: str | None
    message: str


def _duplicates_in_raw(kb_dir: Path, file_hash: str, known: set[str | None]) -> list[str]:
    """Files in raw/ with the content ``file_hash``, without ``known`` ones.

    A file of another document is not one, also when it now has this content. Nor is a
    file behind a link such as raw/ itself: nobody added it, so it is the user's own.
    """
    from openkb.state import HashRegistry
    from openkb.watcher import _files_in

    registry = HashRegistry(kb_dir / ".openkb" / "hashes.json")
    found = []
    for path in sorted(_files_in(kb_dir / "raw")):
        key = _registry_path(Path(path), kb_dir)
        if key in known or registry.get_by_path(key) is not None:
            continue
        if doc_names.is_elsewhere(kb_dir, Path(path)):
            continue
        try:
            if HashRegistry.hash_file(Path(path)) == file_hash:
                found.append(Path(path).relative_to(kb_dir).as_posix())
        except OSError:
            continue  # not readable: not known as the same content
    return found


def _plan_name_removal(
    kb_dir: Path, file_hash: str, meta: dict, identifier: str, keep_raw: bool
) -> doc_names.NameRemoval | None:
    from openkb.state import HashRegistry

    original = HashRegistry.original_in_raw(meta)
    twins = _duplicates_in_raw(kb_dir, file_hash, {original, meta.get("raw_path")})
    return doc_names.plan_name_removal(
        kb_dir, file_hash, meta, identifier, twins=twins, keep_raw=keep_raw
    )


def _build_remove_plan(
    kb_dir: Path,
    file_hash: str,
    meta: dict,
    *,
    keep_raw: bool,
    keep_empty: bool,
) -> RemovePlan:
    """Scan the KB and predict every file remove will touch (no writes).

    Only frontmatter ``sources:`` membership drives the delete/edit
    classification so the plan reflects what the executor will actually do.
    """
    from openkb.agent.compiler import pages_with_unread_sources, scan_affected_pages
    from openkb.state import HashRegistry

    name = meta.get("name", "?")
    doc_name = meta.get("doc_name") or Path(name).stem
    doc_type = meta.get("type", "")
    wiki_dir = kb_dir / "wiki"
    openkb_dir = kb_dir / ".openkb"

    actions: list[RemoveAction] = []

    summary_path = wiki_dir / "summaries" / f"{doc_name}.md"
    if summary_path.exists():
        actions.append(RemoveAction("DELETE", str(summary_path.relative_to(kb_dir))))

    source_md = wiki_dir / "sources" / f"{doc_name}.md"
    source_json = wiki_dir / "sources" / f"{doc_name}.json"
    if source_md.exists():
        actions.append(RemoveAction("DELETE", str(source_md.relative_to(kb_dir))))
    if source_json.exists():
        actions.append(RemoveAction("DELETE", str(source_json.relative_to(kb_dir))))

    # Per-doc extracted-images directory (PDF page images + base64 images
    # from docx/pptx + copied relative refs from .md inputs). Created by
    # openkb.images during ingest, keyed by doc_name.
    images_dir = wiki_dir / "sources" / "images" / doc_name
    if images_dir.is_dir():
        actions.append(
            RemoveAction("DELETE", f"{images_dir.relative_to(kb_dir)}/  (images directory)")
        )

    source_file_marker = f"summaries/{doc_name}.md"
    affected_concepts = scan_affected_pages(wiki_dir / "concepts", source_file_marker)
    concept_deletes = [s for s, r in affected_concepts if r == 0 and not keep_empty]
    concept_edits = [s for s, r in affected_concepts if r > 0 or keep_empty]
    for slug in concept_deletes:
        actions.append(RemoveAction("DELETE", f"wiki/concepts/{slug}.md  (only source: this doc)"))
    for slug in concept_edits:
        actions.append(
            RemoveAction("MODIFY", f"wiki/concepts/{slug}.md  (drop this doc from sources)")
        )

    affected_entities = scan_affected_pages(wiki_dir / "entities", source_file_marker)
    entity_deletes = [s for s, r in affected_entities if r == 0 and not keep_empty]
    entity_edits = [s for s, r in affected_entities if r > 0 or keep_empty]
    for slug in entity_deletes:
        actions.append(RemoveAction("DELETE", f"wiki/entities/{slug}.md  (only source: this doc)"))
    for slug in entity_edits:
        actions.append(
            RemoveAction("MODIFY", f"wiki/entities/{slug}.md  (drop this doc from sources)")
        )

    for page_dir in ("concepts", "entities"):
        for slug in pages_with_unread_sources(wiki_dir / page_dir, source_file_marker):
            note = "sources list not understood: take this doc out by hand"
            actions.append(RemoveAction("KEEP", f"wiki/{page_dir}/{slug}.md  ({note})"))

    if (wiki_dir / "index.md").exists():
        actions.append(RemoveAction("MODIFY", "wiki/index.md  (remove Documents entry)"))

    actions.append(RemoveAction("REGISTRY", f"remove hash entry  ({file_hash[:12]}…)"))

    # Up to PageIndex 0.3 a long PDF left state in `.openkb`: a row in
    # `pageindex.db`, `files/<collection>/<doc_id>.pdf` and extracted images.
    # Only flag this when both the registry says long_pdf and that old state
    # exists on disk. Since #627 nothing is kept there.
    pageindex_doc_id = meta.get("doc_id")
    cleanup_pageindex = doc_type == "long_pdf" and (openkb_dir / "pageindex.db").exists()
    if cleanup_pageindex:
        if pageindex_doc_id:
            actions.append(RemoveAction("PAGEINDEX", f"delete document ({pageindex_doc_id[:12]}…)"))
        else:
            actions.append(
                RemoveAction("PAGEINDEX", "delete document (lookup by doc_name; legacy entry)")
            )

    from openkb.indexer import uploaded_documents

    if pageindex_doc_id in uploaded_documents(kb_dir):
        actions.append(RemoveAction("CLOUD", f"delete {pageindex_doc_id} from PageIndex Cloud"))

    # Raw copies are named by doc_name since the collision fix: use the
    # recorded raw_path when present. Only pre-upgrade entries (no
    # raw_path field) fall back to the original filename — a recorded
    # path that no longer exists must NOT fall through, or it could
    # delete a same-named raw file belonging to another document.
    raw_path = None
    others_files = doc_names.files_of_others(kb_dir, file_hash, doc_name)
    # Behind a linked raw/ it can be the user's own file.
    outside = "(outside of the knowledge base)"
    recorded = meta.get("raw_path") or f"raw/{name}"
    foreign = doc_names.is_outside(kb_dir, recorded)
    if foreign and (kb_dir / recorded).exists():
        actions.append(RemoveAction("KEEP", f"{recorded}  {outside}"))
    if not keep_raw and not foreign:
        raw_dir = kb_dir / "raw"
        if meta.get("raw_path"):
            candidate = kb_dir / meta["raw_path"]
        else:
            candidate = raw_dir / name
        if candidate.exists():
            shown = str(candidate.relative_to(kb_dir))
            if doc_names.is_in(others_files, candidate):
                actions.append(RemoveAction("KEEP", f"{shown}  (belongs to another document)"))
            elif is_edited(candidate, file_hash, meta.get("original_hash")):
                # The text of the user is nowhere else (#877).
                actions.append(RemoveAction("KEEP", f"{shown}  (edited by hand, not added yet)"))
            else:
                raw_path = candidate
                actions.append(RemoveAction("DELETE", shown))

    # The user's own file next to a renamed raw copy: left behind, it would be
    # added again as a new document (#686). A version that was never added stays.
    other_raw_files: list[Path] = []
    original = None if keep_raw else HashRegistry.original_in_raw(meta)
    if original and (kb_dir / original).is_file():
        known_hashes = (file_hash, meta.get("original_hash"))
        if doc_names.is_outside(kb_dir, original):
            actions.append(RemoveAction("KEEP", f"{original}  {outside}"))
        elif doc_names.is_in(others_files, kb_dir / original):
            actions.append(RemoveAction("KEEP", f"{original}  (belongs to another document)"))
        elif HashRegistry.hash_file(kb_dir / original) in known_hashes:
            other_raw_files.append(kb_dir / original)
            actions.append(RemoveAction("DELETE", original))
        else:
            actions.append(RemoveAction("KEEP", f"{original}  (changed, not added yet)"))
    if not keep_raw:
        for record in meta.get("names", []):
            for other in filter(
                None, (record.get("raw_path"), HashRegistry.original_in_raw(record))
            ):
                if not (kb_dir / other).is_file():
                    continue
                if doc_names.is_outside(kb_dir, other):
                    actions.append(RemoveAction("KEEP", f"{other}  {outside}"))
                elif doc_names.is_in(others_files, kb_dir / other):
                    actions.append(RemoveAction("KEEP", f"{other}  (belongs to another document)"))
                elif HashRegistry.hash_file(kb_dir / other) == file_hash:
                    other_raw_files.append(kb_dir / other)
                    actions.append(RemoveAction("DELETE", other))
                else:
                    actions.append(RemoveAction("KEEP", f"{other}  (changed, not added yet)"))
        # Further files with the same content would bring it back as well (#710).
        known = {original, _registry_path(raw_path, kb_dir) if raw_path else None}
        for duplicate in _duplicates_in_raw(kb_dir, file_hash, known):
            other_raw_files.append(kb_dir / duplicate)
            actions.append(RemoveAction("DELETE", f"{duplicate}  (same content)"))

    return RemovePlan(
        name=name,
        doc_name=doc_name,
        doc_type=doc_type,
        file_hash=file_hash,
        actions=actions,
        concept_deletes=concept_deletes,
        entity_deletes=entity_deletes,
        raw_path=raw_path,
        other_raw_files=other_raw_files,
        cleanup_pageindex=cleanup_pageindex,
        pageindex_doc_id=pageindex_doc_id,
        summary_path=summary_path,
        source_md=source_md,
        source_json=source_json,
        images_dir=images_dir,
    )


def _execute_remove_plan(
    kb_dir: Path,
    plan: RemovePlan,
    registry,
    *,
    keep_empty: bool,
) -> RemoveResult:
    """Carry out a remove plan, or leave the KB as it is (``RemovalFailedError``)."""
    from openkb import removed_text
    from openkb.indexer import release_cloud_documents, uploaded_documents
    from openkb.state import HashRegistry

    wiki_dir, openkb_dir, name = kb_dir / "wiki", kb_dir / ".openkb", plan.name
    removed_text.refuse_linked_wiki(kb_dir, name)
    # The files that go are listed once: this is what is backed up and what is deleted.
    wiki_files = [plan.summary_path, plan.source_md, plan.source_json, plan.images_dir]
    raw_files = [path for path in [plan.raw_path, *plan.other_raw_files] if path]
    deleted = [*wiki_files, *raw_files]
    if plan.cleanup_pageindex:
        deleted += _pageindex_files(openkb_dir, plan.pageindex_doc_id)
    removed_text.refuse_other_places(kb_dir, name, deleted)
    removed_text.refuse_other_places(kb_dir, name, raw_files, ("raw",))
    late = removed_text.without_backup(deleted, kb_dir)
    backup = [path for path in deleted if path not in late]
    rewritten = [wiki_dir / "concepts", wiki_dir / "entities", wiki_dir / "index.md"]
    rewritten.append(openkb_dir / "hashes.json")
    wiki_files = [path for path in wiki_files if path not in late]
    raw_files = [path for path in raw_files if path not in late]

    def remove_files(registry) -> RemoveResult:
        return _remove_document_files(
            kb_dir, plan, registry, wiki_files, raw_files, keep_empty=keep_empty
        )

    uploaded_before = uploaded_documents(kb_dir)
    try:
        paths = [*backup, *rewritten]
        with removed_text.all_or_nothing(kb_dir, name, paths, late) as snapshot:
            result = remove_files(registry)
            if result.status == "removed":
                removed_text.note_finish(snapshot, kb_dir, late)
    except removed_text.RemovalFailedError as exc:
        if not exc.no_space:
            raise
        click.echo("  [WARN] Not enough free space for a backup: removing without one.")
        try:
            # The failed try may have taken the entry out of the registry in memory.
            result = remove_files(HashRegistry(openkb_dir / "hashes.json"))
        except Exception as cause:
            state = "It is removed in part; run the command again to finish."
            raise removed_text.RemovalFailedError(name, cause, state) from cause
        if result.status == "removed":
            removed_text.finish_removal(kb_dir, name, late)
    if result.status == "removed":
        release_cloud_documents(kb_dir, uploaded_before)
    return result


def _remove_document_files(
    kb_dir: Path,
    plan: RemovePlan,
    registry,
    wiki_files: list[Path],
    raw_files: list[Path],
    *,
    keep_empty: bool,
) -> RemoveResult:
    """Do the steps of a remove plan inside ``all_or_nothing``.

    Every step before ``registry.remove_by_hash`` is idempotent, so a
    PageIndex failure leaves the entry (with its ``doc_id``) intact for a
    retry. The ``lint --fix`` scope is limited to the pages this remove
    actually touched (modified concept + entity pages ∪ index.md) so the
    sweep doesn't strip pre-existing dangling links in unrelated pages
    (issue #58).
    """
    from openkb.agent.compiler import (
        remove_doc_from_concept_pages,
        remove_doc_from_entity_pages,
        remove_doc_from_index,
    )
    from openkb.lint import fix_broken_links
    from openkb.removed_text import delete_path, purge_search_index, scrub_pageindex_db

    wiki_dir = kb_dir / "wiki"
    openkb_dir = kb_dir / ".openkb"
    doc_name = plan.doc_name
    name = plan.name

    for path in wiki_files:
        delete_path(path)

    concept_result = remove_doc_from_concept_pages(wiki_dir, doc_name, keep_empty=keep_empty)
    entity_result = remove_doc_from_entity_pages(wiki_dir, doc_name, keep_empty=keep_empty)
    remove_doc_from_index(
        wiki_dir,
        doc_name,
        concept_result["deleted"],
        entity_slugs_deleted=entity_result["deleted"],
    )

    lint_scope: list[Path] = [wiki_dir / "concepts" / f"{s}.md" for s in concept_result["modified"]]
    lint_scope += [wiki_dir / "entities" / f"{s}.md" for s in entity_result["modified"]]
    index_md = wiki_dir / "index.md"
    if index_md.exists():
        lint_scope.append(index_md)
    deleted = [f"concepts/{slug}" for slug in concept_result["deleted"]]
    deleted += [f"entities/{slug}" for slug in entity_result["deleted"]]
    files_changed, ghosts = fix_broken_links(wiki_dir, restrict_to=lint_scope, deleted=deleted)
    purge_search_index(kb_dir)

    pageindex_message: str | None = None
    if plan.cleanup_pageindex:
        try:
            _, pageindex_message = _cleanup_pageindex(
                openkb_dir,
                kb_dir,
                doc_name,
                plan.pageindex_doc_id,
            )
            scrub_pageindex_db(openkb_dir, plan.pageindex_doc_id)
        except Exception as exc:
            logging.getLogger(__name__).warning("PageIndex cleanup failed", exc_info=True)
            return RemoveResult(
                status="partial",
                name=name,
                doc_name=doc_name,
                actions=plan.actions,
                concepts_deleted=concept_result["deleted"],
                entities_deleted=entity_result["deleted"],
                lint_files_changed=files_changed,
                lint_ghosts_removed=ghosts,
                pageindex_message=None,
                pageindex_error=shown_error(exc),
                message=(
                    f"PageIndex cleanup failed: {shown_error(exc)}; registry entry kept, "
                    f"re-run `openkb remove {name}` to retry"
                ),
            )

    registry.remove_by_hash(plan.file_hash)
    for path in raw_files:
        delete_path(path)
    return RemoveResult(
        status="removed",
        name=name,
        doc_name=doc_name,
        actions=plan.actions,
        concepts_deleted=concept_result["deleted"],
        entities_deleted=entity_result["deleted"],
        lint_files_changed=files_changed,
        lint_ghosts_removed=ghosts,
        pageindex_message=pageindex_message,
        pageindex_error=None,
        message=f"{name} removed from knowledge base.",
    )


PARTIAL_REMOVE = "PageIndex cleanup failed (see server logs); remove the document again to retry"


def run_remove_for_api(
    kb_dir: Path,
    identifier: str,
    *,
    keep_raw: bool = False,
    keep_empty: bool = False,
    dry_run: bool = False,
) -> dict:
    """Resolve ``identifier`` and run remove under the KB ingest lock.

    Shared entry point for the REST ``/api/v1/remove`` endpoint. Resolve +
    plan + execute all run inside ``kb_ingest_lock`` so concurrent
    add/remove can't interleave (matching the CLI's ``@_with_kb_lock``).

    Returns a dict whose ``status`` is one of ``not_found``, ``multiple``,
    ``dry_run``, ``removed``, ``partial``.
    """
    from openkb.state import HashRegistry

    openkb_dir = kb_dir / ".openkb"
    with kb_ingest_lock(openkb_dir):
        # Read the list only now: an add may have changed it while we waited.
        registry = HashRegistry(openkb_dir / "hashes.json")
        matches = _resolve_doc_identifier(registry, identifier)
        if not matches:
            return {"status": "not_found", "identifier": identifier}
        if len(matches) > 1:
            return {
                "status": "multiple",
                "identifier": identifier,
                "candidates": [
                    {"name": m.get("name", "?"), "doc_name": m.get("doc_name", "?")}
                    for _, m in matches
                ],
            }

        file_hash, meta = matches[0]
        try:
            one_name = _plan_name_removal(kb_dir, file_hash, meta, identifier, keep_raw)
        except doc_names.AmbiguousNameError as exc:
            candidates = [{"name": n, "doc_name": meta.get("doc_name", "?")} for n in exc.names]
            return {"status": "multiple", "identifier": identifier, "candidates": candidates}
        if one_name is not None:
            if not dry_run:
                one_name.message = doc_names.remove_name(kb_dir, one_name, registry)
            return {
                "status": "dry_run" if dry_run else "removed",
                "name": one_name.name,
                "doc_name": one_name.doc_name,
                "actions": [{"tag": tag, "target": target} for tag, target in one_name.actions],
                "message": one_name.message,
            }
        plan = _build_remove_plan(
            kb_dir,
            file_hash,
            meta,
            keep_raw=keep_raw,
            keep_empty=keep_empty,
        )
        if dry_run:
            return {
                "status": "dry_run",
                "name": plan.name,
                "doc_name": plan.doc_name,
                "actions": [a.__dict__ for a in plan.actions],
                "concepts_deleted": plan.concept_deletes,
                "entities_deleted": plan.entity_deletes,
            }

        from openkb.indexer import failed_cloud_deletes

        with failed_cloud_deletes() as cloud_failed:
            result = _execute_remove_plan(kb_dir, plan, registry, keep_empty=keep_empty)
        return {
            "cloud_failed": cloud_failed,
            "status": result.status,
            "name": result.name,
            "doc_name": result.doc_name,
            "actions": [a.__dict__ for a in result.actions],
            "concepts_deleted": result.concepts_deleted,
            "entities_deleted": result.entities_deleted,
            "lint_files_changed": result.lint_files_changed,
            "lint_ghosts_removed": result.lint_ghosts_removed,
            "pageindex_message": result.pageindex_message,
            "pageindex_error": "see server logs" if result.pageindex_error else None,
            "message": PARTIAL_REMOVE if result.pageindex_error else result.message,
        }


@cli.command()
@click.argument("identifier")
@click.option(
    "--keep-raw", is_flag=True, default=False, help="Don't delete the original file from raw/."
)
@click.option(
    "--keep-empty",
    "--keep-empty-concepts",
    "keep_empty",
    is_flag=True,
    default=False,
    help="Keep concept AND entity pages whose only source was the "
    "removed doc (leaving an empty sources: [] list). Useful "
    "when replacing the doc with a newer version. "
    "(--keep-empty-concepts is a backward-compatible alias.)",
)
@click.option(
    "--dry-run",
    is_flag=True,
    default=False,
    help="Print what would be done without modifying anything.",
)
@click.option("--yes", "-y", is_flag=True, default=False, help="Skip the confirmation prompt.")
@click.pass_context
@_with_kb_lock(exclusive=True)
def remove(ctx, identifier, keep_raw, keep_empty, dry_run, yes):
    """Remove a document from the knowledge base.

    IDENTIFIER may be the original filename ("paper.pdf"), the doc_name
    slug ("paper-a1b2c3d4e5f6"), or a substring that uniquely matches one.

    Deletes the doc's summary and source files, prunes the doc from
    concept- and entity-page frontmatter and Related Documents sections,
    drops the Documents entry from index.md, removes the hash entry, and
    finally runs `lint --fix` to clean any dangling wikilinks.

    Concept and entity pages whose only source was this doc are deleted by
    default; use --keep-empty to retain them.
    """
    from openkb.removed_text import RemovalFailedError
    from openkb.state import HashRegistry

    kb_dir = _find_kb_dir(ctx.obj.get("kb_dir_override"))
    if kb_dir is None:
        click.echo("No knowledge base found. Run `openkb init` first.")
        ctx.exit(1)

    openkb_dir = kb_dir / ".openkb"
    registry = HashRegistry(openkb_dir / "hashes.json")

    matches = _resolve_doc_identifier(registry, identifier)
    if not matches:
        click.echo(f"No document matching '{identifier}' found in the KB.")
        click.echo("Try `openkb list` to see indexed documents.")
        ctx.exit(1)
    if len(matches) > 1:
        click.echo(f"'{identifier}' matches multiple documents:")
        for _, m in matches:
            click.echo(f"  - {m.get('name', '?')}  (doc_name: {m.get('doc_name', '?')})")
        click.echo("Use a more specific name or the exact doc_name slug.")
        ctx.exit(1)

    file_hash, meta = matches[0]
    try:
        one_name = _plan_name_removal(kb_dir, file_hash, meta, identifier, keep_raw)
    except doc_names.AmbiguousNameError as exc:
        click.echo(f"'{identifier}' matches several names of one document: {exc}")
        click.echo("Use one of these names, or the doc_name to remove the document.")
        return
    if one_name is not None:
        click.echo(f"Removing the name '{one_name.name}' (doc_name: {one_name.doc_name}).\n")
        for tag, target in one_name.actions:
            click.echo(f"  {tag:<8} {target}")
        if dry_run:
            click.echo("\n(dry-run — nothing modified)")
        elif not yes and not click.confirm("\nProceed?", default=False):
            click.echo("Aborted.")
        else:
            try:
                message = doc_names.remove_name(kb_dir, one_name, registry)
            except RemovalFailedError as exc:
                raise click.ClickException(shown_error(exc)) from exc
            click.echo(f"\n  [OK] {message}")
        return
    plan = _build_remove_plan(
        kb_dir,
        file_hash,
        meta,
        keep_raw=keep_raw,
        keep_empty=keep_empty,
    )

    # ----- Print the plan -----
    click.echo(f"Removing '{plan.name}' (doc_name: {plan.doc_name}, type: {plan.doc_type or '?'}).")
    click.echo("")
    for action in plan.actions:
        click.echo(f"  {action.tag:<8} {action.target}")
    if plan.concept_deletes:
        click.echo("")
        click.echo(
            f"  {len(plan.concept_deletes)} concept(s) will be DELETED because this is their only source."
        )
        click.echo("  Pass --keep-empty to retain them instead.")
    if plan.entity_deletes:
        click.echo("")
        click.echo(
            f"  {len(plan.entity_deletes)} entity(s) will be DELETED because this is their only source."
        )
        click.echo("  Pass --keep-empty to retain them instead.")
    click.echo("")

    if dry_run:
        click.echo("(dry-run — nothing modified)")
        return

    if not yes:
        if not ctx.meta["openkb.lock"].confirm("Proceed?"):
            click.echo("Aborted.")
            return
        # Another command may have run while we waited: do only what was shown.
        registry = HashRegistry(openkb_dir / "hashes.json")
        matches = _resolve_doc_identifier(registry, identifier)
        if len(matches) != 1 or plan != _build_remove_plan(
            kb_dir, *matches[0], keep_raw=keep_raw, keep_empty=keep_empty
        ):
            click.echo(
                "The knowledge base changed while you were answering. "
                "Nothing was removed; run the command again."
            )
            ctx.exit(1)

    try:
        result = _execute_remove_plan(kb_dir, plan, registry, keep_empty=keep_empty)
    except RemovalFailedError as exc:
        logging.getLogger(__name__).debug("Removal failed", exc_info=True)
        raise click.ClickException(shown_error(exc)) from exc

    if result.lint_files_changed:
        click.echo(
            f"  lint --fix cleaned {result.lint_ghosts_removed} dangling wikilink(s) in {result.lint_files_changed} file(s)"
        )
    if result.pageindex_message is not None:
        click.echo(f"  PageIndex: {result.pageindex_message}")
    if result.pageindex_error is not None:
        click.echo(
            f"  [WARN] PageIndex cleanup failed: {result.pageindex_error} "
            f"— registry entry kept; re-run `openkb remove {result.name}` to retry"
        )
        ctx.exit(1)

    click.echo(f"  [OK] {result.name} removed from knowledge base.")


def _refresh_schema(wiki_dir: Path) -> bool:
    """Back up + overwrite ``wiki/AGENTS.md`` with the current ``AGENTS_MD``.

    If the on-disk schema differs from the bundled default, copy it to
    ``wiki/AGENTS.md.bak`` then overwrite with ``AGENTS_MD``. No-op when the
    file is missing or already identical. Returns True if it overwrote.
    """
    from openkb.schema import is_inside

    agents_file = wiki_dir / "AGENTS.md"
    if not is_inside(agents_file, wiki_dir):
        # No-op when missing or a link to elsewhere: get_agents_md() already falls back to the
        # bundled AGENTS_MD default at runtime, so there is nothing to refresh.
        return False
    current = agents_file.read_text(encoding="utf-8")
    if current == AGENTS_MD:
        return False
    backup = wiki_dir / "AGENTS.md.bak"
    atomic_write_text(backup, current)  # takes the place of a link, never writes through it
    click.echo(f"  Backed up existing schema to {backup.relative_to(wiki_dir.parent)}")
    atomic_write_text(agents_file, AGENTS_MD)
    click.echo("  Refreshed wiki/AGENTS.md to the current schema.")
    return True


def _cloud_documents_to_delete(kb_dir: Path) -> set[str]:
    """The cloud documents ``delete-kb`` deletes when the command ends.

    They go only if the knowledge base is gone then: not when the user said no
    and not when its deletion failed. The key is read now, because the ``.env``
    of the knowledge base goes with it.
    """
    from openkb.indexer import cloud_api_key, release_cloud_documents, uploaded_documents

    try:
        uploaded = uploaded_documents(kb_dir)
    except Exception as exc:  # a broken knowledge base can still be deleted
        click.echo(
            f"[WARN] Could not read which documents are in PageIndex Cloud: {shown_error(exc)}"
        )
        return set()
    if uploaded:
        api_key = cloud_api_key(kb_dir)

        def delete_them() -> None:
            if not (kb_dir / ".openkb").exists():
                release_cloud_documents(kb_dir, uploaded, api_key=api_key)

        click.get_current_context().call_on_close(delete_them)
    return uploaded


@cli.command(name="delete-kb")
@click.argument("name")
@click.option(
    "--yes", "-y", is_flag=True, default=False, help="Skip the type-the-name confirmation."
)
@click.pass_context
def delete_kb_cmd(ctx, name, yes):
    """Permanently delete a knowledge base (physical removal, irreversible).

    NAME is the KB name as addressed by the web UI / registry. Removes the raw
    documents, the wiki, skills, decks and settings, and unregisters the KB from
    the global config. Your other files in the folder stay. There is no undo.
    """
    from openkb.config import _is_kb_dir, registered_kbs, resolve_kb_alias
    from openkb.kb_admin import cloud_uploads, delete_kb

    try:
        kb_dir = resolve_kb_alias(name)
    except ValueError as exc:
        click.echo(f"Invalid KB name: {exc}")
        ctx.exit(1)
    # Accept a live KB dir OR a registered ghost (directory already removed by
    # hand) so the stuck registry entry has a cleanup path; reject anything else.
    registered = any(p == kb_dir for _, p in registered_kbs())
    if not _is_kb_dir(kb_dir) and not registered:
        click.echo(f"No knowledge base named '{name}' found.")
        ctx.exit(1)
    click.echo(f"About to PERMANENTLY delete knowledge base '{name}':")
    uploaded, problem = cloud_uploads(kb_dir)
    if problem:
        click.echo(f"[WARN] Could not read which documents are in PageIndex Cloud: {problem}")
    for doc_id in sorted(uploaded):
        click.echo(f"  {doc_id} in your PageIndex Cloud account")
    click.echo(f"  {kb_dir}")
    click.echo("This removes its raw documents, wiki, skills, decks and settings.")
    click.echo("Other files in the folder stay. This cannot be undone.")
    if not yes:
        typed = click.prompt("Type the KB name to confirm", default="", show_default=False)
        if typed.strip() != name:
            click.echo("Name did not match — aborted.")
            return
    left = delete_kb(kb_dir)
    click.echo(f"Deleted knowledge base '{name}'.")
    if left:
        click.echo(f"These files stay in {kb_dir}: {', '.join(left)}")


@cli.command()
@click.argument("doc_name", required=False)
@click.option(
    "--all", "all_docs", is_flag=True, default=False, help="Recompile every indexed document."
)
@click.option(
    "--dry-run",
    is_flag=True,
    default=False,
    help="List the docs that would be recompiled; no LLM calls, no writes.",
)
@click.option(
    "--yes", "-y", is_flag=True, default=False, help="Skip the --all confirmation prompt."
)
@click.option(
    "--refresh-schema",
    "refresh_schema",
    is_flag=True,
    default=False,
    help="Overwrite wiki/AGENTS.md with the bundled schema (backs up "
    "the old one to AGENTS.md.bak) if it differs.",
)
@click.pass_context
@_with_kb_lock(exclusive=True)
def recompile(ctx, doc_name, all_docs, dry_run, yes, refresh_schema):
    """Re-run the current compile pipeline on already-indexed documents.

    Recompiling re-runs the same ``compile_short_doc`` / ``compile_long_doc``
    that ``openkb add`` uses, so pre-feature KBs gain the ``entities/`` layer
    and pages refresh to the current format. It does NOT re-run PageIndex or
    re-convert raw files — it reuses the on-disk ``wiki/sources/`` and
    ``wiki/summaries/`` content (and the registry's PageIndex ``doc_id``).

    DOC_NAME recompiles one doc (resolved like ``openkb remove`` — filename,
    slug, or unique substring). ``--all`` recompiles every indexed doc.
    Exactly one of DOC_NAME or ``--all`` is required.

    Side effect: this regenerates summaries (short docs) and rewrites concept
    pages with the current logic — manual edits to those pages are overwritten.

    ``--all`` stops when the model server refuses connections.
    """
    from openkb.state import HashRegistry

    kb_dir = _find_kb_dir(ctx.obj.get("kb_dir_override"))
    if kb_dir is None:
        click.echo("No knowledge base found. Run `openkb init` first.")
        ctx.exit(1)

    if all_docs and doc_name:
        click.echo("Specify either a DOC_NAME or --all, not both.")
        ctx.exit(1)
    if not all_docs and not doc_name:
        click.echo("Specify a document name or pass --all to recompile every doc.")
        ctx.exit(1)

    openkb_dir = kb_dir / ".openkb"
    wiki_dir = kb_dir / "wiki"
    registry = HashRegistry(openkb_dir / "hashes.json")

    # Resolve the set of docs to recompile (hash + metadata pairs — the hash
    # is needed to record the compile state on the entry, #224).
    if all_docs:
        entries = list(registry.all_entries().items())
        if not entries:
            click.echo("No documents indexed yet. Run `openkb add` first.")
            return
        targets = entries
    else:
        matches = _resolve_doc_identifier(registry, doc_name)
        if not matches:
            click.echo(f"No document matching '{doc_name}' found in the KB.")
            click.echo("Try `openkb list` to see indexed documents.")
            ctx.exit(1)
        if len(matches) > 1:
            click.echo(f"'{doc_name}' matches multiple documents:")
            for _, m in matches:
                click.echo(f"  - {m.get('name', '?')}  (doc_name: {m.get('doc_name', '?')})")
            click.echo("Use a more specific name or the exact doc_name slug.")
            ctx.exit(1)
        targets = [matches[0]]

    def _classify(meta: dict) -> str:
        return "long" if _is_long_doc(meta) else "short"

    # --dry-run: enumerate only, no LLM calls, no writes.
    if dry_run:
        click.echo(f"Would recompile {len(targets)} document(s):")
        for _file_hash, meta in targets:
            name = meta.get("doc_name") or meta.get("name", "?")
            click.echo(f"  - {name}  ({_classify(meta)})")
        click.echo(
            "\nNote: recompiling regenerates summaries (short docs) and rewrites "
            "concept pages — manual edits would be overwritten."
        )
        click.echo("(dry-run — nothing modified)")
        return

    # --all confirmation (the summary/concept-regeneration side effect).
    if all_docs and not yes:
        click.echo(
            f"This will recompile {len(targets)} document(s), regenerating "
            "summaries and rewriting concept pages with the current logic.\n"
            "Manual edits to those pages will be overwritten."
        )
        if not ctx.meta["openkb.lock"].confirm("Proceed?"):
            click.echo("Aborted.")
            return
        # Documents may have been added or removed while we waited.
        registry = HashRegistry(openkb_dir / "hashes.json")
        targets = list(registry.all_entries().items())

    if refresh_schema:
        _refresh_schema(wiki_dir)

    _setup_llm_key(kb_dir)
    config = resolve_effective_config(kb_dir)[0]
    model: str = rewrite_ollama_model(config.get("model", DEFAULT_CONFIG["model"]))
    max_concurrency = resolve_concurrency(config) or DEFAULT_COMPILE_CONCURRENCY

    # Import lazily and reference via the module so tests can patch
    # ``openkb.agent.compiler.compile_*`` and see the call.
    from openkb.agent import compiler

    recompiled = 0
    partial = 0
    skipped = 0
    total = len(targets)
    stop = ""  # why the rest was not tried (#1091)
    for i, (file_hash, meta) in enumerate(targets, 1):
        name = meta.get("doc_name") or Path(meta.get("name", "")).stem
        if not name:
            click.echo(f"[{i}/{total}] [SKIP] registry entry has no doc_name.")
            skipped += 1
            continue

        if _is_long_doc(meta):
            summary_path = wiki_dir / "summaries" / f"{name}.md"
            doc_id = meta.get("doc_id")
            if not doc_id:
                click.echo(
                    f"[{i}/{total}] [SKIP] {name}: legacy long-doc entry without a "
                    "doc_id — re-add to refresh."
                )
                skipped += 1
                continue
            if not summary_path.exists():
                click.echo(
                    f"[{i}/{total}] [SKIP] {name}: missing summary at "
                    f"{summary_path.relative_to(kb_dir)}."
                )
                skipped += 1
                continue
            click.echo(f"[{i}/{total}] Recompiling long doc {name}...")
            start = time.time()
            try:
                compile_result = asyncio.run(
                    compiler.compile_long_doc(
                        name,
                        summary_path,
                        doc_id,
                        kb_dir,
                        model,
                        max_concurrency=max_concurrency,
                    )
                )
            except Exception as exc:
                click.echo(f"  [ERROR] Compilation failed: {shown_error(exc)}")
                logging.getLogger(__name__).debug("Recompile traceback:", exc_info=True)
                skipped += 1
                if stop := stop_text(refused_by(exc), total - i, "document(s)"):
                    break
                continue
            outcome = _normalize_compile_outcome(compile_result)
            _record_compile_outcome(registry, file_hash, meta, outcome)
            if outcome.complete:
                click.echo(f"  [OK] {name} ({time.time() - start:.1f}s)")
                recompiled += 1
            else:
                missing_n = len(outcome.missing_concepts) + len(outcome.missing_entities)
                click.echo(
                    f"  [WARN] {name} still partial: {missing_n} concept/entity "
                    f"update(s) missing ({time.time() - start:.1f}s)"
                )
                partial += 1
        else:
            source_path = wiki_dir / "sources" / f"{name}.md"
            if not source_path.exists():
                click.echo(
                    f"[{i}/{total}] [SKIP] {name}: missing source at "
                    f"{source_path.relative_to(kb_dir)}."
                )
                skipped += 1
                continue
            click.echo(f"[{i}/{total}] Recompiling short doc {name}...")
            start = time.time()
            try:
                compile_result = asyncio.run(
                    compiler.compile_short_doc(
                        name,
                        source_path,
                        kb_dir,
                        model,
                        max_concurrency=max_concurrency,
                    )
                )
            except Exception as exc:
                click.echo(f"  [ERROR] Compilation failed: {shown_error(exc)}")
                logging.getLogger(__name__).debug("Recompile traceback:", exc_info=True)
                skipped += 1
                if stop := stop_text(refused_by(exc), total - i, "document(s)"):
                    break
                continue
            outcome = _normalize_compile_outcome(compile_result)
            _record_compile_outcome(registry, file_hash, meta, outcome)
            if outcome.complete:
                click.echo(f"  [OK] {name} ({time.time() - start:.1f}s)")
                recompiled += 1
            else:
                missing_n = len(outcome.missing_concepts) + len(outcome.missing_entities)
                click.echo(
                    f"  [WARN] {name} still partial: {missing_n} concept/entity "
                    f"update(s) missing ({time.time() - start:.1f}s)"
                )
                partial += 1

    click.echo(f"\nDone: recompiled {recompiled}, partial {partial}, skipped {skipped}.")
    if stop:
        click.echo(stop)
    append_log(
        wiki_dir,
        "recompile",
        f"recompiled {recompiled}, partial {partial}, skipped {skipped}",
    )
    # Every skip above is a document that could not be recompiled.
    if partial or skipped:
        ctx.exit(1)


async def iter_recompile(
    kb_dir: Path,
    doc_name: str | None = None,
    *,
    all_docs: bool = False,
    dry_run: bool = False,
    refresh_schema: bool = False,
    bundle=None,
):
    """Async generator view of ``recompile`` for the REST ``/api/v1/recompile``.

    Shared entry point for both the non-streaming JSON path and the SSE
    streaming path. Yields ``{"event": ..., ...}`` dicts (see the endpoint):
    ``start`` -> optional ``plan`` -> one ``doc`` per document -> ``final``.
    Terminal errors yield an ``error`` event carrying an HTTP-mapped ``code``:
    400 (bad args), 404 (not found / empty registry), 409 (multiple).

    The whole resolve + compile span runs under ``kb_ingest_lock`` (matching
    the CLI's ``@_with_kb_lock(exclusive=True)``). Compile calls are awaited on
    the caller's event loop instead of ``asyncio.run``, so this is safe inside
    an async FastAPI endpoint. Reference ``compiler`` via the module so tests
    can patch ``openkb.agent.compiler.compile_*`` and see the call.
    """
    from openkb.api_values import shown
    from openkb.state import HashRegistry

    openkb_dir = kb_dir / ".openkb"
    wiki_dir = kb_dir / "wiki"

    def _classify(meta: dict) -> str:
        return "long" if _is_long_doc(meta) else "short"

    with kb_ingest_lock(openkb_dir):
        # Read the list only now: an add may have changed it while we waited.
        registry = HashRegistry(openkb_dir / "hashes.json")

        # --- validate args ---
        if all_docs and doc_name:
            yield {
                "event": "error",
                "code": 400,
                "message": "Specify either a doc_name or all_docs, not both.",
            }
            return
        if not all_docs and not doc_name:
            yield {
                "event": "error",
                "code": 400,
                "message": "Specify a document name or set all_docs to recompile every doc.",
            }
            return

        # --- resolve targets ---
        if all_docs:
            entries = list(registry.all_entries().items())
            if not entries:
                yield {"event": "error", "code": 404, "message": "No documents indexed yet."}
                return
            targets = entries
        else:
            # Guarded above: not all_docs implies a non-empty doc_name.
            assert doc_name is not None
            matches = _resolve_doc_identifier(registry, doc_name)
            if not matches:
                yield {
                    "event": "error",
                    "code": 404,
                    "message": f"No document matching '{shown(doc_name)}' found in the KB.",
                }
                return
            if len(matches) > 1:
                yield {
                    "event": "error",
                    "code": 409,
                    "message": "doc_name matches multiple documents.",
                    "candidates": [
                        {"name": m.get("name", "?"), "doc_name": m.get("doc_name", "?")}
                        for _, m in matches
                    ],
                }
                return
            targets = [matches[0]]

        total = len(targets)
        yield {"event": "start", "total": total, "all_docs": all_docs}

        # --- dry-run: enumerate only, no LLM calls, no writes ---
        if dry_run:
            yield {
                "event": "plan",
                "targets": [
                    {
                        "name": meta.get("doc_name") or meta.get("name", "?"),
                        "doc_name": meta.get("doc_name") or meta.get("name", "?"),
                        "type": _classify(meta),
                    }
                    for _file_hash, meta in targets
                ],
                "total": total,
            }
            yield {
                "event": "final",
                "status": "dry_run",
                "total": total,
                "recompiled": 0,
                "partial": 0,
                "skipped": 0,
                "docs": [],
            }
            return

        if refresh_schema:
            _refresh_schema(wiki_dir)

        if bundle is None:
            _setup_llm_key(kb_dir)
        config = resolve_effective_config(kb_dir)[0]
        model: str = rewrite_ollama_model(config.get("model", DEFAULT_CONFIG["model"]))
        max_concurrency = resolve_concurrency(config) or DEFAULT_COMPILE_CONCURRENCY

        from openkb.agent import compiler

        recompiled = 0
        partial = 0
        skipped = 0
        docs: list[dict] = []
        refused = None
        for file_hash, meta in targets:
            name = meta.get("doc_name") or Path(meta.get("name", "")).stem
            doc_type = _classify(meta)
            ok = False

            if not name:
                doc: dict[str, Any] = {
                    "name": None,
                    "doc_name": None,
                    "type": doc_type,
                    "status": "skipped",
                    "elapsed": None,
                    "message": "registry entry has no doc_name.",
                }
            elif _is_long_doc(meta):
                summary_path = wiki_dir / "summaries" / f"{name}.md"
                doc_id = meta.get("doc_id")
                if not doc_id:
                    doc = {
                        "name": name,
                        "doc_name": name,
                        "type": "long",
                        "status": "skipped",
                        "elapsed": None,
                        "message": "legacy long-doc entry without a doc_id; re-add to refresh.",
                    }
                elif not summary_path.exists():
                    doc = {
                        "name": name,
                        "doc_name": name,
                        "type": "long",
                        "status": "skipped",
                        "elapsed": None,
                        "message": f"missing summary at wiki/summaries/{name}.md.",
                    }
                else:
                    start = time.time()
                    try:
                        compile_result = await compiler.compile_long_doc(
                            name,
                            summary_path,
                            doc_id,
                            kb_dir,
                            model,
                            bundle=bundle,
                            max_concurrency=max_concurrency,
                        )
                    except Exception as exc:
                        refused = refused_by(exc)
                        doc = {
                            "name": name,
                            "doc_name": name,
                            "type": "long",
                            "status": "error",
                            "elapsed": round(time.time() - start, 1),
                            "message": error_text("Compilation", exc),
                        }
                    else:
                        outcome = _normalize_compile_outcome(compile_result)
                        _record_compile_outcome(registry, file_hash, meta, outcome)
                        missing_n = len(outcome.missing_concepts) + len(outcome.missing_entities)
                        doc = {
                            "name": name,
                            "doc_name": name,
                            "type": "long",
                            "status": "ok" if outcome.complete else "partial",
                            "elapsed": round(time.time() - start, 1),
                            "message": None
                            if outcome.complete
                            else f"{missing_n} concept/entity update(s) still missing.",
                        }
                        ok = outcome.complete
            else:
                source_path = wiki_dir / "sources" / f"{name}.md"
                if not source_path.exists():
                    doc = {
                        "name": name,
                        "doc_name": name,
                        "type": "short",
                        "status": "skipped",
                        "elapsed": None,
                        "message": f"missing source at wiki/sources/{name}.md.",
                    }
                else:
                    start = time.time()
                    try:
                        compile_result = await compiler.compile_short_doc(
                            name,
                            source_path,
                            kb_dir,
                            model,
                            bundle=bundle,
                            max_concurrency=max_concurrency,
                        )
                    except Exception as exc:
                        refused = refused_by(exc)
                        doc = {
                            "name": name,
                            "doc_name": name,
                            "type": "short",
                            "status": "error",
                            "elapsed": round(time.time() - start, 1),
                            "message": error_text("Compilation", exc),
                        }
                    else:
                        outcome = _normalize_compile_outcome(compile_result)
                        _record_compile_outcome(registry, file_hash, meta, outcome)
                        missing_n = len(outcome.missing_concepts) + len(outcome.missing_entities)
                        doc = {
                            "name": name,
                            "doc_name": name,
                            "type": "short",
                            "status": "ok" if outcome.complete else "partial",
                            "elapsed": round(time.time() - start, 1),
                            "message": None
                            if outcome.complete
                            else f"{missing_n} concept/entity update(s) still missing.",
                        }
                        ok = outcome.complete

            docs.append(doc)
            yield {"event": "doc", **doc}
            if ok:
                recompiled += 1
            elif doc.get("status") == "partial":
                partial += 1
            else:
                skipped += 1
            if refused:  # the next document would fail the same way (#1091)
                break

        append_log(
            wiki_dir,
            "recompile",
            f"recompiled {recompiled}, partial {partial}, skipped {skipped}",
        )
        yield {
            "event": "final",
            "status": "done",
            "total": total,
            "recompiled": recompiled,
            "partial": partial,
            "skipped": skipped,
            "not_tried": total - len(docs),
            "docs": docs,
        }


@cli.command()
@click.option(
    "--resume",
    "-r",
    "resume",
    is_flag=False,
    flag_value="__latest__",
    default=None,
    metavar="[ID]",
    help="Resume the latest chat session, or a specific one by id or prefix.",
)
@click.option(
    "--list",
    "list_sessions_flag",
    is_flag=True,
    default=False,
    help="List chat sessions.",
)
@click.option(
    "--delete",
    "delete_id",
    default=None,
    metavar="ID",
    help="Delete a chat session by id or prefix.",
)
@click.option(
    "--no-color",
    "no_color",
    is_flag=True,
    default=False,
    help="Disable colored output.",
)
@click.pass_context
def chat(ctx, resume, list_sessions_flag, delete_id, no_color):
    """Start an interactive chat with the knowledge base."""
    kb_dir = _find_kb_dir(ctx.obj.get("kb_dir_override"))
    if kb_dir is None:
        click.echo("No knowledge base found. Run `openkb init` first.")
        ctx.exit(1)

    from openkb.agent.chat_session import (
        ChatSession,
        delete_session,
        list_sessions,
        load_session,
        relative_time,
        resolve_session_id,
    )

    if list_sessions_flag:
        sessions = list_sessions(kb_dir)
        if not sessions:
            click.echo("No chat sessions yet.")
            return
        click.echo(f"  {'ID':<22} {'TURNS':<6} {'UPDATED':<12} TITLE")
        click.echo(f"  {'-' * 22} {'-' * 6} {'-' * 12} {'-' * 30}")
        for s in sessions:
            rel = relative_time(s.get("updated_at", ""))
            title = s.get("title") or "(empty)"
            click.echo(f"  {s['id']:<22} {s['turn_count']:<6} {rel:<12} {title}")
        click.echo(f"\n{len(sessions)} session(s) in {kb_dir / '.openkb' / 'chats'}")
        return

    if delete_id is not None:
        try:
            resolved = resolve_session_id(kb_dir, delete_id)
        except ValueError as exc:
            click.echo(f"[ERROR] {exc}")
            ctx.exit(1)
        if not resolved:
            click.echo(f"No matching session: {delete_id}")
            ctx.exit(1)
        if delete_session(kb_dir, resolved):
            click.echo(f"Deleted session {resolved}")
        else:
            click.echo(f"Could not delete session: {resolved}")
            ctx.exit(1)
        return

    config = resolve_effective_config(kb_dir)[0]
    _setup_llm_key(kb_dir)

    if resume is not None:
        try:
            resolved = resolve_session_id(kb_dir, resume)
        except ValueError as exc:
            click.echo(f"[ERROR] {exc}")
            ctx.exit(1)
        if not resolved:
            if resume == "__latest__":
                click.echo("No previous chat sessions to resume.")
            else:
                click.echo(f"No matching session: {resume}")
            ctx.exit(1)
        session = load_session(kb_dir, resolved)
    else:
        model: str = rewrite_ollama_model(config.get("model", DEFAULT_CONFIG["model"]))
        language: str = config.get("language", "en")
        session = ChatSession.new(kb_dir, model, language)

    from openkb.agent.chat import run_chat

    try:
        asyncio.run(run_chat(kb_dir, session, no_color=no_color))
    except Exception as exc:
        click.echo(f"[ERROR] Chat failed: {shown_error(exc)}")
        ctx.exit(1)


@cli.command()
@click.pass_context
def watch(ctx):
    """Watch the raw/ directory for new documents and process them automatically."""
    kb_dir = _find_kb_dir(ctx.obj.get("kb_dir_override"))
    if kb_dir is None:
        click.echo("No knowledge base found. Run `openkb init` first.")
        ctx.exit(1)

    from openkb.watcher import watch_directory

    raw_dir = kb_dir / "raw"
    raw_dir.mkdir(exist_ok=True)

    def on_new_files(paths):
        for p in paths:
            fp = Path(p)
            if fp.suffix.lower() not in SUPPORTED_EXTENSIONS:
                click.echo(
                    f"Skipping unsupported file type: {fp.suffix}. "
                    f"Supported: {', '.join(sorted(SUPPORTED_EXTENSIONS))}"
                )
                continue
            try:
                add_single_file(fp, kb_dir)
            except click.ClickException as exc:  # e.g. settings that became unreadable (#877)
                exc.show()
                click.echo(
                    f"  Not added: {fp.name}. The watch goes on. When this is repaired, "
                    "save the document again or restart the watch.",
                    err=True,
                )

    click.echo(f"Watching {raw_dir} for new documents. Press Ctrl+C to stop.")
    watch_directory(raw_dir, on_new_files)


async def run_lint(kb_dir: Path) -> bool:
    """Run structural + knowledge lint and write the report.

    Returns ``False`` if the knowledge lint failed (the report is still
    written) and ``True`` otherwise, also when there is nothing to lint.
    Async because knowledge lint uses an LLM agent. Usable from CLI
    (via ``asyncio.run``) and directly from the chat REPL.
    """
    from openkb.lint import run_structural_lint
    from openkb.agent.linter import run_knowledge_lint

    openkb_dir = kb_dir / ".openkb"

    with kb_read_lock(openkb_dir):
        # Skip lint entirely when the KB has no indexed documents
        hashes_file = openkb_dir / "hashes.json"
        if hashes_file.exists():
            hashes = json.loads(hashes_file.read_text(encoding="utf-8"))
        else:
            hashes = {}
        if not hashes:
            click.echo("Nothing to lint — no documents indexed yet. Run `openkb add` first.")
            return True

        config = resolve_effective_config(kb_dir)[0]
        _setup_llm_key(kb_dir)
        model: str = rewrite_ollama_model(config.get("model", DEFAULT_CONFIG["model"]))

        click.echo("Running structural lint...")
        structural_report = run_structural_lint(kb_dir)
        click.echo(structural_report)

        click.echo("Running knowledge lint...")
        complete = True
        try:
            knowledge_report = await run_knowledge_lint(kb_dir, model)
        except Exception as exc:
            complete = False
            knowledge_report = f"Knowledge lint failed: {shown_error(exc)}"
        click.echo(knowledge_report)

    # Write combined report
    with kb_ingest_lock(openkb_dir):
        reports_dir = kb_dir / "wiki" / "reports"
        reports_dir.mkdir(parents=True, exist_ok=True)
        import datetime

        timestamp = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
        report_path = reports_dir / f"lint_{timestamp}.md"
        report_content = f"# Lint Report — {timestamp}\n\n## Structural\n\n{structural_report}\n\n## Semantic\n\n{knowledge_report}\n"
        report_path.write_text(report_content, encoding="utf-8")
        append_log(kb_dir / "wiki", "lint", f"report → {report_path.name}")
    click.echo(f"\nReport written to {report_path}")
    return complete


@cli.command()
@click.option(
    "--fix",
    is_flag=True,
    default=False,
    help="Rewrite broken [[wikilinks]] in place (fuzzy match) or "
    "strip to plain text when no match. Runs before the report.",
)
@click.pass_context
def lint(ctx, fix):
    """Lint the knowledge base for structural and semantic inconsistencies."""
    kb_dir = _find_kb_dir(ctx.obj.get("kb_dir_override"))
    if kb_dir is None:
        click.echo("No knowledge base found. Run `openkb init` first.")
        ctx.exit(1)
    if fix:
        from openkb.lint import repair_links

        with kb_ingest_lock(kb_dir / ".openkb"):
            files_changed, removed, rewritten = repair_links(kb_dir / "wiki")
        if files_changed:
            click.echo(f"Fixed {removed + rewritten} wikilink(s) across {files_changed} file(s).")
        else:
            click.echo("Nothing to fix — all wikilinks resolve.")
    if not asyncio.run(run_lint(kb_dir)):
        ctx.exit(1)


@cli.command()
@click.option(
    "--open/--no-open",
    "open_browser",
    default=True,
    help="Open the graph in your browser after generating (default: on; --no-open for headless).",
)
@click.pass_context
@_with_kb_lock(exclusive=False)
def visualize(ctx, open_browser):
    """Render the wiki's [[wikilink]] graph as a self-contained interactive HTML page."""
    kb_dir = _find_kb_dir(ctx.obj.get("kb_dir_override"))
    if kb_dir is None:
        click.echo("No knowledge base found. Run `openkb init` first.")
        ctx.exit(1)
    from openkb import visualize as viz

    graph = viz.build_graph(kb_dir / "wiki")
    if not graph["nodes"]:
        click.echo("No wiki pages to visualize yet. Run `openkb add` first.")
        return
    out = kb_dir / "output" / "visualize" / "graph.html"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(viz.render_html(graph), encoding="utf-8")
    click.echo(
        f"Graph written to {out}  ({len(graph['nodes'])} nodes, {len(graph['edges'])} edges)"
    )
    if open_browser:
        import webbrowser

        try:
            opened = webbrowser.open(
                out.resolve().as_uri()
            )  # resolve() so a relative --kb-dir still yields a valid file URI
        except Exception:
            opened = False
        if not opened:
            click.echo(
                "(couldn't launch a browser — open the file above manually, or use --no-open)"
            )


def _partial_status_label(meta: dict) -> str:
    """Registry-state label for ``openkb list`` (#224).

    Empty for complete entries (the common case stays quiet); ``partial
    (N missing)`` for the registered ``partial`` state, where N is the number
    of concept/entity updates the document still owes (bare ``partial`` when
    the plan never parsed and the slugs are unknown).
    """
    if meta.get("status") != "partial":
        return ""
    missing = len(meta.get("missing_concepts") or []) + len(meta.get("missing_entities") or [])
    return f"partial ({missing} missing)" if missing else "partial"


def print_list(kb_dir: Path) -> None:
    """Print all documents in the knowledge base. Usable from CLI and chat REPL."""
    openkb_dir = kb_dir / ".openkb"
    hashes_file = openkb_dir / "hashes.json"
    if not hashes_file.exists():
        click.echo("No documents indexed yet.")
        return

    hashes = json.loads(hashes_file.read_text(encoding="utf-8"))
    if not hashes:
        click.echo("No documents indexed yet.")
        return

    # Display documents table with count in header. The Status column shows
    # the registered ``partial`` state (#224) and is blank for complete docs.
    doc_count = len(hashes)
    click.echo(f"Documents ({doc_count}):")
    click.echo(f"  {'Name':<40} {'Type':<12} {'Pages':<8} {'Status':<20}")
    click.echo(f"  {'-' * 40} {'-' * 12} {'-' * 8} {'-' * 20}")
    for file_hash, meta in hashes.items():
        name = meta.get("name", "unknown")
        raw_type = meta.get("type", "unknown")
        display = _display_type(raw_type)
        pages = meta.get("pages", "")
        pages_str = str(pages) if pages else ""
        status_str = _partial_status_label(meta)
        click.echo(f"  {name:<40} {display:<12} {pages_str:<8} {status_str:<20}")
        for other in meta.get("names", []):
            click.echo(f"    = {other['name']}")

    # Display summaries
    summaries_dir = kb_dir / "wiki" / "summaries"
    if summaries_dir.exists():
        summaries = sorted(p.stem for p in summaries_dir.glob("*.md"))
        if summaries:
            click.echo(f"\nSummaries ({len(summaries)}):")
            for s in summaries:
                click.echo(f"  - {s}")

    # Display concepts
    concepts_dir = kb_dir / "wiki" / "concepts"
    if concepts_dir.exists():
        concepts = sorted(p.stem for p in concepts_dir.glob("*.md"))
        if concepts:
            click.echo(f"\nConcepts ({len(concepts)}):")
            for c in concepts:
                click.echo(f"  - {c}")

    # Display entities
    entities_dir = kb_dir / "wiki" / "entities"
    if entities_dir.exists():
        entities = sorted(p.stem for p in entities_dir.glob("*.md"))
        if entities:
            click.echo(f"\nEntities ({len(entities)}):")
            for e in entities:
                click.echo(f"  - {e}")

    # Display reports
    reports_dir = kb_dir / "wiki" / "reports"
    if reports_dir.exists():
        reports = sorted(p.name for p in reports_dir.glob("*.md"))
        if reports:
            click.echo(f"\nReports ({len(reports)}):")
            for r in reports:
                click.echo(f"  - {r}")


@cli.command(name="list")
@click.pass_context
@_with_kb_lock(exclusive=False)
def list_cmd(ctx):
    """List all documents in the knowledge base."""
    kb_dir = _find_kb_dir(ctx.obj.get("kb_dir_override"))
    if kb_dir is None:
        click.echo("No knowledge base found. Run `openkb init` first.")
        ctx.exit(1)
    print_list(kb_dir)


def print_status(kb_dir: Path) -> None:
    """Print knowledge base status. Usable from CLI and chat REPL."""
    wiki_dir = kb_dir / "wiki"
    subdirs = ["sources", "summaries", "concepts", "entities", "reports"]

    # Print the active KB path as the first line. Agents and scripts
    # parse this to locate the wiki without assuming cwd == KB root.
    click.echo(f"Knowledge base: {kb_dir}")
    click.echo("")
    click.echo("Knowledge Base Status:")
    click.echo(f"  {'Directory':<20} {'Files':<10}")
    click.echo(f"  {'-' * 20} {'-' * 10}")

    for subdir in subdirs:
        path = wiki_dir / subdir
        if path.exists():
            count = len(list(path.glob("*.md")))
        else:
            count = 0
        if subdir == "sources":  # the source of a long document is JSON
            count += len(list(path.glob("*.json")))
        click.echo(f"  {subdir:<20} {count:<10}")

    # Raw files
    raw_dir = kb_dir / "raw"
    if raw_dir.exists():
        raw_count = len([f for f in raw_dir.iterdir() if f.is_file()])
        click.echo(f"  {'raw':<20} {raw_count:<10}")

    # Hash registry summary
    openkb_dir = kb_dir / ".openkb"
    hashes_file = openkb_dir / "hashes.json"
    if hashes_file.exists():
        hashes = json.loads(hashes_file.read_text(encoding="utf-8"))
        click.echo(f"\n  Total indexed: {len(hashes)} document(s)")

    # Last compile time: newest compiled page across summaries/, concepts/,
    # and entities/ (an entity-only compile must still bump the shown time).
    compiled_pages = [
        p
        for sub in PAGE_CONTENT_DIRS
        for p in (wiki_dir / sub).glob("*.md")
        if (wiki_dir / sub).exists()
    ]
    if compiled_pages:
        newest_page = max(compiled_pages, key=lambda p: p.stat().st_mtime)
        import datetime

        mtime = datetime.datetime.fromtimestamp(newest_page.stat().st_mtime)
        click.echo(f"  Last compile:  {mtime.strftime('%Y-%m-%d %H:%M:%S')}")

    # Last lint time: newest file in wiki/reports/
    reports_dir = wiki_dir / "reports"
    if reports_dir.exists():
        reports = list(reports_dir.glob("*.md"))
        if reports:
            newest_report = max(reports, key=lambda p: p.stat().st_mtime)
            import datetime

            mtime = datetime.datetime.fromtimestamp(newest_report.stat().st_mtime)
            click.echo(f"  Last lint:     {mtime.strftime('%Y-%m-%d %H:%M:%S')}")


@cli.command()
@click.pass_context
@_with_kb_lock(exclusive=False)
def status(ctx):
    """Show the current status of the knowledge base.

    Output starts with a ``Knowledge base: <path>`` line so agents and
    scripts can locate the wiki without assuming cwd == KB root.
    """
    kb_dir = _find_kb_dir(ctx.obj.get("kb_dir_override"))
    if kb_dir is None:
        click.echo("No knowledge base found. Run `openkb init` first.")
        ctx.exit(1)
    print_status(kb_dir)


# ---------------------------------------------------------------------------
# feedback
# ---------------------------------------------------------------------------

# The tracker of OpenKB CE (#671). The origin, VectifyAI/OpenKB, gets no reports from here.
_FEEDBACK_REPO = "mike-011/OpenKB"
_FEEDBACK_TYPES = ("bug", "feature", "question", "other")


def _openkb_version() -> str:
    """Return the installed openkb package version + build stamp (#81).

    Delegates to ``openkb.version.version_string`` so the chat REPL, feedback
    issue body, and any future caller all surface the same line
    (``v0.5.0rc1 · 20261123-1745-000``; ``dev`` build fallback). Mirrors
    ``openkb.agent.chat._openkb_version``.
    """
    from openkb.version import version_string

    return version_string()


def _collect_feedback_diagnostics(ctx) -> dict[str, str]:
    """Auto-collect non-sensitive environment info to attach to a feedback
    issue. Kept deliberately small — no paths, no API keys, no usernames.
    """
    import platform

    kb_dir = _find_kb_dir(ctx.obj.get("kb_dir_override") if ctx.obj else None)
    return {
        "openkb": _openkb_version(),
        "python": platform.python_version(),
        "platform": f"{platform.system()} {platform.release()}",
        "kb_initialised": "yes" if kb_dir else "no",
    }


def _build_feedback_url(
    message: str,
    feedback_type: str,
    diagnostics: dict[str, str],
) -> str:
    """Build a GitHub issue URL with title and body prefilled.

    No ``labels``: GitHub answers 404 to a link that sets them when the person
    may not label issues, and reports come from outsiders.
    """
    from urllib.parse import urlencode

    first_line = message.splitlines()[0] if message else ""
    truncated = first_line[:60] + ("…" if len(first_line) > 60 else "")
    title_prefix = f"[{feedback_type}] " if feedback_type != "other" else ""
    title = f"{title_prefix}{truncated}" if truncated else f"{title_prefix}Feedback from CLI"

    if diagnostics:
        diag_block = "\n".join(f"- **{k}**: {v}" for k, v in diagnostics.items())
        body = (
            f"{message}\n\n"
            "---\n\n"
            "<details>\n"
            "<summary>Diagnostics (auto-collected by <code>openkb feedback</code>)</summary>\n\n"
            f"{diag_block}\n"
            "</details>\n"
        )
    else:
        body = message

    # Blank issues are off in the tracker, so the link names the issue template.
    params = {"template": "task.md", "title": title, "body": body}
    return f"https://github.com/{_FEEDBACK_REPO}/issues/new?{urlencode(params)}"


@cli.command()
@click.argument("message", required=False)
@click.option(
    "--type",
    "feedback_type",
    type=click.Choice(_FEEDBACK_TYPES),
    default=None,
    help="Feedback type, written in front of the issue title.",
)
@click.pass_context
def feedback(ctx, message, feedback_type):
    """Report to OpenKB CE by opening a prefilled GitHub issue.

    Examples:

      \b
      openkb feedback                              # interactive
      openkb feedback "openkb add hangs on .docx"  # one-line bug report
      openkb feedback --type feature "..."         # title starts with [feature]

    The command does not send anything to the OpenKB CE maintainers directly —
    it opens GitHub in your browser with title and body prefilled.
    You log in with your own GitHub account and submit the issue.

    OpenKB CE started from VectifyAI/OpenKB. Thank you to its authors!
    """
    if not message:
        click.echo(
            "What's your feedback? End with an empty line + Ctrl-D "
            "(Unix) or Ctrl-Z+Enter (Windows). Ctrl-C cancels."
        )
        message = sys.stdin.read().strip()

    if not message:
        click.echo("No feedback provided. Aborted.")
        ctx.exit(1)
        return

    if feedback_type is None:
        # Skip the prompt in non-TTY contexts (CI / piped stdin) so
        # ``echo "msg" | openkb feedback`` doesn't hang on the second
        # prompt after consuming all piped input for the message body.
        # Mirrors the ``_stdin_is_tty()`` gate added in PR #48.
        if _stdin_is_tty():
            feedback_type = click.prompt(
                "Type",
                default="other",
                type=click.Choice(_FEEDBACK_TYPES),
                show_default=True,
                show_choices=True,
            )
        else:
            feedback_type = "other"

    diagnostics = _collect_feedback_diagnostics(ctx)
    url = _build_feedback_url(message, feedback_type, diagnostics)

    click.echo("Copy this URL into a browser if the auto-open below fails:")
    click.echo(f"  {url}")

    import webbrowser

    try:
        opened = webbrowser.open(url)
    except Exception as exc:
        # webbrowser.open rarely raises but be defensive — the printed URL
        # above is the fallback path.
        click.echo(f"  (browser auto-open failed: {exc})", err=True)
        return

    # ``webbrowser.open`` returns False on headless boxes (no GUI, no
    # ``BROWSER`` env) without raising. Without this check we'd silently
    # print "Opened" and the user would think the issue was filed.
    if opened:
        click.echo("Opened GitHub in your browser.")
    else:
        click.echo(
            "  (no browser available — copy the URL above to file the issue)",
            err=True,
        )


# ---------------------------------------------------------------------------
# `openkb skill ...` — skill factory (v0.1)
# ---------------------------------------------------------------------------


@cli.group()
def skill():
    """Compile knowledge into a redistributable Anthropic Skill."""


@skill.command("new")
@click.argument("name")
@click.argument("intent")
@click.option(
    "-y",
    "--yes",
    "yes_flag",
    is_flag=True,
    default=False,
    help="Overwrite existing output/skills/<name>/ without prompting.",
)
@click.pass_context
def skill_new(ctx, name, intent, yes_flag):
    """Compile a new skill from this KB's wiki.

    NAME is a kebab-case slug used for the output directory and skill name.
    INTENT is a natural-language description of what this skill should do.

    Example:

      openkb skill new karpathy-thinking "Reason about transformers like Karpathy"
    """
    kb_dir = _find_kb_dir(ctx.obj.get("kb_dir_override"))
    if kb_dir is None:
        click.echo("No knowledge base found. Run `openkb init` first.", err=True)
        ctx.exit(1)

    err = _preflight_skill_new(kb_dir, name)
    if err:
        click.echo(f"[ERROR] {err}", err=True)
        ctx.exit(1)

    # Verify LLM key + load config BEFORE touching existing output. Any
    # failure here (missing API key, malformed config) must leave the old
    # skill directory intact — we can't replace it if we can't proceed.
    try:
        _setup_llm_key(kb_dir)
    except RuntimeError as exc:
        click.echo(f"[ERROR] {exc}", err=True)
        ctx.exit(1)
    config = resolve_effective_config(kb_dir)[0]
    model = rewrite_ollama_model(config.get("model", DEFAULT_CONFIG["model"]))

    # Overwrite handling (CLI-specific): only the question is asked here. The
    # generator replaces the old skill when the run succeeded, and saves it in
    # <kb>/output/skills/<name>-workspace/iteration-N/, so the user can roll
    # back via `openkb skill rollback`. See ``openkb/skill/workspace.py``.
    from openkb.skill import skill_dir

    if skill_dir(kb_dir, name).exists() and not yes_flag:
        if sys.stdin.isatty():
            if not click.confirm(
                f"output/skills/{name}/ already exists. Overwrite?",
                default=False,
            ):
                click.echo("Aborted.")
                ctx.exit(1)
            yes_flag = True
        else:
            click.echo(
                f"[ERROR] output/skills/{name}/ exists. Pass -y to overwrite "
                f"in non-interactive contexts.",
                err=True,
            )
            ctx.exit(1)

    # Run the generator. Generator.run handles compile -> validate ->
    # marketplace publish, so both CLI and chat get the same quality gate.
    from openkb.skill.generator import Generator

    click.echo(f"Compiling skill '{name}'...")
    gen = Generator(
        target_type="skill",
        name=name,
        intent=intent,
        kb_dir=kb_dir,
        model=model,
        overwrite=yes_flag,
    )
    try:
        asyncio.run(gen.run())
    except RuntimeError as exc:
        click.echo(f"[ERROR] {shown_error(exc)}", err=True)
        ctx.exit(1)

    # Surface validation issues. Don't block — files are on disk and
    # the user can fix or rollback.
    result = gen.validation
    if result is not None and (result.errors or result.warnings):
        click.echo("\n[WARN] Validation found issues:")
        for err in result.errors:
            click.echo(f"  ERROR:   {err}")
        for warn in result.warnings:
            click.echo(f"  WARN:    {warn}")
        click.echo(
            f"\nRun `openkb skill validate {name}` to re-check, or "
            f"`openkb skill rollback {name}` to revert."
        )

    click.echo(f"\nSaved: output/skills/{name}/")
    if gen.previous_version is not None:
        rel = gen.previous_version.relative_to(kb_dir)
        click.echo(f"Previous version: {rel}/  (run `openkb skill rollback {name}` to restore)")
    click.echo("Manifest: .claude-plugin/marketplace.json updated")
    click.echo("\nInstall locally:")
    click.echo(f"  cp -r output/skills/{name} ~/.claude/skills/")
    click.echo("\nShare (push KB to GitHub, then):")
    click.echo("  npx skills@latest add <owner>/<repo>")


@skill.command("history")
@click.argument("name")
@click.pass_context
def skill_history(ctx, name):
    """List previous iterations of a skill."""
    import datetime as _dt

    from openkb.skill.workspace import list_iterations

    kb_dir = _find_kb_dir(ctx.obj.get("kb_dir_override"))
    if kb_dir is None:
        click.echo("No knowledge base found. Run `openkb init` first.", err=True)
        ctx.exit(1)

    err = _validate_skill_name(name)
    if err:
        click.echo(f"[ERROR] {err}", err=True)
        ctx.exit(1)

    from openkb.skill import skill_dir

    current = skill_dir(kb_dir, name)
    iters = list_iterations(kb_dir, name)
    if not iters and not current.is_dir():
        click.echo(f"[ERROR] Skill '{name}' not found.", err=True)
        ctx.exit(1)
    if not iters:
        click.echo(f"No previous iterations for '{name}'.")
        return

    click.echo(f"Iterations of '{name}' ({len(iters)} total):\n")
    click.echo("  N  Path                                                  Created")
    click.echo("  -  --------------------------------------------------    -------")
    for path in iters:
        n = int(path.name.split("-", 1)[1])
        rel = path.relative_to(kb_dir)
        try:
            mtime = _dt.datetime.fromtimestamp(path.stat().st_mtime)
            stamp = mtime.strftime("%Y-%m-%d %H:%M")
        except OSError:
            stamp = "-"
        click.echo(f"  {n}  {rel}  {stamp}")

    if current.is_dir():
        rel_curr = current.relative_to(kb_dir)
        click.echo(f"\n  Current: {rel_curr}/")

    latest_n = int(iters[-1].name.split("-", 1)[1])
    click.echo("\nRestore an iteration:")
    click.echo(f"  openkb skill rollback {name}          # restore latest (iteration-{latest_n})")
    click.echo(f"  openkb skill rollback {name} --to 1   # restore iteration-1")


@skill.command("rollback")
@click.argument("name")
@click.option(
    "--to",
    "to_n",
    default=None,
    type=int,
    help="Iteration number to restore. Defaults to latest.",
)
@click.option(
    "-y",
    "--yes",
    "yes_flag",
    is_flag=True,
    default=False,
    help="Skip confirmation.",
)
@click.pass_context
def skill_rollback(ctx, name, to_n, yes_flag):
    """Restore a previous iteration as the current skill."""
    from openkb.skill.marketplace import regenerate_marketplace
    from openkb.skill.workspace import (
        OutputConflictError,
        list_iterations,
        restore_iteration,
    )

    kb_dir = _find_kb_dir(ctx.obj.get("kb_dir_override"))
    if kb_dir is None:
        click.echo("No knowledge base found. Run `openkb init` first.", err=True)
        ctx.exit(1)

    err = _validate_skill_name(name)
    if err:
        click.echo(f"[ERROR] {err}", err=True)
        ctx.exit(1)

    iters = list_iterations(kb_dir, name)
    if not iters:
        click.echo(
            f"[ERROR] No iterations exist for '{name}'. Nothing to roll back.",
            err=True,
        )
        ctx.exit(1)

    target_n = to_n if to_n is not None else int(iters[-1].name.split("-", 1)[1])
    target_label = f"iteration-{target_n}"
    if not any(p.name == target_label for p in iters):
        click.echo(
            f"[ERROR] Iteration {target_n} not found for '{name}'. "
            f"Run `openkb skill history {name}` to see available iterations.",
            err=True,
        )
        ctx.exit(1)

    from openkb.skill import skill_dir

    current = skill_dir(kb_dir, name)
    if current.exists():
        prompt = f"This will overwrite output/skills/{name}/ with {target_label}. Continue?"
        if yes_flag:
            pass
        elif sys.stdin.isatty():
            if not click.confirm(prompt, default=False):
                click.echo("Aborted.")
                ctx.exit(1)
        else:
            click.echo(
                f"[ERROR] output/skills/{name}/ exists. Pass -y to overwrite "
                f"in non-interactive contexts.",
                err=True,
            )
            ctx.exit(1)

    try:
        restore_iteration(kb_dir, name, n=to_n)
    except (FileNotFoundError, OutputConflictError) as exc:
        click.echo(f"[ERROR] {exc}", err=True)
        ctx.exit(1)

    regenerate_marketplace(kb_dir)
    click.echo(f"Restored output/skills/{name}/ from {target_label}.")
    click.echo("Manifest: .claude-plugin/marketplace.json updated")


@skill.command("validate")
@click.argument("name", required=False)
@click.option(
    "--strict",
    is_flag=True,
    default=False,
    help="Treat warnings as failures (exit non-zero).",
)
@click.pass_context
def skill_validate(ctx, name, strict):
    """Validate one skill (by name) or all compiled skills in this KB."""
    from openkb.skill import skill_dir, skills_root
    from openkb.skill.validator import validate_skill

    kb_dir = _find_kb_dir(ctx.obj.get("kb_dir_override"))
    if kb_dir is None:
        click.echo("No knowledge base found. Run `openkb init` first.", err=True)
        ctx.exit(1)

    root = skills_root(kb_dir)
    if not name and not root.is_dir():
        click.echo("No skills found. Compile one with `openkb skill new`.")
        return

    if name:
        try:
            target = skill_dir(kb_dir, name)
        except ValueError:
            target = None
        if target is None or not target.is_dir():
            click.echo(f"[ERROR] Skill '{name}' not found.", err=True)
            ctx.exit(1)
        targets = [target]
    else:
        targets = sorted(
            d for d in root.iterdir() if d.is_dir() and not d.name.endswith("-workspace")
        )

    any_failed = False
    for t in targets:
        result = validate_skill(t, strict=strict)
        passed = result.passed_strict if strict else result.passed
        prefix = "[OK]" if passed else "[FAIL]"
        click.echo(f"{prefix} {t.name}")
        for err in result.errors:
            click.echo(f"  ERROR:   {err}")
        for warn in result.warnings:
            click.echo(f"  WARN:    {warn}")
        if not passed:
            any_failed = True

    if any_failed:
        ctx.exit(1)


@skill.command("eval")
@click.argument("name")
@click.option(
    "--save",
    "save_flag",
    is_flag=True,
    default=False,
    help="Persist the generated eval set to .openkb/eval-sets/<name>.json",
)
@click.option(
    "--eval-set",
    "eval_set_path",
    default=None,
    type=click.Path(),
    help="Use a saved eval set instead of generating fresh prompts.",
)
@click.option(
    "--count",
    default=10,
    type=int,
    help="Number of should-trigger + should-not prompts (each).",
)
@click.pass_context
def skill_eval(ctx, name, save_flag, eval_set_path, count):
    """Measure how accurately a compiled skill's description fires.

    Generates trigger-eval prompts via LLM, then asks a grader LLM whether
    the description should activate the skill for each prompt. Prints pass
    rate + miss list.
    """
    from openkb.skill.evaluator import (
        run_eval,
        save_eval_set,
        load_eval_set,
        EvalPrompt,
    )

    from openkb.skill import skill_dir as _skill_dir

    kb_dir = _find_kb_dir(ctx.obj.get("kb_dir_override"))
    if kb_dir is None:
        click.echo("No knowledge base found. Run `openkb init` first.", err=True)
        ctx.exit(1)

    err = _validate_skill_name(name)
    if err:
        click.echo(f"[ERROR] {err}", err=True)
        ctx.exit(1)

    skill_dir = _skill_dir(kb_dir, name)
    if not skill_dir.is_dir():
        click.echo(f"[ERROR] Skill '{name}' not found.", err=True)
        ctx.exit(1)

    try:
        _setup_llm_key(kb_dir)
    except RuntimeError as exc:
        click.echo(f"[ERROR] {exc}", err=True)
        ctx.exit(1)
    config = resolve_effective_config(kb_dir)[0]
    model = rewrite_ollama_model(config.get("model", DEFAULT_CONFIG["model"]))

    eval_set: list[EvalPrompt] | None = None
    if eval_set_path:
        try:
            eval_set = load_eval_set(Path(eval_set_path))
        except RuntimeError as exc:
            click.echo(f"[ERROR] {exc}", err=True)
            ctx.exit(1)
        click.echo(f"Loaded eval set from {eval_set_path} ({len(eval_set)} prompts).")
    else:
        click.echo(f"Generating eval set for '{name}' (count={count} per side)...")

    try:
        result = asyncio.run(
            run_eval(
                skill_dir,
                model=model,
                eval_set=eval_set,
                count=count,
            )
        )
    except Exception as exc:  # any error of the model request, as in `query`
        logging.getLogger(__name__).debug("Skill eval failed", exc_info=True)
        click.echo(f"[ERROR] {shown_error(exc)}", err=True)
        ctx.exit(1)

    click.echo(f"\nEval set: {result.total} prompts")
    click.echo(
        f"Trigger accuracy: {result.passed}/{result.trigger_scored} "
        f"({result.pass_rate * 100:.0f}%)  "
        f"— does the description fire on the right questions?"
    )
    coverage_scored = (
        result.trigger_questions - len(result.coverage_ambiguous) - len(result.coverage_errors)
    )
    click.echo(
        f"Body coverage:    {result.coverage_passed}/{coverage_scored} "
        f"({result.coverage_rate * 100:.0f}%)  "
        f"— does SKILL.md actually support what the description promises?"
    )

    if result.misses:
        click.echo(f"\nTrigger misses ({len(result.misses)}):")
        for miss in result.misses:
            click.echo(f"  - {miss.label} {miss.prompt.question}")

    if result.coverage_misses:
        click.echo(f"\nCoverage gaps ({len(result.coverage_misses)}):")
        for gap in result.coverage_misses:
            tail = f" — {gap.reason}" if gap.reason else ""
            click.echo(f"  - {gap.prompt.question}{tail}")

    if result.trigger_ambiguous:
        click.echo(
            f"\n[WARN] The trigger grader gave no clear answer on "
            f"{len(result.trigger_ambiguous)} prompt(s) — excluded from "
            f"the trigger score. Try a more capable model:"
        )
        for prompt in result.trigger_ambiguous:
            click.echo(f"  - {prompt.question}")

    if result.coverage_ambiguous:
        click.echo(
            f"\n[WARN] Coverage grader returned unparseable output on "
            f"{len(result.coverage_ambiguous)} prompt(s) — excluded from "
            f"the body-coverage score. Try a more capable model:"
        )
        for amb in result.coverage_ambiguous:
            tail = f" — {amb.reason}" if amb.reason else ""
            click.echo(f"  - {amb.prompt.question}{tail}")

    if result.trigger_errors or result.coverage_errors:
        click.echo(
            f"\n[WARN] {len(result.trigger_errors)} trigger and "
            f"{len(result.coverage_errors)} coverage grader call(s) "
            f"failed and are excluded from the scores above:"
        )
        for err in result.trigger_errors:
            click.echo(f"  - trigger:  {err.prompt.question} — {err.reason}")
        for err in result.coverage_errors:
            click.echo(f"  - coverage: {err.prompt.question} — {err.reason}")

    if (
        not result.misses
        and not result.trigger_ambiguous
        and not result.coverage_misses
        and not result.coverage_ambiguous
        and not result.trigger_errors
        and not result.coverage_errors
    ):
        click.echo("\nAll prompts graded correctly with full body support.")

    if save_flag and eval_set is None:
        path = save_eval_set(kb_dir, name, result.prompts)
        click.echo(f"\nEval set persisted to {path}")

    if result.trigger_errors or result.coverage_errors:
        ctx.exit(1)


# ---------------------------------------------------------------------------
# `openkb deck ...` — deck factory (v0.2)
# ---------------------------------------------------------------------------


@cli.group()
def deck():
    """Generate a polished single-file HTML slide deck from the wiki."""


@deck.command("new")
@click.argument("name")
@click.argument("intent")
@click.option(
    "-y",
    "--yes",
    "yes_flag",
    is_flag=True,
    default=False,
    help="Overwrite existing output/decks/<name>/ without prompting.",
)
@click.option(
    "--critique",
    "critique_flag",
    is_flag=True,
    default=False,
    help="Opt-in second-pass review via a critic agent (slower, higher quality).",
)
@click.option(
    "--skill",
    "skill_name",
    metavar="SKILL_NAME",
    default=None,
    # NOTE: 'openkb-deck-neon' below must stay in sync with
    # DEFAULT_DECK_SKILL in openkb/deck/creator.py.
    help=(
        "Which deck skill to use. Defaults to 'openkb-deck-neon' "
        "(the built-in). Pass e.g. 'deck-guizang-editorial' to route to "
        "a third-party skill installed under ~/.openkb/skills/."
    ),
)
@click.pass_context
def deck_new(ctx, name, intent, yes_flag, critique_flag, skill_name):
    """Generate a new HTML deck from this KB's wiki.

    NAME is a kebab-case slug used for the output directory.
    INTENT is a natural-language description of what the deck is about.

    Example:

      openkb deck new transformers-pitch "Explain attention to engineers"
      openkb deck new transformers-pitch "Explain attention to engineers" --critique
      openkb deck new transformers-pitch "..." --skill deck-guizang-editorial
    """
    kb_dir = _find_kb_dir(ctx.obj.get("kb_dir_override"))
    if kb_dir is None:
        click.echo("No knowledge base found. Run `openkb init` first.", err=True)
        ctx.exit(1)

    # Reuse the shared safety gates: name validation + wiki content check.
    # Matches chat's `/deck new` so users see the same errors in both UIs.
    err = _preflight_skill_new(kb_dir, name)
    if err:
        # _preflight_skill_new returns messages like "Skill name must not be empty."
        # and "Wiki at ... is empty — add documents with `openkb add` first."
        err = err.replace("Skill name", "Deck name")
        # Only append the kebab-case hint when the failure is actually about
        # the slug, not the wiki-content gate.
        if "kebab" not in err.lower() and "Wiki" not in err and "wiki" not in err:
            err = err + " Use a kebab-case slug like 'my-deck'."
        click.echo(f"[ERROR] {err}", err=True)
        ctx.exit(1)

    # Verify LLM key + load config BEFORE touching existing output. Any
    # failure here (missing API key, malformed config) must leave the old
    # deck directory intact — we can't replace it if we can't proceed.
    try:
        _setup_llm_key(kb_dir)
    except RuntimeError as exc:
        click.echo(f"[ERROR] {exc}", err=True)
        ctx.exit(1)
    config = resolve_effective_config(kb_dir)[0]
    model = rewrite_ollama_model(config.get("model", DEFAULT_CONFIG["model"]))

    # Overwrite handling: only the question. The generator replaces the old
    # deck when the run succeeded, and saves it in the workspace.
    from openkb.deck import deck_dir as _deck_dir

    if _deck_dir(kb_dir, name).exists() and not yes_flag:
        if sys.stdin.isatty():
            if not click.confirm(
                f"output/decks/{name}/ already exists. Overwrite?",
                default=False,
            ):
                click.echo("Aborted.")
                ctx.exit(1)
            yes_flag = True
        else:
            click.echo(
                f"[ERROR] output/decks/{name}/ exists. Pass -y to overwrite "
                f"in non-interactive contexts.",
                err=True,
            )
            ctx.exit(1)

    # Run the generator.
    from openkb.skill.generator import Generator
    from openkb.deck.creator import DEFAULT_DECK_SKILL

    skill_label = skill_name if skill_name else f"{DEFAULT_DECK_SKILL} (default)"
    click.echo(f"Generating deck '{name}' via skill {skill_label}...")
    gen = Generator(
        target_type="deck",
        name=name,
        intent=intent,
        kb_dir=kb_dir,
        model=model,
        critique=critique_flag,
        skill_name=skill_name,
        overwrite=yes_flag,
    )
    try:
        asyncio.run(gen.run())
    except RuntimeError as exc:
        click.echo(f"[ERROR] {shown_error(exc)}", err=True)
        ctx.exit(1)

    # Surface validation result.
    if gen.validation:
        for w in gen.validation.warnings:
            click.echo(f"[WARN] {w}", err=True)
        for e in gen.validation.errors:
            click.echo(f"[ERROR] {e}", err=True)
        if gen.validation.errors:
            click.echo(
                f"Deck written to {gen.output_dir / 'index.html'} but failed validation. "
                f"Inspect and re-run.",
                err=True,
            )
            ctx.exit(1)

    click.echo(f"Deck written to {gen.output_dir / 'index.html'}")
    if gen.previous_version is not None:
        click.echo(f"Previous version: {gen.previous_version}")


# ---------------------------------------------------------------------------
# REST API helpers (structured init/list/status/lint + add wrapper)
#
# These return plain dicts (or AddFileResult) so openkb.api can serialize them
# directly as JSON. They deliberately reuse the locked CLI code paths so the
# API and CLI never diverge in behavior.
# ---------------------------------------------------------------------------


def _newest_mtime_iso(paths: list[Path]) -> str | None:
    """Newest mtime among paths as an ISO-8601 string, or None when empty."""
    if not paths:
        return None
    import datetime

    newest = max(paths, key=lambda p: p.stat().st_mtime)
    local_tz = datetime.datetime.now().astimezone().tzinfo
    return datetime.datetime.fromtimestamp(
        newest.stat().st_mtime,
        tz=local_tz,
    ).isoformat()


def initialize_kb(
    kb_dir: Path,
    *,
    model: str | None = None,
    api_key: str | None = None,
    openai_api_base: str | None = None,
) -> dict[str, Any]:
    """Initialize a knowledge base at an explicit directory (REST ``/init``).

    Non-interactive counterpart to the ``init`` Click command: creates the
    raw/wiki/.openkb layout, seed files, config, and empty hash registry, then
    optionally writes LLM credentials to a KB-local ``.env``. Raises
    ``FileExistsError`` if the KB is already initialized, and ``ValueError`` for a
    credential that ``.env`` cannot hold; nothing is created then.
    """
    kb_dir = kb_dir.expanduser().resolve()
    openkb_dir = kb_dir / ".openkb"
    refusal = _init_refusal(kb_dir)
    if refusal:
        raise InitRefusedError(refusal, kb_dir)

    for key, value in (("LLM_API_KEY", api_key), ("OPENAI_API_BASE", openai_api_base)):
        check_env_value(key, value or "")

    kb_dir.mkdir(parents=True, exist_ok=True)
    kept = _create_wiki(kb_dir)

    openkb_dir.mkdir(exist_ok=True)
    # Seed config.yaml: an explicit model wins; otherwise inherit the
    # operator's project-root config.yaml (model/language/optional blocks)
    # so a KB created via the REST UI matches the deployed setup. Nothing else
    # is written: the global and built-in defaults then stay in effect (#572).
    template_config = Path.cwd() / "config.yaml"
    if model is not None:
        save_config(openkb_dir / "config.yaml", {"model": model})
    elif template_config.exists():
        shutil.copy2(template_config, openkb_dir / "config.yaml")
    else:
        save_config(openkb_dir / "config.yaml", {})
    atomic_write_json(openkb_dir / "hashes.json", {})

    # The KB-local .env gets only what this request passed. Nothing is copied
    # from the server's .env: it holds unrelated secrets, and a copy would win
    # over a key changed on the server later. The server reads its own .env.
    env_path = kb_dir / ".env"
    can_write_env = not env_path.exists()
    env_pairs: dict[str, str] = {}
    if can_write_env:
        env_pairs["LITELLM_LOCAL_MODEL_COST_MAP"] = "true"
        if api_key:
            env_pairs["LLM_API_KEY"] = api_key
        if openai_api_base:
            env_pairs["OPENAI_API_BASE"] = openai_api_base
        merge_env_file(env_path, env_pairs)

    # Keep .env out of git: API keys and refresh tokens land there
    _gitignore_env(kb_dir)

    register_kb(kb_dir, keep_default=True)
    return {
        "kb_dir": str(kb_dir),
        "created": True,
        "env_written": {
            "api_key": "LLM_API_KEY" in env_pairs,
            "openai_api_base": "OPENAI_API_BASE" in env_pairs,
        },
        "kept": kept,
        "message": "Knowledge base initialized.",
    }


def get_kb_list(kb_dir: Path) -> dict[str, Any]:
    """Return a structured inventory of the knowledge base (REST ``/list``)."""
    openkb_dir = kb_dir / ".openkb"
    hashes_file = openkb_dir / "hashes.json"
    hashes = json.loads(hashes_file.read_text(encoding="utf-8")) if hashes_file.exists() else {}

    documents = []
    for file_hash, meta in hashes.items():
        raw_type = meta.get("type", "unknown")
        pages = meta.get("pages")
        documents.append(
            {
                "hash": file_hash,
                "name": meta.get("name", "unknown"),
                "names": [r.get("name", "unknown") for r in doc_names.all_names(meta)],
                "type": raw_type,
                "display_type": _display_type(raw_type),
                "pages": pages if pages not in ("", 0) else None,
                # Registered compile state (#224): "complete" (no marker) or
                # "partial" with the slugs the doc still owes.
                "status": meta.get("status") or "complete",
                "missing_concepts": list(meta.get("missing_concepts") or []),
                "missing_entities": list(meta.get("missing_entities") or []),
            }
        )

    summaries_dir = kb_dir / "wiki" / "summaries"
    concepts_dir = kb_dir / "wiki" / "concepts"
    entities_dir = kb_dir / "wiki" / "entities"
    reports_dir = kb_dir / "wiki" / "reports"
    return {
        "documents": documents,
        "document_count": len(documents),
        "summaries": sorted(p.stem for p in summaries_dir.glob("*.md"))
        if summaries_dir.exists()
        else [],
        "concepts": sorted(p.stem for p in concepts_dir.glob("*.md"))
        if concepts_dir.exists()
        else [],
        "entities": sorted(p.stem for p in entities_dir.glob("*.md"))
        if entities_dir.exists()
        else [],
        "reports": sorted(p.name for p in reports_dir.glob("*.md")) if reports_dir.exists() else [],
    }


def get_kb_status(kb_dir: Path) -> dict[str, Any]:
    """Return structured status for the knowledge base (REST ``/status``)."""
    wiki_dir = kb_dir / "wiki"
    subdirs = ["sources", "summaries", "concepts", "entities", "reports"]
    directories = {}
    for subdir in subdirs:
        path = wiki_dir / subdir
        directories[subdir] = len(list(path.glob("*.md"))) if path.exists() else 0
    # The source of a long document is JSON, one file per document.
    directories["sources"] += len(list((wiki_dir / "sources").glob("*.json")))

    raw_dir = kb_dir / "raw"
    raw_count = len([f for f in raw_dir.iterdir() if f.is_file()]) if raw_dir.exists() else 0

    hashes_file = kb_dir / ".openkb" / "hashes.json"
    hashes = json.loads(hashes_file.read_text(encoding="utf-8")) if hashes_file.exists() else {}

    compiled = [p for sub in PAGE_CONTENT_DIRS for p in (wiki_dir / sub).glob("*.md")]
    reports = list((wiki_dir / "reports").glob("*.md")) if (wiki_dir / "reports").exists() else []
    return {
        "directories": directories,
        "raw_count": raw_count,
        "total_indexed": len(hashes),
        "last_compile": _newest_mtime_iso(compiled),
        "last_lint": _newest_mtime_iso(reports),
    }


def _fix_summary(files_changed: int | None, fixed: int | None) -> str:
    """One-line summary of a ``lint --fix`` pass (mirrors the CLI wording)."""
    if files_changed:
        return f"Fixed {fixed} wikilink(s) across {files_changed} file(s)."
    return "Nothing to fix — all wikilinks resolve."


async def run_lint_report(
    kb_dir: Path, *, fix: bool = False, echo: bool = False, bundle=None
) -> dict[str, Any]:
    """Run lint and return structured report metadata (REST ``/lint``).

    Mirrors ``run_lint`` (structural + knowledge lint, writes a combined
    report) but returns a JSON-serializable dict instead of printing and
    returning only a path. Skips with a structured payload when there is
    nothing to lint.

    When ``fix`` is True, ``repair_links`` runs first under the KB ingest
    lock (mirroring ``openkb lint --fix``), so the report reflects the
    post-fix state and the fix counts are returned as
    ``lint_files_changed`` / ``lint_ghosts_removed``.
    """
    from openkb.lint import repair_links, run_structural_lint
    from openkb.agent.linter import run_knowledge_lint
    from openkb.agent.query import build_run_config_from_bundle

    # Optional fix pass runs first (matching `openkb lint --fix`), before any
    # skip/report logic, so the report and message reflect the post-fix state.
    lint_files_changed: int | None = None
    lint_ghosts_removed: int | None = None
    links_fixed: int | None = None
    if fix:

        def fix_links() -> tuple[int, int, int]:
            with kb_ingest_lock(kb_dir / ".openkb"):
                return repair_links(kb_dir / "wiki")

        # In a thread: the wait for the lock must not stop the API server (#570).
        files_changed, removed, rewritten = await asyncio.to_thread(fix_links)
        lint_files_changed = files_changed
        lint_ghosts_removed = removed
        links_fixed = removed + rewritten

    openkb_dir = kb_dir / ".openkb"
    hashes_file = openkb_dir / "hashes.json"
    hashes = json.loads(hashes_file.read_text(encoding="utf-8")) if hashes_file.exists() else {}

    if not hashes:
        message = "Nothing to lint - no documents indexed yet. Run `openkb add` first."
        if fix:
            message = f"{_fix_summary(lint_files_changed, links_fixed)} {message}"
        if echo:
            click.echo(message)
        return {
            "skipped": True,
            "reason": "no_documents_indexed",
            "message": message,
            "structural_report": None,
            "knowledge_report": None,
            "report_path": None,
            "lint_files_changed": lint_files_changed,
            "lint_ghosts_removed": lint_ghosts_removed,
        }

    config = resolve_effective_config(kb_dir)[0]
    if bundle is None:
        _setup_llm_key(kb_dir)
    model: str = rewrite_ollama_model(config.get("model", DEFAULT_CONFIG["model"]))
    run_config = build_run_config_from_bundle(model, bundle)

    if echo:
        click.echo("Running structural lint...")
    structural_report = await asyncio.to_thread(run_structural_lint, kb_dir)
    if echo:
        click.echo(structural_report)
        click.echo("Running knowledge lint...")

    try:
        knowledge_report = await run_knowledge_lint(
            kb_dir, model, bundle=bundle, run_config=run_config
        )
    except Exception as exc:
        knowledge_report = error_text("Knowledge lint", exc)
    if echo:
        click.echo(knowledge_report)

    reports_dir = kb_dir / "wiki" / "reports"
    reports_dir.mkdir(parents=True, exist_ok=True)
    import datetime

    timestamp = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
    report_path = reports_dir / f"lint_{timestamp}.md"
    counter = 1
    while report_path.exists():
        report_path = reports_dir / f"lint_{timestamp}_{counter}.md"
        counter += 1
    report_content = (
        f"# Lint Report — {timestamp}\n\n"
        f"## Structural\n\n{structural_report}\n\n"
        f"## Semantic\n\n{knowledge_report}\n"
    )
    report_path.write_text(report_content, encoding="utf-8")
    append_log(kb_dir / "wiki", "lint", f"report → {report_path.name}")
    if echo:
        click.echo(f"\nReport written to {report_path}")

    message = "Lint report written."
    if fix:
        message = f"{_fix_summary(lint_files_changed, links_fixed)} {message}"
    return {
        "skipped": False,
        "reason": None,
        "message": message,
        "structural_report": structural_report,
        "knowledge_report": knowledge_report,
        "report_path": report_path.relative_to(kb_dir).as_posix(),
        "lint_files_changed": lint_files_changed,
        "lint_ghosts_removed": lint_ghosts_removed,
    }


def _register_commands() -> None:
    """Attach the commands of other modules, which import from this one."""
    from openkb.mcp_server import mcp_command
    from openkb.source_cmd import source as source_command

    cli.add_command(source_command)
    cli.add_command(mcp_command)


_register_commands()
