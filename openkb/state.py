from __future__ import annotations

import hashlib
import json
import logging
import unicodedata
from pathlib import Path, PurePosixPath

from openkb.locks import atomic_write_json

logger = logging.getLogger(__name__)


def _leads_out(metadata: dict) -> bool:
    """Whether a name or a path of the entry can lead to a file outside of the wiki or raw/."""
    doc_name = str(metadata.get("doc_name") or "")
    if doc_name and (Path(doc_name).name != doc_name or doc_name == ".."):
        return True
    records = (metadata, *metadata.get("names", ()))  # further names of the file (#874)
    keys = ("name", "raw_path", "source_path")
    paths = [Path(str(record.get(key) or "")) for record in records for key in keys]
    return any(path.is_absolute() or ".." in path.parts for path in paths)


def _only_safe(data: dict[str, dict], path: Path) -> dict[str, dict]:
    """The entries without those that lead out (#1093).

    The file can come with a knowledge base from somebody else. The commands build
    paths from its names to read, to write and to delete.
    """
    for file_hash in [key for key, metadata in data.items() if _leads_out(metadata)]:
        logger.warning(
            "%s: the entry %s is not used, because its name or path leads out of the "
            "knowledge base.",
            path,
            file_hash[:12],
        )
        del data[file_hash]
    return data


class HashRegistry:
    """Persistent registry mapping file SHA-256 hashes to metadata dicts."""

    def __init__(self, path: Path) -> None:
        self._path = path
        if path.exists():
            with path.open("r", encoding="utf-8") as fh:
                self._data: dict[str, dict] = _only_safe(json.load(fh), path)
        else:
            self._data = {}

    # ------------------------------------------------------------------
    # Query helpers
    # ------------------------------------------------------------------

    def is_known(self, file_hash: str) -> bool:
        """Return True if file_hash is already registered."""
        return file_hash in self._data

    def get(self, file_hash: str) -> dict | None:
        """Return metadata for file_hash, or None if not found."""
        return self._data.get(file_hash)

    def all_entries(self) -> dict[str, dict]:
        """Return a shallow copy of all hash -> metadata entries."""
        return dict(self._data)

    def get_by_path(self, path: str) -> dict | None:
        """Return metadata whose path/raw_path/source_path equals ``path``.

        ``path`` is a registry path string (posix, relative to the KB dir
        when inside it) as produced by ``converter._registry_path``. Entries
        written before the path index existed carry none of these fields and
        never match.
        """
        for metadata in self._data.values():
            if path in (
                metadata.get("path"),
                metadata.get("raw_path"),
                metadata.get("source_path"),
            ):
                return metadata
        return None

    @staticmethod
    def original_in_raw(metadata: dict) -> str | None:
        """Path of the user's file in raw/ when the add made a second, renamed copy.

        ``raw/my paper.md`` is kept next to ``raw/my-paper.md`` (``raw_path``).
        None when the document has only one file there.
        """
        path, raw_path = metadata.get("path"), metadata.get("raw_path")
        if not path or not raw_path or path == raw_path:
            return None
        if ".." in PurePosixPath(path).parts:
            return None
        in_raw = PurePosixPath(path).is_relative_to(PurePosixPath(raw_path).parent)
        return path if in_raw else None

    def kept_original(self, path: str) -> dict:
        """Metadata to carry over when the copy ``path`` of a pair was edited (#686).

        The user's file still has an older version. ``original_hash`` says which
        one, so that it is not taken for a new document.
        """
        for file_hash, metadata in self._data.items():
            if metadata.get("raw_path") == path and self.original_in_raw(metadata):
                return {
                    "path": metadata["path"],
                    "original_hash": metadata.get("original_hash", file_hash),
                }
        return {}

    def is_old_original(self, path: str, file_hash: str) -> bool:
        """True when ``path`` still has the older version noted by :meth:`kept_original`."""
        return any(
            metadata.get("path") == path and metadata.get("original_hash") == file_hash
            for metadata in self._data.values()
        )

    def find_legacy_by_stem(self, stem: str) -> tuple[str, dict] | None:
        """Find a pre-path-index entry matching ``stem``.

        Returns ``(file_hash, metadata)`` for an entry that has no truthy
        ``path`` (a missing or empty ``path`` is treated as unindexed) and
        whose ``doc_name`` — or, for even older entries lacking
        ``doc_name``, the stem of its ``name`` — equals ``stem``. When
        several legacy entries match (pre-fix registries can hold
        same-named entries), the first in insertion order is returned.
        Callers use the hash to backfill ``path`` via :meth:`add`. Returns
        None when every matching name is already path-indexed. The
        comparison is NFKC-normalized on both sides, so macOS NFD
        filenames match their NFC registry entries.
        """
        for file_hash, metadata in self._data.items():
            if metadata.get("path"):
                continue
            entry_name = metadata.get("doc_name") or Path(metadata.get("name", "")).stem
            if unicodedata.normalize("NFKC", entry_name) == unicodedata.normalize("NFKC", stem):
                return file_hash, metadata
        return None

    # ------------------------------------------------------------------
    # Mutation
    # ------------------------------------------------------------------

    def add(self, file_hash: str, metadata: dict) -> None:
        """Register file_hash with metadata and persist to disk."""
        self._data[file_hash] = metadata
        self._persist()

    def remove_by_doc_name(self, doc_name: str) -> bool:
        """Remove the entry whose metadata['doc_name'] matches. Returns True if removed."""
        for file_hash, meta in list(self._data.items()):
            if meta.get("doc_name") == doc_name:
                del self._data[file_hash]
                self._persist()
                return True
        return False

    def remove_by_hash(self, file_hash: str) -> bool:
        """Remove the entry keyed by ``file_hash``. Returns True if removed.

        Preferred over :meth:`remove_by_doc_name` when the caller already
        has the hash in hand — works regardless of whether the entry's
        metadata carries a ``doc_name`` field (legacy entries written
        before commit c504e26 do not).
        """
        if file_hash not in self._data:
            return False
        del self._data[file_hash]
        self._persist()
        return True

    # ------------------------------------------------------------------
    # Internal
    # ------------------------------------------------------------------

    def _persist(self) -> None:
        atomic_write_json(self._path, self._data)

    # ------------------------------------------------------------------
    # Static utility
    # ------------------------------------------------------------------

    @staticmethod
    def hash_file(path: Path) -> str:
        """Return the SHA-256 hex digest (64 chars) of the file at path."""
        h = hashlib.sha256()
        with path.open("rb") as fh:
            for chunk in iter(lambda: fh.read(65536), b""):
                h.update(chunk)
        return h.hexdigest()
