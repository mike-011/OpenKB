"""The login of a configured address is cut out of what OpenKB CE writes (#950)."""

import base64
import logging
import os
import sys
import threading

import litellm
import pytest
from uvicorn.logging import AccessFormatter

from openkb import error_logins
from openkb.error_logins import (
    install_error_hooks,
    install_log_filter,
    remember_address,
    remember_key,
    shown_error,
    without_address_logins,
)


@pytest.fixture(autouse=True)
def no_addresses(monkeypatch):
    for name in list(os.environ):
        if name.upper().endswith(("_PROXY", "_API_BASE", "_BASE_URL", *error_logins._KEY_NAMES)):
            monkeypatch.delenv(name)
    monkeypatch.setattr(litellm, "api_base", None)
    monkeypatch.setattr(error_logins, "_seen", set())
    monkeypatch.setattr(error_logins, "_seen_keys", set())
    factory = logging.getLogRecordFactory()
    yield
    logging.setLogRecordFactory(factory)


@pytest.mark.parametrize(
    "address,text,shown",
    [
        # The whole address, and the part of a password that was read as a port.
        (
            "http://u:s3cret/x@host:1",
            "cannot open http://u:s3cret/x@host:1/v1",
            "cannot open http://***@host:1/v1",
        ),
        ("http://u:s3cret/x@host", "Invalid port: 's3cret'", "Invalid port: '***'"),
        ("http://u:12/34@host", "Invalid port: '12'", "Invalid port: '***'"),
        ("u:s3cret@host:3128", "proxy u:s3cret@host:3128 failed", "proxy ***@host:3128 failed"),
        ("http://t0ken-only@host", "bad host 't0ken-only'", "bad host '***'"),
        ("http://u:p%40ssword@host", "wrong login p@ssword", "wrong login ***"),
        (
            "http://u:s3cret@host",
            f"Basic {base64.b64encode(b'u:s3cret').decode()} refused",
            "Basic *** refused",
        ),
        # Signs as they are next to percent signs, a quote in a repr, JSON escapes.
        ("http://u:s3!cret x9@host", "bad 's3!cret%20x9'", "bad '***'"),
        ("http://u:s3+cr%C3%A4t@host", "bad s3+cr%c3%a4t, s3%2Bcr\u00e4t", "bad ***, ***"),
        ("http://u:s3'cret@host", r"InvalidURL('bad s3\'cret')", "InvalidURL('bad ***')"),
        ("http://u:s3cr\u00e4t@host", r'{"url": "s3cr\u00e4t"}', '{"url": "***"}'),
        # A byte that is not UTF-8, as the shell gives it.
        ("http://u:p\udce4ssw@host", r"bad 'p\udce4ssw', p%E4ssw", "bad '***', ***"),
        ("http://u:s3cret\uff20host", "Invalid port: 's3cret'", "Invalid port: '***'"),
        # A short part of a password does not take words and numbers out of a text.
        ("http://u:12/ab@host", "12 of 34 ab files, port 1234", "12 of 34 ab files, port 1234"),
        ("http://u:pass@host", "passed in 5 s", "passed in 5 s"),
        ("http://host:3128", "Connection to host:3128 refused", "Connection to host:3128 refused"),
    ],
)
@pytest.mark.parametrize("place", ["HTTPS_PROXY", "all_proxy", "OPENAI_API_BASE", "block", "REST"])
def test_no_part_of_the_password_is_left(monkeypatch, place, address, text, shown):
    if place == "block":
        monkeypatch.setattr(litellm, "api_base", address)
    elif place == "REST":
        remember_address(address)
    else:
        monkeypatch.setenv(place, address)
    assert without_address_logins(text) == shown
    assert without_address_logins(shown) == shown


def test_a_log_record_of_any_library_is_clean(monkeypatch, caplog):
    """Also the traceback, for a handler that OpenKB CE did not make."""
    monkeypatch.setenv("HTTPS_PROXY", "http://u:s3cret/x@host")
    install_log_filter()
    install_log_filter()
    logger = logging.getLogger("some.library")
    with caplog.at_level(logging.DEBUG):
        try:
            raise ValueError("Invalid port: 's3cret'")
        except ValueError as exc:
            logger.warning("try %d: %s", 1, exc, exc_info=True)
        logger.warning("nothing %s here", "secret")
    assert "s3cret'" not in caplog.text
    assert "try 1: Invalid port: '***'" in caplog.text
    assert "Traceback" in caplog.text and "ValueError: Invalid port: '***'" in caplog.text
    assert caplog.records[-1].args == ("secret",)


def test_the_access_log_keeps_its_line(monkeypatch, caplog):
    """The formatter of uvicorn reads the five arguments of the record."""
    monkeypatch.setenv("HTTPS_PROXY", "http://u:query@host")
    install_log_filter()
    logger = logging.getLogger("uvicorn.access")
    # A server that another test started has changed both.
    monkeypatch.setattr(logger, "propagate", True)
    monkeypatch.setattr(logger, "disabled", False)
    with caplog.at_level(logging.INFO), caplog.at_level(logging.INFO, logger="uvicorn.access"):
        args = ("127.0.0.1:5", "POST", "/api/v1/query", "1.1", 200)
        logger.info('%s - "%s %s HTTP/%s" %d', *args)
    line = AccessFormatter("%(request_line)s %(status_code)s", use_colors=False).format(
        caplog.records[-1]
    )
    assert line == "POST /api/v1/*** HTTP/1.1 200 OK"


def test_a_record_with_wrong_arguments_has_no_login(monkeypatch, capsys):
    """Logging reports such a record itself and prints the arguments."""
    monkeypatch.setenv("HTTPS_PROXY", "http://u:s3cret/x@host")
    install_log_filter()
    logger = logging.Logger("own")
    logger.addHandler(logging.StreamHandler(sys.stderr))
    text = "Invalid port: 's3cret'"
    logger.warning("%s", text, "one too many")
    err = capsys.readouterr().err
    assert "Logging error" in err and "s3cret" not in err


@pytest.mark.parametrize("address", ["http://u:p\udce4ssw@host", "http://u:p\ud800ssw@host"])
def test_an_address_that_is_not_utf8_does_not_hide_the_error(address, caplog):
    remember_address(address)
    install_log_filter()
    assert shown_error(ValueError("the real error")) == "the real error"
    logging.getLogger("some.library").warning("the real warning")
    assert "the real warning" in caplog.text


def test_a_fault_of_the_filter_shows_neither_an_error_nor_the_text(monkeypatch):
    monkeypatch.setenv("HTTPS_PROXY", "http://u:s3cret/x@host")

    def broken(login):
        raise RuntimeError(login)

    monkeypatch.setattr(error_logins, "_pattern", broken)
    shown = shown_error(ValueError("Invalid port: 's3cret'"))
    assert "s3cret" not in shown and "RuntimeError" in shown


@pytest.fixture
def hooks(monkeypatch):
    """What the hooks from before get."""
    left = []
    monkeypatch.setattr(sys, "excepthook", lambda *args: left.append(str(args[1])))
    monkeypatch.setattr(threading, "excepthook", lambda args: left.append(str(args.exc_value)))
    install_error_hooks()
    install_error_hooks()
    return left


@pytest.mark.parametrize("where", ["main", "thread"])
def test_an_error_that_nobody_catches_is_printed_clean(monkeypatch, capsys, hooks, where):
    def fail(text):
        try:
            raise ValueError(text)
        except ValueError as exc:
            if where == "main":
                sys.excepthook(type(exc), exc, exc.__traceback__)
            else:
                raise

    def run(text):
        if where == "main":
            return fail(text)
        thread = threading.Thread(target=fail, args=(text,))
        thread.start()
        thread.join()

    monkeypatch.setenv("HTTPS_PROXY", "http://u:s3cret/x@host")
    run("Invalid port: 's3cret'")
    err = capsys.readouterr().err
    assert "Traceback" in err and err.endswith("ValueError: Invalid port: '***'\n")
    assert hooks == []
    run("something else")  # without a login it goes the usual way
    assert hooks == ["something else"] and capsys.readouterr().err == ""


def test_the_search_is_quick_without_a_login(monkeypatch):
    """Every log record comes here: the 2000 names of LiteLLM are not read each time."""
    install_log_filter()
    logging.getLogRecordFactory()("n", 30, "p", 1, "text", (), None)
    error_logins._litellm_names.cache_clear()
    for _ in range(50):
        logging.getLogRecordFactory()("n", 30, "p", 1, "text", (), None)
    assert error_logins._litellm_names.cache_info().misses == 1


KEY = "sk-made-up-0123456789"


@pytest.mark.parametrize("name", ["LLM_API_KEY", "openai_api_key", "OPENKB_API_TOKEN", None])
def test_an_api_key_in_an_error_text_is_not_shown(monkeypatch, caplog, name):
    remember_key(KEY) if name is None else monkeypatch.setenv(name, f" {KEY} ")
    text = "Incorrect API key provided: {}. Check it."
    assert shown_error(ValueError(text.format(KEY))) == text.format("***")
    install_log_filter()
    logging.getLogger("some.library").warning("refused: %s", KEY)
    assert "refused: ***" in caplog.text and KEY not in caplog.text


def test_a_key_of_words_and_the_token_of_bedrock_are_not_shown(monkeypatch):
    monkeypatch.setenv("LLM_API_KEY", "correct-horse-battery-staple")
    monkeypatch.setenv("AWS_BEARER_TOKEN_BEDROCK", KEY)
    shown = shown_error(ValueError(f"refused: correct-horse-battery-staple, {KEY}"))
    assert shown == "refused: ***, ***"


@pytest.mark.parametrize("word", ["ollama", "not-needed", "placeholder-key", "123456789012"])
def test_a_word_in_place_of_a_key_stays_in_the_text(monkeypatch, word):
    monkeypatch.setenv("LLM_API_KEY", word)
    remember_key(word)
    assert shown_error(ValueError(f"{word} is not running")) == f"{word} is not running"


def test_a_server_that_repeats_the_key(monkeypatch, tmp_path):
    """The whole way of ``openkb query``, up to the console."""
    from click.testing import CliRunner

    from openkb import cli

    (tmp_path / "wiki").mkdir()
    (tmp_path / ".openkb").mkdir()
    (tmp_path / ".openkb" / "config.yaml").write_text("model: openai/m\n", encoding="utf-8")
    monkeypatch.setenv("LLM_API_KEY", KEY)

    async def refused(*args, **kwargs):
        raise RuntimeError(f"Incorrect API key provided: {KEY}")

    monkeypatch.setattr("openkb.agent.query.run_query", refused)
    result = CliRunner().invoke(cli.cli, ["--kb-dir", str(tmp_path), "query", "what?"])
    assert result.exit_code == 1
    assert "Query failed: Incorrect API key provided: ***" in result.output
    assert KEY not in result.output
