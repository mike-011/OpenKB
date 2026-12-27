"""User-provided ``litellm:`` settings are applied verbatim onto the litellm module.

``litellm:`` in config.yaml is a free-form passthrough of LiteLLM module-level
globals (``drop_params``, ``modify_params``, ``ssl_verify``, ...).
``cli._apply_litellm_settings`` assigns each key onto the ``litellm`` module so
it takes effect process-wide for every call routed through LiteLLM. It warns,
without blocking, for a key the installed LiteLLM doesn't expose (typo / version
mismatch) and refuses to overwrite a LiteLLM *function*. Settings are sticky:
applied, never reset — see ``test_apply_is_sticky_not_reset``.
"""

from __future__ import annotations

import logging

import litellm
import pytest

from openkb.cli import _KNOWN_PROVIDER_KEYS, _apply_litellm_settings, _setup_llm_key
from openkb.config import get_extra_headers, get_parallel_tool_calls, get_timeout


@pytest.fixture(autouse=True)
def _restore_litellm_globals():
    """Snapshot and restore the litellm globals these tests mutate.

    setattr on the litellm module is process-wide, so without this an applied
    value would leak into every later test sharing the interpreter. ``api_key``
    is included because the end-to-end test exercises full ``_setup_llm_key``.
    """
    keys = ("drop_params", "modify_params", "ssl_verify", "api_key", "api_base")
    saved = {k: getattr(litellm, k) for k in keys}
    try:
        yield
    finally:
        for k, v in saved.items():
            setattr(litellm, k, v)


def test_apply_forwards_values_as_is_no_coercion():
    _apply_litellm_settings({"ssl_verify": False, "modify_params": True})
    assert litellm.ssl_verify is False
    assert litellm.modify_params is True


def test_apply_skips_only_the_unknown_key_with_a_warning(caplog):
    bogus = "definitely_not_a_litellm_setting_xyz"
    assert not hasattr(litellm, bogus)
    litellm.drop_params = False
    with caplog.at_level(logging.WARNING, logger="openkb.cli"):
        _apply_litellm_settings({bogus: 123, "drop_params": True})
    # Not silently created as a dead attribute…
    assert not hasattr(litellm, bogus)
    # …the user is told (on the logger, like the sibling resolvers)…
    assert bogus in caplog.text
    assert "ignoring it" in caplog.text
    # …and the known key next to it is applied.
    assert litellm.drop_params is True


def test_apply_refuses_to_overwrite_callable(caplog):
    """A key naming a LiteLLM *function* (hasattr is True) must NOT be clobbered
    — overwriting litellm.completion with a scalar would brick every later call.
    """
    assert callable(litellm.completion)
    with caplog.at_level(logging.WARNING, logger="openkb.cli"):
        _apply_litellm_settings({"completion": 5})
    assert callable(litellm.completion)  # untouched
    assert "completion" in caplog.text
    assert "function" in caplog.text


def test_apply_is_sticky_not_reset():
    """Documented contract: settings are applied, never reset. Applying {} after
    a real setting leaves the earlier value in place (it does NOT revert to the
    LiteLLM default) — unlike timeout/extra_headers. Pins the intentional
    process-wide stickiness so a future 'reset on empty' change is caught.
    """
    litellm.drop_params = False
    litellm.modify_params = True
    _apply_litellm_settings({"drop_params": True, "modify_params": False})
    _apply_litellm_settings({})  # a later config without a litellm: block
    assert litellm.drop_params is True  # stays set, not reset to default
    assert litellm.modify_params is False


def _write_kb_config(tmp_path, body: str):
    openkb_dir = tmp_path / ".openkb"
    openkb_dir.mkdir(parents=True)
    (openkb_dir / "config.yaml").write_text(body, encoding="utf-8")


def _isolate_env(monkeypatch):
    """Without keys in the environment, ``_setup_llm_key`` sets none in this process."""
    monkeypatch.delenv("LLM_API_KEY", raising=False)
    for key in _KNOWN_PROVIDER_KEYS:
        monkeypatch.delenv(key, raising=False)
    monkeypatch.delenv("OPENAI_API_BASE", raising=False)
    monkeypatch.delenv("OLLAMA_API_BASE", raising=False)


def test_litellm_block_routes_timeout_and_extra_headers_per_call(tmp_path, monkeypatch):
    """`timeout` / `extra_headers` inside the litellm: block route to the
    per-call stashes (not litellm module globals); the rest stay globals.
    """
    _isolate_env(monkeypatch)
    _write_kb_config(
        tmp_path,
        "model: gpt-4o-mini\n"
        "litellm:\n"
        "  timeout: 1200\n"
        "  drop_params: true\n"
        "  extra_headers:\n"
        "    Editor-Version: vscode/1.95.0\n",
    )
    litellm.drop_params = False
    _setup_llm_key(tmp_path)
    assert get_timeout() == 1200.0
    assert get_extra_headers() == {"Editor-Version": "vscode/1.95.0"}
    assert litellm.drop_params is True
    # timeout was routed per-call, NOT setattr'd onto the module: litellm.timeout
    # is still its function (a global 1200.0 would have replaced it).
    assert callable(litellm.timeout)


@pytest.mark.parametrize(
    ("body", "read", "expected"),
    [
        pytest.param("timeout: 900\n", get_timeout, 900.0, id="top-level-timeout"),
        pytest.param(
            "timeout: 30\nlitellm:\n  timeout: 1200\n",
            get_timeout,
            1200.0,
            id="timeout-in-the-block-wins",
        ),
        pytest.param(
            "extra_headers:\n  X-Top: toplevel\n"
            "litellm:\n  extra_headers:\n    X-Block: blockval\n",
            get_extra_headers,
            {"X-Block": "blockval"},
            id="headers-in-the-block-win",
        ),
        pytest.param(
            "extra_headers:\n  X-Top: toplevel\nlitellm:\n  extra_headers: {}\n",
            get_extra_headers,
            {},
            id="empty-headers-in-the-block-clear-the-top-level",
        ),
        # (value, was it set): without the key each agent builder applies its own default.
        pytest.param(
            "parallel_tool_calls: true\n",
            get_parallel_tool_calls,
            (True, True),
            id="parallel-tool-calls",
        ),
        pytest.param("", get_parallel_tool_calls, (None, False), id="no-parallel-tool-calls"),
    ],
)
def test_config_value_is_used_for_every_request(tmp_path, monkeypatch, body, read, expected):
    """The ``litellm:`` block is the current place; the top level still works."""
    _isolate_env(monkeypatch)
    _write_kb_config(tmp_path, "model: gpt-4o-mini\n" + body)
    _setup_llm_key(tmp_path)
    assert read() == expected
