"""OpenKB package."""

import os

# litellm and pageindex call ``dotenv.load_dotenv`` when they are imported and take a
# ``.env`` above their own folder or above the current one. An ``OPENAI_API_BASE`` in such
# a file got the key of the knowledge base (#672). This switch of python-dotenv turns the
# call off. It stands here because this file runs before every other import of ours, late
# imports included, and child processes inherit it. Our own files are read with
# ``openkb.envfile.load_env_file``. Checked by tests/contract/test_dotenv_switch_contract.py.
os.environ["PYTHON_DOTENV_DISABLED"] = "1"

# LiteLLM fetches some files on its own: a tokenizer from huggingface.co when it counts
# tokens for a Llama model (#984), its price list, and a list of headers for Claude. With
# this variable it uses the copies in its package, or an estimate. A value that is already
# set wins. The price list is loaded while LiteLLM is imported, so the variable is set
# here, like the switch above; for a tokenizer it is read at each count.
os.environ.setdefault("LITELLM_OFFLINE_MODE", "true")
# PageIndex has its own download of the price list. It looks only whether this variable is
# set when it is imported, whatever the value (#1025).
os.environ.setdefault("LITELLM_LOCAL_MODEL_COST_MAP", "True")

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
