"""Dotted-quad tokens are exact addresses, and nothing else moves (#389)."""

from __future__ import annotations

import pytest

from benchmarks import model_suite as ms

IP_MONITOR = next(f for f in ms.FACTS if f["id"] == "ip-monitor")["needles"]


class TestQuadBoundaries:
    @pytest.mark.parametrize(
        "text",
        [
            "The monitoring server runs on 192.168.0.1375.",
            "The monitoring server runs on 192.168.0.137.5.",
            "The monitoring server runs on 5192.168.0.137.",
            "The monitoring server runs on 1.192.168.0.137.",
            "The monitoring server runs on 192.168.0.1370",
            "build 192.168.0.137.2026 of the tool",
        ],
    )
    def test_longer_dotted_number_is_not_the_address(self, text):
        assert "192.168.0.137" not in ms.normalize_tokens(text)
        assert not ms.fact_in_text(text, IP_MONITOR)

    @pytest.mark.parametrize(
        ("text", "tokens"),
        [
            ("192.168.0.1375", ["192", "168", "0", "1375"]),
            ("192.168.0.137.5", ["192", "168", "0", "137", "5"]),
            ("1.192.168.0.137", ["1", "192", "168", "0", "137"]),
        ],
    )
    def test_non_address_falls_back_to_plain_number_tokens(self, text, tokens):
        assert ms.normalize_tokens(text) == tokens

    @pytest.mark.parametrize(
        ("text", "tokens"),
        [
            (
                "The monitoring server runs on 192.168.0.137.",
                ["the", "monitoring", "server", "runs", "on", "192.168.0.137"],
            ),
            ("Host 192.168.0.137, then next", ["host", "192.168.0.137", "then", "next"]),
            ("listens on 192.168.0.137:8080", ["listens", "on", "192.168.0.137", "8080"]),
            ("net 192.168.0.137/24", ["net", "192.168.0.137", "24"]),
            (
                "see http://192.168.0.137:11434/api/chat now",
                ["see", "http", "192.168.0.137", "11434", "api", "chat", "now"],
            ),
            ("(192.168.0.137)", ["192.168.0.137"]),
            ("ip=192.168.0.137;", ["ip", "192.168.0.137"]),
            ("version 1.2.3.4", ["version", "1.2.3.4"]),
        ],
    )
    def test_address_with_ordinary_neighbours_stays_one_token(self, text, tokens):
        assert ms.normalize_tokens(text) == tokens

    @pytest.mark.parametrize(
        "text",
        [
            "The monitoring server runs on 192.168.0.137.",
            "It listens on 192.168.0.137:9090, see http://192.168.0.137:9090/metrics.",
            "Monitoring: 192.168.0.137/24",
        ],
    )
    def test_ip_monitor_still_matches_real_mentions(self, text):
        assert ms.fact_in_text(text, IP_MONITOR)

    def test_needle_parts_that_are_addresses_are_still_exact(self):
        assert ms.needle_matches(["192.168.0.137"], ["192.168.0.137"])
        assert not ms.needle_matches(["192.168.0.137"], ["192.168.0.1"])
        assert ms.DOTTED_QUAD.fullmatch("192.168.0.137") is not None


class TestShortOctetWithPort:
    """The time rewrite must not fire inside an address (``.5:80``)."""

    @pytest.mark.parametrize(
        ("text", "tokens"),
        [
            ("192.168.0.5:80", ["192.168.0.5", "80"]),
            ("192.168.0.77:53", ["192.168.0.77", "53"]),
            ("http://192.168.0.5:80/health", ["http", "192.168.0.5", "80", "health"]),
            ("192.168.0.5:8080", ["192.168.0.5", "8080"]),
        ],
    )
    def test_two_digit_port_after_a_short_octet(self, text, tokens):
        assert ms.normalize_tokens(text) == tokens

    def test_a_fact_with_a_short_last_octet_is_matchable(self):
        assert ms.fact_in_text("The proxy answers on 192.168.0.5:80.", [["192.168.0.5"]])
        assert not ms.fact_in_text("The proxy answers on 192.168.0.5:80.", [["192.168.0.55"]])


class TestEverythingElseTokenisesAsBefore:
    """Pinned from the judge before the boundary change — must not move."""

    @pytest.mark.parametrize(
        ("text", "tokens"),
        [
            ("release v1.2.3 shipped", ["release", "v", "1", "2", "3", "shipped"]),
            ("meeting at 10:15", ["meeting", "at", "10:15"]),
            ("at 23:00.", ["at", "23:00"]),
            ("10:15:30", ["10:15", "30"]),
            ("резерв в 02:00 по Варшаве", ["резерв", "в", "2:00", "по", "варшаве"]),
            ("щопʼятниці о 23:00", ["щоп'ятниці", "о", "23:00"]),
            ("date 30.11.2026", ["date", "30", "11", "2026"]),
            ("date 2026.11.30", ["date", "2026", "11", "30"]),
            ("date 2026-11-30", ["date", "2026", "11", "30"]),
            ("ratio 1.5:30 x", ["ratio", "1", "5:30", "x"]),
            (
                "okrąg podręcznik piątek źródło żółć",
                ["okrąg", "podręcznik", "piątek", "źródło", "żółć"],
            ),
        ],
    )
    def test_versions_times_dates_and_polish_words(self, text, tokens):
        assert ms.normalize_tokens(text) == tokens
