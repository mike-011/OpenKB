"""Python runs this file at the start of a process that a test has started (#957)."""

import importlib.util
from pathlib import Path

_spec = importlib.util.spec_from_file_location(
    "network_guard", Path(__file__).parents[1] / "__init__.py"
)
_guard = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_guard)
_guard.guard_this_process()
