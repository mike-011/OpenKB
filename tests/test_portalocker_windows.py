"""portalocker 4 made pywin32 optional; Windows shared locks still need it.

Without the ``win32`` extra every shared lock raises ImportError on Windows,
where CI does not run.
"""

import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_portalocker_is_installed_with_pywin32_on_windows():
    project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    (requirement,) = [d for d in project["project"]["dependencies"] if d.startswith("portalocker")]
    assert requirement.startswith("portalocker[win32]=="), requirement

    packages = tomllib.loads((ROOT / "uv.lock").read_text(encoding="utf-8"))["package"]
    (locked,) = [p for p in packages if p["name"] == "portalocker"]
    assert "pywin32" in [d["name"] for d in locked["optional-dependencies"]["win32"]]
