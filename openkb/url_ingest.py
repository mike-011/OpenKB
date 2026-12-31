"""Fetch remote URLs into the knowledge base's ``raw/`` directory.

This module is the input-acquisition layer for ``openkb add <URL>``: it
takes an http(s) URL, decides whether it points at a PDF or an HTML
document (using both the HTTP ``Content-Type`` header and a magic-byte
sniff so a mistyped header doesn't fool us), saves a local file under
``raw/``, and hands the path back to the caller.

The caller (``openkb.cli.add``) then dispatches the saved path to the
normal local-file ingest pipeline (``add_single_file`` →
``convert_document`` → markitdown / PageIndex), so all the existing
short-vs-long-doc routing applies automatically based on the file
extension and page count.

PDF responses are streamed to disk in chunks (large papers can be tens
of MB). HTML responses are passed through trafilatura's main-content
extractor — saving the raw HTML directly would feed nav/footer/cookie
chrome into the LLM and produce noisy summaries.
"""

from __future__ import annotations

import http.client
import os
import re
import unicodedata
import urllib.error
import urllib.request
from pathlib import Path
from urllib.parse import quote, unquote, urlparse

import click

from openkb import __version__
from openkb.error_logins import shown_error
from openkb.url_guard import open_url

_USER_AGENT = f"OpenKB-CE/{__version__} (+https://github.com/mike-011/OpenKB)"
_TIMEOUT_SECONDS = 30
_CHUNK_BYTES = 64 * 1024
_SNIFF_BYTES = 512
_HTML_MIN_EXTRACT_CHARS = 300
_HTML_MAX_BYTES = 20_000_000
_MAX_FILENAME_STEM = 80
# File names are limited to 255 bytes; this leaves room for suffixes added later.
_MAX_FILENAME_STEM_BYTES = 200


# Never quotes the link: the password must not reach the screen or a log.
LOGIN_IN_LINK = (
    "A login in a link (https://user:password@host/...) is not supported. "
    "Download the file yourself and add it by its path."
)


def has_login(link: str) -> bool:
    """True for a web link with a user name or a password before the host (#839)."""
    match = re.match(r"\s*(?:https?://+)+([^/?#]*)(.*)", link, re.IGNORECASE | re.DOTALL)
    if match is None:
        return False
    # The full-width signs become a plain "@" when a host name is read.
    host, rest = (re.sub("[\uff20\ufe6b]", "@", part) for part in match.groups())
    if "@" in host:
        return True
    # "/", "?" or "#" in a password ends the host early: ``user:pa/ss@host``.
    return "@" in rest and re.fullmatch(r"(\[[^\]]*\]|[^:]*)(:\d*)?", host) is None


# "scheme:" with any number of slashes, or "user:" when the scheme is missing,
# and all up to the last "@". A drive letter ("C:\") is not a scheme.
_LOGIN_RE = re.compile(r"([^:/\\]{2,}:[/\\]*|[^:/\\]:(?![/\\])).*[@\uff20\ufe6b]", re.DOTALL)


def hide_login(typed: str) -> str:
    """One typed path or link for a message, with ``***`` for a login in it.

    For a link that :func:`looks_like_url` does not know: one slash, quotes
    around it, another scheme, an invisible character before it. The result is
    only for reading, so this hides too much rather than too little.
    """
    return _LOGIN_RE.sub(r"\1***@", typed)


def looks_like_url(s: str) -> bool:
    """Cheap check used by ``openkb add`` to branch into URL ingest."""
    return s.strip().lower().startswith(("http://", "https://"))


def _ascii_url(url: str) -> str:
    """Return ``url`` in ASCII, the only thing ``urllib`` accepts (#632).

    A non-Latin host name gets its IDNA form (``xn--…``). Other characters,
    also those of a user name and password before the host, are percent-encoded.
    ``%`` is printable ASCII and stays, so a link that is already encoded is not
    encoded twice.
    """
    url = url.strip()
    netloc = urlparse(url).netloc
    userinfo, at, host = netloc.rpartition("@")
    if not host.isascii():
        # Not the "idna" codec: it turns "ß" into "ss", which is another name.
        labels = unicodedata.normalize("NFKC", host).lower().replace("\u3002", ".")
        ascii_host = re.sub(
            r"[^.:]+",
            lambda m: m[0] if m[0].isascii() else "xn--" + m[0].encode("punycode").decode(),
            labels,
        )
        url = url.replace(netloc, userinfo + at + ascii_host, 1)
    return re.sub(r"[^!-~]+", lambda m: quote(m[0]), url)


def _sniff_content_type(head: bytes, declared: str) -> str:
    """Return ``'pdf'``, ``'html'``, or ``'unknown'`` based on magic bytes,
    falling back to the server's declared Content-Type.

    Magic bytes win when they disagree with the header (some servers
    mislabel PDFs as ``application/octet-stream`` or send HTML
    interstitial pages with ``application/pdf``).
    """
    if head.startswith(b"%PDF-"):
        return "pdf"
    stripped = head.lstrip(b" \t\r\n\xef\xbb\xbf")  # strip BOM + leading whitespace
    if stripped[:1] == b"<":
        return "html"
    declared_main = declared.split(";")[0].strip().lower()
    if declared_main == "application/pdf":
        return "pdf"
    if declared_main.startswith("text/html") or declared_main == "application/xhtml+xml":
        return "html"
    return "unknown"


def _keep_in_filename(char: str) -> bool:
    """True for ``._-`` and for letters, digits and marks of any script."""
    if "\ufe00" <= char <= "\ufe0f":  # emoji variation selectors
        return False
    category = unicodedata.category(char)
    return char in "._-" or category[0] in "LN" or category in ("Mn", "Mc")


def _sanitize_filename(name: str, ext: str) -> str:
    """Make a filename safe for shell + filesystem use.

    - URL-decodes percent escapes.
    - Strips the existing extension **only when it matches the target
      ``ext``** — so ``"2509.11420"`` keeps its dot when we're saving a
      ``.pdf`` (the dot is part of the arxiv identifier, not an
      extension).
    - Keeps letters, digits and combining marks of all scripts and ``._-``.
      Replaces everything else with ``-``, collapses repeated ``-``, and trims.
    - Caps the stem at 80 chars and 200 bytes to fit filesystem limits.
    - Returns ``<stem><ext>``, falling back to ``document<ext>`` if the
      sanitized stem is empty.
    """
    decoded = unicodedata.normalize("NFKC", unquote(name))
    if ext and decoded.lower().endswith(ext.lower()):
        stem = decoded[: -len(ext)]
    else:
        stem = decoded
    stem = "".join(c if _keep_in_filename(c) else "-" for c in stem)
    stem = re.sub(r"-+", "-", stem).strip("-._")
    head = stem[:_MAX_FILENAME_STEM].encode()[:_MAX_FILENAME_STEM_BYTES]
    stem = head.decode(errors="ignore").rstrip("-._")
    return f"{stem}{ext}" if stem else f"document{ext}"


def _parse_content_disposition_filename(header: str | None) -> str | None:
    """Extract a filename hint from a ``Content-Disposition`` header.

    Handles three forms (in priority order):

    1. ``filename*=UTF-8''percent-encoded`` (RFC 5987)
    2. ``filename="quoted with spaces.pdf"``
    3. ``filename=unquoted-no-spaces.pdf``
    """
    if not header:
        return None
    # RFC 5987 extended form first
    m = re.search(r"filename\*=(?:[\w-]+'[\w-]*')?([^;]+)", header)
    if m:
        return unquote(m.group(1).strip())
    # Quoted form (may contain spaces / parens / commas)
    m = re.search(r'filename="([^"]+)"', header)
    if m:
        return _decode_header_name(m.group(1))
    # Unquoted form (stops at whitespace or semicolon)
    m = re.search(r"filename=([^\s;]+)", header)
    if m:
        return _decode_header_name(m.group(1))
    return None


def _decode_header_name(name: str) -> str:
    """Undo the latin-1 decoding of ``http.client`` when the server sent UTF-8."""
    try:
        return name.encode("latin-1").decode("utf-8")
    except UnicodeError:
        return name


def _pdf_filename(url: str, content_disposition: str | None) -> str:
    """Derive a ``.pdf`` filename for a downloaded PDF.

    Priority: ``Content-Disposition: filename=`` header → URL basename →
    URL host. The result is run through :func:`_sanitize_filename`.
    """
    cd_name = _parse_content_disposition_filename(content_disposition)
    if cd_name:
        return _sanitize_filename(cd_name, ".pdf")
    parsed = urlparse(url)
    last = (parsed.path.rsplit("/", 1)[-1] or parsed.netloc).strip()
    return _sanitize_filename(last or "document", ".pdf")


def _unique_path(target: Path) -> Path:
    """Return ``target`` if it doesn't exist yet, otherwise append ``_2``,
    ``_3``, … to the stem until an unused name is found.

    Prevents silent overwrites in ``raw/`` when two different URLs
    sanitize to the same filename (e.g. two blog posts both titled
    "Introduction" → both ``Introduction.md``).
    """
    if not os.path.lexists(target):  # a link that leads nowhere has the name too
        return target
    stem = target.stem
    suffix = target.suffix
    parent = target.parent
    for i in range(2, 10_000):
        candidate = parent / f"{stem}_{i}{suffix}"
        if not os.path.lexists(candidate):
            return candidate
    raise RuntimeError(f"Could not find a free filename for {target} after 10k attempts")


def _download_pdf_chunked(response, head_bytes: bytes, target: Path) -> None:
    """Write the already-read ``head_bytes`` plus the remaining streamed
    body to ``target``. Chunked so very large PDFs (50+ MB) don't sit in
    RAM.

    ``target`` appears only when it is complete (#550): until then the data is
    in a ``.part`` file, which neither ``watch`` nor ``add`` picks up. Raises
    ``EOFError`` when fewer bytes arrive than the server announced.
    """
    part = target.with_name(target.name + ".part")
    try:
        with open(part, "wb") as fh:
            fh.write(head_bytes)
            while chunk := response.read(_CHUNK_BYTES):
                fh.write(chunk)
            size = fh.tell()
        announced = response.headers.get("Content-Length") or ""
        if announced.isdigit() and size < int(announced):
            raise EOFError(f"only {size} of {announced} bytes arrived")
        part.replace(target)
    finally:
        part.unlink(missing_ok=True)


def _read_page(response, head_bytes: bytes) -> bytes | None:
    """The whole web page of the first answer, so that it is not downloaded a
    second time without the address check (#684). None if it cannot be used.
    """
    try:
        page = head_bytes + response.read(_HTML_MAX_BYTES)
    except (OSError, http.client.HTTPException) as exc:
        click.echo(f"  [ERROR] Download failed, nothing was saved: {shown_error(exc)}", err=True)
        return None
    announced = response.headers.get("Content-Length") or ""
    if len(page) > _HTML_MAX_BYTES:
        click.echo("  [ERROR] The web page is too large, nothing was saved.", err=True)
        return None
    if announced.isdigit() and len(page) < int(announced):
        click.echo(
            f"  [ERROR] Download failed, nothing was saved: only {len(page)} "
            f"of {announced} bytes arrived",
            err=True,
        )
        return None
    return page


def _extract_html(raw_html: bytes, url: str, raw_dir: Path) -> Path | None:
    """Extract the main content of the page as Markdown with trafilatura,
    and write it to ``raw/<title-slug>.md``.

    Returns the saved path, or None if extraction failed entirely. A
    short extraction (< 300 chars) is saved anyway but flagged on
    stderr — pages that are JS-rendered or paywalled often produce
    near-empty extractions.
    """
    import trafilatura

    markdown = trafilatura.extract(
        raw_html,
        output_format="markdown",
        include_links=True,
    )
    if not markdown:
        click.echo(
            "  [ERROR] No main content extracted — page may be empty, JS-rendered, or paywalled.",
            err=True,
        )
        return None

    if len(markdown) < _HTML_MIN_EXTRACT_CHARS:
        click.echo(
            f"  [WARN] Only {len(markdown)} chars extracted — page may be "
            f"JS-rendered or behind a login. Saving anyway; inspect the "
            f"resulting wiki entry and use `openkb remove` if it's empty.",
            err=True,
        )

    metadata = trafilatura.extract_metadata(raw_html)
    title = (metadata.title if metadata else None) or url
    filename = _sanitize_filename(title, ".md")
    # Pick a non-colliding name — two blog posts titled "Introduction"
    # would otherwise overwrite each other in raw/ and leave the hash
    # registry pointing at stale bytes.
    target = _unique_path(raw_dir / filename)
    target.write_text(markdown, encoding="utf-8")
    click.echo(
        f"  Extracted: {title!r}\n"
        f"  Saved: raw/{target.name} ({len(markdown) // 1024 or 1} KB clean markdown)"
    )
    return target


def fetch_url_to_raw(url: str, kb_dir: Path) -> Path | None:
    """Fetch ``url`` into ``<kb>/raw/`` and return the local path.

    Routing is decided by HTTP ``Content-Type`` validated against magic
    bytes (in case the server lies):

    - PDF  → urllib chunked download → ``raw/<sanitized>.pdf``
    - HTML → trafilatura main-content extract → ``raw/<title-slug>.md``
    - anything else → error, returns None

    The caller then hands the saved path to ``add_single_file``, so the
    existing PageIndex / markitdown routing by file extension and page
    count takes over from there.
    """
    if has_login(url):
        click.echo(f"  [ERROR] {LOGIN_IN_LINK}", err=True)
        return None

    raw_dir = kb_dir / "raw"
    raw_dir.mkdir(parents=True, exist_ok=True)

    click.echo(f"Downloading: {url}")

    try:
        # Every later step, trafilatura included, must use this same address.
        url = _ascii_url(url)
        request = urllib.request.Request(
            url,
            headers={"User-Agent": _USER_AGENT, "Accept": "*/*"},
        )
        response = open_url(request, timeout=_TIMEOUT_SECONDS)
    except urllib.error.HTTPError as exc:
        click.echo(f"  [ERROR] HTTP {exc.code} {exc.reason}", err=True)
        return None
    except urllib.error.URLError as exc:
        click.echo(f"  [ERROR] Network error: {exc.reason}", err=True)
        return None
    except Exception as exc:
        click.echo(f"  [ERROR] Fetch failed: {shown_error(exc)}", err=True)
        return None

    with response:
        declared = response.headers.get("Content-Type", "") or ""
        try:
            head_bytes = response.read(_SNIFF_BYTES)
        except (OSError, http.client.HTTPException) as exc:
            click.echo(
                f"  [ERROR] Download failed, nothing was saved: {shown_error(exc)}", err=True
            )
            return None
        actual = _sniff_content_type(head_bytes, declared)

        if actual == "pdf":
            # Derive the filename from the *post-redirect* URL — urllib
            # follows redirects by default, so the user-typed URL may
            # not be the URL that actually served the bytes (DOI / short
            # link resolvers, mirror redirects, etc.). Falls back to the
            # original input when the response doesn't expose a final
            # URL.
            final_url = response.geturl() or url
            filename = _pdf_filename(
                final_url,
                response.headers.get("Content-Disposition"),
            )
            target = _unique_path(raw_dir / filename)
            try:
                _download_pdf_chunked(response, head_bytes, target)
            except (EOFError, OSError, http.client.HTTPException) as exc:
                click.echo(
                    f"  [ERROR] Download failed, nothing was saved: {shown_error(exc)}", err=True
                )
                return None
            size_mb = target.stat().st_size / (1024 * 1024)
            click.echo(f"  Saved: raw/{target.name} ({size_mb:.1f} MB PDF)")
            return target

        if actual == "html":
            page = _read_page(response, head_bytes)
            return None if page is None else _extract_html(page, url, raw_dir)

    click.echo(
        f"  [ERROR] Unsupported content type {declared!r} for URL ingest. "
        "Download the file manually and pass its path to `openkb add` instead.",
        err=True,
    )
    return None
