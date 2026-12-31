"""Sync saved bindings into the knowledge base through ``add_single_file``.

One sync per binding: list the remote, compile what changed, propagate
deletions. ``docs/connectors-sync.md`` documents the full semantics.
"""

from __future__ import annotations

import hashlib
import logging
import tempfile
import time
from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timezone
from functools import partial
from importlib import import_module
from pathlib import Path
from types import EllipsisType

from openkb.add_failure import (
    REASONS,
    add_warning,
    error_text,
    failure_code,
    failure_message,
    forget_failure,
    reason_details,
    refused_server,
    skip_code,
    skip_message,
    stop_text,
)
from openkb.config import LlmCredentialBundle
from openkb.connectors.backend import ObjectBackend, ProviderError, RemoteObject, TransientError
from openkb.connectors.credentials import resolved_secrets, s3_credentials
from openkb.connectors.model import S3Binding, colliding_binding, collision_message
from openkb.connectors.s3 import S3Backend
from openkb.connectors.state import (
    KbBusyError,
    SecretInStateError,
    describes,
    fresh_entry,
    is_stale,
    note_started,
    read_state,
    update_state,
)
from openkb.connectors.store import Binding, load_bindings, unusable_bindings
from openkb.doc_names import all_names, move_name, release_exchanged, restore_released
from openkb.locks import kb_ingest_lock
from openkb.state import HashRegistry

RETRY_ATTEMPTS = 3
MAX_WAIT_SECONDS = 60
MAX_WAIT_PER_SOURCE = 300
_MAX_NAME_BYTES = 200  # the copy in raw/ gets a suffix
logger = logging.getLogger(__name__)
# Provider → module and class. Loaded on use, so one provider never pulls in the other.
_SIGN_IN_BACKENDS = {
    "gdrive": ("openkb.connectors.gdrive", "GDriveBackend"),
    "onedrive": ("openkb.connectors.onedrive", "OneDriveBackend"),
}

AddFn = Callable[..., str]
RemoveFn = Callable[..., str]
SignInFn = Callable[[], object]


@dataclass
class NotProcessed:
    """One object that is empty, has no text (#680) or is too long (#708)."""

    name: str
    reason_code: str
    message: str
    reason_details: dict[str, int] | None = None


@dataclass
class FileWarning:
    """One object that was added, but whose result should be checked (#964)."""

    name: str
    warning_code: str
    message: str
    warning_details: dict[str, str] | None = None


@dataclass
class BindingReport:
    name: str
    provider: str
    ok: bool
    added: int = 0
    skipped: int = 0
    updated: int = 0
    failed: int = 0
    removed: int = 0
    error: str | None = None
    stale: bool = False
    warnings: list[FileWarning] = field(default_factory=list)
    not_processed: list[NotProcessed] = field(default_factory=list)
    # Ids of cloud documents that are no longer used but could not be deleted.
    cloud_failed: list[str] = field(default_factory=list)


@dataclass
class SyncOutcome:
    reports: list[BindingReport] = field(default_factory=list)

    @property
    def exit_code(self) -> int:
        for report in self.reports:
            if not report.ok or report.failed:
                return 1
        return 0


def recover_auth(*, non_interactive: bool, sign_in: SignInFn | None) -> object:
    """Run loopback sign-in, or fail the provider when that is not allowed.

    S3 does not call this. Drive does, when a refresh token is missing or
    rejected. ``--non-interactive`` never invokes ``sign_in``.
    """
    if non_interactive or sign_in is None:
        raise ProviderError(
            "Sign-in is required. Re-run without --non-interactive to open a browser."
        )
    return sign_in()


def _extensions() -> set[str]:
    from openkb.cli import SUPPORTED_EXTENSIONS

    return SUPPORTED_EXTENSIONS


def _add_file(
    path: Path, kb_dir: Path, identity: str, bundle: LlmCredentialBundle | None = None
) -> str:
    from openkb.cli import add_single_file
    from openkb.locks import kb_ingest_lock_held

    if kb_ingest_lock_held(kb_dir / ".openkb"):
        raise RuntimeError("sync called add_single_file while holding the ingest lock")
    return add_single_file(path, kb_dir, bundle=bundle, identity=identity)


def _remove_file(kb_dir: Path, doc_id: str) -> str:
    """Delete one compiled document through the regular remove pipeline."""
    from openkb.cli import run_remove_for_api

    result = run_remove_for_api(kb_dir, doc_id)
    if result.get("status") == "removed":
        return "removed"
    raise ProviderError(str(result.get("message") or f"remove failed ({result.get('status')})"))


def _safe_error(action: str, exc: BaseException) -> str:
    """The text of a sync error for the report, the state file and the REST API.

    Provider errors carry fixed texts of their own. Any other exception may
    hold a server path or a raw library message (#703), so it is logged in
    full and the report gets a fixed reason.
    """
    if isinstance(exc, (ProviderError, TransientError)):
        return str(exc)
    return error_text(action, exc)


class _Patience:
    """How long one sync of a source may still wait, all files together."""

    def __init__(self) -> None:
        self.left = MAX_WAIT_PER_SOURCE


def _retry(action: Callable[[], object], patience: _Patience) -> object:
    last: TransientError | None = None
    for attempt in range(RETRY_ATTEMPTS):
        try:
            return action()
        except TransientError as exc:
            last = exc
            if attempt + 1 < RETRY_ATTEMPTS and exc.wait:
                if exc.wait > min(MAX_WAIT_SECONDS, patience.left):
                    raise TransientError(f"{exc}; try again in {exc.wait} seconds") from exc
                logger.warning("%s; waiting %d seconds as the server asks", exc, exc.wait)
                patience.left -= exc.wait
                time.sleep(exc.wait)
    assert last is not None
    raise last


def _local_name(name: str) -> str:
    """The name for the download; most file systems take 255 bytes, an object more."""
    plain = Path(name).name or "object"
    if len(plain.encode("utf-8", "replace")) <= _MAX_NAME_BYTES:
        return plain
    mark = hashlib.sha256(plain.encode("utf-8", "replace")).hexdigest()[:8]
    suffix = Path(plain).suffix
    stem = plain.encode("utf-8", "replace")[: _MAX_NAME_BYTES - 40].decode("utf-8", "ignore")
    return f"{stem}-{mark}{suffix}"


def _previous_entry(kb_dir: Path, binding: Binding) -> dict[str, object]:
    """The saved row, or nothing when the source had another place then.

    Sync removes what the last one had and the listing does not show. With the row of
    another prefix that would be every document of the old place (#1096).
    """
    entry = read_state(kb_dir).get(binding.name)
    if isinstance(entry, dict) and describes(entry, binding.provider, binding.location()):
        return entry
    return {}


def _still_bound(kb_dir: Path, binding: Binding) -> bool:
    """Whether the source is as it was at the start of the sync."""
    return binding in load_bindings(kb_dir)


def _previous_versions(kb_dir: Path, binding: Binding) -> dict[str, str]:
    """The identity → version map the last completed sync recorded for this place."""
    versions = _previous_entry(kb_dir, binding).get("versions")
    if not isinstance(versions, dict):
        return {}
    return {str(key): str(value) for key, value in versions.items()}


def _previous_reasons(kb_dir: Path, binding: Binding) -> dict[str, str]:
    """The identity → reason map of objects the last sync did not process (#680)."""
    reasons = _previous_entry(kb_dir, binding).get("not_processed")
    if not isinstance(reasons, dict):
        return {}
    return {str(key): str(value) for key, value in reasons.items() if value in REASONS}


def _is_added(registry: HashRegistry, identity: str) -> bool:
    """Whether a document came from the object ``identity``."""
    entries = registry.all_entries().values()
    return any(identity == record.get("path") for meta in entries for record in all_names(meta))


def _is_elsewhere(kb_dir: Path, identity: str, path: Path) -> bool:
    """Whether the content of ``path`` is the one of another object or file."""
    registry = HashRegistry(kb_dir / ".openkb" / "hashes.json")
    meta = registry.get(HashRegistry.hash_file(path))
    if meta is None:
        return False
    return all(record.get("path") != identity for record in (meta, *meta.get("names", ())))


def _take_over(kb_dir: Path, identity: str, path: Path, gone: set[str]) -> bool:
    """Give the document of an object that is gone to ``identity``, which has its content.

    That is a file that moved to another folder and kept its name (#1086).
    """
    if not gone:
        return False
    with kb_ingest_lock(kb_dir / ".openkb"):
        registry = HashRegistry(kb_dir / ".openkb" / "hashes.json")
        return move_name(registry, HashRegistry.hash_file(path), gone, identity)


def _exchanged(kb_dir: Path, waiting: dict[str, tuple[RemoteObject, str]]) -> list[RemoteObject]:
    """The objects of ``waiting`` that can be added now: they have exchanged their texts (#1108)."""
    with kb_ingest_lock(kb_dir / ".openkb"):
        registry = HashRegistry(kb_dir / ".openkb" / "hashes.json")
        wanted = {identity: text for identity, (_, text) in waiting.items()}
        return [waiting[identity][0] for identity in release_exchanged(registry, wanted)]


def _record(
    kb_dir: Path,
    binding: Binding,
    *,
    added: int,
    skipped: int,
    updated: int,
    failed: int,
    removed: int,
    error: str | None,
    synced: bool,
    versions: dict[str, str] | None,
    not_processed: dict[str, str] | None = None,
) -> str | None:
    """Persist one binding's status row; a busy KB never aborts the sync.

    Returns a note when the row could not be written, so the caller can
    keep the work's report and say why it was not saved. ``versions is
    None`` preserves the previously recorded versions — a run without a
    full listing must not erase them, also not those of the place that the source
    had before: a mistyped address can be corrected again. Nothing is written for
    a source that was changed or removed during the sync.
    """
    if versions is None and read_state(kb_dir).get(binding.name):
        if not _previous_entry(kb_dir, binding):
            return None  # the row stays, and `source list` shows it as stale
    entry = fresh_entry(binding.provider, binding.location())
    entry["added"] = added
    entry["skipped"] = skipped
    entry["updated"] = updated
    entry["failed"] = failed
    entry["removed"] = removed
    entry["error"] = error
    if synced:
        entry["last_sync_at"] = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    entry["versions"] = versions if versions is not None else _previous_versions(kb_dir, binding)
    reasons = not_processed if versions is not None else _previous_reasons(kb_dir, binding)
    if reasons:
        entry["not_processed"] = reasons
    save = partial(
        update_state,
        kb_dir,
        binding.name,
        entry,
        secrets=resolved_secrets(kb_dir),
        still_valid=partial(_still_bound, kb_dir, binding),
    )
    try:
        try:
            save()
        except SecretInStateError:
            entry["error"] = "sync failed"
            save()
    except KbBusyError as exc:
        return str(exc)
    return None


def _sync_one(
    kb_dir: Path,
    binding: Binding,
    backend: ObjectBackend,
    add: AddFn,
    remove: RemoveFn,
) -> BindingReport:
    added = skipped = updated = failed = removed = 0
    error: str | None = None
    patience = _Patience()
    place = (binding.provider, binding.location())
    still_bound = partial(_still_bound, kb_dir, binding)
    previous = _previous_versions(kb_dir, binding)
    previous_reasons = _previous_reasons(kb_dir, binding)
    reasons: dict[str, str] = {}
    not_processed: list[NotProcessed] = []
    warnings: list[FileWarning] = []
    refused, not_tried = None, 0
    try:
        objects = _retry(backend.list_objects, patience)
    except (TransientError, ProviderError) as exc:
        _record(
            kb_dir,
            binding,
            added=0,
            skipped=0,
            updated=0,
            failed=0,
            removed=0,
            error=str(exc),
            synced=False,
            versions=None,
        )
        return BindingReport(
            name=binding.name,
            provider=binding.provider,
            ok=False,
            error=str(exc),
        )
    assert isinstance(objects, list)
    registry = HashRegistry(kb_dir / ".openkb" / "hashes.json")
    allowed = _extensions()
    remote_ids = {obj.identity for obj in objects if isinstance(obj, RemoteObject)}
    gone = previous.keys() - remote_ids
    versions: dict[str, str] = {}
    waiting: dict[str, tuple[RemoteObject, str]] = {}

    def in_order() -> Iterator[object]:
        yield from objects
        if waiting:
            yield from _exchanged(kb_dir, waiting)
            with kb_ingest_lock(kb_dir / ".openkb"):
                restore_released(HashRegistry(kb_dir / ".openkb" / "hashes.json"))

    for obj in in_order():
        if not isinstance(obj, RemoteObject):
            continue
        if waiting.pop(obj.identity, None):
            skipped -= 1  # it is counted again
        suffix = Path(obj.name).suffix.lower()
        if obj.online_only:
            text = skip_message(obj.name, "online_only")
            not_processed.append(NotProcessed(obj.name, "online_only", text))
        if obj.online_only or suffix not in allowed:
            skipped += 1
            continue
        reason = previous_reasons.get(obj.identity)
        if reason and obj.version and previous.get(obj.identity) == obj.version:
            skipped += 1
            versions[obj.identity] = obj.version
            reasons[obj.identity] = reason
            not_processed.append(NotProcessed(obj.name, reason, skip_message(obj.name, reason)))
            continue
        prior = registry.get_by_path(obj.identity)
        if obj.version and prior is not None and previous.get(obj.identity) == obj.version:
            skipped += 1
            versions[obj.identity] = obj.version
            continue
        # Known, but without a version until it succeeds: the next sync tries it
        # again, and a remote deletion before that still removes its document.
        versions[obj.identity] = ""
        if refused:  # the next object would fail the same way (#1091)
            not_tried += 1
            continue
        try:
            with tempfile.TemporaryDirectory(prefix="openkb-src-") as tmp:
                dest = Path(tmp) / _local_name(obj.name)

                def download(obj: RemoteObject = obj, dest: Path = dest) -> None:
                    backend.download(obj, dest)

                _retry(download, patience)
                note_started(kb_dir, binding.name, place, obj.identity, still_bound)
                forget_failure()
                status = add(dest, kb_dir, identity=obj.identity)
                # The add leaves out content that another document has at the moment, also when
                # it finishes that one ("added"). The other can lose it later, so the object
                # is tried again (#1095).
                elsewhere = _is_elsewhere(kb_dir, obj.identity, dest)
                if elsewhere and prior is None:
                    elsewhere = not _take_over(kb_dir, obj.identity, dest, gone)
                elif elsewhere and status == "skipped" and skip_code() is None:
                    waiting[obj.identity] = (obj, HashRegistry.hash_file(dest))
        except TransientError as exc:
            failed += 1
            error = str(exc)
            continue
        except Exception as exc:
            failed += 1
            error = _safe_error(f"Sync of {obj.name}", exc)
            continue
        if status == "skipped":
            skipped += 1
            if reason := skip_code():
                reasons[obj.identity] = reason
                text = skip_message(obj.name, reason)
                not_processed.append(NotProcessed(obj.name, reason, text, reason_details()))
        elif status == "failed":
            failed += 1
            error = f"Failed to compile {obj.name}."
            if failure_code() == "raw_edited":
                error = failure_message(obj.name)
            refused = refused_server()
            continue
        elif prior is not None:
            updated += 1
        else:
            added += 1
        if status != "skipped" and (warning := add_warning()):
            warnings.append(FileWarning(obj.name, warning.code, warning.text, warning.details))
        # Only full success pins the version: a failed or partial compile
        # must be downloaded and compiled again on the next sync.
        # So must a document over ``context_length``: the limit can be raised.
        if status in ("added", "skipped"):
            too_long = status == "skipped" and skip_code() == "document_too_long"
            again = too_long or (elsewhere and skip_code() is None)
            versions[obj.identity] = "" if again else obj.version
    # Remote deletions propagate: anything the last completed sync compiled
    # and the listing no longer shows is removed from the wiki. Only a full
    # listing reaches this point, and a failed removal stays in the map and
    # is retried next sync.
    for identity in previous:
        if identity in remote_ids:
            continue
        if not_tried:  # one of those can be this object under a new name
            versions[identity] = previous[identity]
            continue
        # Read again: a renamed object has just given its document a further name.
        registry = HashRegistry(kb_dir / ".openkb" / "hashes.json")
        if not _is_added(registry, identity):
            continue
        try:
            # By the object and not by the document: a file of the user with the same
            # content keeps the document (#874).
            outcome = remove(kb_dir, identity)
        except Exception as exc:
            failed += 1
            error = _safe_error(f"Removal of {identity}", exc)
            versions[identity] = previous[identity]
            continue
        if outcome == "removed":
            removed += 1
        else:
            failed += 1
            error = f"Failed to remove {identity}."
            versions[identity] = previous[identity]
    ok = failed == 0
    error = stop_text(refused, not_tried) or error
    note = _record(
        kb_dir,
        binding,
        added=added,
        skipped=skipped,
        updated=updated,
        failed=failed,
        removed=removed,
        error=error,
        synced=True,
        versions=versions,
        not_processed=reasons,
    )
    if note is not None and error is None:
        error = note
    return BindingReport(
        name=binding.name,
        provider=binding.provider,
        ok=ok,
        added=added,
        skipped=skipped,
        updated=updated,
        failed=failed,
        removed=removed,
        error=error,
        warnings=warnings,
        not_processed=not_processed,
    )


def _sync_binding(
    kb_dir: Path,
    binding: Binding,
    backend_factory: Callable[[], ObjectBackend],
    add: AddFn,
    remove: RemoveFn,
) -> BindingReport:
    """Sync one binding; any failure stays in this binding's report row.

    The row also names the cloud documents that could not be deleted (#867).
    """
    from openkb.indexer import failed_cloud_deletes

    with failed_cloud_deletes() as cloud_failed:
        report = _sync_or_fail(kb_dir, binding, backend_factory, add, remove)
    report.cloud_failed = cloud_failed
    return report


def _sync_or_fail(
    kb_dir: Path,
    binding: Binding,
    backend_factory: Callable[[], ObjectBackend],
    add: AddFn,
    remove: RemoveFn,
) -> BindingReport:
    try:
        return _sync_one(kb_dir, binding, backend_factory(), add, remove)
    except Exception as exc:
        message = _safe_error(f"Sync of {binding.name}", exc)
        try:
            return _fail_group(kb_dir, [binding], message)[0]
        except Exception as unsaved:  # a full disk must not stop the other bindings
            _safe_error(f"Saving the status of {binding.name}", unsaved)
            return BindingReport(binding.name, binding.provider, ok=False, error=message)


def _fail_group(kb_dir: Path, bindings: Sequence[Binding], message: str) -> list[BindingReport]:
    reports: list[BindingReport] = []
    for binding in bindings:
        _record(
            kb_dir,
            binding,
            added=0,
            skipped=0,
            updated=0,
            failed=0,
            removed=0,
            error=message,
            synced=False,
            versions=None,
        )
        reports.append(
            BindingReport(
                name=binding.name,
                provider=binding.provider,
                ok=False,
                error=message,
            )
        )
    return reports


def _sync_s3_group(
    kb_dir: Path,
    bindings: list[S3Binding],
    *,
    add: AddFn,
    remove: RemoveFn | None,
    backend_for: Callable[[S3Binding, str, str], ObjectBackend] | None,
    saved: Sequence[Binding],
) -> list[BindingReport]:
    creds = s3_credentials(kb_dir)
    if creds is None:
        return _fail_group(
            kb_dir,
            list(bindings),
            "S3 credentials are missing. Set OPENKB_S3_ACCESS_KEY_ID and "
            "OPENKB_S3_SECRET_ACCESS_KEY in the environment or <kb>/.env.",
        )
    access, secret = creds
    remove_fn = remove or _remove_file
    reports: list[BindingReport] = []
    for binding in bindings:
        # Saved by an older version or by hand; ``upsert_binding`` refuses it now.
        other = colliding_binding(binding, saved)
        if other is not None:
            message = (
                collision_message(binding, other) + " Nothing was removed and nothing was synced. "
                "Remove one of the two with `openkb source remove`."
            )
            reports.extend(_fail_group(kb_dir, [binding], message))
            continue

        def make_backend(binding: S3Binding = binding) -> ObjectBackend:
            if backend_for is not None:
                return backend_for(binding, access, secret)
            return S3Backend(binding, access, secret)

        reports.append(_sync_binding(kb_dir, binding, make_backend, add, remove_fn))
    return reports


def _sync_sign_in_group(
    kb_dir: Path,
    provider: str,
    bindings: list[Binding],
    *,
    non_interactive: bool,
    sign_in: SignInFn | None,
    announce: Callable[[str], None] | None,
    add: AddFn,
    remove: RemoveFn | None,
    backend_for: Callable[[Binding, str], ObjectBackend] | None,
) -> list[BindingReport]:
    """Sync Google Drive or OneDrive bindings, which share one access token."""
    module_name, backend_name = _SIGN_IN_BACKENDS[provider]
    module = import_module(module_name)

    def renew() -> str:
        return module.access_token_for(
            kb_dir,
            non_interactive=non_interactive,
            sign_in_hook=sign_in,
            announce=announce,
        )

    try:
        token = renew()
    except Exception as exc:
        return _fail_group(kb_dir, bindings, _safe_error("Sign-in", exc))
    reports: list[BindingReport] = []
    for binding in bindings:

        def make_backend(binding: Binding = binding) -> ObjectBackend:
            if backend_for is not None:
                return backend_for(binding, token)
            return getattr(module, backend_name)(binding, token, token_fn=renew)

        reports.append(_sync_binding(kb_dir, binding, make_backend, add, remove or _remove_file))
    return reports


def _grouped(bindings: list[Binding]) -> list[tuple[str, list[Binding]]]:
    order: list[str] = []
    groups: dict[str, list[Binding]] = {}
    for binding in bindings:
        if binding.provider not in groups:
            order.append(binding.provider)
            groups[binding.provider] = []
        groups[binding.provider].append(binding)
    return [(provider, groups[provider]) for provider in order]


def sync_bindings(
    kb_dir: Path,
    *,
    name: str | None = None,
    non_interactive: bool = False,
    sign_in: SignInFn | None = None,
    announce: Callable[[str], None] | None = None,
    add: AddFn | None = None,
    remove: RemoveFn | None = None,
    backend_for: Callable[[S3Binding, str, str], ObjectBackend] | None = None,
    gdrive_backend_for: Callable[[Binding, str], ObjectBackend] | None = None,
    onedrive_backend_for: Callable[[Binding, str], ObjectBackend] | None = None,
    bundle: LlmCredentialBundle | None | EllipsisType = ...,
) -> SyncOutcome:
    """Sync every binding, or the one named ``name``.

    Each binding is independent: one provider's failure — including a
    ``TransientError`` — is kept to its own report row and the rest still
    run. Unchanged objects (same provider version) are not downloaded and
    remote deletions are propagated; see ``docs/connectors-sync.md``.

    ``sign_in`` and ``announce`` are for Drive and OneDrive.
    ``--non-interactive`` drops both, so a missing or rejected token fails
    that provider and no browser opens. ``add``, ``remove`` and the backend
    hooks exist so tests skip the network, the compiler and the remove
    pipeline. S3 never calls ``sign_in``.

    ``bundle`` has the model settings of this knowledge base, and every caller
    that passes no ``add`` must name it. ``None`` sets them for the whole process.
    Only the command line may do that: other knowledge bases of a server would
    use them too (#909).
    """
    if add is None:
        if bundle is ...:
            raise TypeError("sync_bindings needs bundle: the model settings, or None in a command")
        add = partial(_add_file, bundle=bundle)
    if non_interactive:
        sign_in = None
        announce = None
    saved = bindings = load_bindings(kb_dir)
    unusable = unusable_bindings(kb_dir)
    if name is not None:
        bindings = [item for item in bindings if item.name == name]
        unusable = [item for item in unusable if item.name == name]
        if not bindings and not unusable:
            return SyncOutcome(
                reports=[
                    BindingReport(
                        name=name,
                        provider="",
                        ok=False,
                        error=f"No binding named {name!r}.",
                    )
                ]
            )
    reports: list[BindingReport] = []
    for provider, group in _grouped(bindings):
        if provider == "s3":
            s3_group = [item for item in group if isinstance(item, S3Binding)]
            reports.extend(
                _sync_s3_group(
                    kb_dir,
                    s3_group,
                    add=add,
                    remove=remove,
                    backend_for=backend_for,
                    saved=saved,
                )
            )
        elif provider in _SIGN_IN_BACKENDS:
            reports.extend(
                _sync_sign_in_group(
                    kb_dir,
                    provider,
                    group,
                    non_interactive=non_interactive,
                    sign_in=sign_in,
                    announce=announce,
                    add=add,
                    remove=remove,
                    backend_for=(
                        gdrive_backend_for if provider == "gdrive" else onedrive_backend_for
                    ),
                )
            )
        else:
            reports.extend(_fail_group(kb_dir, group, f"Provider {provider} is not available."))
    reports.extend(
        BindingReport(name=item.name, provider=item.provider, ok=False, error=item.reason)
        for item in unusable
    )
    return SyncOutcome(reports=reports)


def binding_views(kb_dir: Path) -> list[dict[str, object]]:
    """Bindings plus the last sync row, for the CLI and the Workbench."""
    state = read_state(kb_dir)
    views: list[dict[str, object]] = []
    for binding in load_bindings(kb_dir):
        entry = state.get(binding.name)
        row = entry if isinstance(entry, dict) else None
        views.append(
            {
                "name": binding.name,
                "provider": binding.provider,
                "location": binding.location(),
                "description": binding.describe(),
                "stale": is_stale(binding.provider, binding.location(), row),
                "last_sync_at": None if row is None else row.get("last_sync_at"),
                "added": 0 if row is None else int(row.get("added") or 0),
                "skipped": 0 if row is None else int(row.get("skipped") or 0),
                "updated": 0 if row is None else int(row.get("updated") or 0),
                "failed": 0 if row is None else int(row.get("failed") or 0),
                "removed": 0 if row is None else int(row.get("removed") or 0),
                "error": None if row is None else row.get("error"),
            }
        )
    views.extend(
        {
            "name": item.name,
            "provider": item.provider,
            "location": {},
            "description": item.reason,
            "stale": True,
            "error": item.reason,
            "entry_id": item.entry_id,
        }
        for item in unusable_bindings(kb_dir)
    )
    return views
