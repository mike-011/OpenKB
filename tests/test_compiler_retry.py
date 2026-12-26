"""Tests for the one LLM retry policy (openkb/agent/retry_policy.py, #223).

One isinstance classifier (``is_retryable``), one backoff
(``backoff_seconds``), a documented maximum number of provider calls
(``MAX_LLM_ATTEMPTS`` here, the full pipeline budget in
``docs/llm-retry-policy.md``).

``TestIsRetryableClassifier`` re-contracts the deleted
``TestShouldRetryException``: every expectation is kept one-to-one, but the
name-based fake exception classes are replaced by the real classes the
isinstance classifier matches. ``TestRetryKwargForwarding`` keeps the #233
intent (the forwarded kwarg must be LiteLLM's recognized ``num_retries``) with
the one retry policy's value: 0 — LiteLLM's internal retry tier is switched
off so the attempt loop is the only retry engine.
"""

import asyncio
import builtins
from unittest.mock import AsyncMock, MagicMock, call, patch

import httpx
import litellm
import pytest

from openkb.agent import retry_policy
from openkb.agent.compiler import (
    TruncatedResponseError,
    _llm_call,
    _llm_call_async,
)


def _exc(cls) -> Exception:
    """Build a real LiteLLM exception (message/model/provider kwargs)."""
    return cls(message="boom", model="m", llm_provider="test")


def _fake_response():
    choice = MagicMock()
    choice.message.content = "ok"
    choice.finish_reason = "stop"
    resp = MagicMock()
    resp.choices = [choice]
    resp.usage = MagicMock(prompt_tokens=100, completion_tokens=50)
    resp.usage.prompt_tokens_details = None
    return resp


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


class TestIsRetryableClassifier:
    """One isinstance classifier decides every identical-call retry.

    Conservative doctrine (carried over from ``_should_retry_exception``):
    recognized transient errors are retried, everything else — including
    unrecognized errors — is not.
    """

    def test_retryable_timeout(self):
        """Timeouts (builtin and LiteLLM) should be retryable."""
        assert retry_policy.is_retryable(TimeoutError("Gateway Timeout")) is True
        assert retry_policy.is_retryable(_exc(litellm.Timeout)) is True

    def test_retryable_server_error_5xx(self):
        """5xx server errors should be retryable."""
        assert retry_policy.is_retryable(_exc(litellm.InternalServerError)) is True

    def test_not_retryable_bad_request_4xx(self):
        """A 4xx BadRequest should NOT be retryable."""
        assert retry_policy.is_retryable(_exc(litellm.BadRequestError)) is False

    def test_retryable_rate_limit(self):
        """Rate limit errors should be retryable."""
        assert retry_policy.is_retryable(_exc(litellm.RateLimitError)) is True

    def test_retryable_connection_error(self):
        """Connection errors should be retryable."""
        assert retry_policy.is_retryable(ConnectionError("Connection refused")) is True
        assert retry_policy.is_retryable(_exc(litellm.APIConnectionError)) is True

    def test_retryable_service_unavailable(self):
        """Service unavailable errors should be retryable."""
        assert retry_policy.is_retryable(_exc(litellm.ServiceUnavailableError)) is True

    def test_retryable_transient_stream_error(self):
        """A stream that produced no chunks (gateway drop) should be retryable."""
        assert retry_policy.is_retryable(retry_policy.TransientStreamError("empty")) is True

    def test_not_retryable_truncation(self):
        """Truncated output should NOT be retryable."""
        assert retry_policy.is_retryable(TruncatedResponseError("hit length limit")) is False

    def test_not_retryable_value_error(self):
        """ValueError should NOT be retryable."""
        assert retry_policy.is_retryable(ValueError("empty content")) is False

    def test_not_retryable_type_error(self):
        """TypeError should NOT be retryable."""
        assert retry_policy.is_retryable(TypeError("malformed")) is False

    def test_not_retryable_auth_error(self):
        """Authentication errors should NOT be retryable."""
        assert retry_policy.is_retryable(_exc(litellm.AuthenticationError)) is False

    def test_not_retryable_permission_error(self):
        """Permission errors should NOT be retryable."""
        assert retry_policy.is_retryable(PermissionError("forbidden")) is False

    def test_not_retryable_context_window_exceeded(self):
        """An over-window prompt fails again identically — NOT retryable."""
        assert retry_policy.is_retryable(_exc(litellm.ContextWindowExceededError)) is False

    def test_not_retryable_unknown(self):
        """Unknown errors should NOT be retried (conservative)."""

        class WeirdCustomError(Exception):
            pass

        assert retry_policy.is_retryable(WeirdCustomError("something weird")) is False

    def test_not_retryable_generic_exception(self):
        """Generic Exception without special shape should NOT be retried."""
        assert retry_policy.is_retryable(Exception("generic error")) is False


class TestOneBackoffSchedule:
    """One backoff schedule (exponential, capped) for every retry tier."""

    def test_backoff_is_exponential_and_capped(self):
        assert retry_policy.backoff_seconds(1) == 2.0
        assert retry_policy.backoff_seconds(2) == 4.0
        assert retry_policy.backoff_seconds(3) == 8.0
        assert retry_policy.backoff_seconds(10) == retry_policy.BACKOFF_CAP_SECONDS

    def test_max_llm_attempts(self):
        """The documented provider-call cap for one LLM call."""
        assert retry_policy.MAX_LLM_ATTEMPTS == 3


class TestLlmCallRetryPolicy:
    """``_llm_call``/``_llm_call_async`` apply the one policy: transient
    errors consume the attempt budget with the one backoff between attempts;
    permanent errors cost exactly one provider call."""

    def test_llm_call_permanent_error_fails_fast(self):
        with patch(
            "openkb.agent.compiler.litellm.completion", side_effect=ValueError("malformed")
        ) as completion:
            with pytest.raises(ValueError):
                _llm_call("m", [{"role": "user", "content": "hi"}], "step")
        assert completion.call_count == 1, "permanent errors must not be retried"

    @pytest.mark.asyncio
    async def test_llm_call_async_permanent_error_fails_fast(self):
        with patch(
            "openkb.agent.compiler.litellm.acompletion",
            new_callable=AsyncMock,
            side_effect=ValueError("malformed"),
        ) as acompletion:
            with pytest.raises(ValueError):
                await _llm_call_async("m", [{"role": "user", "content": "hi"}], "step")
        assert acompletion.call_count == 1, "permanent errors must not be retried"

    def test_llm_call_transient_error_retries_with_one_backoff(self):
        err = ConnectionError("reset")
        with (
            patch(
                "openkb.agent.compiler.litellm.completion",
                side_effect=[err, err, [_fake_response()]],
            ) as completion,
            patch("time.sleep") as sleep,
        ):
            out = _llm_call("m", [{"role": "user", "content": "hi"}], "step")
        assert out == "ok"
        assert completion.call_count == 3
        # One backoff schedule: 2s after the first failure, 4s after the second.
        assert sleep.call_args_list == [call(2.0), call(4.0)]

    @pytest.mark.asyncio
    async def test_llm_call_async_transient_error_retries_with_one_backoff(self):
        err = ConnectionError("reset")
        with (
            patch(
                "openkb.agent.compiler.litellm.acompletion",
                new_callable=AsyncMock,
                side_effect=[err, err, [_fake_response()]],
            ) as acompletion,
            patch("asyncio.sleep", new_callable=AsyncMock) as sleep,
        ):
            out = await _llm_call_async("m", [{"role": "user", "content": "hi"}], "step")
        assert out == "ok"
        assert acompletion.call_count == 3
        assert sleep.call_args_list == [call(2.0), call(4.0)]

    def test_llm_call_transient_error_stops_at_max_attempts(self):
        """A persistent transient failure costs at most 3 provider calls."""
        with (
            patch(
                "openkb.agent.compiler.litellm.completion",
                side_effect=ConnectionError("reset"),
            ) as completion,
            patch("time.sleep"),
        ):
            with pytest.raises(ConnectionError):
                _llm_call("m", [{"role": "user", "content": "hi"}], "step")
        assert completion.call_count == 3

    def test_empty_stream_is_transient_and_retried(self):
        """A stream that produced no chunks is retried and can recover."""
        with (
            patch(
                "openkb.agent.compiler.litellm.completion",
                side_effect=[[], [_fake_response()]],
            ) as completion,
            patch("time.sleep"),
        ):
            out = _llm_call("m", [{"role": "user", "content": "hi"}], "step")
        assert out == "ok"
        assert completion.call_count == 2

    def test_empty_stream_raises_transient_stream_error(self):
        """An empty stream that never recovers raises the policy's own
        transient error type (not a bare RuntimeError)."""
        with (
            patch(
                "openkb.agent.compiler.litellm.completion",
                side_effect=[[], [], []],
            ) as completion,
            patch("time.sleep"),
        ):
            with pytest.raises(retry_policy.TransientStreamError):
                _llm_call("m", [{"role": "user", "content": "hi"}], "step")
        assert completion.call_count == 3


class TestRetryKwargForwarding:
    """Regression tests for #233: the retry kwarg forwarded to LiteLLM must be
    ``num_retries`` (LiteLLM's recognized internal control parameter), not
    ``retries``. An unrecognized kwarg falls through as a provider
    request-body field, which strict-mode proxies reject.

    The one retry policy sets it to 0: LiteLLM's internal retry tier (with its
    own backoff and its own error classification) is switched off so the
    attempt loop stays the only retry engine and provider calls stay inside
    the documented budget. An explicit caller value is still respected.
    """

    def test_llm_call_forwards_num_retries_zero_not_retries(self):
        with patch(
            "openkb.agent.compiler.litellm.completion", return_value=[_fake_response()]
        ) as completion:
            _llm_call("gpt-4o", [{"role": "user", "content": "hi"}], "step")
        assert completion.call_args.kwargs["num_retries"] == 0
        assert "retries" not in completion.call_args.kwargs

    def test_llm_call_does_not_override_explicit_num_retries(self):
        with patch(
            "openkb.agent.compiler.litellm.completion", return_value=[_fake_response()]
        ) as completion:
            _llm_call("gpt-4o", [{"role": "user", "content": "hi"}], "step", num_retries=5)
        assert completion.call_args.kwargs["num_retries"] == 5

    def test_llm_call_async_forwards_num_retries_zero_not_retries(self):
        with patch(
            "openkb.agent.compiler.litellm.acompletion",
            new_callable=AsyncMock,
            return_value=[_fake_response()],
        ) as acompletion:
            asyncio.run(_llm_call_async("gpt-4o", [{"role": "user", "content": "hi"}], "step"))
        assert acompletion.call_args.kwargs["num_retries"] == 0
        assert "retries" not in acompletion.call_args.kwargs


class TestCompileRetryPolicy:
    """``cli._run_compile_with_retry`` is the wholesale compile tier of the
    one policy: it retries a blown-up compile only for transient failures,
    after the one backoff."""

    def test_compile_retry_permanent_error_fails_fast(self):
        from openkb.cli import _run_compile_with_retry

        calls = {"n": 0}

        def factory():
            calls["n"] += 1
            raise ValueError("permanent")

        with patch("openkb.cli.time.sleep") as sleep:
            with pytest.raises(ValueError):
                _run_compile_with_retry(factory, "compile")
        assert calls["n"] == 1, "a permanent failure must not be retried"
        sleep.assert_not_called()

    def test_compile_retry_transient_retries_once_with_backoff(self):
        from openkb.cli import _run_compile_with_retry

        calls = {"n": 0}

        async def _ok():
            return True

        def factory():
            calls["n"] += 1
            if calls["n"] == 1:
                raise TimeoutError("transient")
            return _ok()

        with patch("openkb.cli.time.sleep") as sleep:
            result = _run_compile_with_retry(factory, "compile")
        assert result.complete is True
        assert calls["n"] == 2, "a transient failure gets one wholesale retry"
        assert sleep.call_args_list == [call(2.0)]


class TestRetryLoopClassifierDriven:
    """Regression tests for #195: the retry loop must take its retry decision
    from ``retry_policy.is_retryable``. The classifier used to pick only the log
    wording while permanent errors (auth, bad request) burned the whole
    3-attempt budget before being logged as "permanent error (no retry)".
    """

    def test_llm_call_does_not_retry_authentication_error(self):
        with patch(
            "openkb.agent.compiler.litellm.completion",
            side_effect=_exc(litellm.AuthenticationError),
        ) as completion:
            with pytest.raises(litellm.AuthenticationError):
                _llm_call("gpt-4o", [{"role": "user", "content": "hi"}], "step")
        assert completion.call_count == 1, "a permanent auth error must fail on the first attempt"

    def test_llm_call_does_not_retry_bad_request_error(self):
        with patch(
            "openkb.agent.compiler.litellm.completion",
            side_effect=_exc(litellm.BadRequestError),
        ) as completion:
            with pytest.raises(litellm.BadRequestError):
                _llm_call("gpt-4o", [{"role": "user", "content": "hi"}], "step")
        assert completion.call_count == 1, (
            "a permanent bad-request error must fail on the first attempt"
        )

    def test_llm_call_async_does_not_retry_authentication_error(self):
        with patch(
            "openkb.agent.compiler.litellm.acompletion",
            new_callable=AsyncMock,
            side_effect=_exc(litellm.AuthenticationError),
        ) as acompletion:
            with pytest.raises(litellm.AuthenticationError):
                asyncio.run(_llm_call_async("gpt-4o", [{"role": "user", "content": "hi"}], "step"))
        assert acompletion.call_count == 1, "a permanent auth error must fail on the first attempt"

    def test_llm_call_async_does_not_retry_bad_request_error(self):
        with patch(
            "openkb.agent.compiler.litellm.acompletion",
            new_callable=AsyncMock,
            side_effect=_exc(litellm.BadRequestError),
        ) as acompletion:
            with pytest.raises(litellm.BadRequestError):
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
        assert retry_policy.backoff_seconds(1) == 2.0
        assert retry_policy.backoff_seconds(2) == 4.0
        assert retry_policy.backoff_seconds(3) == 8.0
        assert retry_policy.backoff_seconds(51) == 30.0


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
        assert retry_policy.is_retryable(RuntimeError("stream exploded"), stream_phase=True) is True
        assert retry_policy.is_retryable(RuntimeError("stream exploded")) is False

    def test_stream_phase_keeps_permanent_errors_permanent(self):
        assert retry_policy.is_retryable(ValueError("bad chunk"), stream_phase=True) is False
        assert (
            retry_policy.is_retryable(_exc(litellm.AuthenticationError), stream_phase=True) is False
        )


class TestClassifierOnRealExceptionClasses:
    """Test the exception filtering logic for retry decisions."""

    def test_retryable_timeout(self):
        """litellm.Timeout should be retryable."""
        exc = litellm.Timeout(message="Gateway Timeout", model=_MODEL, llm_provider=_PROVIDER)
        assert retry_policy.is_retryable(exc) is True

    def test_retryable_api_error_5xx(self):
        """A generic litellm.APIError with a 5xx status_code should be retryable."""
        exc = _api_error(500)
        assert retry_policy.is_retryable(exc) is True

    def test_not_retryable_api_error_4xx(self):
        """A generic litellm.APIError with a 4xx status_code should NOT be retryable."""
        exc = _api_error(400)
        assert retry_policy.is_retryable(exc) is False

    def test_retryable_rate_limit(self):
        """Rate limit errors should be retryable."""
        exc = litellm.RateLimitError(
            message="429 Too Many Requests", llm_provider=_PROVIDER, model=_MODEL
        )
        assert retry_policy.is_retryable(exc) is True

    def test_retryable_connection_error(self):
        """Connection errors should be retryable."""
        exc = ConnectionError("Connection refused")
        assert retry_policy.is_retryable(exc) is True

    def test_retryable_api_connection_error(self):
        """litellm.APIConnectionError should be retryable."""
        exc = litellm.APIConnectionError(
            message="Connection refused", llm_provider=_PROVIDER, model=_MODEL
        )
        assert retry_policy.is_retryable(exc) is True

    def test_retryable_service_unavailable(self):
        """Service unavailable errors should be retryable."""
        exc = litellm.ServiceUnavailableError(
            message="Service down", llm_provider=_PROVIDER, model=_MODEL
        )
        assert retry_policy.is_retryable(exc) is True

    def test_retryable_internal_server_error(self):
        """litellm.InternalServerError (500) should be retryable."""
        exc = litellm.InternalServerError(
            message="500 Internal Server Error", llm_provider=_PROVIDER, model=_MODEL
        )
        assert retry_policy.is_retryable(exc) is True

    def test_retryable_bad_gateway_error(self):
        """litellm.BadGatewayError (502) should be retryable."""
        exc = litellm.BadGatewayError(
            message="502 Bad Gateway", llm_provider=_PROVIDER, model=_MODEL
        )
        assert retry_policy.is_retryable(exc) is True

    def test_not_retryable_truncation(self):
        """Truncated output should NOT be retryable."""
        exc = TruncatedResponseError("hit length limit")
        assert retry_policy.is_retryable(exc) is False

    def test_not_retryable_value_error(self):
        """ValueError should NOT be retryable."""
        exc = ValueError("empty content")
        assert retry_policy.is_retryable(exc) is False

    def test_not_retryable_type_error(self):
        """TypeError should NOT be retryable."""
        exc = TypeError("malformed")
        assert retry_policy.is_retryable(exc) is False

    def test_not_retryable_auth_error(self):
        """Authentication errors should NOT be retryable."""
        exc = litellm.AuthenticationError(
            message="invalid API key", llm_provider=_PROVIDER, model=_MODEL
        )
        assert retry_policy.is_retryable(exc) is False

    def test_not_retryable_permission_error(self):
        """Permission errors should NOT be retryable."""
        exc = litellm.PermissionDeniedError(
            message="forbidden", llm_provider=_PROVIDER, model=_MODEL, response=_response_403()
        )
        assert retry_policy.is_retryable(exc) is False

    def test_not_retryable_bad_request(self):
        """BadRequest errors should NOT be retryable."""
        exc = litellm.BadRequestError(
            message="invalid params", model=_MODEL, llm_provider=_PROVIDER
        )
        assert retry_policy.is_retryable(exc) is False

    def test_not_retryable_unknown(self):
        """Unknown errors should NOT be retried (conservative)."""

        class WeirdCustomError(Exception):
            pass

        exc = WeirdCustomError("something weird")
        assert retry_policy.is_retryable(exc) is False

    def test_not_retryable_generic_exception(self):
        """Generic Exception without special name should NOT be retried."""
        exc = Exception("generic error")
        assert retry_policy.is_retryable(exc) is False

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
        """A caller may replace a module's ``litellm`` wholesale with a mock
        (tests/test_compiler.py does); the classifier must still decide
        instead of raising TypeError inside isinstance()."""
        with patch.object(retry_policy, "litellm", MagicMock()):
            assert retry_policy.is_retryable(_api_error(500)) is True
            assert retry_policy.is_retryable(_api_error(400)) is False
            assert retry_policy.is_retryable(RuntimeError("stream exploded")) is False


class TestGlobalNumRetriesIsNeutralised:
    """A process-global ``litellm.num_retries`` (the ``litellm: num_retries:``
    config key sets it) must not reach the sync call (#389).

    LiteLLM's sync wrapper reads ``kwargs.get("num_retries") or
    litellm.num_retries``, so the explicit 0 of the one retry policy fell
    through to the global, LiteLLM entered its own retry tier, failed to
    import tenacity (not a dependency) and raised a bare ``Exception`` - which
    the classifier rightly treats as permanent. A transient HTTP 500 became a
    hard failure after ONE provider call. Driven through the real pinned
    litellm against a local server, not a mock."""

    @pytest.fixture
    def failing_server(self, monkeypatch):
        import threading
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

        hits: list[str] = []

        class _Always500(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *args):
                pass

            def do_POST(self):
                self.rfile.read(int(self.headers.get("content-length") or 0))
                hits.append(self.path)
                body = b'{"error": {"message": "fake 500", "type": "server_error"}}'
                self.send_response(500)
                self.send_header("content-type", "application/json")
                self.send_header("content-length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        httpd = ThreadingHTTPServer(("127.0.0.1", 0), _Always500)
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        for name in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy"):
            monkeypatch.delenv(name, raising=False)
        monkeypatch.setenv("NO_PROXY", "127.0.0.1,localhost")
        try:
            yield f"http://127.0.0.1:{httpd.server_address[1]}", hits
        finally:
            httpd.shutdown()
            httpd.server_close()

    def test_sync_500_stays_transient_with_global_num_retries(self, failing_server, monkeypatch):
        base, hits = failing_server
        monkeypatch.setattr(litellm, "num_retries", 3)
        with (
            patch("openkb.agent.compiler.time.sleep") as sleep,
            pytest.raises(litellm.InternalServerError),
        ):
            _llm_call(
                "openai/fake-model",
                [{"role": "user", "content": "hi"}],
                "step",
                api_base=base,
                api_key="dummy",
            )
        # The one policy's budget, spent by the one attempt loop.
        assert len(hits) == retry_policy.MAX_LLM_ATTEMPTS
        assert sleep.call_args_list == [call(2.0), call(4.0)]

    def test_async_500_stays_transient_with_global_num_retries(self, failing_server, monkeypatch):
        base, hits = failing_server
        monkeypatch.setattr(litellm, "num_retries", 3)
        with (
            patch("asyncio.sleep", new_callable=AsyncMock),
            pytest.raises(litellm.InternalServerError),
        ):
            asyncio.run(
                _llm_call_async(
                    "openai/fake-model",
                    [{"role": "user", "content": "hi"}],
                    "step",
                    api_base=base,
                    api_key="dummy",
                )
            )
        assert len(hits) == retry_policy.MAX_LLM_ATTEMPTS


class TestIsWorthRegenerating:
    """The sweep's own gate (#389): it cannot reuse ``is_retryable``, whose
    "permanent" verdict covers exactly the failures a fresh sample fixes."""

    @pytest.mark.parametrize(
        "exc",
        [
            ValueError("LLM returned empty content for concept 'alpha'"),
            TruncatedResponseError("hit the length limit"),
            TimeoutError("gateway timeout"),
            _exc(litellm.InternalServerError),
        ],
    )
    def test_fresh_sample_may_help(self, exc):
        assert retry_policy.is_worth_regenerating(exc) is True

    @pytest.mark.parametrize(
        "cls",
        [
            litellm.AuthenticationError,
            litellm.NotFoundError,
            litellm.BadRequestError,
            litellm.ContextWindowExceededError,  # same prompt, same overflow (#196)
        ],
    )
    def test_rejected_request_is_not_regenerated(self, cls):
        assert retry_policy.is_worth_regenerating(_exc(cls)) is False
