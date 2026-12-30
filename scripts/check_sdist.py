#!/usr/bin/env python3
"""Compare a source archive (sdist) with git before it is published (#1017).

Fails when the archive holds a file that git does not track, except the files
that a build makes (``BUILT``). Tracked files that are not in the archive are
listed as a warning, except those left out on purpose (``LEFT_OUT``).

Run it in the checkout that the archive was built from:
    python scripts/check_sdist.py dist/openkb-0.7.0.tar.gz

Exit code: 0 the archive is clean, 1 it holds other files, 2 it cannot be checked.
"""

from __future__ import annotations

import argparse
import subprocess
import sys
import tarfile
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent

# Not in git, but they belong in a release.
BUILT = {"PKG-INFO", "openkb/_build_stamp", "openkb/_build_channel"}
BUILT_DIR = "openkb/web/"
# In git, but not in a release: `exclude` of the sdist in pyproject.toml.
LEFT_OUT = "examples/docs/"


def files_in_sdist(path: Path) -> set[str]:
    """Every entry that is not a folder, without the leading ``openkb-<version>/``."""
    with tarfile.open(path, "r:gz") as archive:
        return {m.name.partition("/")[2] or m.name for m in archive if not m.isdir()}


def tracked_files() -> set[str]:
    out = subprocess.run(["git", "ls-files", "-z"], cwd=REPO_ROOT, capture_output=True, check=True)
    names = out.stdout.decode("utf-8", "surrogateescape").split("\0")
    return {name for name in names if name}


def main() -> int:
    parser = argparse.ArgumentParser(description="Compare an sdist with the files git tracks.")
    parser.add_argument("sdist", type=Path)
    sdist = parser.parse_args().sdist
    try:
        shipped, tracked = files_in_sdist(sdist), tracked_files()
    except (OSError, tarfile.TarError, subprocess.CalledProcessError) as error:
        print(f"error: cannot check {sdist}: {error}", file=sys.stderr)
        return 2
    if not shipped or not tracked:
        print(f"error: cannot check {sdist}: no files in the archive or in git", file=sys.stderr)
        return 2

    missing = sorted(f for f in tracked - shipped if not f.startswith(LEFT_OUT))
    if missing:
        print(f"warning: {len(missing)} tracked files are not in {sdist.name}:")
        print("\n".join(f"  {name!r}" for name in missing))

    foreign = sorted(f for f in shipped - tracked - BUILT if not f.startswith(BUILT_DIR))
    if foreign:
        print(f"error: {len(foreign)} files in {sdist.name} are not in git:", file=sys.stderr)
        print("\n".join(f"  {name!r}" for name in foreign), file=sys.stderr)
        return 1
    print(f"{sdist.name}: {len(shipped)} files, all from git or from the build")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
