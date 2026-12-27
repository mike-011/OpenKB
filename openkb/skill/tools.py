"""Path-scoped write tool for the skill-create agent.

The agent reads the wiki with the tools of ``openkb.agent.tools``, the same
ones the query agent uses. This module holds its one write tool:

  * WRITE under skill root    — ``write_skill_file``

The helper enforces write boundaries at the Python level — every write
resolves its target path, then verifies it stays inside the skill root.
Path traversal (``..``) and absolute paths are rejected outright.
"""

from __future__ import annotations

from pathlib import Path


def write_skill_file(path: str, content: str, skill_root: str) -> str:
    """Write a file under the skill directory.

    Args:
        path: Path relative to *skill_root* (e.g. ``"SKILL.md"`` or
            ``"references/methodology.md"``). Absolute paths and ``..``
            traversal are rejected.
        content: File contents.
        skill_root: Absolute path to ``<kb>/output/skills/<name>``.
    """
    if path.startswith("/") or ".." in Path(path).parts:
        return "Access denied: only relative paths within the skill directory are allowed."
    root = Path(skill_root).resolve()
    full = (root / path).resolve()
    if not full.is_relative_to(root):
        return "Access denied: path escapes skill root."
    full.parent.mkdir(parents=True, exist_ok=True)
    full.write_text(content, encoding="utf-8")
    return f"Written: {path}"
