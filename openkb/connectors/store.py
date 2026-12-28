"""The ``connectors`` list in ``.openkb/config.yaml``.

This is desired state. Sync status lives in :mod:`openkb.connectors.state`.
Config and state are updated in one ingest-lock hold so a replace cannot
leave the previous location's counts on the new binding.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

import portalocker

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
from openkb.locks import atomic_write_json, kb_lock
from openkb.state import HashRegistry


def config_path(kb_dir: Path) -> Path:
    return kb_dir / ".openkb" / "config.yaml"


def _read_raw(path: Path) -> dict[str, Any]:
    return read_mapping(path) if path.is_file() else {}


Binding = S3Binding | GDriveBinding | OneDriveBinding


def _field(item: dict[str, Any], key: str) -> str:
    """An empty value (``region:``) is no text ``None``."""
    value = item.get(key)
    return "" if value is None else str(value)


def _parse_or_raise(item: object) -> Binding:
    if not isinstance(item, dict):
        raise ValueError("The entry is not a mapping.")
    provider = item.get("provider")
    if provider == "s3":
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


def _shown(value: object) -> str:
    """For the list: one damaged entry must not make all of them unreadable (#977)."""
    return str(value or "").encode("utf-8", "backslashreplace").decode("utf-8")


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
                )
            )
    return found


def _count_remote_pages(kb_dir: Path, binding: Binding) -> int:
    registry = HashRegistry(kb_dir / ".openkb" / "hashes.json")
    needle = binding.page_prefix()
    count = 0
    for meta in registry.all_entries().values():
        path = meta.get("path")
        if isinstance(path, str) and path.startswith(needle):
            count += 1
    return count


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
                    f"{count} documents compiled from the previous location remain in the wiki."
                )
            else:
                message = f"Binding `{binding.name}` saved ({binding.describe()})."
    except TimeoutError as exc:
        raise KbBusyError(BUSY_MESSAGE) from exc
    except portalocker.exceptions.LockException as exc:
        raise KbBusyError(BUSY_MESSAGE) from exc
    warning = plain_http_warning(binding)
    return f"{message}\n{warning}" if warning else message


def remove_binding(kb_dir: Path, name: str) -> str:
    """Delete the binding record and its status. Wiki pages and ``raw/`` stay."""
    try:
        with kb_lock(kb_dir / ".openkb", exclusive=True, timeout=LOCK_TIMEOUT_SECONDS):
            path = config_path(kb_dir)
            raw = _read_raw(path)
            items = raw.get("connectors")
            if not isinstance(items, list):
                items = []
            kept = [
                item for item in items if not (isinstance(item, dict) and item.get("name") == name)
            ]
            if len(kept) == len(items):
                raise KeyError(name)
            raw["connectors"] = kept
            save_config(path, raw)
            data = read_state(kb_dir)
            data.pop(name, None)
            atomic_write_json(state_path(kb_dir), data)
    except TimeoutError as exc:
        raise KbBusyError(BUSY_MESSAGE) from exc
    except portalocker.exceptions.LockException as exc:
        raise KbBusyError(BUSY_MESSAGE) from exc
    return f"Removed binding `{name}`. Documents compiled from it remain in the wiki."
