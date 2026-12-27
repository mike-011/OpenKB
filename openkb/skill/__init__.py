"""All skill-related code (generator, marketplace, agent runtime, validator,
workspace, evaluator) lives in this subpackage.

Today's only artifact type is ``skill``; the generator + marketplace
abstractions are nominally generic, but in v0.x they only serve skill
artifacts. If/when ppt / podcast / report targets land, factor the
generic primitives back out to ``openkb/<shared>/`` at that time.

This module also owns two single-source-of-truth helpers consumed by
every submodule:

* path construction — ``skill_dir`` / ``skills_root`` / ``skill_workspace_dir``
* SKILL.md frontmatter parsing — ``extract_frontmatter`` / ``load_frontmatter`` /
  ``extract_description``

Keeping them at the package root avoids both circular imports and the
"five files independently hardcode the same path" drift problem.
"""

from __future__ import annotations

import os
import re
from pathlib import Path

import yaml

__all__ = [
    "path_inside",
    "skills_root",
    "skill_dir",
    "skill_workspace_dir",
    "extract_frontmatter",
    "load_frontmatter",
    "extract_body",
    "extract_description",
]


def path_inside(root: Path, name: str) -> Path:
    """``root / name``; ``ValueError`` if this is not a place inside ``root``.

    The second line of defence behind the check of the name. It compares texts
    and follows no links. Like ``chat_session._session_file`` it is spelled with
    an anchored prefix, the form that the code scanner of the CI understands.
    """
    base = os.path.join(os.path.normpath(root), "")
    full = os.path.normpath(root / name)
    if not full.startswith(base):
        raise ValueError(f"Not a path inside {root.name}/: {name!r}")
    return root / full[len(base) :]


def skills_root(kb_dir: Path) -> Path:
    """``<kb>/output/skills`` — the directory holding every compiled skill."""
    return kb_dir / "output" / "skills"


def skill_dir(kb_dir: Path, skill_name: str) -> Path:
    """``<kb>/output/skills/<name>`` — one compiled skill's home."""
    return path_inside(skills_root(kb_dir), skill_name)


def skill_workspace_dir(kb_dir: Path, skill_name: str) -> Path:
    """``<kb>/output/skills/<name>-workspace`` — iteration history for a skill."""
    return path_inside(skills_root(kb_dir), f"{skill_name}-workspace")


_DESC_RE = re.compile(r"^description:\s*(.*?)\s*$", re.MULTILINE)


def _frontmatter_end(lines: list[str]) -> int | None:
    """The index of the closing ``---``. Like the opening one it may have spaces after it."""
    if not lines or lines[0].strip() != "---":
        return None
    return next((i for i, line in enumerate(lines[1:], 1) if line.rstrip() == "---"), None)


def extract_frontmatter(text: str) -> str | None:
    """Return the YAML body between the first two ``---`` lines, or ``None``.

    Canonical parser for SKILL.md frontmatter — every consumer in this
    package should route through here so edge cases (CRLF, missing close,
    body containing ``---``) behave identically across the validator,
    evaluator, marketplace, and workspace modules.
    """
    lines = text.splitlines()
    end = _frontmatter_end(lines)
    return None if end is None else "\n".join(lines[1:end])


def load_frontmatter(frontmatter: str) -> object:
    """The value of a YAML frontmatter; ``ValueError`` with the reason if it has none.

    Everything that reads a SKILL.md goes through here. For a wrong value PyYAML
    raises whatever its constructor hits, not a ``YAMLError``: ``ValueError`` for
    the date 2026-02-30, ``KeyError`` for ``!!bool x``, ``RecursionError`` for a
    list that is nested too deep.
    """
    try:
        return yaml.safe_load(frontmatter)
    except Exception as exc:
        raise ValueError(f"the frontmatter is not valid YAML: {exc}") from exc


def extract_body(text: str) -> str:
    """Return the body of a SKILL.md — everything after the closing ``---``.

    Uses the same line-anchored logic as :func:`extract_frontmatter` so a
    body that contains a standalone ``---`` (e.g. a Markdown horizontal
    rule) is preserved intact. Files without frontmatter return their
    full text unchanged.
    """
    lines = text.splitlines()
    end = _frontmatter_end(lines)
    return text if end is None else "\n".join(lines[end + 1 :])


def extract_description(skill_md: Path) -> str:
    """Return the ``description:`` value from a SKILL.md, or ``""``.

    Missing file, missing frontmatter, or missing field all return the
    empty string — callers that need to distinguish should check the file
    themselves first.
    """
    if not skill_md.is_file():
        return ""
    text = skill_md.read_text(encoding="utf-8", errors="replace")
    fm = extract_frontmatter(text)
    if fm is None:
        return ""
    try:
        meta = load_frontmatter(fm)
    except ValueError:
        meta = None
    if isinstance(meta, dict) and isinstance(meta.get("description"), str):
        return meta["description"].strip()
    m = _DESC_RE.search(fm)  # not valid YAML: take the line as it is
    return m.group(1).strip() if m else ""
