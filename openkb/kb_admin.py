"""Knowledge-base admin operations: physically delete a KB + registry cleanup.

Kept out of config.py (which sits near the per-file line gate) because these
mutate the filesystem (``shutil.rmtree`` under the KB ingest lock) and the
global registry — side effects the otherwise-pure config-loading module avoids.

Imports the config MODULE (not names) so ``config.GLOBAL_CONFIG_PATH`` is read
at call time — a test that monkeypatches it (isolated global.yaml) must be
honored, which a by-value ``from openkb.config import GLOBAL_CONFIG_PATH`` would
silently break.
"""

from __future__ import annotations

import shutil
from collections.abc import Callable
from pathlib import Path

from openkb import config
from openkb.error_logins import shown_error
from openkb.locks import kb_ingest_lock


def unregister_kb(kb_path: Path) -> None:
    """Remove ``kb_path`` from the global registry (its ``known_kbs`` entry, any
    ``kb_aliases`` pointing at it, ``default_kb`` if it referenced it). Held
    under the global-config lock; a no-op for a never-registered path."""
    resolved = str(kb_path.resolve())
    with config._with_global_config_lock():
        gc = config._load_global_config_unlocked()
        changed = False
        known = gc.get("known_kbs")
        if isinstance(known, list):
            pruned = [k for k in known if k != resolved]
            if len(pruned) != len(known):
                gc["known_kbs"] = pruned
                changed = True
        aliases = gc.get("kb_aliases")
        if isinstance(aliases, dict):
            pruned_aliases = {a: p for a, p in aliases.items() if p != resolved}
            if len(pruned_aliases) != len(aliases):
                gc["kb_aliases"] = pruned_aliases
                changed = True
        if gc.get("default_kb") == resolved:
            del gc["default_kb"]
            changed = True
        if changed:
            config._atomic_yaml_dump(config.GLOBAL_CONFIG_PATH, gc)


# What OpenKB writes into a KB directory. `.openkb` is last: if a deletion fails
# half way, the folder should still be recognizable for as long as possible.
_KB_PARTS = (
    "raw",
    "output/skills",
    "output/decks",
    "output/visualize",
    ".claude-plugin/marketplace.json",
    "wiki",
    ".openkb",
)


def _remove_kb_files(kb_dir: Path) -> list[str]:
    """Delete what OpenKB created in ``kb_dir``; return the names of what stays.

    A KB can live in a folder with the user's own files (#576), so the folder
    itself goes only when nothing else is in it.
    """
    for part in _KB_PARTS:
        path = kb_dir / part
        if path.is_dir() and not path.is_symlink():
            shutil.rmtree(path)
        else:
            path.unlink(missing_ok=True)
    for parent in ("output", ".claude-plugin"):
        path = kb_dir / parent
        if path.is_dir() and not path.is_symlink() and not any(path.iterdir()):
            path.rmdir()
    # `.env` and `.gitignore` may be the user's own, so they stay with other files.
    left = sorted(entry.name for entry in kb_dir.iterdir())
    if set(left) <= {".env", ".gitignore"}:
        shutil.rmtree(kb_dir)
        return []
    return left


def cloud_uploads(kb_dir: Path) -> tuple[set[str], str | None]:
    """The PageIndex Cloud documents that go with the knowledge base, and why
    they could not be read (a broken knowledge base can still be deleted)."""
    from openkb.indexer import uploaded_documents

    try:
        return uploaded_documents(kb_dir), None
    except Exception as exc:
        return set(), shown_error(exc)


def _delete_local_kb(kb_dir: Path, before_removal: Callable[[], None]) -> list[str]:
    """Physically delete a KB and unregister it (irreversible; the CALLER
    confirms). Returns the names of the user's other files, which stay.

    An existing ``kb_dir`` MUST be a KB (``.openkb`` + ``wiki``) or
    :class:`ValueError` is raised and nothing removed; a ghost entry (directory
    already gone) is tolerated — nothing to delete, just unregistered.
    ``before_removal`` runs under the ingest lock, when no add is in flight.
    """
    kb_dir = kb_dir.resolve()
    left: list[str] = []
    if kb_dir.exists():
        if not config._is_kb_dir(kb_dir):
            raise ValueError(f"Refusing to delete: not a knowledge base directory: {kb_dir}")
        # Serialize against in-flight ingest/recompile by acquiring the ingest
        # lock as a BARRIER (it drains pending journals and waits out any active
        # mutation), then RELEASING it before rmtree. The lock file lives INSIDE
        # kb_dir and Windows cannot delete a still-open file, so it must not be
        # held during rmtree. Re-check existence in case a concurrent delete won
        # the race while we waited on the barrier.
        with kb_ingest_lock(kb_dir / ".openkb"):
            before_removal()
        if kb_dir.exists():
            left = _remove_kb_files(kb_dir)
    unregister_kb(kb_dir)
    return left


def delete_kb(kb_dir: Path, cloud_failed: list[str] | None = None) -> list[str]:
    """Delete a KB (see :func:`_delete_local_kb`), then the cloud documents that
    adds of it uploaded.

    They go only if the knowledge base is gone then, not when its deletion
    failed. Returns the names of the user's other files, which stay. The ids of
    the cloud documents that could not be deleted go into ``cloud_failed``.
    """
    from openkb.indexer import cloud_api_key, failed_cloud_deletes, release_cloud_documents

    kb_dir = kb_dir.resolve()
    uploaded: set[str] = set()
    api_key = ""

    def read_before_removal() -> None:
        # The key too: the ``.env`` of the knowledge base goes with it.
        nonlocal uploaded, api_key
        uploaded = cloud_uploads(kb_dir)[0]
        api_key = cloud_api_key(kb_dir) if uploaded else ""

    with failed_cloud_deletes() as failed:
        try:
            return _delete_local_kb(kb_dir, read_before_removal)
        finally:
            if uploaded and not (kb_dir / ".openkb").exists():
                release_cloud_documents(kb_dir, uploaded, api_key=api_key)
            if cloud_failed is not None:
                cloud_failed.extend(failed)
