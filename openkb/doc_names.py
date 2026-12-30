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
from itertools import chain, count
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
    # An entry of an older release: the fields say now what was implied before.
    main_name = meta.get("name", "")
    implied = {"path": f"raw/{main_name}", "raw_path": f"raw/{main_name}"}
    updated = {"doc_name": Path(main_name).stem, **implied, **meta}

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


def shared_name(registry: HashRegistry, key: str) -> tuple[str, Record] | None:
    """Checksum and name record of ``key`` when its document has other names too.

    An update through this name must leave the document to the others.
    """
    for file_hash, meta in registry.all_entries().items():
        if meta.get("names"):
            for record in all_names(meta):
                if key in (record.get("path"), record.get("raw_path")):
                    return file_hash, record
    return None


def free_doc_name(stem: str, key: str, registry: HashRegistry) -> str:
    """A page name that no document has, for a name that becomes its own document."""
    candidate = converter._sanitize_stem(stem)
    digest = hashlib.sha256(key.encode("utf-8")).hexdigest()[: converter._SUFFIX_LEN]
    numbered = (f"{candidate}-{digest}-{n}" for n in count(2))
    names = chain([candidate, f"{candidate}-{digest}"], numbered)
    return next(name for name in names if not converter._name_taken(name, registry))


def own_raw_file(record: Record, file_hash: str, suffix: str) -> tuple[str | None, tuple[str, ...]]:
    """Like ``converter._own_raw_file``, for one name of several."""
    raw_path = Path(record.get("raw_path") or "")
    if raw_path.suffix == suffix and raw_path.parent == Path("raw"):
        return raw_path.name, (file_hash,)
    return None, ()


def release_name(registry: HashRegistry, key: str, new_hash: str) -> None:
    """Take the name ``key`` from the document it shared; its content is ``new_hash`` now."""
    for file_hash, meta in registry.all_entries().items():
        records = all_names(meta)
        left = [r for r in records if key not in (r.get("path"), r.get("raw_path"))]
        if file_hash != new_hash and left and len(left) < len(records):
            registry.add(file_hash, _with_names(meta, left))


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
    for raw_file in dict.fromkeys(raw_files):
        path = kb_dir / raw_file
        if keep_raw or not path.is_file():
            continue
        if HashRegistry.hash_file(path) in (file_hash, meant[0].get("original_hash")):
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
        message=f"The name {name} was removed. The document stays as {others}.",
    )


def remove_name(kb_dir: Path, plan: NameRemoval, registry: HashRegistry) -> None:
    """Carry out ``plan``. The registry comes first, so a file never goes too early."""
    registry.add(plan.file_hash, plan.entry)
    for path in plan.files:
        path.unlink(missing_ok=True)
    append_log(kb_dir / "wiki", "remove", plan.name)
