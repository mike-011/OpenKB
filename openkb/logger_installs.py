"""Keep LiteLLM from installing packages by itself for a logger (#972).

Three loggers of LiteLLM start ``python -m pip install <package>`` without a version at
the first model request when their package is missing. The settings of a knowledge base
must not install anything: such a logger is left out, one line names the package, and the
command goes on. With the package installed by the user the logger works as before.
"""

from __future__ import annotations

import importlib
import logging
import os

logger = logging.getLogger(__name__)

# logger: (module, name that LiteLLM imports from it, package that pip would install).
# Every ``pip install`` of the pinned LiteLLM on this computer is here, see
# tests/test_logger_installs.py.
_INSTALLS = {
    "sentry": ("sentry_sdk", None, "sentry-sdk"),
    "slack": ("slack_bolt", "App", "slack_bolt"),
    "supabase": ("supabase", None, "supabase"),
}
# LiteLLM sets up the loggers of these lists together, whichever list names them.
_LISTS = ("success_callback", "failure_callback", "input_callback")

_told: set[str] = set()


def without_installs(settings: dict) -> dict:
    """The ``litellm:`` *settings* without the loggers that LiteLLM would install.

    Says once per run which logger is left out and which package it needs.
    """
    result = dict(settings)
    for key in _LISTS:
        names = settings.get(key)
        if not isinstance(names, list):  # LiteLLM refuses every other form
            continue
        missing = [name for name in _INSTALLS if name in names and _would_install(name)]
        if not missing:
            continue
        result[key] = [name for name in names if name not in missing]
        for name in missing:
            if name not in _told:
                _told.add(name)
                logger.warning(
                    "The logger %s (litellm: %s in config.yaml) is left out: it needs the "
                    "package %s, and OpenKB CE does not install packages by itself. To use "
                    "the logger, install the package by hand.",
                    name,
                    key,
                    _INSTALLS[name][2],
                )
    return result


def _would_install(name: str) -> bool:
    if name == "sentry" and not os.environ.get("SENTRY_DSN"):
        return False  # LiteLLM does nothing without an address
    module, attribute, _ = _INSTALLS[name]
    try:  # the same import as in LiteLLM: a broken package counts as missing there
        found = importlib.import_module(module)
    except ImportError:
        return True
    return attribute is not None and not hasattr(found, attribute)
