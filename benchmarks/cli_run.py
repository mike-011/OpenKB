"""How the benchmarks run the ``openkb`` command: with settings of their own (#781).

``openkb init`` writes the new knowledge base into the global settings of the
user and makes it the default one, and every command reads the defaults and the
keys stored there. A benchmark must do neither.
"""

from __future__ import annotations

import os
import site
from pathlib import Path


def own_settings_env(home: Path) -> dict[str, str]:
    """The caller's environment, but with *home* as the home folder.

    OpenKB CE keeps its global settings in ``~/.config/openkb``. ``OPENKB_*``
    variables are left out: ``OPENKB_DIR`` would even send every command of the
    benchmark to the knowledge base it names. A key for the model server has to
    be in the environment (``LLM_API_KEY``).
    """
    home.mkdir(parents=True, exist_ok=True)
    env = {k: v for k, v in os.environ.items() if not k.upper().startswith("OPENKB_")}
    # An ``openkb`` from ``pip install --user`` must still find its packages.
    env.setdefault("PYTHONUSERBASE", site.getuserbase())
    env["HOME"] = env["USERPROFILE"] = str(home)
    env.setdefault("LLM_API_KEY", "bench-key")
    return env
