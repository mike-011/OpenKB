"""The first download of a link refuses addresses that are not public (#684).

Every server here listens on this computer; no test uses the network.
"""

from __future__ import annotations

import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from socketserver import TCPServer

import pytest

from openkb.url_ingest import fetch_url_to_raw

PDF = b"%PDF-1.4\nsecret"


@pytest.fixture(autouse=True)
def _url_guard(monkeypatch):
    """Replaces the fixture of conftest.py: here the check stays on."""
    for name in ("http_proxy", "https_proxy", "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.delenv("no_proxy", raising=False)
    monkeypatch.delenv("OPENKB_ALLOW_PRIVATE_URLS", raising=False)


class _Server(ThreadingHTTPServer):
    def server_bind(self) -> None:
        """Without the question to the DNS server for the name of 127.0.0.2 (#957)."""
        TCPServer.server_bind(self)
        self.server_name, self.server_port = self.server_address


@pytest.fixture
def serve():
    """Start a server; ``serve(host, location=...)`` returns (base URL, requests)."""
    servers = []

    def start(
        host="127.0.0.1",
        *,
        location=None,
        body=PDF,
        content_type="application/pdf",
        then_location=None,
        announced=None,
    ):
        """``then_location`` redirects every request after the first one."""
        requests: list[str] = []

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                requests.append(self.path)
                target = location or (then_location if len(requests) > 1 else None)
                if target:
                    self.send_response(302)
                    self.send_header("Location", target)
                    self.end_headers()
                    return
                self.send_response(200)
                self.send_header("Content-Type", content_type)
                self.send_header("Content-Length", str(announced or len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_CONNECT(self):  # what a proxy gets for an https link
                requests.append(f"CONNECT {self.path}")
                self.send_error(502)

            def log_message(self, *args):
                pass

        server = _Server((host, 0), Handler)
        servers.append(server)
        # A short poll: shutdown() waits for the next one.
        threading.Thread(target=server.serve_forever, args=(0.01,), daemon=True).start()
        return f"http://{host}:{server.server_port}", requests

    yield start
    for server in servers:
        server.shutdown()
        server.server_close()


def _saved(tmp_path):
    return [p.name for p in tmp_path.glob("raw/*")]


@pytest.mark.parametrize("host", ["127.0.0.1", "localhost"])
def test_private_address_is_refused(tmp_path, capsys, serve, host):
    base, requests = serve()
    url = base.replace("127.0.0.1", host) + "/paper.pdf"

    assert fetch_url_to_raw(url, tmp_path) is None

    assert requests == [] and _saved(tmp_path) == []
    error = capsys.readouterr().err
    assert f"{host} is not a public address" in error
    assert "OPENKB_ALLOW_PRIVATE_URLS=1" in error


@pytest.mark.parametrize("hops", [1, 2])
def test_redirect_to_a_private_address_is_refused(tmp_path, capsys, monkeypatch, serve, hops):
    # 127.0.0.1 plays the public server, 127.0.0.2 the internal one.
    monkeypatch.setattr("openkb.url_guard._is_public", lambda address: address == "127.0.0.1")
    internal, internal_requests = serve("127.0.0.2")
    target = f"{internal}/secret.pdf"
    for _ in range(hops):
        target, _requests = serve(location=target)

    assert fetch_url_to_raw(f"{target}/paper.pdf", tmp_path) is None

    assert internal_requests == [] and _saved(tmp_path) == []
    assert "127.0.0.2 is not a public address" in capsys.readouterr().err


def test_public_address_is_downloaded_through_a_redirect(tmp_path, monkeypatch, serve):
    monkeypatch.setattr("openkb.url_guard._is_public", lambda address: address == "127.0.0.1")
    paper, _ = serve()
    link, _ = serve(location=f"{paper}/paper.pdf")

    saved = fetch_url_to_raw(f"{link}/doi", tmp_path)

    assert saved is not None and saved.read_bytes() == PDF


def test_redirect_out_of_http_is_refused(tmp_path, capsys, monkeypatch, serve):
    monkeypatch.setattr("openkb.url_guard._is_public", lambda address: address == "127.0.0.1")
    link, _ = serve(location="ftp://127.0.0.2/secret.pdf")

    assert fetch_url_to_raw(f"{link}/paper.pdf", tmp_path) is None
    assert "unknown url type: ftp" in capsys.readouterr().err


@pytest.mark.parametrize("value", ["1", "true"])
def test_switch_allows_a_private_address(tmp_path, monkeypatch, serve, value):
    monkeypatch.setenv("OPENKB_ALLOW_PRIVATE_URLS", value)
    base, _ = serve()

    saved = fetch_url_to_raw(f"{base}/paper.pdf", tmp_path)

    assert saved is not None and saved.read_bytes() == PDF


def test_switch_allows_a_web_page(tmp_path, monkeypatch, serve):
    monkeypatch.setenv("OPENKB_ALLOW_PRIVATE_URLS", "1")
    text = "A page of the local network, long enough to be kept. " * 20
    page = f"<html><head><title>Intranet</title></head><body><p>{text}</p></body></html>"
    base, requests = serve(body=page.encode(), content_type="text/html")

    saved = fetch_url_to_raw(f"{base}/page", tmp_path)

    assert saved is not None and "local network" in saved.read_text(encoding="utf-8")
    assert requests == ["/page"]


def test_proxy_is_not_asked_for_a_private_address(tmp_path, capsys, monkeypatch, serve):
    proxy, requests = serve()
    monkeypatch.setenv("http_proxy", proxy)

    assert fetch_url_to_raw("http://192.168.0.17/paper.pdf", tmp_path) is None

    assert requests == []
    assert "192.168.0.17 is not a public address" in capsys.readouterr().err


def test_proxy_on_a_private_address_still_serves_public_links(tmp_path, monkeypatch, serve):
    proxy, requests = serve()
    monkeypatch.setenv("http_proxy", proxy)

    assert fetch_url_to_raw("http://8.8.8.8/paper.pdf", tmp_path) is not None
    assert requests == ["http://8.8.8.8/paper.pdf"]


# Other spellings of 127.0.0.1 and of a private address that some URL readers accept.
SPELLINGS = [
    "127.0.0.1",
    "127%2e0%2e0%2e1",
    "127%2E0%2E0%2E1",
    "%31%32%37.0.0.1",
    "127%252e0%252e0%252e1",
    "2130706433",
    "0x7f000001",
    "0X7F.1",
    "0177.0.0.1",
    "010.0.0.1",
    "127.1",
    "127.0.0.1.",
    "127%2e0%2e0%2e1%2e",
    "localhost",
    "LOCALHOST.",
    "[::1]",
    "[::ffff:127.0.0.1]",
    "[::ffff:7f00:1]",
    "[::ffff:0:127.0.0.1]",
    "[::ffff:0:c0a8:1]",
    "%5B::1%5D",
    "[fe80::1%25eth0]",
    "%EF%BC%91%EF%BC%92%EF%BC%97.0.0.1",  # full-width digits
    "127%E3%80%820%E3%80%820%E3%80%821",  # ideographic full stops
    "127.0.0%C2%AD.1",  # a soft hyphen, which IDNA drops
    "127.0.0.1%5C@8.8.8.8",
    "8.8.8.8@127.0.0.1",
]


@pytest.mark.parametrize("scheme", ["http", "https"])
@pytest.mark.parametrize("redirect", [False, True], ids=["typed", "redirect"])
@pytest.mark.parametrize("host", SPELLINGS)
def test_proxy_is_not_asked_for_another_spelling(
    tmp_path, capsys, monkeypatch, serve, host, redirect, scheme
):
    link = f"{scheme}://{host}/secret.pdf"
    proxy, requests = serve(location=link if redirect else None)
    monkeypatch.setenv("http_proxy", proxy)
    monkeypatch.setenv("https_proxy", proxy)
    first = "http://8.8.8.8/paper.pdf"

    assert fetch_url_to_raw(first if redirect else link, tmp_path) is None

    assert requests == ([first] if redirect else [])
    assert _saved(tmp_path) == []
    error = capsys.readouterr().err
    assert "OPENKB_ALLOW_PRIVATE_URLS=1" in error or "A login in a link" in error


@pytest.mark.parametrize("typed", ["１２７.0.0.1", "①②⑦。0。0。1"])
@pytest.mark.parametrize("scheme", ["http", "https"])
def test_proxy_is_not_asked_for_full_width_digits(tmp_path, monkeypatch, serve, typed, scheme):
    proxy, requests = serve()
    monkeypatch.setenv(f"{scheme}_proxy", proxy)

    assert fetch_url_to_raw(f"{scheme}://{typed}/secret.pdf", tmp_path) is None
    assert requests == []


def test_a_login_in_a_redirect_is_not_shown(tmp_path, capsys, monkeypatch, serve):
    proxy, _ = serve(location="https://bob:hunter2@files.example.org/a.pdf")
    monkeypatch.setenv("http_proxy", proxy)
    monkeypatch.setenv("https_proxy", proxy)

    assert fetch_url_to_raw("http://8.8.8.8/paper.pdf", tmp_path) is None
    assert "hunter2" not in capsys.readouterr().err


@pytest.fixture
def no_dns(monkeypatch):
    """This computer resolves no name, as in a network where only the proxy does."""
    import socket

    real = socket.getaddrinfo

    def getaddrinfo(host, *args, **kwargs):
        if host != "127.0.0.1":
            raise socket.gaierror(socket.EAI_NONAME, "Name or service not known")
        return real(host, *args, **kwargs)

    monkeypatch.setattr(socket, "getaddrinfo", getaddrinfo)


@pytest.mark.parametrize("name", ["intranet", "wiki.corp", "nas.local", "a.invalid", "x.LOCALHOST"])
def test_proxy_is_not_asked_for_a_local_name(tmp_path, capsys, monkeypatch, serve, no_dns, name):
    proxy, requests = serve()
    monkeypatch.setenv("http_proxy", proxy)

    assert fetch_url_to_raw(f"http://{name}/paper.pdf", tmp_path) is None
    assert requests == []
    assert f"{name.lower()} is not a public name" in capsys.readouterr().err


@pytest.mark.parametrize(
    ("link", "asked"),
    [
        ("http://files.example.org:8080/a%20b.pdf?q=1", None),
        ("http://files%2Eexample.org/a.pdf", "http://files.example.org/a.pdf"),
        ("http://приклад.укр/a.pdf", "http://xn--80aikifvh.xn--j1amh/a.pdf"),
        ("https://files.example.org/a.pdf", "CONNECT files.example.org:443"),
        ("https://files%2Eexample.org:8443/a.pdf", "CONNECT files.example.org:8443"),
    ],
)
def test_a_public_name_that_only_the_proxy_resolves(
    tmp_path, monkeypatch, serve, no_dns, link, asked
):
    """The proxy gets the spelling that was checked."""
    proxy, requests = serve()
    monkeypatch.setenv("http_proxy", proxy)
    monkeypatch.setenv("https_proxy", proxy)

    fetch_url_to_raw(link, tmp_path)

    assert requests == [asked or link]


def test_downloader_names_openkb_ce(tmp_path):
    from unittest.mock import patch

    with patch("openkb.url_ingest.open_url", side_effect=OSError("stop")) as opened:
        fetch_url_to_raw("https://noname099.xyz/a", tmp_path)

    agent = opened.call_args.args[0].get_header("User-agent")
    assert agent.startswith("OpenKB-CE/")
    assert agent.endswith(" (+https://github.com/mike-011/OpenKB)")


@pytest.mark.parametrize(
    ("address", "public"),
    [
        ("127.0.0.1", False),
        ("192.168.0.17", False),
        ("169.254.169.254", False),
        ("0.0.0.0", False),
        ("::1", False),
        ("fe80::1%eth0", False),
        ("fd00::1", False),
        ("::ffff:127.0.0.1", False),
        ("::127.0.0.1", False),
        ("64:ff9b::7f00:1", False),
        ("64:ff9b::c0a8:1", False),
        ("fec0::1", False),
        ("ff02::1", False),
        ("224.0.0.1", False),
        ("::ffff:0:127.0.0.1", False),  # translated, ::ffff:0:0:0/96
        ("::ffff:0:c0a8:1", False),
        ("64:ff9b:1::7f00:1", False),  # local NAT64
        ("2002:7f00:1::1", False),  # 6to4
        ("2001:0:7f00:1::1", False),  # Teredo
        ("::c0a8:1", False),
        ("64:ff9b::808:808", True),
        ("::ffff:0:808:808", True),
        ("8.8.8.8", True),
        ("2001:4860:4860::8888", True),
    ],
)
def test_which_addresses_are_public(address, public):
    from openkb.url_guard import _is_public

    assert _is_public(address) is public


def test_web_page_is_not_downloaded_a_second_time(tmp_path, monkeypatch, serve):
    """A second download could be redirected inwards, and with ``http_proxy``
    trafilatura does not check addresses. The first answer is used instead."""
    monkeypatch.setattr("openkb.url_guard._is_public", lambda address: address == "127.0.0.2")
    monkeypatch.setattr("trafilatura.downloads._ssrf_active", lambda config: False)
    internal, internal_requests = serve(body=b"<html><p>secret</p></html>")
    text = "The public page, long enough to be kept as it is. " * 20
    page = f"<html><head><title>Public</title></head><body><p>{text}</p></body></html>"
    public, requests = serve(
        "127.0.0.2",
        body=page.encode(),
        content_type="text/html",
        then_location=f"{internal}/secret",
    )

    saved = fetch_url_to_raw(f"{public}/page", tmp_path)

    assert requests == ["/page"] and internal_requests == []
    assert saved is not None and "public page" in saved.read_text(encoding="utf-8")


@pytest.mark.parametrize("sent", [b"<html>", b"<html>" + b"x" * 2000])
def test_a_broken_off_web_page_is_not_saved(tmp_path, capsys, monkeypatch, serve, sent):
    monkeypatch.setenv("OPENKB_ALLOW_PRIVATE_URLS", "1")
    base, _ = serve(body=sent, content_type="text/html", announced=5000)

    assert fetch_url_to_raw(f"{base}/page", tmp_path) is None
    assert _saved(tmp_path) == []
    assert "Download failed" in capsys.readouterr().err


def test_a_too_large_web_page_is_not_saved(tmp_path, capsys, monkeypatch, serve):
    monkeypatch.setenv("OPENKB_ALLOW_PRIVATE_URLS", "1")
    monkeypatch.setattr("openkb.url_ingest._HTML_MAX_BYTES", 1000)
    base, _ = serve(body=b"<html>" + b"x" * 2000, content_type="text/html")

    assert fetch_url_to_raw(f"{base}/page", tmp_path) is None
    assert _saved(tmp_path) == []
    assert "too large" in capsys.readouterr().err
