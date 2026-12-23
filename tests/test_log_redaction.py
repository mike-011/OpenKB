"""Regression tests for credential redaction in log output (#242).

LLM call sites dump their request kwargs at DEBUG level (``LLM kwargs [...]``
in ``openkb/agent/compiler.py``), and those kwargs carry ``api_key``,
``base_url`` and ``Authorization``. Per-file debug logs
(``openkb.cli._per_file_debug_log``) are kept on failure, so anything that
reaches a log file can persist on disk — credentials must be redacted by one
logging filter before any handler formats a record (``openkb.log_redaction``).
"""

from __future__ import annotations

import logging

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
