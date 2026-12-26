"""A link with non-Latin characters is turned into ASCII before it is requested (#632)."""

from __future__ import annotations

import io
from unittest.mock import MagicMock, patch

import pytest

from openkb.url_ingest import _ascii_url, fetch_url_to_raw


def _response(body: bytes, content_type: str) -> MagicMock:
    stream = io.BytesIO(body)
    response = MagicMock()
    response.read = stream.read
    response.headers = {"Content-Type": content_type}
    response.geturl.return_value = None
    response.__enter__.return_value = response
    return response


def _requested(url: str, tmp_path) -> str:
    """The address that ``url`` is requested as; no network is used."""
    response = _response(b"%PDF-1.4 x", "application/pdf")
    with patch("urllib.request.urlopen", return_value=response) as urlopen:
        assert fetch_url_to_raw(url, tmp_path) is not None
    return urlopen.call_args.args[0].full_url


# A link with a login is checked on the conversion alone: whether ``add``
# requests such a link is not the subject here.
@pytest.mark.parametrize(
    ("typed", "sent"),
    [
        pytest.param(
            "https://user:päss@example.com/", "https://user:p%C3%A4ss@example.com/", id="password"
        ),
        pytest.param(
            "https://Користувач:a.Ж@приклад.укр:8443/a",
            "https://%D0%9A%D0%BE%D1%80%D0%B8%D1%81%D1%82%D1%83%D0%B2%D0%B0%D1%87:a.%D0%96"
            "@xn--80aikifvh.xn--j1amh:8443/a",
            id="user-password-host-port",
        ),
        pytest.param(
            "https://me@пошта:x@example.com/",
            "https://me@%D0%BF%D0%BE%D1%88%D1%82%D0%B0:x@example.com/",
            id="at-sign-in-the-user-name",
        ),
        pytest.param(
            "https://приклад.укр@приклад.укр/",
            "https://%D0%BF%D1%80%D0%B8%D0%BA%D0%BB%D0%B0%D0%B4.%D1%83%D0%BA%D1%80"
            "@xn--80aikifvh.xn--j1amh/",
            id="user-name-equal-to-the-host",
        ),
    ],
)
def test_user_info_is_percent_encoded(typed, sent):
    assert _ascii_url(typed) == sent


@pytest.mark.parametrize(
    ("typed", "sent"),
    [
        pytest.param(
            "https://noname099.xyz/Україна",
            "https://noname099.xyz/%D0%A3%D0%BA%D1%80%D0%B0%D1%97%D0%BD%D0%B0",
            id="path",
        ),
        pytest.param(
            "https://noname099.xyz/a?q=мир&n=1",
            "https://noname099.xyz/a?q=%D0%BC%D0%B8%D1%80&n=1",
            id="query",
        ),
        pytest.param(
            "https://noname099.xyz/%D0%BC%D0%B8%D1%80/світ",
            "https://noname099.xyz/%D0%BC%D0%B8%D1%80/%D1%81%D0%B2%D1%96%D1%82",
            id="already-encoded-is-kept",
        ),
        pytest.param(
            "https://Приклад.укр:8443/a",
            "https://xn--80aikifvh.xn--j1amh:8443/a",
            id="host",
        ),
        # The IDNA codec of the standard library would ask "strasse", another name.
        pytest.param("http://straße.invalid/", "http://xn--strae-oqa.invalid/", id="sharp-s"),
        pytest.param("http://приклад。укр", "http://xn--80aikifvh.xn--j1amh", id="ideographic-dot"),
    ],
)
def test_link_is_requested_as_ascii(typed, sent, tmp_path):
    assert _requested(typed, tmp_path) == sent


@pytest.mark.parametrize(
    "url",
    [
        "https://noname099.xyz/a%20b?x=%2F&y=[1]|{2}#top",
        "https://User@NoName099.xyz:8080/100%?",
    ],
)
def test_ascii_link_is_not_changed(url):
    assert _ascii_url(url) == url


def test_web_page_is_extracted_from_the_same_address(tmp_path):
    """trafilatura downloads the page a second time, with its own address checks."""
    response = _response(b"<html></html>", "text/html")
    with (
        patch("urllib.request.urlopen", return_value=response) as urlopen,
        patch("trafilatura.fetch_url", return_value=None) as fetch,
    ):
        fetch_url_to_raw("https://приклад.укр/сторінка", tmp_path)
    sent = urlopen.call_args.args[0].full_url
    assert sent.isascii()
    fetch.assert_called_once_with(sent)
