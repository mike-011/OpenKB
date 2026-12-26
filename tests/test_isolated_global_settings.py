"""No test reads or writes the developer's global settings (#649)."""

import subprocess
import sys
from pathlib import Path

from openkb import config
from openkb.connectors import credentials


def test_global_settings_paths_are_temporary(tmp_path_factory):
    base = tmp_path_factory.getbasetemp()
    for path in (
        config.GLOBAL_CONFIG_DIR,
        config.GLOBAL_CONFIG_PATH,
        config.GLOBAL_CONFIG_LOCK_PATH,
        credentials.GLOBAL_CONFIG_DIR,
    ):
        assert path.is_relative_to(base), path


def test_home_folder_is_temporary(tmp_path_factory):
    assert Path.home().is_relative_to(tmp_path_factory.getbasetemp())


def test_child_process_uses_temporary_global_settings(tmp_path_factory):
    code = "from openkb.config import GLOBAL_CONFIG_PATH as p; print(p)"
    result = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True, check=True
    )
    assert Path(result.stdout.strip()).is_relative_to(tmp_path_factory.getbasetemp())
