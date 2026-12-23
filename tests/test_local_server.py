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
            if var.endswith("_API_KEY"):
                monkeypatch.delenv(var)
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
