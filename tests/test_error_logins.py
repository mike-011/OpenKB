"""The login of a configured address is cut out of what OpenKB CE writes (#950)."""

import base64
import logging
import os

import litellm
import pytest

from openkb import error_logins
from openkb.error_logins import install_log_filter, remember_address, without_address_logins


@pytest.fixture(autouse=True)
def no_addresses(monkeypatch):
    for name in list(os.environ):
        if name.upper().endswith(("_PROXY", "_API_BASE", "_BASE_URL")):
            monkeypatch.delenv(name)
    monkeypatch.setattr(litellm, "api_base", None)
    monkeypatch.setattr(error_logins, "_seen", set())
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
