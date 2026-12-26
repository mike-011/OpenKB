"""The first download of a link refuses addresses that are not public (#684).

Every server here listens on this computer; no test uses the network.
"""

from __future__ import annotations

import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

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

            def log_message(self, *args):
                pass

        server = ThreadingHTTPServer((host, 0), Handler)
        servers.append(server)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        return f"http://{host}:{server.server_port}", requests

    yield start
    for server in servers:
        server.shutdown()
        server.server_close()


def _saved(tmp_path):
    return [p.name for p in (tmp_path / "raw").iterdir()]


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
