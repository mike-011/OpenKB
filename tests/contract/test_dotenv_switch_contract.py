"""Contract: no library reads a ``.env`` file on its own under OpenKB CE (#672).

``openkb/__init__.py`` turns off ``dotenv.load_dotenv`` with
``PYTHON_DOTENV_DISABLED``, because ``litellm`` and ``pageindex`` call it when
they are imported. This test loads the real installed libraries and watches every
file they open. It fails when python-dotenv drops the switch, and when a library
finds another way to read a ``.env``.
"""

from __future__ import annotations

import importlib.util
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

pytestmark = pytest.mark.contract

_PROBE = """
import json, os, sys

opened = []

def watch(event, args):
    if event == "open" and str(args[0]).endswith(".env"):
        opened.append(str(args[0]))

sys.addaudithook(watch)

import openkb
import litellm, pageindex, pageindex.utils
import agents.extensions.models.litellm_model
import openkb.cli, openkb.api, openkb.indexer

by_libraries, opened[:] = list(opened), []
paths = [litellm.__file__, pageindex.__file__]

from openkb.envfile import load_env_file
from pathlib import Path

load_env_file(Path(".env"))
print(json.dumps({
    "paths": paths, "by_libraries": by_libraries, "by_us": opened,
    "value": os.environ.get("OPENKB_PROBE_672"),
}))
"""


def test_only_openkb_reads_env_files(tmp_path):
    # A virtual environment below a checkout with a .env, and a .env in the current folder.
    project = tmp_path / "project"
    site = project / ".venv" / "site"
    site.mkdir(parents=True)
    for name in ("litellm", "pageindex", "agents", "openkb"):
        spec = importlib.util.find_spec(name)
        assert spec is not None and spec.origin is not None
        (site / name).symlink_to(Path(spec.origin).parent, target_is_directory=True)
    here = tmp_path / "here"
    here.mkdir()
    (project / ".env").write_text("OPENKB_PROBE_672=checkout\n", encoding="utf-8")
    (here / ".env").write_text("OPENKB_PROBE_672=here\n", encoding="utf-8")
    script = tmp_path / "probe.py"
    script.write_text(_PROBE, encoding="utf-8")
    dropped = ("OPENKB_PROBE_672", "PYTHON_DOTENV_DISABLED", "LITELLM_MODE")
    env = {k: v for k, v in os.environ.items() if k not in dropped}
    env.update(HOME=str(tmp_path), PYTHONPATH=str(site))

    run = subprocess.run(
        [sys.executable, str(script)], cwd=here, env=env, capture_output=True, text=True
    )

    assert run.returncode == 0, run.stderr
    result = json.loads(run.stdout.splitlines()[-1])
    assert all(path.startswith(str(site)) for path in result["paths"])
    assert result["by_libraries"] == []
    # The same watch sees our own read, so the empty list above means something.
    assert result["by_us"] == [".env"]
    assert result["value"] == "here"
