"""Say what a pull request changes: documentation only, or the build (#1018).

usage: ci_changes.py <base> <head>

Prints two lines for ``$GITHUB_OUTPUT``, each with ``true`` or ``false``.
``docs_only=true``: CI runs only the quick checks, so the list of documents is
short on purpose: a file that is not on it counts as code.
``build_changed=false``: no file of the build changed, so the jobs for Python
3.11 and 3.13 do not run the tests. Standard library only, because the job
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

# Files that decide what is installed or how the tests run. Some do not exist
# today; a new one would change the build, so it is on the list already.
# `.gitignore` is left out on purpose: the install does not read it, and the test
# that does gives the same answer on every Python version.
_BUILD = re.compile(
    r"\.github/.+"
    r"|scripts/.+"
    r"|tests/network_guard/.+"
    r"|(.+/)?conftest\.py"
    r"|pyproject\.toml|uv\.lock|uv\.toml|\.python-version"
    r"|setup\.py|setup\.cfg|hatch\.toml|hatch_build\.py"
    r"|\.?pytest\.ini|\.?pytest\.toml|tox\.ini"
)


def docs_only(paths: list[str]) -> bool:
    """True when there is a change and every changed file is a document."""
    return bool(paths) and all(_DOCUMENT.fullmatch(path) for path in paths)


def build_changed(paths: list[str]) -> bool:
    """True when a file of the build changed, and when the list of changes is empty."""
    return not paths or any(_BUILD.fullmatch(path) for path in paths)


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
    print(f"build_changed={str(build_changed(paths)).lower()}")
