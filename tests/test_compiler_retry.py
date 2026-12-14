"""Tests for LLM retry logic in compiler.py.

The retry classifier is pinned with REAL exception classes only -- litellm's
exception hierarchy and Python builtins (#215: locally defined lookalikes
shadowing builtins hid two classifier defects -- litellm's real 5xx
subclasses were classified permanent while a generic litellm.APIError with a
4xx status_code was classified transient).
"""

import asyncio
import builtins
from unittest.mock import AsyncMock, MagicMock, patch

import httpx
import litellm

from openkb.agent.compiler import (
    TruncatedResponseError,
    _llm_call,
    _llm_call_async,
    _should_retry_exception,
)

# Pure fixtures for the provider context litellm constructors require
# (approved fake pools, docs/golden-principles.md).
_MODEL = "gpt-4o"
_PROVIDER = "openai"
_REQUEST_URL = "https://noname099.xyz/v1/chat/completions"


def _api_error(status_code: int) -> litellm.APIError:
    """A REAL generic litellm.APIError carrying its HTTP ``status_code``."""
    return litellm.APIError(
        status_code=status_code,
        message="upstream error",
        llm_provider=_PROVIDER,
        model=_MODEL,
    )


def _response_403() -> httpx.Response:
    """A real httpx.Response: litellm's 4xx classes carry the HTTP response."""
    return httpx.Response(403, request=httpx.Request("GET", _REQUEST_URL))


class TestShouldRetryException:
    """Test the exception filtering logic for retry decisions."""

    def test_retryable_timeout(self):
        """litellm.Timeout should be retryable."""
        exc = litellm.Timeout(message="Gateway Timeout", model=_MODEL, llm_provider=_PROVIDER)
        assert _should_retry_exception(exc) is True

    def test_retryable_api_error_5xx(self):
        """A generic litellm.APIError with a 5xx status_code should be retryable."""
        exc = _api_error(500)
        assert _should_retry_exception(exc) is True

    def test_not_retryable_api_error_4xx(self):
        """A generic litellm.APIError with a 4xx status_code should NOT be retryable."""
        exc = _api_error(400)
        assert _should_retry_exception(exc) is False

    def test_retryable_rate_limit(self):
        """Rate limit errors should be retryable."""
        exc = litellm.RateLimitError(
            message="429 Too Many Requests", llm_provider=_PROVIDER, model=_MODEL
        )
        assert _should_retry_exception(exc) is True

    def test_retryable_connection_error(self):
        """Connection errors should be retryable."""
        exc = ConnectionError("Connection refused")
        assert _should_retry_exception(exc) is True

    def test_retryable_api_connection_error(self):
        """litellm.APIConnectionError should be retryable."""
        exc = litellm.APIConnectionError(
            message="Connection refused", llm_provider=_PROVIDER, model=_MODEL
        )
        assert _should_retry_exception(exc) is True

    def test_retryable_service_unavailable(self):
        """Service unavailable errors should be retryable."""
        exc = litellm.ServiceUnavailableError(
            message="Service down", llm_provider=_PROVIDER, model=_MODEL
        )
        assert _should_retry_exception(exc) is True

    def test_retryable_internal_server_error(self):
        """litellm.InternalServerError (500) should be retryable."""
        exc = litellm.InternalServerError(
            message="500 Internal Server Error", llm_provider=_PROVIDER, model=_MODEL
        )
        assert _should_retry_exception(exc) is True

    def test_retryable_bad_gateway_error(self):
        """litellm.BadGatewayError (502) should be retryable."""
        exc = litellm.BadGatewayError(
            message="502 Bad Gateway", llm_provider=_PROVIDER, model=_MODEL
        )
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
        exc = litellm.AuthenticationError(
            message="invalid API key", llm_provider=_PROVIDER, model=_MODEL
        )
        assert _should_retry_exception(exc) is False

    def test_not_retryable_permission_error(self):
        """Permission errors should NOT be retryable."""
        exc = litellm.PermissionDeniedError(
            message="forbidden", llm_provider=_PROVIDER, model=_MODEL, response=_response_403()
        )
        assert _should_retry_exception(exc) is False

    def test_not_retryable_bad_request(self):
        """BadRequest errors should NOT be retryable."""
        exc = litellm.BadRequestError(
            message="invalid params", model=_MODEL, llm_provider=_PROVIDER
        )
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

    def test_no_fake_exception_classes_in_this_module(self):
        """No class here may shadow a builtin or reuse a litellm name (#215)."""
        fakes = {
            name
            for name, value in globals().items()
            if isinstance(value, type)
            and issubclass(value, BaseException)
            and (name in dir(builtins) or hasattr(litellm, name))
        }
        assert fakes == set()

    def test_classifier_survives_a_patched_litellm_module(self):
        """A caller may replace this module's ``litellm`` wholesale with a
        mock (tests/test_compiler.py does); the classifier must still decide
        instead of raising TypeError inside isinstance()."""
        import openkb.agent.compiler as compiler_module

        with patch.object(compiler_module, "litellm", MagicMock()):
            assert _should_retry_exception(_api_error(500)) is True
            assert _should_retry_exception(_api_error(400)) is False
            assert _should_retry_exception(RuntimeError("stream exploded")) is False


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
