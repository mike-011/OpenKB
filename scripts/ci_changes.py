"""Say whether a pull request changes documentation only (#1018).

usage: ci_changes.py <base> <head>

Prints ``docs_only=true`` or ``docs_only=false`` for ``$GITHUB_OUTPUT``. With
``true`` CI runs only the quick checks, so the list below is short on purpose:
a file that is not on it counts as code. Standard library only, because the job
installs nothing.
"""

from __future__ import annotations

import re
import subprocess
import sys

# Texts that no code reads at run time, and the files of the agents that work
# on this repository: `AGENTS/` holds their rules (`.md`) and their own helper
# scripts (`.py`) — nothing in `openkb/` imports them, they are not product
# code (#1177). Not on the list, although they look like documents: prompts
# and templates in `openkb/`, documents in `tests/` and `benchmarks/`, the
# example settings, `.env.example`, and all of `.github/`.
_DOCUMENT = re.compile(
    r"[^/]+\.md"
    r"|LICENSE"
    r"|AGENTS/.+\.(md|py)"
    r"|docs/.+\.(md|png|jpg|gif|svg)"
    r"|examples/.+\.md"
)


def docs_only(paths: list[str]) -> bool:
    """True when there is a change and every changed file is a document."""
    return bool(paths) and all(_DOCUMENT.fullmatch(path) for path in paths)


def changed_files(base: str, head: str) -> list[str]:
    # Without rename detection: a code file moved to `docs/` is listed at both places.
    command = ["git", "diff", "--name-only", "--no-renames", "-z", base, head]
    out = subprocess.run(command, check=True, capture_output=True, text=True).stdout
    return [path for path in out.split("\0") if path]


if __name__ == "__main__":
    paths = changed_files(*sys.argv[1:3])
    # `repr`: a name with a line break must not start a line of the log, where the
    # runner would read it as a command.
    print(f"{len(paths)} changed files", *map(repr, paths[:200]), sep="\n  ", file=sys.stderr)
    print(f"docs_only={str(docs_only(paths)).lower()}")
