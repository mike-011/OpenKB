"""Endpoint scrubber for stored benchmark output (rule #77; #235, #294, #389).

Everything the suite writes to ``results.json`` / ``report.md`` goes through
``mask_stored`` first, so a published run carries no infrastructure
identifier of the machine it ran against. The scrubber has two duties that
pull against each other: leak nothing, and leave ordinary text alone — it
rewrites answers and logs that a reviewer will read as evidence.

It runs AFTER judging: verdicts are computed on the raw text.
"""

from __future__ import annotations

import ipaddress
import re
import urllib.parse
from typing import Any

PLACEHOLDER_HOST = "192.168.0.203"  # approved placeholder pool value (rule #77)

_URL_RE = re.compile(r"""[a-zA-Z][a-zA-Z0-9+.-]*://[^\s"'<>]+""")
# The same URL as it appears inside a JSON string ("http:\/\/host\/path") and
# percent-encoded inside another URL or a form body ("http%3A%2F%2Fhost").
_JSON_ESCAPED_URL_RE = re.compile(r"""[a-zA-Z][a-zA-Z0-9+.-]*:\\/\\/[^\s"'<>]+""")
_PERCENT_ENCODED_URL_RE = re.compile(
    r"""[a-zA-Z][a-zA-Z0-9+.-]*%3A%2F%2F[^\s"'<>&;]+""", re.IGNORECASE
)
_TRAILING_PUNCT = ".,;:!?)]}"
_MATCHING_PAIR = {")": "(", "]": "[", "}": "{"}

# An IPv4 literal is not preceded or followed by a digit or by ".digit": a
# sentence-final full stop does not hide it ("refused by 192.168.0.9."), and
# a longer dotted number ("300.1.2.3.4") is not rewritten.
_IPV4 = r"\d{1,3}(?:\.\d{1,3}){3}"
_IPV4_RE = re.compile(rf"(?<!\d)(?<!\d\.){_IPV4}(?!\d)(?!\.\d)")
# An IPv6 candidate must not start or end inside a word, so "std::string" and
# "tests/test_x.py::test_name" are not addresses. The optional dotted tail
# keeps an IPv4-mapped address ("::ffff:192.168.0.9") ONE literal.
_IPV6_RE = re.compile(
    rf"(?<![\w:.])(?:[0-9a-fA-F]{{0,4}}:){{2,7}}(?:{_IPV4}|[0-9a-fA-F]{{0,4}})(?![\w:])"
)

_LABEL = r"[A-Za-z0-9](?:[A-Za-z0-9-]*[A-Za-z0-9])?"
# A dotted name whose last label starts with a letter: "gpu.noname099.xyz".
_DOTTED_NAME = rf"(?:{_LABEL}\.)+[A-Za-z][A-Za-z0-9-]*"
_PORT = r":\d{1,5}"

# host='name' / host="name" / 'host': 'name' / host=name — client errors and
# connection settings name the host under this key.
_HOST_QUOTED_RE = re.compile(
    r"""(\bhost(?:name)?['"]?\s*[=:]\s*)(['"])([^'"\s]+)\2""", re.IGNORECASE
)
_HOST_ASSIGNED_RE = re.compile(r"""(\bhost(?:name)?=)([^\s'",;()\[\]{}]+)""", re.IGNORECASE)
# "... to host name:port" / "... to host dotted.name" / "Host: dotted.name" —
# the word "host" in front makes a single-label name with a port, or a dotted
# name, a host.
_HOST_WORD_RE = re.compile(
    rf"(\bhost(?:\s*:\s*|\s+))(?:(?P<with_port>{_LABEL}(?:\.{_LABEL})*)(?={_PORT}(?!\w))|(?P<dotted>{_DOTTED_NAME})(?![\w-]))",
    re.IGNORECASE,
)
# dotted.name:port anywhere; a single-label name:port only with a 4-5 digit
# port ("hogwarts:11434"), so "error:404" and "status:200" stay as they are.
_DOTTED_NAME_PORT_RE = re.compile(rf"(?<![\w.-])(?P<name>{_DOTTED_NAME})(?={_PORT}(?!\w))")
_BARE_NAME_PORT_RE = re.compile(
    r"(?<![\w.-])(?P<name>[A-Za-z][A-Za-z0-9-]+)(?=:(?P<port>\d{4,5})(?!\w))"
)

# "cli.py:852" is a file and a line, not a host and a port.
_FILE_SUFFIXES = frozenset(
    "c cfg cpp css go h html ini java js json lock log md mjs py pyc rb rs sh "
    "toml ts tsx txt yaml yml".split()
)
# "port:11434" is a key and a value, not a host and a port.
_KEY_WORDS = frozenset(
    "code count ctx errno error exit id length line pid port seed size status "
    "timeout tokens".split()
)


def _split_trailing_punct(text: str) -> tuple[str, str]:
    """Split prose punctuation that wraps a URL off its end: (url, tail)."""
    end = len(text)
    while end and text[end - 1] in _TRAILING_PUNCT:
        closer = text[end - 1]
        opener = _MATCHING_PAIR.get(closer)
        if opener is not None and text.count(closer, 0, end) <= text.count(opener, 0, end):
            break
        end -= 1
    return text[:end], text[end:]


def _mask_url(text: str) -> str:
    """Mask one URL: drop credentials, query and fragment; placeholder the host.

    The query string and the fragment are dropped whole — they are where API
    keys and tokens travel (``?api_key=...``) and nothing in them is needed
    to read a benchmark log.
    """
    try:
        parts = urllib.parse.urlsplit(text)
        netloc_present = bool(parts.netloc)
        port = parts.port
    except ValueError:
        # Malformed authority (bad port, broken IPv6 brackets): mask the
        # whole authority instead of parsing around the garbage.
        scheme, _, rest = text.partition("://")
        path = ("/" + rest.split("/", 1)[1]) if "/" in rest else ""
        path = re.split(r"[?#]", path, maxsplit=1)[0]
        return f"{scheme}://{PLACEHOLDER_HOST}{path}"
    if not netloc_present:
        return text
    masked_netloc = PLACEHOLDER_HOST if port is None else f"{PLACEHOLDER_HOST}:{port}"
    return urllib.parse.urlunsplit((parts.scheme, masked_netloc, parts.path, "", ""))


def _mask_plain_url(match: re.Match[str]) -> str:
    url, tail = _split_trailing_punct(match.group(0))
    return _mask_url(url) + tail


def _mask_json_escaped_url(match: re.Match[str]) -> str:
    url, tail = _split_trailing_punct(match.group(0))
    return _mask_url(url.replace("\\/", "/")).replace("/", "\\/") + tail


def _mask_percent_encoded_url(match: re.Match[str]) -> str:
    url, tail = _split_trailing_punct(match.group(0))
    return urllib.parse.quote(_mask_url(urllib.parse.unquote(url)), safe="") + tail


def _is_ip_literal(candidate: str) -> bool:
    try:
        ipaddress.ip_address(candidate)
    except ValueError:
        return False
    return True


def _mask_ip(match: re.Match[str]) -> str:
    candidate = match.group(0)
    # A bare "::" parses as the unspecified address but is punctuation in
    # ordinary text ("a :: b"): an address has at least one digit or letter.
    if not any(ch.isalnum() for ch in candidate) or not _is_ip_literal(candidate):
        return candidate
    return PLACEHOLDER_HOST


def _mask_host_word(match: re.Match[str]) -> str:
    name = match.group("with_port") or match.group("dotted")
    if match.group("dotted") and name.rsplit(".", 1)[-1].lower() in _FILE_SUFFIXES:
        return match.group(0)
    return match.group(1) + PLACEHOLDER_HOST


def _mask_named_host(match: re.Match[str]) -> str:
    name = match.group("name")
    last_label = name.rsplit(".", 1)[-1].lower()
    if "." in name and last_label in _FILE_SUFFIXES:
        return name
    if "." not in name and last_label in _KEY_WORDS:
        return name
    if "." not in name and int(match.group("port")) > 65535:
        return name  # "llama3:70000" is not a port
    return PLACEHOLDER_HOST


def mask_endpoint(text: str) -> str:
    """Scrub infrastructure identifiers out of a string (rule #77).

    Masked, each to the approved placeholder ``192.168.0.203``:

    * every URL host — any IPv4/IPv6 literal or hostname — with URL
      credentials, the query string and the fragment dropped (keys travel
      there); the port and the path are kept; prose punctuation around the
      URL is kept. JSON-escaped (``http:\\/\\/...``) and percent-encoded
      (``http%3A%2F%2F...``) URLs are handled the same way;
    * bare IPv4 and IPv6 literals, including one followed by a full stop and
      an IPv4-mapped IPv6 address (one placeholder, not two);
    * ``host='name'``, ``host="name"``, ``'host': 'name'``, ``host=name``;
    * ``name:port`` — a dotted name with any port, a single-label name (two
      characters or more) with a 4-5 digit port, and either form (or a dotted
      name alone) after the word "host", as in "Cannot connect to host
      name:11434" or "Host: name.example".

    Accepted over-masking: a four-part dotted number ("version 1.2.3.4") is
    indistinguishable from an address and is rewritten; so is a word
    followed by a 4-5 digit number ("retries:1000") unless the word is a
    common key name (port, seed, ctx, ...).

    Still out of reach: a bare single-label host name with no port and no
    ``host=`` key in free text ("lookup hogwarts failed") cannot be told
    from a word; a dotted host name with no port and no "host" in front
    cannot be told from a file name or a wiki stem; a single-label name with
    a 1-3 digit port and no "host" in front is left as written; a name whose
    last label is a source-file suffix (``cli.py:852``) is read as file and
    line; secrets carried in a URL path are kept with the path. Idempotent.
    """
    scrubbed = _JSON_ESCAPED_URL_RE.sub(_mask_json_escaped_url, text)
    scrubbed = _PERCENT_ENCODED_URL_RE.sub(_mask_percent_encoded_url, scrubbed)
    scrubbed = _URL_RE.sub(_mask_plain_url, scrubbed)
    # IPv6 before IPv4: a mapped address is consumed whole.
    scrubbed = _IPV6_RE.sub(_mask_ip, scrubbed)
    scrubbed = _IPV4_RE.sub(_mask_ip, scrubbed)
    scrubbed = _HOST_QUOTED_RE.sub(rf"\g<1>\g<2>{PLACEHOLDER_HOST}\g<2>", scrubbed)
    scrubbed = _HOST_ASSIGNED_RE.sub(rf"\g<1>{PLACEHOLDER_HOST}", scrubbed)
    scrubbed = _HOST_WORD_RE.sub(_mask_host_word, scrubbed)
    scrubbed = _DOTTED_NAME_PORT_RE.sub(_mask_named_host, scrubbed)
    scrubbed = _BARE_NAME_PORT_RE.sub(_mask_named_host, scrubbed)
    return scrubbed


def mask_stored(value: Any) -> Any:
    """Recursively scrub every stored string before it is written (rule #77)."""
    if isinstance(value, str):
        return mask_endpoint(value)
    if isinstance(value, dict):
        return {key: mask_stored(item) for key, item in value.items()}
    if isinstance(value, list):
        return [mask_stored(item) for item in value]
    if isinstance(value, tuple):
        return tuple(mask_stored(item) for item in value)
    return value
