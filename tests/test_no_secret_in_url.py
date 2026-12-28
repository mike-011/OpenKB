"""The log of the server shows the address of a request, so no secret goes there (#977)."""

from __future__ import annotations

import re

from fastapi.routing import APIRoute

from openkb.api import create_app

SECRET = re.compile(
    r"key|token|secret|passw|pwd|auth|credential|login|user|session|sig|code|model"
    r"|url|base|endpoint|bucket|header",
    re.IGNORECASE,
)


def _parameters() -> dict[str, set[str]]:
    """Every name that a route reads from the address, with the paths that do."""
    found: dict[str, set[str]] = {}

    def walk(dependant, path: str) -> None:
        for field in (*dependant.query_params, *dependant.path_params):
            found.setdefault(field.alias, set()).add(path)
        for inner in dependant.dependencies:
            walk(inner, path)

    def routes(items) -> None:
        for route in items:
            if isinstance(route, APIRoute):
                walk(route.dependant, route.path)

    routes(create_app().routes)
    return found


def test_no_parameter_in_an_address_looks_like_a_secret():
    found = _parameters()
    # What the log can show today: names of knowledge bases, pages and files, and two numbers.
    assert {"kb", "path", "name", "max_events", "timeout_seconds"} <= set(found)
    bad = {name: sorted(paths) for name, paths in found.items() if SECRET.search(name)}
    assert not bad, (
        f"These go into the address of the request, and so into the log of the server: {bad}. "
        "Send the value in the body, or in a header, and see SECURITY.md."
    )


def test_the_check_sees_such_a_parameter():
    for name in ("api_key", "access_token", "openai_api_base", "client_secret", "password"):
        assert SECRET.search(name)
    for name in ("kb", "path", "name", "max_events", "timeout_seconds"):
        assert not SECRET.search(name)
