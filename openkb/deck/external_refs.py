"""Find what a deck loads from the network when it is opened (#755).

A deck is HTML that a model wrote from the user's documents. A foreign server
that is asked for a picture learns the address, the time, and whatever text the
URL carries. So every place that loads a URL counts, not only ``<img src>``.

:func:`find_external_refs` reports them. :func:`with_network_policy` adds a
policy to the page that makes the browser refuse network requests, also those
that a script puts together, which no check of the text can find.

Links the reader has to click (``<a href>``) load nothing and are allowed.
"""

from __future__ import annotations

import re
from html import unescape
from html.parser import HTMLParser
from urllib.parse import unquote

__all__ = ["find_external_refs", "with_network_policy"]

# ─── URLs ────────────────────────────────────────────────────────────────────

_SCHEME = re.compile(r"[a-z][a-z0-9+.\-]*:", re.IGNORECASE)
_LOCAL_SCHEMES = frozenset({"data:", "blob:", "about:", "javascript:"})
_EDGE_CHARS = "".join(map(chr, range(0x21)))  # what a browser strips from a URL


def _clean(url: str) -> str:
    return re.sub(r"[\t\r\n]", "", url.strip(_EDGE_CHARS))


def _is_external(url: str) -> bool:
    url = _clean(url)
    if url[:2].replace("\\", "/") == "//":
        return True
    scheme = _SCHEME.match(url)
    return scheme is not None and scheme[0].lower() not in _LOCAL_SCHEMES


# ─── CSS ─────────────────────────────────────────────────────────────────────

_CSS_ESCAPE = re.compile(r"\\(?:([0-9a-fA-F]{1,6})[ \t\n]?|\n|(.))", re.DOTALL)
_CSS_TOKEN = re.compile(
    r"""
      /\*.*?(?:\*/|\Z)
    | (?P<string>"(?:[^"\\\n]|\\.)*(?:"|\Z)|'(?:[^'\\\n]|\\.)*(?:'|\Z))
    | (?P<name>@?(?:[-\w]|[^\x00-\x7f]|\\[0-9a-fA-F]{1,6}[ \t\n]?|\\[^\n0-9a-fA-F])+)(?P<call>\()?
    | (?P<other>.)
    """,
    re.DOTALL | re.VERBOSE,
)
_CSS_BARE_URL = re.compile(r"\s*(?!\s|[\"'])((?:[^)\\]|\\.)*)\)?", re.DOTALL)
# Functions whose text argument is a URL.
_CSS_URL_CALLS = frozenset({"url", "src", "image", "image-set", "-webkit-image-set"})


def _css_text(raw: str) -> str:
    """Resolve the escapes of a CSS name, string or bare URL."""

    def char(match: re.Match[str]) -> str:
        if match[1]:
            code = int(match[1], 16)
            return chr(code) if 0 < code <= 0x10FFFF else "\ufffd"
        return match[2] or ""

    return _CSS_ESCAPE.sub(char, raw)


def _css_refs(css: str) -> list[str]:
    css = re.sub(r"\r\n?|\f", "\n", css)
    found: list[str] = []
    calls: list[str] = []  # the functions around the current place
    at_rule = ""
    pos = 0

    def check(url: str) -> None:
        if at_rule == "@namespace":
            return  # a name that looks like a URL
        if _is_external(url):
            found.append(f"{'@import ' if at_rule == '@import' else 'CSS '}{_short(url)}")
        elif at_rule == "@import":
            found.extend(_data_refs(url))

    while match := _CSS_TOKEN.match(css, pos):
        pos = match.end()
        if (string := match["string"]) is not None:
            if at_rule == "@import" or _CSS_URL_CALLS.intersection(calls):
                check(_css_text(string[1:].removesuffix(string[0])))
        elif match["name"] is not None:
            name = _css_text(match["name"]).lower()
            if name.startswith("@"):
                at_rule = name
            if match["call"]:
                bare = _CSS_BARE_URL.match(css, pos) if name == "url" else None
                if bare:
                    check(_css_text(bare[1]))
                    pos = bare.end()
                else:
                    calls.append(name)
        elif match["other"] is not None:
            char = match["other"]
            if char == "(":
                calls.append("")
            elif char == ")" and calls:
                calls.pop()
            elif char in ";{}":
                at_rule = ""
                if char != ";":
                    calls.clear()
    return found


# ─── HTML ────────────────────────────────────────────────────────────────────

_LOADING_ATTRS = frozenset({"src", "poster", "background"})
_SRCSET_ATTRS = frozenset({"srcset", "imagesrcset"})
_CSS_ATTRS = frozenset(
    "style fill stroke filter mask clip-path cursor"
    " marker marker-start marker-mid marker-end".split()
)
_CLICKED_TAGS = frozenset({"a", "area"})  # their ``href`` waits for the reader
_NESTED_PAGE_TAGS = frozenset({"iframe", "frame", "object", "embed", "link"})
_ANIMATION_TAGS = frozenset({"set", "animate"})
# The parser hands over their content as text. A browser reads it as elements
# in some places, for example inside <svg>.
_TEXT_TAGS = frozenset(
    "style script title textarea noscript noembed noframes iframe xmp plaintext".split()
)

_SRCSET_ITEM = re.compile(r"[\s,]*([^\s]+)([^,]*)")
_REFRESH = re.compile(r"\s*[\d.]*[\s;,]+(?:url\s*=\s*)?[\"']?([^\"']*)", re.IGNORECASE)
_SCRIPT_LOAD = re.compile(
    r"""(?:\bimport\b[^;'"`]{0,200}
        | \b(?:fetch|importScripts|sendBeacon|Worker|WebSocket|EventSource)\s*\(\s*
        | \.src\s*=\s*)
        ["'`]\s*((?:(?:https?|wss?):)?//[^"'`\s]*)""",
    re.IGNORECASE | re.VERBOSE,
)
_MAX_NESTING = 5


def _short(url: str) -> str:
    url = _clean(url)
    return repr(url if len(url) <= 100 else url[:100] + "…")


def _data_refs(url: str, depth: int = 0) -> list[str]:
    """What a page or style sheet inside a ``data:`` URL loads itself."""
    head, comma, body = _clean(url).partition(",")
    if not comma or not head.lower().startswith("data:"):
        return []
    if head.lower().endswith(";base64"):
        import base64

        try:
            text = base64.b64decode(unquote(body) + "===").decode("utf-8", "replace")
        except ValueError:
            return []
    else:
        text = unquote(body)
    if "css" in head.lower():
        return _css_refs(text)
    return _html_refs(text, depth + 1)


class _RefParser(HTMLParser):
    def __init__(self, depth: int) -> None:
        super().__init__()
        self.depth = depth
        self.refs: list[str] = []
        self._text_tag = ""
        self._text: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self._end_text()
        self._text_tag = tag if tag in _TEXT_TAGS else ""
        # Not a dict: of two attributes with one name the browser takes the first.
        values = [(name, value or "") for name, value in attrs]
        for name, value in values:
            for url in self._loaded_urls(tag, name, value, values):
                if _is_external(url):
                    self.refs.append(f"<{tag} {name}={_short(url)}>")
                elif tag in _NESTED_PAGE_TAGS:
                    self.refs += _data_refs(url, self.depth)
            if name in _CSS_ATTRS:
                self.refs += _css_refs(value)
            elif name == "srcdoc":
                self.refs += _html_refs(value, self.depth + 1)

    @staticmethod
    def _loaded_urls(tag: str, name: str, value: str, attrs: list[tuple[str, str]]) -> list[str]:
        if name in _LOADING_ATTRS or (tag, name) == ("object", "data"):
            return [value]
        if name in ("href", "xlink:href"):
            return [] if tag in _CLICKED_TAGS else [value]
        if name in _SRCSET_ATTRS:
            return _srcset_urls(value)
        if tag == "meta" and name == "content":
            refresh = any(n == "http-equiv" and v.strip().lower() == "refresh" for n, v in attrs)
            target = _REFRESH.match(value) if refresh else None
            return [target[1]] if target else []
        if tag in _ANIMATION_TAGS and name in ("to", "from", "by", "values"):
            changed = [v.strip().lower() for n, v in attrs if n == "attributename"]
            if any(v in ("href", "xlink:href") for v in changed):
                return value.split(";")
        return []

    def handle_data(self, data: str) -> None:
        if self._text_tag:
            self._text.append(data)

    def handle_endtag(self, tag: str) -> None:
        self._end_text()

    def close(self) -> None:
        super().close()
        self._end_text()

    def _end_text(self) -> None:
        text, tag = "".join(self._text), self._text_tag
        self._text, self._text_tag = [], ""
        if tag == "style":
            self.refs += _css_refs(text)
            if "&" in text:  # inside <svg> a browser resolves entities here
                self.refs += _css_refs(unescape(text))
        elif tag == "script":
            self.refs += [f"script {_short(url)}" for url in _SCRIPT_LOAD.findall(text)]
        if "<" in text:
            self.refs += _html_refs(text, self.depth + 1)

    def handle_comment(self, data: str) -> None:
        # A browser ends these comments earlier than some versions of the parser.
        if data.startswith((">", "->")) or "--!>" in data:
            self.refs += _html_refs(data.partition(">")[2], self.depth + 1)

    def unknown_decl(self, data: str) -> None:
        self.refs += _html_refs(data.partition(">")[2], self.depth + 1)


def _srcset_urls(value: str) -> list[str]:
    urls = []
    pos = 0
    while match := _SRCSET_ITEM.match(value, pos):
        urls.append(match[1].rstrip(","))
        # "a.png, b.png": a comma right after the URL ends this item.
        pos = match.end(1) if match[1].endswith(",") else match.end()
    return urls


def _html_refs(html: str, depth: int) -> list[str]:
    if depth > _MAX_NESTING:
        return [f"more than {_MAX_NESTING} pages inside each other"]
    parser = _RefParser(depth)
    parser.feed(html)
    parser.close()
    return parser.refs


def find_external_refs(html: str) -> list[str]:
    """Everything in ``html`` that loads from the network, in page order."""
    return list(dict.fromkeys(_html_refs(html, 0)))


# ─── Policy ──────────────────────────────────────────────────────────────────

_POLICY = (
    '<meta http-equiv="Content-Security-Policy" content="'
    "default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; "
    "img-src data: blob:; font-src data:; media-src data: blob:; "
    "base-uri 'none'; form-action 'none'\">"
)
# Up to the doctype, with comments that every browser ends at the same place. The
# policy has to stay behind the doctype, or the page loses its standards mode.
_BEFORE_DOCTYPE = re.compile(r"\s+|<\?[^>]*>|<!--(?!-?>)(?:(?!--!?>|<!--).)*-->", re.DOTALL)
_DOCTYPE = re.compile(r"<!doctype[^>]*>", re.IGNORECASE)


def with_network_policy(html: str) -> str:
    """``html`` with a policy that forbids network requests, as its first element.

    It travels with the file, so it also holds for a deck opened from the disk
    and for the web interface, which shows a copy without the HTTP headers. It
    does not stop a script that sends the reader to another page.
    """
    end = 1 if html.startswith("\ufeff") else 0
    while part := _BEFORE_DOCTYPE.match(html, end):
        end = part.end()
    doctype = _DOCTYPE.match(html, end)
    at = doctype.end() if doctype else 0
    if html.startswith(_POLICY, at):
        return html
    return html[:at] + _POLICY + html[at:]
