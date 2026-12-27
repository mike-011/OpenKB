"""The rule for logins in links hides at least what the rule of #844 hid (#888).

``_reference`` is a copy of that rule. It must stay as it is: it is the floor
under every later change of ``openkb/login_links.py``.
"""

from __future__ import annotations

import re
from itertools import product

import pytest

from openkb.login_links import without_logins
from openkb.url_ingest import has_login

_LINK = re.compile(
    r"(https?:[/\\]*|(?<![a-z0-9+.-])[a-z][a-z0-9+.-]{1,20}:[/\\]+)"
    r'((?:(?!https?:[/\\])[^\s"<>])+)',
    re.IGNORECASE,
)


def _reference_cut(match: re.Match[str]) -> str:
    scheme, rest = match.groups()
    if not scheme.lower().startswith("http") and not re.match(r"[^@/]*:.*[@\uff20\ufe6b]", rest):
        return match.group()
    while has_login(f"https://{rest}"):
        plain = re.sub("[\uff20\ufe6b]", "@", rest)
        host = re.split(r"[/?#]", plain, maxsplit=1)[0]
        end = host.rfind("@") if "@" in host else plain.rfind("@")
        rest = rest[end + 1 :]
    return scheme + rest


def _reference(text: str) -> str:
    return _LINK.sub(_reference_cut, text)


USER, PASSWORD = "Usr7", "Qz9"  # marks to look for in the result
USERS = [
    "",
    USER,
    f"john.{USER}",
    f"{USER}@corp.com",
    f"corp.local;{USER}@corp",  # the case of the review
    f"corp.local|{USER}",
    f"a.b),{USER}",
    f"a.b;{USER}@c.org",
    f"кіт.укр;{USER}я@x.укр",
    f"{USER}%40corp.com",
    f"a.b;{USER}%3Ax",
]
PASSWORDS = [
    PASSWORD,
    f"p@{PASSWORD}",
    f"{PASSWORD}@x",
    f"a/{PASSWORD}",
    f"{PASSWORD}?x",
    f"{PASSWORD}#1",
    f"{PASSWORD}|me",
    f"{PASSWORD};me@b.org",
    f"{PASSWORD}%40",
    f"пароль{PASSWORD}",
    f"1:{PASSWORD}",
    f"80|{PASSWORD}",
    f"80/{PASSWORD}",
]
HOSTS = ["h.org", "h.org:8443", "[::1]:80", "хост.укр", "localhost", "h.org/x@y"]
FRAMES = [
    "{}",
    "|{}|",
    "[x]({})",
    "'{}','me@b.org'",
    "{},me@b.org",
    "|https://a.org|{}|",
    "|https://a.org|me@b.org|{}|",
]


@pytest.mark.parametrize("scheme", ["https://", "http:\\", "https:/", "ftp://", "postgres+x://"])
def test_no_password_is_left(scheme):
    for user, password, host, sign, frame in product(USERS, PASSWORDS, HOSTS, "@\uff20", FRAMES):
        text = frame.format(f"{scheme}{user}:{password}{sign}{host}")
        cut = without_logins(text)
        for mark in (USER, PASSWORD):
            assert mark not in cut or mark in _reference(text), (text, cut)
        # Not certain, so left as it is: "host:80/path@x" is a link with a port, and
        # "git+ssh://git@host:folder/x@v1" is one of git.
        port = password.startswith("80/")
        folder = not scheme.startswith("http") and "@" in user and set("/?#") & set(password)
        if not port and not folder:
            assert PASSWORD not in cut, (text, cut)


@pytest.mark.parametrize("scheme", ["https://", "http:\\", "https:/"])
def test_a_login_without_a_password_is_left_only_when_it_looks_like_a_mail_address(scheme):
    for user, host, sign, frame in product(USERS, HOSTS, "@\uff20", FRAMES):
        text = frame.format(f"{scheme}{user}{sign}{host}")
        cut = without_logins(text)
        if USER in cut and USER not in _reference(text):
            # "https://corp.local|me@h.org": a link and a mail address, one "@" in all.
            assert re.search(rf"[|),]{USER}[@\uff20]", text), (text, cut)


@pytest.mark.parametrize(
    "text",
    [
        "ssh://git@host.org:22/x@y",
        "git+ssh://git@github.com:org/repo.git@v1",
        "https://web.archive.org/web/2020/https://a.org/@me",
        "|https://a.org|ftp://b.org/x|me@b.org|",
    ],
)
def test_text_without_a_login_stays(text):
    assert without_logins(text) == text
