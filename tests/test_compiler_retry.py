"""Tests for LLM retry logic in compiler.py."""

import asyncio
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from openkb.agent.compiler import (
    TruncatedResponseError,
    _llm_call,
    _llm_call_async,
    _should_retry_exception,
)


# Custom exception classes for testing (so we can control the type name)
class TimeoutError(Exception):
    """Simulates litellm.Timeout."""

    pass


class APIError(Exception):
    """Simulates litellm.APIError (5xx)."""

    pass


class InvalidAPIError(APIError):
    """Simulates InvalidAPIError (4xx)."""

    pass


class BadRequestError(Exception):
    """Simulates BadRequestError."""

    pass


class RateLimitError(Exception):
    """Simulates litellm.RateLimitError."""

    pass


class AuthenticationError(Exception):
    """Simulates AuthenticationError."""

    pass


class PermissionError(Exception):
    """Simulates PermissionError."""

    pass


class ServiceUnavailableError(Exception):
    """Simulates ServiceUnavailableError."""

    pass


class TestShouldRetryException:
    """Test the exception filtering logic for retry decisions."""

    def test_retryable_timeout(self):
        """Timeout should be retryable."""
        exc = TimeoutError("Gateway Timeout")
        assert _should_retry_exception(exc) is True

    def test_retryable_api_error_5xx(self):
        """5xx API errors should be retryable."""
        exc = APIError("503 Service Unavailable")
        assert _should_retry_exception(exc) is True

    def test_not_retryable_invalid_api_error(self):
        """InvalidAPIError (4xx) should NOT be retryable."""
        exc = InvalidAPIError("400 Bad Request")
        assert _should_retry_exception(exc) is False

    def test_retryable_rate_limit(self):
        """Rate limit errors should be retryable."""
        exc = RateLimitError("429 Too Many Requests")
        assert _should_retry_exception(exc) is True

    def test_retryable_connection_error(self):
        """Connection errors should be retryable."""
        exc = ConnectionError("Connection refused")
        assert _should_retry_exception(exc) is True

    def test_retryable_service_unavailable(self):
        """Service unavailable errors should be retryable."""
        exc = ServiceUnavailableError("Service down")
        assert _should_retry_exception(exc) is True

    def test_not_retryable_truncation(self):
        """Truncated output should NOT be retryable."""
        exc = TruncatedResponseError("hit length limit")
        assert _should_retry_exception(exc) is False

    def test_not_retryable_value_error(self):
        """ValueError should NOT be retryable."""
        exc = ValueError("empty content")
        assert _should_retry_exception(exc) is False

    def test_not_retryable_type_error(self):
        """TypeError should NOT be retryable."""
        exc = TypeError("malformed")
        assert _should_retry_exception(exc) is False

    def test_not_retryable_auth_error(self):
        """Authentication errors should NOT be retryable."""
        exc = AuthenticationError("invalid API key")
        assert _should_retry_exception(exc) is False

    def test_not_retryable_permission_error(self):
        """Permission errors should NOT be retryable."""
        exc = PermissionError("forbidden")
        assert _should_retry_exception(exc) is False

    def test_not_retryable_bad_request(self):
        """BadRequest errors should NOT be retryable."""
        exc = BadRequestError("invalid params")
        assert _should_retry_exception(exc) is False

    def test_not_retryable_unknown(self):
        """Unknown errors should NOT be retried (conservative)."""

        class WeirdCustomError(Exception):
            pass

        exc = WeirdCustomError("something weird")
        assert _should_retry_exception(exc) is False

    def test_not_retryable_generic_exception(self):
        """Generic Exception without special name should NOT be retried."""
        exc = Exception("generic error")
        assert _should_retry_exception(exc) is False


def _fake_response():
    choice = MagicMock()
    choice.message.content = "ok"
    choice.finish_reason = "stop"
    resp = MagicMock()
    resp.choices = [choice]
    return resp


class TestRetryKwargForwarding:
    """Regression tests for #233: the retry kwarg forwarded to LiteLLM must be
    ``num_retries`` (LiteLLM's recognized internal control parameter), not
    ``retries``. An unrecognized kwarg falls through as a provider
    request-body field, which strict-mode proxies reject.
    """

    def test_llm_call_forwards_num_retries_not_retries(self):
        with patch(
            "openkb.agent.compiler.litellm.completion", return_value=[_fake_response()]
        ) as completion:
            _llm_call("gpt-4o", [{"role": "user", "content": "hi"}], "step")
        assert completion.call_args.kwargs["num_retries"] == 2
        assert "retries" not in completion.call_args.kwargs

    def test_llm_call_does_not_override_explicit_num_retries(self):
        with patch(
            "openkb.agent.compiler.litellm.completion", return_value=[_fake_response()]
        ) as completion:
            _llm_call("gpt-4o", [{"role": "user", "content": "hi"}], "step", num_retries=5)
        assert completion.call_args.kwargs["num_retries"] == 5

    def test_llm_call_async_forwards_num_retries_not_retries(self):
        with patch(
            "openkb.agent.compiler.litellm.acompletion",
            new_callable=AsyncMock,
            return_value=[_fake_response()],
        ) as acompletion:
            asyncio.run(_llm_call_async("gpt-4o", [{"role": "user", "content": "hi"}], "step"))
        assert acompletion.call_args.kwargs["num_retries"] == 2
        assert "retries" not in acompletion.call_args.kwargs


class TestRetryLoopClassifierDriven:
    """Regression tests for #195: the retry loop must take its retry decision
    from ``_should_retry_exception``. The classifier used to pick only the log
    wording while permanent errors (auth, bad request) burned the whole
    3-attempt budget before being logged as "permanent error (no retry)".
    """

    def test_llm_call_does_not_retry_authentication_error(self):
        with patch(
            "openkb.agent.compiler.litellm.completion",
            side_effect=AuthenticationError("invalid api key"),
        ) as completion:
            with pytest.raises(AuthenticationError):
                _llm_call("gpt-4o", [{"role": "user", "content": "hi"}], "step")
        assert completion.call_count == 1, "a permanent auth error must fail on the first attempt"

    def test_llm_call_does_not_retry_bad_request_error(self):
        with patch(
            "openkb.agent.compiler.litellm.completion",
            side_effect=BadRequestError("invalid params"),
        ) as completion:
            with pytest.raises(BadRequestError):
                _llm_call("gpt-4o", [{"role": "user", "content": "hi"}], "step")
        assert completion.call_count == 1, (
            "a permanent bad-request error must fail on the first attempt"
        )

    def test_llm_call_async_does_not_retry_authentication_error(self):
        with patch(
            "openkb.agent.compiler.litellm.acompletion",
            new_callable=AsyncMock,
            side_effect=AuthenticationError("invalid api key"),
        ) as acompletion:
            with pytest.raises(AuthenticationError):
                asyncio.run(_llm_call_async("gpt-4o", [{"role": "user", "content": "hi"}], "step"))
        assert acompletion.call_count == 1, "a permanent auth error must fail on the first attempt"

    def test_llm_call_async_does_not_retry_bad_request_error(self):
        with patch(
            "openkb.agent.compiler.litellm.acompletion",
            new_callable=AsyncMock,
            side_effect=BadRequestError("invalid params"),
        ) as acompletion:
            with pytest.raises(BadRequestError):
                asyncio.run(_llm_call_async("gpt-4o", [{"role": "user", "content": "hi"}], "step"))
        assert acompletion.call_count == 1, (
            "a permanent bad-request error must fail on the first attempt"
        )


class TestRetryBackoff:
    """Regression tests for #195: retries must be spaced by exponential
    backoff instead of firing back-to-back with no wait at all."""

    def test_llm_call_backs_off_between_transient_attempts(self):
        with (
            patch(
                "openkb.agent.compiler.litellm.completion",
                side_effect=[TimeoutError("t1"), TimeoutError("t2"), [_fake_response()]],
            ) as completion,
            patch("openkb.agent.compiler.time.sleep") as sleep,
        ):
            _llm_call("gpt-4o", [{"role": "user", "content": "hi"}], "step")
        assert completion.call_count == 3
        delays = [c.args[0] for c in sleep.call_args_list]
        assert delays == [2.0, 4.0], f"expected growing backoff, got {delays}"

    def test_llm_call_async_backs_off_between_transient_attempts(self):
        with (
            patch(
                "openkb.agent.compiler.litellm.acompletion",
                new_callable=AsyncMock,
                side_effect=[TimeoutError("t1"), TimeoutError("t2"), [_fake_response()]],
            ) as acompletion,
            patch("openkb.agent.compiler.asyncio.sleep", new_callable=AsyncMock) as sleep,
        ):
            asyncio.run(_llm_call_async("gpt-4o", [{"role": "user", "content": "hi"}], "step"))
        assert acompletion.call_count == 3
        delays = [c.args[0] for c in sleep.call_args_list]
        assert delays == [2.0, 4.0], f"expected growing backoff, got {delays}"

    def test_backoff_schedule_is_exponential_and_capped(self):
        from openkb.agent.compiler import _retry_backoff_seconds

        assert _retry_backoff_seconds(0) == 2.0
        assert _retry_backoff_seconds(1) == 4.0
        assert _retry_backoff_seconds(2) == 8.0
        assert _retry_backoff_seconds(50) == 30.0


class TestRetryBudgetAndPreservation:
    """Guards around the fixed loop: the bounded transient budget survives,
    and the empty-stream failure stays retryable."""

    def test_transient_error_exhausts_attempts_then_raises(self):
        with (
            patch(
                "openkb.agent.compiler.litellm.completion",
                side_effect=TimeoutError("gateway timeout"),
            ) as completion,
            patch("openkb.agent.compiler.time.sleep"),
        ):
            with pytest.raises(TimeoutError):
                _llm_call("gpt-4o", [{"role": "user", "content": "hi"}], "step")
        assert completion.call_count == 3

    def test_empty_stream_is_retried_then_succeeds(self):
        with (
            patch(
                "openkb.agent.compiler.litellm.completion",
                side_effect=[[], [_fake_response()]],
            ) as completion,
            patch("openkb.agent.compiler.time.sleep"),
        ):
            result = _llm_call("gpt-4o", [{"role": "user", "content": "hi"}], "step")
        assert completion.call_count == 2, "a dropped stream must be retried once"
        assert result == "ok"

    def test_stream_phase_makes_unknown_transport_errors_transient(self):
        """A stream that dies mid-flight is a transport hiccup whatever the
        type name says — but the same error at call time stays unclassified
        (conservative)."""
        assert _should_retry_exception(RuntimeError("stream exploded"), stream_phase=True) is True
        assert _should_retry_exception(RuntimeError("stream exploded")) is False

    def test_stream_phase_keeps_permanent_errors_permanent(self):
        assert _should_retry_exception(ValueError("bad chunk"), stream_phase=True) is False
        assert _should_retry_exception(AuthenticationError("bad key"), stream_phase=True) is False
