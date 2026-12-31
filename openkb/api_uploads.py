"""Names of uploaded files: repeat a failed upload, replace a document."""

from __future__ import annotations

import os
import re
import shutil
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable, Iterator, Sequence
from functools import wraps
from itertools import count
from pathlib import Path
from typing import ParamSpec, TypeVar, cast

from fastapi import HTTPException

from openkb.add_failure import (
    REASONS,
    failure_code,
    failure_message,
    forget_failure,
    note_failure,
    skip_message,
)
from openkb.api_models import AddFileItem
from openkb.cli import (
    SUPPORTED_EXTENSIONS,
    AddFileResult,
    _add_for_api,
    _is_registered_raw_artifact,
)
from openkb.converter import _registry_path
from openkb.doc_names import all_names
from openkb.locks import kb_ingest_lock
from openkb.raw_guard import RawEditedError, is_edited, refuse_if_edited
from openkb.removed_text import own_upload_folder, release_upload_folder
from openkb.state import HashRegistry

P = ParamSpec("P")
R = TypeVar("R")

_REPLACEMENT_PREFIX = "upload-"
_UNSUPPORTED_PREFIX = "unsupported-"
# "s3://bucket/key", "pageindex-cloud:id"; two letters or more, so not "C:/".
_REMOTE_IDENTITY_RE = re.compile(r"[a-z][a-z0-9-]+:")


def _registry(kb_dir: Path) -> HashRegistry:
    return HashRegistry(kb_dir / ".openkb" / "hashes.json")


def raw_candidates(raw_dir: Path, filename: str) -> Iterator[Path]:
    """``paper.md``, ``paper-1.md``, ``paper-2.md``, ... in *raw_dir*."""
    first = raw_dir / filename
    yield first
    for number in count(1):
        yield raw_dir / f"{first.stem}-{number}{first.suffix}"


def free_raw_path(raw_dir: Path, filename: str) -> Path:
    """The first of these names that nothing has, not even a link that leads nowhere (#1191)."""
    return next(p for p in raw_candidates(raw_dir, filename) if not os.path.lexists(p))


#: Uploads that wait for their turn: time and size of the file as it was received.
_received: dict[Path, tuple[int, int]] = {}


def _time_and_size(path: Path) -> tuple[int, int] | None:
    try:
        found = path.stat()
    except OSError:
        return None
    return found.st_mtime_ns, found.st_size


def remember_upload(saved_path: Path) -> None:
    if stamp := _time_and_size(saved_path):
        _received[saved_path] = stamp


def was_edited(saved_path: Path) -> bool:
    """Whether somebody changed the uploaded file while it waited: then it is not ours to delete."""
    return saved_path in _received and _time_and_size(saved_path) != _received[saved_path]


def reserve_replacement(kb_dir: Path, filename: str) -> Path | None:
    """Reserve a path for a new version of the document *filename*.

    ``None`` when there is no such document. The path is outside ``raw/``: the
    old version must stay until the new one is added, and a running watch must
    not add the new one as a document of its own.
    """
    entries = _registry(kb_dir).all_entries().values()
    if not any(record.get("name") == filename for meta in entries for record in all_names(meta)):
        return None
    folder = kb_dir / ".openkb" / "staging" / f"{_REPLACEMENT_PREFIX}{uuid.uuid4().hex}"
    own_upload_folder(folder)  # first: a folder without an owner is removed
    folder.mkdir()
    path = folder / filename
    path.touch()
    return path


def _is_staged(saved_path: Path, prefix: str) -> bool:
    folder = saved_path.parent
    return folder.parent.name == "staging" and folder.name.startswith(prefix)


def _is_replacement(saved_path: Path) -> bool:
    return _is_staged(saved_path, _REPLACEMENT_PREFIX)


def _is_unsupported(saved_path: Path) -> bool:
    return _is_staged(saved_path, _UNSUPPORTED_PREFIX)


def reserve_unsupported(kb_dir: Path, filename: str) -> Path:
    """Reserve a path for a file of a type that cannot be added.

    It keeps its place among the uploads, so the answer can name it. It is never
    written to ``raw/``.
    """
    folder = kb_dir / ".openkb" / "staging" / f"{_UNSUPPORTED_PREFIX}{uuid.uuid4().hex}"
    own_upload_folder(folder)  # first: a folder without an owner is removed
    folder.mkdir()
    path = folder / filename
    path.touch()
    return path


def refuse_if_nothing_supported(reserved: list[tuple[Path, str]], kb_dir: Path) -> None:
    """Refuse a request that has only files of unsupported types."""
    from openkb.api_values import shown

    if not all(_is_unsupported(path) for path, _ in reserved):
        return
    for path, _ in reserved:
        discard_upload(path, kb_dir)
    suffix = Path(reserved[0][1]).suffix.lower()
    raise HTTPException(
        status_code=400,
        detail=(
            f"Unsupported file type: {shown(suffix)}. "
            f"Supported: {', '.join(sorted(SUPPORTED_EXTENSIONS))}"
        ),
    )


def discard_upload(saved_path: Path, kb_dir: Path) -> None:
    """Delete an upload that will not be added, unless somebody has edited it."""
    if _is_replacement(saved_path) or _is_unsupported(saved_path):
        shutil.rmtree(saved_path.parent, ignore_errors=True)
        release_upload_folder(saved_path.parent)
    elif not was_edited(saved_path) and not _is_registered_raw_artifact(saved_path, kb_dir):
        # Registered: the same file was uploaded twice at the same time, and the
        # other upload has already added it under this name.
        saved_path.unlink(missing_ok=True)
    _received.pop(saved_path, None)


def not_tried(
    earlier: Sequence[AddFileItem], saved_path: Path, name: str, kb_dir: Path
) -> AddFileItem | None:
    """The result of an upload after one that met no model server, else ``None`` (#1083)."""
    if _is_unsupported(saved_path):
        return None  # needs no model, and says why it cannot be added
    if not any(item.reason_code == "model_refused" for item in earlier):
        return None
    discard_upload(saved_path, kb_dir)
    text = f"{name}: {REASONS['not_tried']}"
    return AddFileItem(original_name=name, status="failed", message=text, reason_code="not_tried")


def _release_uploads(saved_uploads: list[tuple[Path, str]]) -> None:
    """The request is over: what it did not add is not in use any more (#794)."""
    for saved_path, _ in saved_uploads:
        release_upload_folder(saved_path.parent)
        _received.pop(saved_path, None)


# The two below wrap ``(kb, kb_dir, saved_uploads, ...)`` of ``openkb.api_helpers``.
def uploads_released(run: Callable[P, Awaitable[R]]) -> Callable[P, Awaitable[R]]:
    @wraps(run)
    async def released(*args: P.args, **kwargs: P.kwargs) -> R:
        try:
            return await run(*args, **kwargs)
        finally:
            _release_uploads(cast("list[tuple[Path, str]]", args[2]))

    return released


def uploads_released_after_stream(
    source: Callable[P, AsyncIterator[str]],
) -> Callable[P, AsyncIterator[str]]:
    @wraps(source)
    async def released(*args: P.args, **kwargs: P.kwargs) -> AsyncIterator[str]:
        try:
            async for event in source(*args, **kwargs):
                yield event
        finally:
            _release_uploads(cast("list[tuple[Path, str]]", args[2]))

    return released


def settle_upload(saved_path: Path, original_name: str, kb_dir: Path) -> Path:
    """Let a repeated upload take the place of the copy that failed before.

    The copy is a file in ``raw/`` with the same name and the same content that
    belongs to no document. A file with other content is never touched: it may
    be one the user has put there and not added yet. Nor is a link: its target
    would stay where it is, and the link would be gone.
    """
    if _is_replacement(saved_path):
        return saved_path
    with kb_ingest_lock(kb_dir / ".openkb"):
        registry = _registry(kb_dir)

        def unused(path: Path) -> bool:
            return registry.get_by_path(_registry_path(path, kb_dir)) is None

        if not saved_path.is_file() or not saved_path.stat().st_size or not unused(saved_path):
            return saved_path
        size = saved_path.stat().st_size
        file_hash = HashRegistry.hash_file(saved_path)
        for path in raw_candidates(saved_path.parent, original_name):
            if path == saved_path or not os.path.lexists(path):
                return saved_path
            if (
                path.is_file()
                and not path.is_symlink()
                and path.stat().st_size == size
                and unused(path)
                and HashRegistry.hash_file(path) == file_hash
            ):
                os.replace(saved_path, path)
                return path
    return saved_path  # pragma: no cover - the names above never end


def replace_document(saved_path: Path, kb_dir: Path, *, bundle=None) -> AddFileResult | None:
    """Add a file from :func:`reserve_replacement` as the new version.

    A file from :func:`reserve_unsupported` is only reported as skipped.
    ``None`` when *saved_path* is an ordinary upload. The file is added under
    the identity of the old version, the way ``openkb add`` updates a changed
    file. If that fails, the add is rolled back and the old version stays.
    """
    if _is_unsupported(saved_path):
        discard_upload(saved_path, kb_dir)
        message = skip_message(saved_path.name, "unsupported")
        return AddFileResult(saved_path.name, None, "skipped", message, "unsupported")
    if not _is_replacement(saved_path):
        return None
    try:
        with kb_ingest_lock(kb_dir / ".openkb"):
            return _replace_locked(saved_path, kb_dir, bundle)
    finally:
        discard_upload(saved_path, kb_dir)


def _replace_locked(saved_path: Path, kb_dir: Path, bundle) -> AddFileResult:
    name = saved_path.name
    registry = _registry(kb_dir)
    matches = [
        (file_hash, record)
        for file_hash, meta in registry.all_entries().items()
        for record in all_names(meta)
        if record.get("name") == name
    ]
    local = [(h, m) for h, m in matches if not _REMOTE_IDENTITY_RE.match(m.get("path") or "")]
    if len(local) != 1:
        if local:
            reason = f"{len(local)} documents have this name; remove the ones you do not need first"
        elif matches:
            reason = "it comes from a connected source; change it there"
        else:
            reason = "it was removed in the meantime; upload it again"
        return AddFileResult(name, None, "failed", f"Not replaced: {name} ({reason})")

    old_hash, meta = local[0]
    identity = meta.get("path")
    if not identity:
        # An entry from before documents were known by path: give it one, or the
        # new version would not be recognised as the same document.
        identity = meta.get("raw_path") or f"raw/{name}"
        doc_name = (registry.get(old_hash) or {}).get("doc_name") or Path(name).stem
        entry = registry.get(old_hash) or meta
        registry.add(old_hash, {**entry, "doc_name": doc_name, "path": identity})

    # "My paper.md" is kept as uploaded and as raw/My-paper.md; the add checks and
    # writes only the second one.
    uploaded = kb_dir / identity
    known = (old_hash, meta.get("original_hash"), HashRegistry.hash_file(saved_path))
    if identity.startswith("raw/"):
        forget_failure()
        try:
            refuse_if_edited(uploaded, kb_dir, *known)
        except RawEditedError as exc:
            note_failure(exc)
            return AddFileResult(name, None, "failed", failure_message(name), failure_code())

    result = _add_for_api(saved_path, kb_dir, bundle=bundle, identity=identity)
    if result.status in ("added", "added_partial"):
        raw_path = (_registry(kb_dir).get_by_path(identity) or {}).get("raw_path")
        result.saved_path = str(kb_dir / raw_path) if raw_path else None
        if identity.startswith("raw/") and identity != raw_path and uploaded.is_file():
            if not is_edited(uploaded, *known):
                os.replace(saved_path, uploaded)
    return result
