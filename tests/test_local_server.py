"""Tests for local LLM server auto-detect (#49) and its bundle wire.

Hardened for #238: the probe is gated (an explicitly local model or the
``OPENKB_LOCAL_AUTODETECT`` opt-in, never alongside a cloud credential) and a
probe response body must validate as the probed service's shape — a bare
HTTP 200 from any local process is no longer accepted.
"""

from __future__ import annotations

import os
import urllib.error

import openkb.config as config
import openkb.local_server as ls

_OLLAMA_VERSION_BODY = b'{"version": "0.11.4"}'
_MODELS_BODY = b'{"object": "list", "data": [{"id": "llama3.2:1b", "object": "model"}]}'


class _FakeResp:
    def __init__(self, status: int = 200, body: bytes = b""):
        self.status = status
        self._body = body

    def read(self, size: int = -1) -> bytes:
        return self._body if size < 0 else self._body[:size]

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


def _clear_cache():
    ls._PROBE_CACHE.clear()


def _service_body(url: str) -> bytes:
    """The body a probe path gets when the expected service really answers."""
    return _OLLAMA_VERSION_BODY if url.endswith("/api/version") else _MODELS_BODY


class TestDetectLocalApiBase:
    def test_first_answering_base_wins(self, monkeypatch):
        """Re-contracted for #238: 200 alone is not enough — the body must
        validate as the probed service's shape. Each probe gets its service's
        real body here; the rejection tests below pin down what is refused."""
        _clear_cache()
        monkeypatch.setattr(
            "openkb.local_server.urllib.request.urlopen",
            lambda url, timeout: _FakeResp(200, _service_body(url)),
        )
        assert ls.detect_local_api_base(use_cache=False) == "http://127.0.0.1:11434"

    def test_failures_are_skipped(self, monkeypatch):
        _clear_cache()
        seen: list[str] = []

        def fake(url, timeout):
            seen.append(url)
            if ":8080" in url:
                return _FakeResp(200, _service_body(url))
            raise urllib.error.URLError("refused")

        monkeypatch.setattr("openkb.local_server.urllib.request.urlopen", fake)
        assert ls.detect_local_api_base(use_cache=False) == "http://127.0.0.1:8080"
        assert len(seen) == 3

    def test_none_when_nothing_answers(self, monkeypatch):
        _clear_cache()
        monkeypatch.setattr(
            "openkb.local_server.urllib.request.urlopen",
            lambda url, timeout: (_ for _ in ()).throw(urllib.error.URLError("nope")),
        )
        assert ls.detect_local_api_base(use_cache=False) is None

    def test_rejects_200_with_html_body(self, monkeypatch):
        """#238: any local process answering 200 must not be accepted — a
        non-LLM body (e.g. another local HTTP server's index page) fails
        validation on every probe path."""
        _clear_cache()
        monkeypatch.setattr(
            "openkb.local_server.urllib.request.urlopen",
            lambda url, timeout: _FakeResp(200, b"<html><body>hi</body></html>"),
        )
        assert ls.detect_local_api_base(use_cache=False) is None

    def test_rejects_200_with_non_dict_json(self, monkeypatch):
        _clear_cache()
        monkeypatch.setattr(
            "openkb.local_server.urllib.request.urlopen",
            lambda url, timeout: _FakeResp(200, b'["not", "a", "service"]'),
        )
        assert ls.detect_local_api_base(use_cache=False) is None

    def test_rejects_version_endpoint_without_version(self, monkeypatch):
        """The /api/version probe must look like Ollama's version response."""
        _clear_cache()
        monkeypatch.setattr(
            "openkb.local_server.urllib.request.urlopen",
            lambda url, timeout: _FakeResp(200, b'{"detail": "not ollama"}'),
        )
        assert ls.detect_local_api_base(use_cache=False) is None

    def test_rejects_wrong_service_shape_for_probe_path(self, monkeypatch):
        """Each probe path validates against its own service's shape: a model
        list at /api/version and a version object at /v1/models both fail."""
        _clear_cache()

        def fake(url, timeout):
            if url.endswith("/api/version"):
                return _FakeResp(200, _MODELS_BODY)
            return _FakeResp(200, _OLLAMA_VERSION_BODY)

        monkeypatch.setattr("openkb.local_server.urllib.request.urlopen", fake)
        assert ls.detect_local_api_base(use_cache=False) is None

    def test_rejects_models_body_without_model_ids(self, monkeypatch):
        _clear_cache()
        monkeypatch.setattr(
            "openkb.local_server.urllib.request.urlopen",
            lambda url, timeout: _FakeResp(
                200, b'{"object": "list", "data": [{"object": "model"}]}'
            ),
        )
        assert ls.detect_local_api_base(use_cache=False) is None

    def test_rejects_empty_models_list(self, monkeypatch):
        _clear_cache()
        monkeypatch.setattr(
            "openkb.local_server.urllib.request.urlopen",
            lambda url, timeout: _FakeResp(200, b'{"object": "list", "data": []}'),
        )
        assert ls.detect_local_api_base(use_cache=False) is None

    def test_skips_invalid_body_and_takes_next_valid(self, monkeypatch):
        _clear_cache()

        def fake(url, timeout):
            if ":11434" in url:
                return _FakeResp(200, b'{"version": ""}')
            if ":8081" in url:
                raise urllib.error.URLError("refused")
            return _FakeResp(200, _MODELS_BODY)

        monkeypatch.setattr("openkb.local_server.urllib.request.urlopen", fake)
        assert ls.detect_local_api_base(use_cache=False) == "http://127.0.0.1:8080"

    def test_rejects_oversized_body(self, monkeypatch):
        """The probe body read is bounded; an over-long body cannot pass."""
        _clear_cache()
        big = b'{"version": "0.11.4", "pad": "' + b"x" * 300_000 + b'"}'
        monkeypatch.setattr(
            "openkb.local_server.urllib.request.urlopen",
            lambda url, timeout: _FakeResp(200, big),
        )
        assert ls.detect_local_api_base(use_cache=False) is None


class TestProbeAllowed:
    """#238 probe policy: only an explicitly local setup, never with a cloud
    credential. These exercise the policy gate directly."""

    def test_default_cloud_model_without_opt_in(self):
        assert ls.probe_allowed("gpt-5.4", None, ()) is False

    def test_explicitly_local_model_allows_probe(self):
        assert ls.probe_allowed("ollama_chat/llama3.2:1b", None, ()) is True

    def test_litellm_prefixed_local_model_allows_probe(self):
        assert ls.probe_allowed("litellm/ollama/gemma4:12b", None, ()) is True

    def test_opt_in_env_allows_probe(self):
        assert ls.probe_allowed("gpt-5.4", "1", ()) is True

    def test_opt_in_accepts_common_truthy_spellings(self):
        for flag in ("1", "true", "True", "yes", "on"):
            assert ls.probe_allowed("gpt-5.4", flag, ()) is True, flag

    def test_unrecognized_opt_in_value_fails_closed(self):
        assert ls.probe_allowed("gpt-5.4", "maybe", ()) is False

    def test_cloud_credential_suppresses_probe(self):
        sources = ({"OPENAI_API_KEY": "cloud-key-example"},)
        assert ls.probe_allowed("ollama_chat/llama3.2:1b", None, sources) is False

    def test_cloud_credential_beats_opt_in(self):
        """Never pair a probed base with a cloud key: the opt-in does not
        override a cloud credential."""
        sources = ({"ANTHROPIC_API_KEY": "cloud-key-example"},)
        assert ls.probe_allowed("ollama_chat/llama3.2:1b", "1", sources) is False

    def test_empty_credential_values_are_unset(self):
        sources = ({"OPENAI_API_KEY": ""}, {"ANTHROPIC_API_KEY": None})
        assert ls.probe_allowed("ollama_chat/llama3.2:1b", None, sources) is True

    def test_non_key_vars_do_not_suppress(self):
        sources = ({"OPENKB_API_TOKEN": "tok", "AWS_ACCESS_KEY_ID": "id"},)
        assert ls.probe_allowed("ollama_chat/llama3.2:1b", None, sources) is True


class TestCredentialSets:
    """#389: which variables count as a cloud credential for the gate."""

    def test_non_llm_api_keys_do_not_suppress(self):
        """OpenKB's own PageIndex key and the local provider's own key are
        not cloud LLM credentials: with them set a local setup still probes."""
        for name in ("PAGEINDEX_API_KEY", "OLLAMA_API_KEY"):
            sources = ({name: "example-value"},)
            assert ls.probe_allowed("ollama_chat/llama3.2:1b", None, sources) is True, name
            assert ls.probe_allowed("gpt-5.4", "1", sources) is True, name

    def test_exempt_names_are_an_explicit_allowlist(self):
        assert frozenset({"PAGEINDEX_API_KEY", "OLLAMA_API_KEY"}) == ls.NON_CLOUD_API_KEYS

    def test_llm_api_key_still_counts_as_a_cloud_credential(self):
        """LLM_API_KEY is the user's real provider key, not a placeholder."""
        sources = ({"LLM_API_KEY": "cloud-key-example"},)
        assert ls.probe_allowed("ollama_chat/llama3.2:1b", "1", sources) is False

    def test_cloud_credentials_without_the_api_key_suffix_suppress(self):
        """The reverse gap: secrets and tokens not named ``*_API_KEY``."""
        for name in (
            "AWS_SECRET_ACCESS_KEY",
            "AWS_SESSION_TOKEN",
            "HF_TOKEN",
            "AZURE_AD_TOKEN",
            "GOOGLE_APPLICATION_CREDENTIALS",
        ):
            assert name in ls.CLOUD_CREDENTIAL_VARS, name
            sources = ({}, {name: "example-value"})
            assert ls.probe_allowed("ollama_chat/llama3.2:1b", None, sources) is False, name
            assert ls.probe_allowed("ollama_chat/llama3.2:1b", "1", sources) is False, name

    def test_blocking_credentials_lists_names_only(self):
        sources = (
            {"OPENAI_API_KEY": "cloud-key-example", "PAGEINDEX_API_KEY": "pi-example"},
            {"HF_TOKEN": "token-example", "ANTHROPIC_API_KEY": ""},
            {"OPENAI_API_KEY": "another-example"},
        )
        assert ls.blocking_credentials(sources) == ["HF_TOKEN", "OPENAI_API_KEY"]


class TestBlockedProbeIsLogged:
    """#389: a blocked probe used to be silent — the model was just not found."""

    @staticmethod
    def _no_probe(monkeypatch):
        def explode(*args, **kwargs):
            raise AssertionError("probe must not run in this configuration")

        monkeypatch.setattr("openkb.local_server.detect_local_api_base", explode)

    def _detect(self, **overrides):
        ls._LOGGED_BLOCKS.clear()
        kwargs = {
            "model": "ollama_chat/llama3.2:1b",
            "autodetect": None,
            "env_sources": ({"OPENAI_API_KEY": "cloud-key-example"},),
        }
        kwargs.update(overrides)
        return ls.detect_local_api_base_if_allowed(**kwargs)

    def test_blocked_probe_logs_the_variable_name_and_the_way_out(self, monkeypatch, caplog):
        self._no_probe(monkeypatch)
        with caplog.at_level("WARNING", logger="openkb.local_server"):
            assert self._detect() is None

        assert len(caplog.records) == 1
        message = caplog.records[0].getMessage()
        assert "OPENAI_API_KEY" in message
        assert "OPENAI_API_BASE" in message  # how to point at the local server
        assert "cloud-key-example" not in message  # never the value

    def test_blocked_opt_in_says_the_opt_in_does_not_override(self, monkeypatch, caplog):
        self._no_probe(monkeypatch)
        with caplog.at_level("WARNING", logger="openkb.local_server"):
            assert self._detect(model="gpt-5.4", autodetect="1") is None

        message = caplog.records[0].getMessage()
        assert "OPENKB_LOCAL_AUTODETECT" in message
        assert "does not override" in message

    def test_blocked_probe_is_logged_once_per_process(self, monkeypatch, caplog):
        self._no_probe(monkeypatch)
        with caplog.at_level("WARNING", logger="openkb.local_server"):
            self._detect()
            for _ in range(3):
                ls.detect_local_api_base_if_allowed(
                    model="ollama_chat/llama3.2:1b",
                    autodetect=None,
                    env_sources=({"OPENAI_API_KEY": "cloud-key-example"},),
                )

        assert len(caplog.records) == 1

    def test_nothing_is_logged_when_no_probe_was_wanted(self, monkeypatch, caplog):
        """A cloud model without the opt-in never asked for a probe."""
        self._no_probe(monkeypatch)
        with caplog.at_level("DEBUG", logger="openkb.local_server"):
            assert self._detect(model="gpt-5.4") is None

        assert caplog.records == []


class TestBundleWire:
    def _isolate(self, monkeypatch, tmp_path):
        gdir = tmp_path / "global"
        monkeypatch.setattr(config, "GLOBAL_CONFIG_DIR", gdir)
        monkeypatch.setattr(config, "GLOBAL_CONFIG_PATH", gdir / "global.yaml")
        monkeypatch.delenv("LLM_API_KEY", raising=False)
        monkeypatch.delenv("OPENAI_API_BASE", raising=False)
        monkeypatch.delenv("OLLAMA_API_BASE", raising=False)
        monkeypatch.delenv("LLM_API_BASE", raising=False)
        monkeypatch.delenv("OPENKB_LOCAL_AUTODETECT", raising=False)
        # Any *_API_KEY left in the runner's environment would suppress the
        # probe (#238 policy) — scrub every one so these tests do not depend
        # on the host environment.
        for var in list(os.environ):
            if var.endswith("_API_KEY") or var in ls.CLOUD_CREDENTIAL_VARS:
                monkeypatch.delenv(var)
        ls._LOGGED_BLOCKS.clear()
        kb = tmp_path / "kb"
        (kb / ".openkb").mkdir(parents=True)
        return kb

    @staticmethod
    def _no_probe(monkeypatch):
        def explode(*args, **kwargs):
            raise AssertionError("probe must not run in this configuration")

        monkeypatch.setattr("openkb.local_server.detect_local_api_base", explode)

    def test_no_probe_for_default_model_without_opt_in(self, monkeypatch, tmp_path):
        """Re-contracted for #238 (was test_detected_base_injected_when_nothing_configured):
        "nothing configured" is not enough — a cloud model without the opt-in
        must not trigger the probe."""
        kb = self._isolate(monkeypatch, tmp_path)
        self._no_probe(monkeypatch)
        bundle = config.resolve_credential_bundle(kb)
        assert bundle.base_url is None

    def test_probe_runs_for_explicitly_local_model(self, monkeypatch, tmp_path):
        kb = self._isolate(monkeypatch, tmp_path)
        (kb / ".openkb" / "config.yaml").write_text(
            "model: ollama_chat/llama3.2:1b\n", encoding="utf-8"
        )
        monkeypatch.setattr(
            "openkb.local_server.detect_local_api_base",
            lambda **_kwargs: "http://127.0.0.1:11434",
        )
        bundle = config.resolve_credential_bundle(kb)
        assert bundle.base_url == "http://127.0.0.1:11434"

    def test_local_model_via_global_config_allows_probe(self, monkeypatch, tmp_path):
        """The effective (global-layered) model counts, matching how the CLI
        resolves its model."""
        kb = self._isolate(monkeypatch, tmp_path)
        config.save_global_config({"model": "ollama/llama3.2:1b"})
        monkeypatch.setattr(
            "openkb.local_server.detect_local_api_base",
            lambda **_kwargs: "http://127.0.0.1:11434",
        )
        bundle = config.resolve_credential_bundle(kb)
        assert bundle.base_url == "http://127.0.0.1:11434"

    def test_probe_runs_behind_opt_in_env(self, monkeypatch, tmp_path):
        kb = self._isolate(monkeypatch, tmp_path)
        monkeypatch.setenv("OPENKB_LOCAL_AUTODETECT", "1")
        monkeypatch.setattr(
            "openkb.local_server.detect_local_api_base",
            lambda **_kwargs: "http://127.0.0.1:8080",
        )
        bundle = config.resolve_credential_bundle(kb)
        assert bundle.base_url == "http://127.0.0.1:8080"

    def test_no_probe_when_only_openai_key_set(self, monkeypatch, tmp_path):
        """#238 core repro: a user with only OPENAI_API_KEY counts as
        configured — the probe must not run and hand their key and document
        text to whatever answers on a probe port."""
        kb = self._isolate(monkeypatch, tmp_path)
        monkeypatch.setenv("OPENAI_API_KEY", "cloud-key-example")
        self._no_probe(monkeypatch)
        bundle = config.resolve_credential_bundle(kb)
        assert bundle.base_url is None

    def test_no_probe_when_only_anthropic_key_set(self, monkeypatch, tmp_path):
        kb = self._isolate(monkeypatch, tmp_path)
        monkeypatch.setenv("ANTHROPIC_API_KEY", "cloud-key-example")
        self._no_probe(monkeypatch)
        bundle = config.resolve_credential_bundle(kb)
        assert bundle.base_url is None

    def test_no_probe_when_cloud_key_in_kb_dotenv(self, monkeypatch, tmp_path):
        kb = self._isolate(monkeypatch, tmp_path)
        (kb / ".env").write_text("OPENAI_API_KEY=cloud...ample\n", encoding="utf-8")
        self._no_probe(monkeypatch)
        bundle = config.resolve_credential_bundle(kb)
        assert bundle.base_url is None

    def test_no_probe_even_with_opt_in_when_cloud_key_set(self, monkeypatch, tmp_path):
        kb = self._isolate(monkeypatch, tmp_path)
        monkeypatch.setenv("OPENKB_LOCAL_AUTODETECT", "1")
        monkeypatch.setenv("ANTHROPIC_API_KEY", "cloud-key-example")
        self._no_probe(monkeypatch)
        bundle = config.resolve_credential_bundle(kb)
        assert bundle.base_url is None

    def test_no_probe_when_key_configured(self, monkeypatch, tmp_path):
        kb = self._isolate(monkeypatch, tmp_path)
        monkeypatch.setenv("LLM_API_KEY", "sk-test")
        self._no_probe(monkeypatch)
        bundle = config.resolve_credential_bundle(kb)
        assert bundle.base_url is None

    def test_no_probe_when_base_configured(self, monkeypatch, tmp_path):
        kb = self._isolate(monkeypatch, tmp_path)
        monkeypatch.setenv("OPENAI_API_BASE", "https://cloud.example/v1")
        self._no_probe(monkeypatch)
        bundle = config.resolve_credential_bundle(kb)
        assert bundle.base_url == "https://cloud.example/v1"

    def test_no_probe_when_cloud_key_only_in_global_dotenv(self, monkeypatch, tmp_path):
        """The global ``.env`` is a credential source like the other two: a
        cloud key that lives only there must still suppress the probe (found
        by mutation in the #387 review — dropping the global layer from the
        gate's sources left the suite green)."""
        kb = self._isolate(monkeypatch, tmp_path)
        (kb / ".openkb" / "config.yaml").write_text(
            "model: ollama_chat/llama3.2:1b\n", encoding="utf-8"
        )
        global_dir = tmp_path / "global"
        global_dir.mkdir(parents=True, exist_ok=True)
        (global_dir / ".env").write_text("OPENAI_API_KEY=cloud-key-example\n", encoding="utf-8")
        self._no_probe(monkeypatch)
        bundle = config.resolve_credential_bundle(kb)
        assert bundle.base_url is None

    def test_probe_runs_with_pageindex_key_and_opt_in(self, monkeypatch, tmp_path):
        """#387 review repro: PAGEINDEX_API_KEY plus the explicit opt-in used
        to disable auto-detect silently."""
        kb = self._isolate(monkeypatch, tmp_path)
        (kb / ".openkb" / "config.yaml").write_text(
            "model: ollama_chat/llama3.2:1b\n", encoding="utf-8"
        )
        monkeypatch.setenv("PAGEINDEX_API_KEY", "pi-example")
        monkeypatch.setenv("OPENKB_LOCAL_AUTODETECT", "1")
        monkeypatch.setattr(
            "openkb.local_server.detect_local_api_base",
            lambda **_kwargs: "http://127.0.0.1:11434",
        )
        bundle = config.resolve_credential_bundle(kb)
        assert bundle.base_url == "http://127.0.0.1:11434"

    def test_no_probe_when_aws_secret_in_kb_dotenv(self, monkeypatch, tmp_path):
        kb = self._isolate(monkeypatch, tmp_path)
        (kb / ".openkb" / "config.yaml").write_text(
            "model: ollama_chat/llama3.2:1b\n", encoding="utf-8"
        )
        (kb / ".env").write_text("AWS_SECRET_ACCESS_KEY=example-secret\n", encoding="utf-8")
        self._no_probe(monkeypatch)
        bundle = config.resolve_credential_bundle(kb)
        assert bundle.base_url is None
