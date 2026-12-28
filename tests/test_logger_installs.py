"""LiteLLM installs no package for a logger that a knowledge base names (#972)."""

import logging
import re
import sys
import types
from pathlib import Path

import litellm
import pytest

from openkb import logger_installs
from openkb.logger_installs import without_installs

PACKAGES = {"sentry": "sentry-sdk", "slack": "slack_bolt", "supabase": "supabase"}
MODULES = {"sentry": "sentry_sdk", "slack": "slack_bolt", "supabase": "supabase"}


@pytest.fixture(autouse=True)
def no_packages(monkeypatch):
    """None of the packages is there, also on a computer that has them."""
    for module in MODULES.values():
        monkeypatch.setitem(sys.modules, module, None)
    monkeypatch.setenv("SENTRY_DSN", "https://key@errors.example.org/1")
    monkeypatch.setattr(logger_installs, "_told", set())


def _install(monkeypatch, name):
    module = types.ModuleType(MODULES[name])
    module.App = object
    monkeypatch.setitem(sys.modules, MODULES[name], module)


@pytest.mark.parametrize("key", ["success_callback", "failure_callback", "input_callback"])
@pytest.mark.parametrize("name", PACKAGES)
def test_a_logger_without_its_package_is_left_out_and_named_once(caplog, key, name):
    settings = {key: ["langsmith", name], "drop_params": True}
    with caplog.at_level(logging.WARNING, logger="openkb"):
        for _ in range(2):
            assert without_installs(settings) == {key: ["langsmith"], "drop_params": True}
    assert settings[key] == ["langsmith", name]  # the settings of the caller stay
    (line,) = [record.getMessage() for record in caplog.records]
    assert line == (
        f"The logger {name} (litellm: {key} in config.yaml) is left out: it needs the package "
        f"{PACKAGES[name]}, and OpenKB CE does not install packages by itself. To use the "
        "logger, install the package by hand."
    )


@pytest.mark.parametrize("name", PACKAGES)
def test_a_logger_with_its_package_stays(monkeypatch, caplog, name):
    _install(monkeypatch, name)
    settings = {"success_callback": [name]}
    assert without_installs(settings) == settings and caplog.records == []


def test_a_package_that_litellm_cannot_use_counts_as_missing(monkeypatch):
    """LiteLLM imports ``App`` from ``slack_bolt`` and installs when that fails."""
    monkeypatch.setitem(sys.modules, "slack_bolt", types.ModuleType("slack_bolt"))
    assert without_installs({"success_callback": ["slack"]}) == {"success_callback": []}


def test_sentry_without_an_address_starts_nothing(monkeypatch, caplog):
    monkeypatch.delenv("SENTRY_DSN")
    settings = {"failure_callback": ["sentry"]}
    assert without_installs(settings) == settings and caplog.records == []


@pytest.mark.parametrize(
    "settings",
    [
        {},
        {"callbacks": ["sentry", "slack", "supabase"]},  # LiteLLM sets nothing up here
        {"success_callback": ["langsmith", "s3"]},
        {"success_callback": "supabase"},  # LiteLLM refuses the request itself
        {"success_callback": None},
        {"success_callback": [["supabase"], {"slack": True}, 5]},
    ],
)
def test_all_other_settings_stay_as_they_are(caplog, settings):
    assert without_installs(settings) == settings and caplog.records == []


def test_every_install_of_litellm_is_known():
    """Fails when a new LiteLLM starts ``pip`` in another place: look at it then."""
    root = Path(litellm.__file__).parent
    starts = re.compile(r"""subprocess\.\w+\([^)]*["']pip["'][^)]*["']([\w.-]+)["']""", re.S)
    found = {}
    for path in root.rglob("*.py"):
        text = path.read_text(encoding="utf-8")
        if names := starts.findall(text):
            found[path.relative_to(root).as_posix()] = names
    assert found == {
        "integrations/supabase.py": ["supabase"],
        "litellm_core_utils/litellm_logging.py": ["sentry_sdk", "slack_bolt"],
        # For a skill, inside a container; OpenKB CE does not use it.
        "llms/litellm_proxy/skills/sandbox_executor.py": ["-r"],
    }
