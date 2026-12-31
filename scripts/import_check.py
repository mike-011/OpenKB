"""Find code that this Python cannot load (#1018).

usage: import_check.py [<root>]

Byte-compiles every ``.py`` file in ``openkb/``, ``tests/`` and ``scripts/``,
then imports every module of ``openkb``. CI runs it on the lowest and the
highest supported Python, also when it does not run the tests there. It exits
with 1 and names each broken file or module. Standard library only.
"""

from __future__ import annotations

import importlib
import os
import sys
from pathlib import Path

# Packages of the extras that the job does not install (s3, gdrive, onedrive).
# Only "this exact module is not there" is allowed. Any other import error fails.
# The rest of a module after such an import is not checked here; the job
# `contract-extras` installs the packages of two of them, gdrive and onedrive.
_OPTIONAL = {
    "boto3",
    "botocore",
    "google",
    "google.auth",
    "google.oauth2",
    "googleapiclient",
    "msal",
}


def _module_name(relative: Path) -> str:
    parts = relative.with_suffix("").parts
    return ".".join(parts[:-1] if parts[-1] == "__init__" else parts)


def check(root: Path) -> list[str]:
    """One line for each file that does not compile and module that does not import."""
    broken = []
    modules = []
    for folder in ("openkb", "tests", "scripts"):
        for path in sorted((root / folder).rglob("*.py")):
            relative = path.relative_to(root)
            try:
                # `compile` writes no file. `dont_inherit`: no `__future__` of this script.
                compile(path.read_bytes(), str(path), "exec", dont_inherit=True)
            except (SyntaxError, ValueError) as error:
                broken.append(f"{relative}: {type(error).__name__}: {error}")
                continue
            # `__main__` starts the program on import, so it is only compiled.
            if folder == "openkb" and path.name != "__main__.py":
                modules.append(_module_name(relative))
    if not modules:
        return [*broken, f"no module found in {root / 'openkb'}"]

    sys.path.insert(0, str(root))
    # LiteLLM would else download its price list when it is imported.
    os.environ.setdefault("LITELLM_LOCAL_MODEL_COST_MAP", "True")
    for name in modules:
        try:
            importlib.import_module(name)
        # `SystemExit`: a module that calls `sys.exit(0)` would end the check as passed.
        except (Exception, SystemExit) as error:
            if isinstance(error, ModuleNotFoundError) and error.name in _OPTIONAL:
                print(f"skipped {name}: the optional package {error.name} is not installed")
                continue
            broken.append(f"{name}: {type(error).__name__}: {error}")
    print(f"{len(modules)} modules tried")
    return broken


if __name__ == "__main__":
    default = Path(__file__).resolve().parents[1]
    problems = check(Path(sys.argv[1]).resolve() if sys.argv[1:] else default)
    print(sys.version)
    if problems:
        print("BROKEN:", *problems, sep="\n  ")
        sys.exit(1)
