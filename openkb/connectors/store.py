"""The ``connectors`` list in ``.openkb/config.yaml``.

This is desired state. Sync status lives in :mod:`openkb.connectors.state`.
Config and state are updated in one ingest-lock hold so a replace cannot
leave the previous location's counts on the new binding.
"""

from __future__ import annotations

import hmac
import secrets
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import portalocker
import yaml

from openkb.config import save_config
from openkb.config_files import read_mapping
from openkb.connectors.model import (
    GDriveBinding,
    OneDriveBinding,
    S3Binding,
    colliding_binding,
    collision_message,
    parse_gdrive_binding,
    parse_onedrive_binding,
    parse_s3_binding,
    plain_http_warning,
)
from openkb.connectors.state import (
    BUSY_MESSAGE,
    LOCK_TIMEOUT_SECONDS,
    KbBusyError,
    read_state,
    state_path,
)
from openkb.doc_names import all_names
from openkb.locks import atomic_write_json, kb_lock
from openkb.state import HashRegistry


def config_path(kb_dir: Path) -> Path:
    return kb_dir / ".openkb" / "config.yaml"


def _read_raw(path: Path) -> dict[str, Any]:
    return read_mapping(path) if path.is_file() else {}


Binding = S3Binding | GDriveBinding | OneDriveBinding


def _field(item: dict[str, Any], key: str) -> str:
    """The value as text. Empty (``region:``) and ``false`` mean "not set"; ``0`` is a number."""
    value = item.get(key)
    if not value and type(value) not in (int, float):
        return ""
    return str(value)


def _parse_or_raise(item: object) -> Binding:
    if not isinstance(item, dict):
        raise ValueError("The entry is not a mapping.")
    provider = item.get("provider")
    if provider == "s3":
        if _field(item, "prefix") in ("0", "0.0") and not isinstance(item["prefix"], str):
            # Until #977 this was the whole bucket. To take it as the folder "0" would remove
            # the other documents at the next sync, so a person has to say what is meant.
            raise ValueError(
                "The prefix is the number 0. Write '0' in quotes for the folder of that name, "
                "or leave the prefix empty for the whole bucket."
            )
        return parse_s3_binding(
            name=_field(item, "name"),
            region=_field(item, "region"),
            bucket=_field(item, "bucket"),
            prefix=_field(item, "prefix"),
            endpoint_url=_field(item, "endpoint_url"),
        )
    if provider == "gdrive":
        return parse_gdrive_binding(
            name=_field(item, "name"),
            folder=_field(item, "folder_id"),
        )
    if provider == "onedrive":
        return parse_onedrive_binding(
            name=_field(item, "name"),
            path=_field(item, "path"),
        )
    raise ValueError(f"Unknown provider {provider!r}.")


def _parse_item(item: object) -> Binding | None:
    try:
        return _parse_or_raise(item)
    except ValueError:
        return None


def _saved_items(kb_dir: Path) -> list[object]:
    items = _read_raw(config_path(kb_dir)).get("connectors")
    return items if isinstance(items, list) else []


def load_bindings(kb_dir: Path) -> list[Binding]:
    """The bindings that can be used; :func:`unusable_bindings` names the others."""
    parsed = [_parse_item(item) for item in _saved_items(kb_dir)]
    return [binding for binding in parsed if binding is not None]


@dataclass(frozen=True)
class UnusableBinding:
    """An entry of ``config.yaml`` that is not valid, and why."""

    name: str
    provider: str
    reason: str
    entry_id: str


def _shown(value: object) -> str:
    """For the list: one damaged entry must not make all of them unreadable (#977)."""
    return str(value or "").encode("utf-8", "backslashreplace").decode("utf-8")


def _name(item: object) -> str:
    """The name under which an entry is listed and synced; ``name: 5`` is ``5``."""
    return _field(item, "name").strip() if isinstance(item, dict) else ""


# New at every start of the server. A client with an old id loads the list again.
_ENTRY_ID_KEY = secrets.token_bytes(32)


def _entry_id(item: object) -> str:
    """Names an entry by its content. Its name can be damaged, missing or used twice, and
    its position changes when another entry is removed.

    Keyed: a secret written into an entry by hand could be guessed from a plain hash (#977).
    """
    text = yaml.safe_dump(item).encode("utf-8")
    return hmac.new(_ENTRY_ID_KEY, text, "sha256").hexdigest()[:16]


def unusable_bindings(kb_dir: Path) -> list[UnusableBinding]:
    found: list[UnusableBinding] = []
    for item in _saved_items(kb_dir):
        try:
            _parse_or_raise(item)
        except ValueError as exc:
            row = item if isinstance(item, dict) else {}
            found.append(
                UnusableBinding(
                    name=_shown(row.get("name")) or "(no name)",
                    provider=_shown(row.get("provider")),
                    reason=f"This entry of .openkb/config.yaml cannot be used: {exc}",
                    entry_id=_entry_id(item),
                )
            )
    return found


def _count_remote_pages(kb_dir: Path, binding: Binding) -> int:
    registry = HashRegistry(kb_dir / ".openkb" / "hashes.json")
    needle = binding.page_prefix()
    count = 0
    for meta in registry.all_entries().values():
        paths = [record.get("path") for record in all_names(meta)]
        if any(isinstance(path, str) and path.startswith(needle) for path in paths):
            count += 1
    return count


def _until_replaced(old: Binding, new: Binding) -> str:
    """The endpoint is no part of the page identity, so equal names meet there."""
    if isinstance(old, S3Binding) and isinstance(new, S3Binding) and old.bucket == new.bucket:
        if old.endpoint_url != new.endpoint_url:
            return "; the next sync replaces those whose object has the same name"
    return ""


def upsert_binding(kb_dir: Path, binding: Binding) -> str:
    """Insert or replace ``binding``. Returns ``created`` or ``replaced``.

    A replaced binding's sync status is cleared. Compiled pages stay. A binding
    whose pages would collide with those of another one is a ``ValueError``.
    """
    message = "created"
    try:
        with kb_lock(kb_dir / ".openkb", exclusive=True, timeout=LOCK_TIMEOUT_SECONDS):
            path = config_path(kb_dir)
            raw = _read_raw(path)
            items = raw.get("connectors")
            if not isinstance(items, list):
                items = []
            kept: list[object] = []
            previous: Binding | None = None
            for item in items:
                parsed = _parse_item(item)
                if parsed is not None and parsed.name == binding.name:
                    previous = parsed
                    continue
                if isinstance(item, dict) and item.get("name") == binding.name:
                    previous = parsed
                    continue
                kept.append(item)
            other = colliding_binding(binding, map(_parse_item, kept))
            if isinstance(binding, S3Binding) and other is not None:
                raise ValueError(
                    collision_message(binding, other)
                    + " Nothing was saved. Use another knowledge base for one of them."
                )
            kept.append({"name": binding.name, "provider": binding.provider, **binding.location()})
            raw["connectors"] = kept
            save_config(path, raw)
            if previous is not None:
                data = read_state(kb_dir)
                data.pop(binding.name, None)
                atomic_write_json(state_path(kb_dir), data)
                count = _count_remote_pages(kb_dir, previous)
                message = (
                    f"Binding `{binding.name}` now points to {binding.describe()}. "
                    f"{count} documents compiled from the previous location remain in the wiki"
                    f"{_until_replaced(previous, binding)}."
                )
            else:
                message = f"Binding `{binding.name}` saved ({binding.describe()})."
    except TimeoutError as exc:
        raise KbBusyError(BUSY_MESSAGE) from exc
    except portalocker.exceptions.LockException as exc:
        raise KbBusyError(BUSY_MESSAGE) from exc
    warning = plain_http_warning(binding)
    return f"{message}\n{warning}" if warning else message


def remove_binding(kb_dir: Path, name: str | None = None, *, entry_id: str | None = None) -> str:
    """Delete the binding record and its status. Wiki pages and ``raw/`` stay.

    ``entry_id`` of :func:`unusable_bindings` removes exactly that entry, whatever its name.
    ``KeyError`` when there is no such entry.
    """

    def wanted(item: object) -> bool:
        if entry_id is not None:
            return _entry_id(item) == entry_id
        return bool(name) and _name(item) == name

    try:
        with kb_lock(kb_dir / ".openkb", exclusive=True, timeout=LOCK_TIMEOUT_SECONDS):
            path = config_path(kb_dir)
            raw = _read_raw(path)
            items = raw.get("connectors")
            if not isinstance(items, list):
                items = []
            kept = [item for item in items if not wanted(item)]
            if len(kept) == len(items):
                raise KeyError(name)
            found = next(_name(item) for item in items if wanted(item))
            raw["connectors"] = kept
            save_config(path, raw)
            if found not in map(_name, kept):  # else the status belongs to another entry
                data = read_state(kb_dir)
                data.pop(found, None)
                atomic_write_json(state_path(kb_dir), data)
    except TimeoutError as exc:
        raise KbBusyError(BUSY_MESSAGE) from exc
    except portalocker.exceptions.LockException as exc:
        raise KbBusyError(BUSY_MESSAGE) from exc
    label = _shown(found) or "(no name)"
    return f"Removed binding `{label}`. Documents compiled from it remain in the wiki."
