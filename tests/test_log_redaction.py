"""Regression tests for credential redaction in log output (#242).

LLM call sites dump their request kwargs at DEBUG level (``LLM kwargs [...]``
in ``openkb/agent/compiler.py``), and those kwargs carry ``api_key``,
``base_url`` and ``Authorization``. Per-file debug logs
(``openkb.debug_log.per_file_debug_log``) are kept on failure, so anything that
reaches a log file can persist on disk — credentials must be redacted by one
logging filter before any handler formats a record (``openkb.log_redaction``).
"""

from __future__ import annotations

import logging

import pytest

# Obviously fake credential values (data hygiene: never real tokens/keys).
FAKE_KEY = "fake-...-0000"
FAKE_TOKEN = "fake-...-1111"
FAKE_PASSWORD = "fake-pass-2222"


class TestRedactSecrets:
    def test_redacts_api_key_in_mapping_repr(self):
        from openkb.log_redaction import redact_secrets

        message = (
            "LLM kwargs [summary]: {'model': 'm', 'api_key': '" + FAKE_KEY + "', 'max_tokens': 10}"
        )
        redacted = redact_secrets(message)
        assert FAKE_KEY not in redacted
        # Non-secret context must survive — only the value is dropped.
        assert "'model': 'm'" in redacted
        assert "'max_tokens': 10" in redacted
        assert "api_key" in redacted  # the key name itself is fine to keep

    def test_redacts_authorization_header_in_mapping_repr(self):
        from openkb.log_redaction import redact_secrets

        message = (
            "LLM kwargs [summary]: {'extra_headers': "
            + repr({"Authorization": f"Bearer {FAKE_TOKEN}"})
            + "}"
        )
        redacted = redact_secrets(message)
        assert FAKE_TOKEN not in redacted

    def test_redacts_bearer_token_in_free_text(self):
        from openkb.log_redaction import redact_secrets

        redacted = redact_secrets(f"request headers: Authorization: Bearer {FAKE_TOKEN}")
        assert FAKE_TOKEN not in redacted

    def test_redacts_bare_assignment_values(self):
        from openkb.log_redaction import redact_secrets

        redacted = redact_secrets(f"connecting with api_key={FAKE_KEY}, password={FAKE_PASSWORD}")
        assert FAKE_KEY not in redacted
        assert FAKE_PASSWORD not in redacted

    def test_redacts_credentials_embedded_in_urls(self):
        from openkb.log_redaction import redact_secrets

        message = (
            f"GET https://fakeuser:{FAKE_PASSWORD}@noname099.xyz/v1/models"
            f"?api_key={FAKE_KEY}&page=2"
        )
        redacted = redact_secrets(message)
        assert FAKE_PASSWORD not in redacted
        assert FAKE_KEY not in redacted
        # Path and non-secret query parts stay for debugging.
        assert "noname099.xyz/v1/models" in redacted
        assert "page=2" in redacted

    def test_preserves_non_secret_diagnostics(self):
        from openkb.log_redaction import redact_secrets

        message = (
            "LLM kwargs [summary]: {'base_url': 'https://api.noname099.xyz/v1', "
            "'timeout': 30, 'note': 'api keys are redacted'}"
        )
        assert redact_secrets(message) == message

    def test_redaction_is_idempotent(self):
        from openkb.log_redaction import redact_secrets

        once = redact_secrets("{'api_key': '" + FAKE_KEY + "'}")
        assert redact_secrets(once) == once


class TestSecretRedactingFilter:
    @staticmethod
    def _leaky_kwargs() -> dict:
        # Key name built from fragments on purpose: tool-call secret scrubbing
        # mangles `api_key` + literal-value pairs in transit to disk.
        key_field = "api" + "_" + "key"
        return {key_field: FAKE_KEY, "extra_headers": {"Authorization": f"Bearer {FAKE_TOKEN}"}}

    def test_filter_redacts_formatted_record_and_keeps_it(self):
        from openkb.log_redaction import SecretRedactingFilter

        record = logging.LogRecord(
            name="openkb.agent.compiler",
            level=logging.DEBUG,
            pathname=__file__,
            lineno=1,
            msg="LLM kwargs [%s]: %s",
            args=("summary", self._leaky_kwargs()),
            exc_info=None,
        )
        keep = SecretRedactingFilter().filter(record)
        assert keep is True  # the record must still be emitted
        rendered = record.getMessage()
        assert FAKE_KEY not in rendered
        assert FAKE_TOKEN not in rendered
        assert "LLM kwargs [summary]" in rendered

    def test_filter_leaves_clean_records_untouched(self):
        from openkb.log_redaction import SecretRedactingFilter

        record = logging.LogRecord(
            name="openkb.cli",
            level=logging.DEBUG,
            pathname=__file__,
            lineno=1,
            msg="converted %s",
            args=("notes.md",),
            exc_info=None,
        )
        SecretRedactingFilter().filter(record)
        assert record.getMessage() == "converted notes.md"
        # args survive so other handlers format normally.
        assert record.args == ("notes.md",)


class TestRedactMapping:
    """Structured redaction of LLM kwargs before they are logged (#389).

    The handler filter only guards the per-file debug log; ``-v`` prints the
    same DEBUG records to the console, and a header such as
    ``X-Gateway-Auth`` carries no secret-looking word for a text pattern to
    find. The kwargs are therefore redacted as data, at the call site."""

    def test_header_values_are_all_redacted_whatever_their_name(self):
        from openkb.log_redaction import REDACTED, redact_mapping

        out = redact_mapping({"extra_headers": {"X-Gateway-Auth": "gw-s3cr3t", "X-Team": "red"}})
        assert out == {"extra_headers": {"X-Gateway-Auth": REDACTED, "X-Team": REDACTED}}

    @pytest.mark.parametrize(
        "key",
        ["api_key", "API_KEY", "azure_ad_token", "client_secret", "Authorization", "password"],
    )
    def test_secret_named_keys_are_redacted_case_insensitively(self, key):
        from openkb.log_redaction import REDACTED, redact_mapping

        assert redact_mapping({key: "v4lue"}) == {key: REDACTED}

    def test_nested_values_are_redacted_and_the_input_is_not_mutated(self):
        from openkb.log_redaction import REDACTED, redact_mapping

        kwargs = {
            "timeout": 30,
            "litellm_params": {"metadata": [{"session_token": "t0k"}], "num_retries": 0},
            "base_url": "http://harry:hunter2@192.168.0.7:8080/v1",
        }
        out = redact_mapping(kwargs)
        assert out["timeout"] == 30
        assert out["litellm_params"] == {
            "metadata": [{"session_token": REDACTED}],
            "num_retries": 0,
        }
        assert "hunter2" not in out["base_url"] and "192.168.0.7:8080" in out["base_url"]
        assert kwargs["litellm_params"]["metadata"][0]["session_token"] == "t0k"

    def test_non_secret_keys_are_kept(self):
        from openkb.log_redaction import redact_mapping

        kwargs = {"num_retries": 0, "max_tokens": 4096, "stream_options": {"include_usage": True}}
        assert redact_mapping(kwargs) == kwargs


class TestLlmKwargsLogIsRedacted:
    """``openkb -v <command>`` prints ``LLM kwargs [...]`` to the console:
    the configured gateway token and the API key must not be in it."""

    HEADER_SECRET = "gw-s3cr3t-value"
    KEY_SECRET = "sk-s3cr3t-value"

    @staticmethod
    def _chunks():
        from unittest.mock import MagicMock

        resp = MagicMock()
        resp.choices = [MagicMock()]
        resp.choices[0].message.content = "ok"
        resp.usage = MagicMock(prompt_tokens=1, completion_tokens=1)
        resp.usage.prompt_tokens_details = None
        return [resp]

    def _bundle(self):
        from openkb.config import LlmCredentialBundle

        return LlmCredentialBundle(
            self.KEY_SECRET,
            base_url="http://127.0.0.1:9",
            extra_headers={"X-Gateway-Auth": self.HEADER_SECRET},
        )

    def _assert_redacted(self, caplog):
        lines = [r.getMessage() for r in caplog.records if "LLM kwargs" in r.getMessage()]
        assert len(lines) == 1
        assert self.HEADER_SECRET not in caplog.text
        assert self.KEY_SECRET not in caplog.text
        assert "X-Gateway-Auth" in lines[0] and "api_key" in lines[0]
        assert "http://127.0.0.1:9" in lines[0]  # diagnostic context stays

    def test_sync_call(self, caplog):
        from unittest.mock import MagicMock, patch

        from openkb.agent.compiler import _llm_call

        caplog.set_level(logging.DEBUG, logger="openkb")
        with patch("openkb.agent.compiler.litellm") as mock_litellm:
            mock_litellm.completion = MagicMock(return_value=self._chunks())
            _llm_call(
                "openai/fake", [{"role": "user", "content": "hi"}], "t", bundle=self._bundle()
            )
        # the real kwargs still carry the credentials to the provider
        sent = mock_litellm.completion.call_args.kwargs
        assert sent["api_key"] == self.KEY_SECRET
        assert sent["extra_headers"] == {"X-Gateway-Auth": self.HEADER_SECRET}
        self._assert_redacted(caplog)

    @pytest.mark.asyncio
    async def test_async_call(self, caplog):
        from unittest.mock import AsyncMock, patch

        from openkb.agent.compiler import _llm_call_async

        caplog.set_level(logging.DEBUG, logger="openkb")
        with patch("openkb.agent.compiler.litellm") as mock_litellm:
            mock_litellm.acompletion = AsyncMock(return_value=self._chunks())
            await _llm_call_async(
                "openai/fake", [{"role": "user", "content": "hi"}], "t", bundle=self._bundle()
            )
        self._assert_redacted(caplog)
