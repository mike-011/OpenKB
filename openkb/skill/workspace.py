"""Workspace of a skill or deck — build beside the current version, keep history.

``<kb>/output/<kind>/<name>-workspace/`` belongs to ``<kb>/output/<kind>/<name>/``,
where ``kind`` is ``skills`` or ``decks``. It holds:

* ``draft/`` — the version a run is writing (:func:`new_draft`). The current
  version stays as it is until the run succeeded (#753).
* ``iteration-N/`` — the versions that were replaced. :func:`publish_draft`
  saves the current one there in the same step that puts the draft in its
  place. Numbers only increase, so no work is destroyed by a new compile.
* ``failed/`` — the last new version that was not good enough to replace the
  current one.

After the new skill is generated, :func:`write_diff` drops a
``diff.md`` inside the saved iteration capturing the structural delta
(description change, ref/script add/remove, SKILL.md line-count delta).
"""

from __future__ import annotations

import contextlib
import re
import shutil
from pathlib import Path
from typing import Iterator, Literal

import portalocker

from openkb.deck import deck_dir, deck_workspace_dir
from openkb.locks import flock, funlock, kb_ingest_lock
from openkb.mutation import snapshot_paths
from openkb.skill import extract_description, path_inside, skill_dir, skill_workspace_dir

__all__ = [
    "Kind",
    "OutputConflictError",
    "new_draft",
    "publish_draft",
    "keep_failed_draft",
    "save_iteration",
    "list_iterations",
    "restore_iteration",
    "write_diff",
]

Kind = Literal["skills", "decks"]


class OutputConflictError(RuntimeError):
    """The folder cannot be written now. Nothing was changed."""


class OutputExistsError(OutputConflictError):
    """The name is taken, and nobody asked to overwrite it."""


class OutputLinkError(OutputConflictError):
    """The folder is a link or leads out of the knowledge base."""


def _output_dir(kb_dir: Path, name: str, kind: Kind) -> Path:
    return skill_dir(kb_dir, name) if kind == "skills" else deck_dir(kb_dir, name)


def _workspace_dir(kb_dir: Path, name: str, kind: Kind) -> Path:
    if kind == "skills":
        return skill_workspace_dir(kb_dir, name)
    return deck_workspace_dir(kb_dir, name)


def _refuse_links(kb_dir: Path, target: Path) -> None:
    # The mutation journal covers real folders inside the knowledge base only.
    if target.is_symlink() or not target.resolve().is_relative_to(kb_dir.resolve()):
        place = target.relative_to(kb_dir).as_posix()
        raise OutputLinkError(
            f"{place} is a link or leads out of the knowledge base. Replace the link by a folder."
        )


# ---------------------------------------------------------------------------
# Draft: one run per name, away from the current version
# ---------------------------------------------------------------------------


@contextlib.contextmanager
def _one_run(kb_dir: Path, name: str, kind: Kind) -> Iterator[None]:
    """Refuse a second run for this name, in this process or in another one."""
    path = path_inside(kb_dir / ".openkb", f"output-{kind}-{name}.lock")
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a+", encoding="utf-8") as fh:
        try:
            flock(fh, exclusive=True, timeout=0)
        except portalocker.LockException as exc:
            raise OutputConflictError(
                f"Another run is writing output/{kind}/{name}/. Try again when it has ended."
            ) from exc
        try:
            yield
        finally:
            funlock(fh)


@contextlib.contextmanager
def new_draft(kb_dir: Path, name: str, kind: Kind, *, overwrite: bool) -> Iterator[Path]:
    """Yield an empty folder for the new version of ``output/<kind>/<name>/``.

    A folder that was not published when the block ends is removed.
    """
    target = _output_dir(kb_dir, name, kind)
    workspace = _workspace_dir(kb_dir, name, kind)
    with _one_run(kb_dir, name, kind):
        _refuse_links(kb_dir, target)
        if target.exists() and not overwrite:
            raise OutputExistsError(
                f"output/{kind}/{name}/ already exists. Choose another name, or repeat "
                f"the request with overwrite=true (the current version is saved first)."
            )
        draft = workspace / "draft"
        shutil.rmtree(draft, ignore_errors=True)  # of a run that was killed
        draft.mkdir(parents=True)
        try:
            yield draft
        finally:
            shutil.rmtree(draft, ignore_errors=True)
            with contextlib.suppress(OSError):
                workspace.rmdir()  # only if nothing else is in it


def publish_draft(kb_dir: Path, name: str, kind: Kind, draft: Path) -> Path | None:
    """Put ``draft`` in the place of the current version and save that one.

    Returns the saved iteration, or ``None`` if there was no current version.
    Both happen or none: an error is rolled back here, and a crash by the next
    process that takes the knowledge base lock.
    """
    target = _output_dir(kb_dir, name, kind)
    _refuse_links(kb_dir, target)
    with kb_ingest_lock(kb_dir / ".openkb"):
        snapshot = snapshot_paths(kb_dir, [target], operation=f"replace output/{kind}/{name}")
        try:
            snapshot.track_new([_next_iteration(kb_dir, name, kind)])
            saved = save_iteration(kb_dir, name, kind)
            if target.exists():
                shutil.rmtree(target)
            draft.rename(target)
            snapshot.mark_committed()
        except BaseException:
            if snapshot.rollback_best_effort() is None:
                snapshot.discard_best_effort()
            raise
        snapshot.discard_best_effort()
    return saved


def keep_failed_draft(kb_dir: Path, name: str, kind: Kind, draft: Path) -> Path:
    """Keep a draft that may not replace the current version, for the user to look at."""
    failed = _workspace_dir(kb_dir, name, kind) / "failed"
    if failed.exists():
        shutil.rmtree(failed)
    return draft.rename(failed)


_ITER_RE = re.compile(r"^iteration-(\d+)$")


def _iter_number(path: Path) -> int | None:
    m = _ITER_RE.match(path.name)
    return int(m.group(1)) if m else None


def list_iterations(kb_dir: Path, skill_name: str, kind: Kind = "skills") -> list[Path]:
    """List existing iteration directories for a skill, sorted by N ascending.

    Returns an empty list if the workspace doesn't exist.
    """
    ws = _workspace_dir(kb_dir, skill_name, kind)
    if not ws.is_dir():
        return []
    iters: list[tuple[int, Path]] = []
    for child in ws.iterdir():
        if not child.is_dir():
            continue
        n = _iter_number(child)
        if n is None:
            continue
        iters.append((n, child))
    iters.sort(key=lambda t: t[0])
    return [p for _, p in iters]


def _next_iteration(kb_dir: Path, name: str, kind: Kind) -> Path:
    existing = list_iterations(kb_dir, name, kind)
    next_n = (max((_iter_number(p) for p in existing), default=0) or 0) + 1
    return _workspace_dir(kb_dir, name, kind) / f"iteration-{next_n}"


def save_iteration(kb_dir: Path, skill_name: str, kind: Kind = "skills") -> Path | None:
    """Copy current ``<kb>/output/<kind>/<name>/`` to the next iteration slot.

    Returns the saved iteration path, or ``None`` if there's nothing to save
    (first compile of a new name, or a folder without any file).
    """
    src = _output_dir(kb_dir, skill_name, kind)
    if not any(p.is_file() for p in src.rglob("*")):
        return None

    dest = _next_iteration(kb_dir, skill_name, kind)
    dest.parent.mkdir(parents=True, exist_ok=True)
    shutil.copytree(src, dest)
    return dest


def restore_iteration(kb_dir: Path, skill_name: str, n: int | None = None) -> Path:
    """Restore an iteration as the current skill.

    If ``n`` is ``None``, restore the highest-numbered iteration. Raises
    ``FileNotFoundError`` if the requested iteration doesn't exist.

    Returns the path to the restored skill directory.
    """
    iters = list_iterations(kb_dir, skill_name)
    if not iters:
        raise FileNotFoundError(f"No iterations exist for skill {skill_name!r}.")

    if n is None:
        src = iters[-1]
    else:
        match = next(
            (p for p in iters if _iter_number(p) == n),
            None,
        )
        if match is None:
            raise FileNotFoundError(f"Iteration {n} not found for skill {skill_name!r}.")
        src = match

    # Publishing saves the current state before overwriting it — rollback is a
    # mutation too, and the workspace promise ("no work is destroyed") has to
    # hold in both directions. A user who edits files in chat then rolls back
    # gets those edits preserved as the next iteration, not silently lost.
    copy = src.parent / "restore"
    with kb_ingest_lock(kb_dir / ".openkb"):
        shutil.rmtree(copy, ignore_errors=True)
        shutil.copytree(src, copy)
        publish_draft(kb_dir, skill_name, "skills", copy)
    return _output_dir(kb_dir, skill_name, "skills")


# ---------------------------------------------------------------------------
# Diff
# ---------------------------------------------------------------------------


def _list_files(root: Path, subdir: str) -> set[str]:
    base = root / subdir
    if not base.is_dir():
        return set()
    return {str(p.relative_to(root)).replace("\\", "/") for p in base.rglob("*") if p.is_file()}


def _line_count(path: Path) -> int:
    if not path.is_file():
        return 0
    return len(path.read_text(encoding="utf-8", errors="replace").splitlines())


def write_diff(prev: Path, curr: Path, diff_path: Path) -> None:
    """Write a human-readable structural diff from ``prev`` to ``curr``.

    Covers:
      * description: line changes (from SKILL.md frontmatter)
      * files added/removed under ``references/`` and ``scripts/``
      * line-count delta on SKILL.md
    """
    prev_desc = extract_description(prev / "SKILL.md")
    curr_desc = extract_description(curr / "SKILL.md")

    prev_refs = _list_files(prev, "references")
    curr_refs = _list_files(curr, "references")
    prev_scripts = _list_files(prev, "scripts")
    curr_scripts = _list_files(curr, "scripts")

    added = sorted((curr_refs - prev_refs) | (curr_scripts - prev_scripts))
    removed = sorted((prev_refs - curr_refs) | (prev_scripts - curr_scripts))

    prev_lc = _line_count(prev / "SKILL.md")
    curr_lc = _line_count(curr / "SKILL.md")
    delta = curr_lc - prev_lc

    lines: list[str] = []
    lines.append(f"# Skill diff: {prev.name} -> current\n")

    lines.append("## description\n")
    if prev_desc == curr_desc:
        lines.append("_unchanged_\n")
    else:
        lines.append(f"- before: {' '.join(prev_desc.split()) or '(none)'}")
        lines.append(f"- after:  {' '.join(curr_desc.split()) or '(none)'}\n")

    lines.append("## files\n")
    if not added and not removed:
        lines.append("_no files added or removed_\n")
    else:
        for p in added:
            lines.append(f"- added: {p}")
        for p in removed:
            lines.append(f"- removed: {p}")
        lines.append("")

    lines.append("## SKILL.md line count\n")
    sign = "+" if delta >= 0 else ""
    lines.append(f"- before: {prev_lc} lines")
    lines.append(f"- after:  {curr_lc} lines ({sign}{delta})\n")

    diff_path.parent.mkdir(parents=True, exist_ok=True)
    diff_path.write_text("\n".join(lines), encoding="utf-8")
