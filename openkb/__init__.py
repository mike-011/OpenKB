"""OpenKB package."""

import os

# litellm and pageindex call ``dotenv.load_dotenv`` when they are imported and take a
# ``.env`` above their own folder or above the current one. An ``OPENAI_API_BASE`` in such
# a file got the key of the knowledge base (#672). This switch of python-dotenv turns the
# call off. It stands here because this file runs before every other import of ours, late
# imports included, and child processes inherit it. Our own files are read with
# ``openkb.envfile.load_env_file``. Checked by tests/contract/test_dotenv_switch_contract.py.
os.environ["PYTHON_DOTENV_DISABLED"] = "1"

from importlib.metadata import PackageNotFoundError  # noqa: E402
from importlib.metadata import version as _version  # noqa: E402

from openkb.error_logins import install_error_hooks  # noqa: E402

# Before every other import, too: the Agents SDK and LiteLLM read the proxy variables
# while they are imported, and an address that cannot be read ends the program there.
install_error_hooks()

try:
    __version__ = _version("openkb")
except PackageNotFoundError:
    __version__ = "0.0.0+unknown"
