"""Which documents of a knowledge base belong to which remote object, for a sync."""

from __future__ import annotations

from pathlib import Path

from openkb.connectors.backend import RemoteObject
from openkb.doc_names import all_names, move_name, release_exchanged
from openkb.locks import kb_ingest_lock
from openkb.state import HashRegistry


def is_added(registry: HashRegistry, identity: str) -> bool:
    """Whether a document came from the object ``identity``."""
    entries = registry.all_entries().values()
    return any(identity == record.get("path") for meta in entries for record in all_names(meta))


def is_elsewhere(kb_dir: Path, identity: str, path: Path) -> bool:
    """Whether the content of ``path`` is the one of another object or file."""
    registry = HashRegistry(kb_dir / ".openkb" / "hashes.json")
    meta = registry.get(HashRegistry.hash_file(path))
    if meta is None:
        return False
    return all(record.get("path") != identity for record in (meta, *meta.get("names", ())))


def take_over(kb_dir: Path, identity: str, path: Path, gone: set[str]) -> bool:
    """Give the document of an object that is gone to ``identity``, which has its content.

    That is a file that moved to another folder and kept its name (#1086).
    """
    if not gone:
        return False
    with kb_ingest_lock(kb_dir / ".openkb"):
        registry = HashRegistry(kb_dir / ".openkb" / "hashes.json")
        return move_name(registry, HashRegistry.hash_file(path), gone, identity)


def exchanged(kb_dir: Path, waiting: dict[str, tuple[RemoteObject, str]]) -> list[RemoteObject]:
    """The objects of ``waiting`` that can be added now: they have exchanged their texts (#1108)."""
    with kb_ingest_lock(kb_dir / ".openkb"):
        registry = HashRegistry(kb_dir / ".openkb" / "hashes.json")
        wanted = {identity: text for identity, (_, text) in waiting.items()}
        return [waiting[identity][0] for identity in release_exchanged(registry, wanted)]
