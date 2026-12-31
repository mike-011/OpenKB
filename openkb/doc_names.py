"""Several names for one document, like hard links in a file system (#874).

A document is known by the checksum of its file. A further file with the same
content is only one more name of it: nothing is converted or compiled again.
The main name is in the fields ``name``, ``path`` and ``raw_path`` of the
registry entry, the others are in its list ``names``. Every name has a file of
its own in ``raw/``, a real copy, so that an edit of one never changes another.
"""

from __future__ import annotations

import hashlib
import re
import shutil
import unicodedata
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import click

from openkb import converter
from openkb.add_failure import note_kept
from openkb.log import append_log
from openkb.state import HashRegistry

Record = dict[str, Any]  # name, path, raw_path

_given: ContextVar[str | None] = ContextVar("openkb_given_name", default=None)


@contextmanager
def given_name(name: str) -> Iterator[None]:
    """The user calls the file ``name``; we saved it under another one ("paper-1.md")."""
    token = _given.set(name)
    try:
        yield
    finally:
        _given.reset(token)


def name_before_number(path: Path) -> str:
    """``Title.md`` for a download that is ``Title_2.md`` only because that name was taken."""
    plain = path.with_name(re.sub(r"_\d+$", "", path.stem) + path.suffix)
    return plain.name if plain.exists() else path.name


def all_names(meta: dict) -> list[Record]:
    main = {key: meta[key] for key in ("name", "path", "raw_path", "original_hash") if key in meta}
    return [main, *meta.get("names", [])]


def _with_names(meta: dict, records: list[Record]) -> dict:
    own = ("name", "path", "raw_path", "original_hash", "names")
    rest = {key: value for key, value in meta.items() if key not in own}
    further = {"names": records[1:]} if len(records) > 1 else {}
    return {**records[0], **rest, **further}


def _same_name(one: str, other: str) -> bool:
    return unicodedata.normalize("NFC", one) == unicodedata.normalize("NFC", other)


def _has_name(meta: dict, *names: str | None) -> bool:
    return any(_same_name(r.get("name", ""), n) for r in all_names(meta) for n in names if n)


def is_settled(registry: HashRegistry, file_hash: str, path: str) -> bool:
    """True when an add of ``path`` with this known content has nothing to do or say."""
    meta = registry.get(file_hash)
    if registry.is_old_original(path, file_hash):
        return True
    if meta is None:
        return False
    owner = registry.get_by_path(path)
    return owner is meta or (owner is None and _has_name(meta, Path(path).name))


# --- add --------------------------------------------------------------------


def add_name(src: Path, kb_dir: Path, file_hash: str, key: str, staging_dir: Path | None) -> bool:
    """Record ``src``, whose content is known, as a further name of its document.

    ``key`` is the registry path of ``src``. Returns False when that failed; then
    everything is as before.
    """
    from openkb.add_coordinator import AddMutationPlan, run_add_mutation

    registry = HashRegistry(kb_dir / ".openkb" / "hashes.json")
    meta = registry.get(file_hash)
    if meta is None or is_settled(registry, file_hash, key) or _has_name(meta, _given.get()):
        return True
    if registry.get_by_path(key) is not None:
        _say(
            f"{src.name} now has the content of {meta.get('name')}; "
            "its document keeps its older version."
        )
        return True

    raw_dir = kb_dir / "raw"
    in_place = src.resolve().is_relative_to(raw_dir.resolve()) and not src.is_symlink()
    record: Record = {"name": src.name, "path": key}
    # An entry of an older release: the fields say now what was implied before. It does
    # not say where the file came from, so ``path`` stays open, see ``_find_name``.
    main_name = meta.get("name", "")
    updated = {"doc_name": Path(main_name).stem, "raw_path": f"raw/{main_name}", **meta}

    def body(snapshot) -> None:
        if in_place:
            record["raw_path"] = converter._registry_path(src, kb_dir)
        else:
            assert staging_dir is not None
            stem = converter._sanitize_stem(src.stem)
            suffix = src.suffix.lower()
            name = converter._new_raw_name(stem, suffix, file_hash, key, kb_dir, registry)
            staged = staging_dir / "raw" / name
            staged.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, staged)
            copy, created = converter.publish_raw_copy(staged, file_hash, stem, src, key, kb_dir)
            if created:
                snapshot.note_written(copy, file_hash)
            record["raw_path"] = converter._registry_path(copy, kb_dir)
        registry.add(file_hash, {**updated, "names": [*meta.get("names", []), record]})
        # An older version would take the page of this document at the next add.
        for old_hash, old in registry.all_entries().items():
            if old.get("name") == main_name and registry.is_leftover(old_hash):
                registry.remove_by_hash(old_hash)

    text = f"{src.name} is now another name of {main_name}. Nothing was compiled again."
    plan = AddMutationPlan(
        operation="add",
        details={"file_hash": file_hash, "name": src.name},
        touched_paths=[kb_dir / ".openkb" / "hashes.json"],
        body=body,
        post_commit_hooks=[
            lambda: append_log(kb_dir / "wiki", "ingest", f"{src.name} (same as {main_name})")
        ],
    )
    if not run_add_mutation(kb_dir, plan):
        return False
    _say(text)
    return True


def _say(text: str) -> None:
    note_kept(text)  # for the answer of the REST API
    click.echo(f"  [NOTE] {text}")


# --- update -----------------------------------------------------------------


def _find_name(registry: HashRegistry, key: str, local: bool) -> tuple[str, Record] | None:
    """Checksum and name record of ``key``.

    Releases up to 0.3.0 did not note where a file came from: then the file name
    counts, as in ``HashRegistry.find_legacy_by_stem``. Only for a file on this
    computer (``local``): an object of a cloud source is never the user's file.
    """
    entries = [(h, r) for h, meta in registry.all_entries().items() for r in all_names(meta)]
    for file_hash, record in entries:
        if key in (record.get("path"), record.get("raw_path")):
            return file_hash, record
    if local and registry.get_by_path(key) is None:
        for file_hash, record in reversed(entries):  # the newest version comes last
            if not record.get("path") and _same_name(record.get("name", ""), Path(key).name):
                return file_hash, record
    return None


def shared_name(
    registry: HashRegistry, key: str, *, local: bool = True
) -> tuple[str, Record] | None:
    """Checksum and name record of ``key`` when its document has other names too.

    An update through this name must leave the document to the others.
    """
    found = _find_name(registry, key, local)
    return found if found and (registry.get(found[0]) or {}).get("names") else None


def own_raw_file(
    record: Record, file_hash: str, suffix: str, kb_dir: Path
) -> tuple[str | None, tuple[str, ...]]:
    """Like ``converter._own_raw_file``, for one name of several."""
    # With a linked raw/ the record has the place that the link leads to.
    raw_path = kb_dir / (record.get("raw_path") or "")
    if raw_path.suffix == suffix and raw_path.parent.resolve() == (kb_dir / "raw").resolve():
        return raw_path.name, (file_hash,)
    return None, ()


def release_name(registry: HashRegistry, key: str, new_hash: str, *, local: bool = True) -> None:
    """Take the name ``key`` from the document it shared; its content is ``new_hash`` now."""
    found = shared_name(registry, key, local=local)
    if found is None or found[0] == new_hash:
        return
    file_hash, gone = found
    meta = registry.get(file_hash) or {}
    left = [r for r in all_names(meta) if r != gone]
    if not left:
        return
    registry.add(file_hash, _with_names(meta, left))


def move_name(registry: HashRegistry, file_hash: str, gone: set[str], key: str) -> bool:
    """The document stands at ``key`` now; before, it was at one of the places in ``gone``.

    False when it came from none of them, or had another file name there. Only the entry
    changes, no page and no file.
    """
    meta = registry.get(file_hash) or {}
    records = all_names(meta)
    name = key.rsplit("/", 1)[-1]
    here = [r for r in records if r.get("path") in gone and _same_name(r.get("name", ""), name)]
    moved = next(iter(here), None)
    if moved is None:
        return False
    moved["path"] = key
    registry.add(file_hash, _with_names(meta, records))
    return True


def release_exchanged(registry: HashRegistry, wanted: dict[str, str]) -> list[str]:
    """Make an add possible for files that have exchanged their texts (#1108).

    ``wanted`` has the checksum of the new text of each file by its path. Each text is
    known under the name of another one, in a circle, so no add takes it. Returns the
    paths of these files in the order in which they can be added: with one text free, the
    first add works, that one frees the text for the next, and so on.
    """
    ready: list[str] = []
    for start in wanted:
        circle: list[str] = []
        path: str | None = start
        while path in wanted and path not in circle:
            circle.append(path)
            meta = registry.get(wanted[path]) or {}
            path = None if meta.get("names") else meta.get("path")
        if path == start and start not in ready:
            _release_text(registry, wanted[start])
            ready += [start, *reversed(circle[1:])]
    return ready


def _placeholder(file_hash: str) -> str:
    return hashlib.sha256(f"released {file_hash}".encode()).hexdigest()


def _release_text(registry: HashRegistry, file_hash: str) -> None:
    """Free the text ``file_hash`` for another name. Its document stays.

    The entry gets a checksum that no file has, until the document gets its own new text.
    ``original_hash`` says what its copy in raw/ holds.
    """
    meta = registry.get(file_hash) or {}
    registry.move(file_hash, _placeholder(file_hash), {**meta, "original_hash": file_hash})


def restore_released(registry: HashRegistry) -> None:
    """Undo :func:`release_exchanged` where the text was not taken after all."""
    for key, meta in registry.all_entries().items():
        text = meta.get("original_hash")
        if text and key == _placeholder(text) and registry.get(text) is None:
            registry.move(key, text, {k: v for k, v in meta.items() if k != "original_hash"})


# --- remove -----------------------------------------------------------------


@dataclass
class NameRemoval:
    """What ``remove`` does when the document stays under another name."""

    name: str
    doc_name: str
    file_hash: str
    entry: dict  # the registry entry after the removal
    files: list[Path]
    actions: list[tuple[str, str]]
    message: str


class AmbiguousNameError(ValueError):
    """A part of a name fits several names of one document."""

    def __init__(self, names: list[str]) -> None:
        super().__init__(", ".join(names))
        self.names = names


def is_in(files: set[Path], path: Path) -> bool:
    return _place(path) in files


def _place(path: Path) -> Path:
    """Where *path* is; of a link the link itself, not its target."""
    return path.parent.resolve() / path.name


def is_elsewhere(kb_dir: Path, path: Path) -> bool:
    """Whether *path* lies outside of the knowledge base; of a link the link itself."""
    return not _place(path).is_relative_to(kb_dir.resolve())


def is_outside(kb_dir: Path, recorded: str) -> bool:
    """Whether the registry names *recorded* by its place outside of the knowledge base.

    So it is for a file that already lay behind a linked ``raw/`` when it was added: it is
    the user's own, and no removal deletes it.
    """
    return not (kb_dir / recorded).is_relative_to(kb_dir)


def files_of_others(kb_dir: Path, file_hash: str, doc_name: str) -> set[Path]:
    """The files in ``raw/`` that belong to other documents than *doc_name* (#1119).

    An entry of an older release can have no ``raw_path``; its file is ``raw/<name>``. An
    imported cloud document has none either, but it has no file. A file of the user next
    to its renamed copy belongs to the document, too.
    """
    found: set[Path] = set()
    for other_hash, meta in HashRegistry(kb_dir / ".openkb" / "hashes.json").all_entries().items():
        other_name = meta.get("doc_name") or Path(meta.get("name", "")).stem
        if other_hash == file_hash or other_name == doc_name:
            continue
        for record in all_names(meta):
            name = None if meta.get("type") == "pageindex_cloud" else record.get("name")
            files = [record.get("raw_path") or (f"raw/{name}" if name else None)]
            files.append(HashRegistry.original_in_raw(record))
            found.update(_place(kb_dir / file) for file in files if file)
    return found


def plan_name_removal(
    kb_dir: Path, file_hash: str, meta: dict, identifier: str, *, twins: list[str], keep_raw: bool
) -> NameRemoval | None:
    """Plan the removal of one name, or None when the whole document goes.

    ``twins`` are files in ``raw/`` with the same content that no add recorded,
    as an older release left them. With a file name of their own they count as
    names: a file that the user did not name is never deleted.
    """
    doc_name = meta.get("doc_name") or Path(meta.get("name", "")).stem
    records = all_names(meta)
    meant = [r for r in records if identifier in (r.get("name"), r.get("path"))]
    if not meant:
        if identifier in (file_hash, doc_name):
            return None
        needle = identifier.lower()
        meant = [r for r in records if needle in r.get("name", "").lower()]
        if not meant:
            return None
        if len(meant) > 1:
            raise AmbiguousNameError([r["name"] for r in meant])
    name = meant[0]["name"]
    left = [r for r in records if r not in meant]
    known = list(records)
    for twin in twins:
        if not any(_same_name(r.get("name", ""), Path(twin).name) for r in known):
            left.append({"name": Path(twin).name, "path": twin, "raw_path": twin})
            known.append(left[-1])
    if not left:
        return None

    actions = [("REGISTRY", f"remove the name {name}; the document stays")]
    files: list[Path] = []
    raw_files = [f"raw/{name}"] if not meant[0].get("raw_path") else []
    for record in meant:
        raw_files += filter(None, [record.get("raw_path"), HashRegistry.original_in_raw(record)])
    raw_files += [twin for twin in twins if _same_name(Path(twin).name, name)]
    others_files = files_of_others(kb_dir, file_hash, doc_name)
    for raw_file in dict.fromkeys(raw_files):
        path = kb_dir / raw_file
        if keep_raw or not path.is_file():
            continue
        if is_outside(kb_dir, raw_file):
            actions.append(("KEEP", f"{raw_file}  (outside of the knowledge base)"))
        elif is_in(others_files, path):
            actions.append(("KEEP", f"{raw_file}  (belongs to another document)"))
        elif HashRegistry.hash_file(path) in (file_hash, meant[0].get("original_hash")):
            files.append(path)
            actions.append(("DELETE", raw_file))
        else:
            actions.append(("KEEP", f"{raw_file}  (changed, not added yet)"))
    others = ", ".join(r["name"] for r in left)
    return NameRemoval(
        name=name,
        doc_name=doc_name,
        file_hash=file_hash,
        entry=_with_names({"doc_name": doc_name, **meta}, left),
        files=files,
        actions=actions,
        message=f"Only the name {name} goes. The document stays as {others}.",
    )


def remove_name(kb_dir: Path, plan: NameRemoval, registry: HashRegistry) -> str:
    """Carry out ``plan`` and say what was done.

    The registry comes first, so a file never goes too early. When a path of the entry
    leads to another place, nothing is changed (``RemovalFailedError``).
    """
    from openkb.removed_text import refuse_other_places

    refuse_other_places(kb_dir, plan.name, plan.files, ("raw",))
    message = plan.message
    registry.add(plan.file_hash, plan.entry)
    for path in plan.files:
        try:
            path.unlink(missing_ok=True)
        except OSError as exc:
            message += (
                f" {path.relative_to(kb_dir).as_posix()} could not be deleted ({exc.strerror}). "
                "Delete it by hand, or the next add records the name again."
            )
    append_log(kb_dir / "wiki", "remove", plan.name)
    return message
