"""Endpoint scrubber: no leak, and no damage to ordinary text (#389).

Inputs use only the approved fake pools (LAN 192.168.0.x, the fictional
domains, loopback, the RFC 3849 documentation prefix).
"""

from __future__ import annotations

import pytest

from benchmarks import model_suite as ms

P = "192.168.0.203"

# (input, expected) — every row is also checked for idempotence below.
LEAKS = [
    # (a) an IPv4 literal followed by sentence punctuation
    ("upstream refused by 192.168.0.9.", f"upstream refused by {P}."),
    ("refused by 192.168.0.9, retrying", f"refused by {P}, retrying"),
    ("(192.168.0.9)", f"({P})"),
    ("192.168.0.9:8080 refused", f"{P}:8080 refused"),
    # (b) query string and fragment go with the host
    (
        "url=http://192.168.0.9:11434/api/chat?api_key=sk-test-123",
        f"url=http://{P}:11434/api/chat",
    ),
    ("GET https://noname099.xyz/v1/models?token=abc#frag ok", f"GET https://{P}/v1/models ok"),
    ("http://noname099.xyz:badport/v1?key=abc", f"http://{P}/v1"),
    # (c) host:port and host='...' forms in client errors
    (
        "Cannot connect to host gpu.noname099.xyz:11434 ssl:default",
        f"Cannot connect to host {P}:11434 ssl:default",
    ),
    (
        "Cannot connect to host hogwarts:80 ssl:default",
        f"Cannot connect to host {P}:80 ssl:default",
    ),
    ("Cannot connect to host gpu.denegv2030.net", f"Cannot connect to host {P}"),
    (
        "HTTPConnectionPool(host='hogwarts', port=11434)",
        f"HTTPConnectionPool(host='{P}', port=11434)",
    ),
    (
        'HTTPConnectionPool(host="gpu.noname099.xyz", port=443)',
        f'HTTPConnectionPool(host="{P}", port=443)',
    ),
    ("{'host': 'hogwarts', 'port': 11434}", f"{{'host': '{P}', 'port': 11434}}"),
    ("dsn host=hogwarts port=5432", f"dsn host={P} port=5432"),
    ("retry hogwarts:11434 in 5 s", f"retry {P}:11434 in 5 s"),
    ("Host: gpu.noname099.xyz", f"Host: {P}"),
    ("hostname='hogwarts'", f"hostname='{P}'"),
    ("user@noname099.xyz:22 closed", f"user@{P}:22 closed"),
    ("proxy gpu.noname099.xyz:80 answered", f"proxy {P}:80 answered"),
    # (d) IPv6: a mapped address is ONE placeholder
    ("peer ::ffff:192.168.0.9 closed", f"peer {P} closed"),
    ("listening on fd00::1.", f"listening on {P}."),
    ("bound to [2001:db8::1]:8080", f"bound to [{P}]:8080"),
    ("loopback ::1 refused", f"loopback {P} refused"),
    # (e) closing punctuation around a URL survives
    ("(http://gpu.noname099.xyz/c).", f"(http://{P}/c)."),
    ("see http://noname099.xyz/v1, then retry", f"see http://{P}/v1, then retry"),
    ("failed: http://noname099.xyz/v1.", f"failed: http://{P}/v1."),
    ("[http://noname099.xyz/v1]", f"[http://{P}/v1]"),
    # (f) a four-part dotted number cannot be told from an address
    ("version 1.2.3.4", f"version {P}"),
    # (g) percent-encoded and JSON-escaped URLs
    ("next=http%3A%2F%2Fnoname099.xyz%3A11434%2Fapi", f"next=http%3A%2F%2F{P}%3A11434%2Fapi"),
    ("next=http%3a%2f%2fnoname099.xyz%2Fapi%3Fkey%3Dsk-test", f"next=http%3A%2F%2F{P}%2Fapi"),
    ('{"url": "http:\\/\\/noname099.xyz:11434\\/api"}', f'{{"url": "http:\\/\\/{P}:11434\\/api"}}'),
]

# Ordinary text the scrubber must hand back byte for byte.
UNTOUCHED = [
    # (d) "::" is not an address
    "tests/test_x.py::test_name failed",
    "std::string",
    "Outer::Inner::method raised",
    "a :: b",
    "type sig :: Int",
    "at 10:15:30 the run ended",
    "2026-12-14T10:00:00+00:00",
    # not addresses
    "192.168.0.137.5 is not an address",
    "release v1.2.3 and build 300.1.2.3",
    # name:number that is not a host
    "error:404 on fetch",
    "status:200",
    "openkb/cli.py:852 in add",
    "cli.py:852",
    "port:11434 is busy",
    "tag llama3:70000",
    "drive E:1234",
    "host: unreachable",
    "MAC 00:1a:2b:3c:4d:5e",
    "README.md:12 and wiki/summaries/server-setup.md:3: note",
    "256.1.1.1 and 01.02.03.04 are not addresses",
    "file:///etc/hosts",
    "ctx:32768",
    "model qwen3:14b and mimo-v2.6:9b",
    "meeting at 10:15, ratio 3:2",
    # prose around the word "host"
    "the host machine is fine",
    "host is down",
    # fixture prose
    "нет ответа; db-migration-2026-11.md и резервные-копии.md (02:00)",
    "see [[summaries/server-setup]] and pages/network-vlan.md.",
    "Summary: Added: 10, Skipped: 0, Failed: 0, Deleted: 0",
]


class TestScrubberLeaks:
    @pytest.mark.parametrize(("text", "expected"), LEAKS)
    def test_identifier_is_masked(self, text, expected):
        assert ms.mask_endpoint(text) == expected

    @pytest.mark.parametrize(("text", "expected"), LEAKS)
    def test_masking_is_idempotent(self, text, expected):
        once = ms.mask_endpoint(text)
        assert ms.mask_endpoint(once) == once

    def test_query_secret_does_not_survive(self):
        masked = ms.mask_endpoint("POST http://192.168.0.9:11434/api/chat?api_key=sk-test-123&x=1")
        assert "sk-test-123" not in masked and "api_key" not in masked

    def test_mapped_ipv6_is_one_placeholder(self):
        assert ms.mask_endpoint("::ffff:192.168.0.9").count(P) == 1
        assert ms.mask_endpoint("::ffff:192.168.0.9") == P


class TestScrubberLeavesTextAlone:
    @pytest.mark.parametrize("text", UNTOUCHED)
    def test_ordinary_text_is_untouched(self, text):
        assert ms.mask_endpoint(text) == text

    def test_stored_structure_keeps_test_ids_and_notes(self):
        stored = {
            "note": "tests/test_x.py::test_name failed | cited: ['server-setup.md']",
            "runs": [{"reason": "form=none tool_ok=False calls=0", "latency_s": 1.5}],
        }
        assert ms.mask_stored(stored) == stored


class TestScrubberModule:
    def test_public_names_stay_importable_from_the_suite(self):
        from benchmarks import scrub

        assert ms.mask_endpoint is scrub.mask_endpoint
        assert ms.mask_stored is scrub.mask_stored
        assert ms.PLACEHOLDER_HOST == scrub.PLACEHOLDER_HOST == P

    def test_docstring_states_what_is_out_of_reach(self):
        doc = " ".join((ms.mask_endpoint.__doc__ or "").split())
        assert "single-label" in doc and "cannot be told from a word" in doc
