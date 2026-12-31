"""The log of the server shows the address of a request, so no secret goes there (#977)."""

from __future__ import annotations

import re
import sys

import pytest
from fastapi import APIRouter, Query

from openkb import api_connectors_router, api_output
from openkb.api import create_app

SECRET = re.compile(
    r"key|token|secret|passw|pwd|auth|credential|login|user|session|sig|code|model"
    r"|url|base|endpoint|bucket|header",
    re.IGNORECASE,
)
# What the log can show today: names of knowledge bases, pages and files, and two numbers.
KNOWN = {"kb", "path", "name", "max_events", "timeout_seconds"}


def _in_the_address() -> dict[str, set[str]]:
    """Every name that a route reads from the address, with the paths that do.

    From the OpenAPI document: ``app.routes`` does not show the routes of a router.
    """
    found: dict[str, set[str]] = {}
    for path, methods in create_app().openapi()["paths"].items():
        for operation in methods.values():
            for parameter in operation.get("parameters", []):
                if parameter["in"] in ("query", "path"):
                    found.setdefault(parameter["name"], set()).add(path)
    return found


def _secrets() -> dict[str, set[str]]:
    return {name: paths for name, paths in _in_the_address().items() if SECRET.search(name)}


def test_no_parameter_in_an_address_looks_like_a_secret():
    found = _in_the_address()
    assert KNOWN <= set(found)
    routers = {"/api/v1/connectors", "/api/v1/output", "/api/v1/kb/config", "/api/v1/graph/html"}
    assert routers <= found["kb"], "the routes of the routers are not checked any more"
    assert not _secrets(), (
        "These go into the address of the request, and so into the log of the server. "
        "Send the value in the body, or in a header, and see SECURITY.md."
    )


@pytest.mark.parametrize(
    "router", [api_connectors_router.connectors_router, api_output.output_router]
)
def test_the_check_sees_a_new_parameter_of_a_router(router):
    before = list(router.routes)

    @router.get("/api/v1/new")
    def new(api_key: str = Query("")) -> None: ...

    try:
        assert _secrets() == {"api_key": {"/api/v1/new"}}
    finally:
        router.routes[:] = before


def test_no_route_is_hidden_from_the_document():
    """Such a route would not be checked, here and in the other sweeps over all routes."""
    documents = {"/openapi.json", "/docs", "/docs/oauth2-redirect", "/redoc"}
    assert _hidden(create_app().router, *_routers()) <= documents


def _hidden(*routers: APIRouter) -> set[str]:
    """Paths of hidden routes; "?" is a whole router, hidden where it is included."""
    routes = [route for router in routers for route in router.routes]
    return {
        getattr(route, "path", "?")
        for route in routes
        if not getattr(getattr(route, "include_context", route), "include_in_schema", True)
    }


def test_the_check_sees_a_hidden_route_and_a_hidden_router():
    inner, outer = APIRouter(), APIRouter()
    inner.get("/open")(lambda: None)
    outer.include_router(inner)
    assert _hidden(inner, outer) == set()
    inner.get("/hidden", include_in_schema=False)(lambda: None)
    assert _hidden(inner) == {"/hidden"}
    outer.include_router(inner, include_in_schema=False)
    assert _hidden(outer) == {"?"}


def _routers():
    for name, module in list(sys.modules.items()):
        if name.startswith("openkb.api"):
            yield from (v for v in vars(module).values() if isinstance(v, APIRouter))


def test_the_names_that_look_like_a_secret():
    for name in ("api_key", "access_token", "openai_api_base", "client_secret", "password"):
        assert SECRET.search(name)
    assert not [name for name in KNOWN if SECRET.search(name)]
