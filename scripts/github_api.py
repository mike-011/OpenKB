"""GitHub API requests of the notification scripts, with one retry rule (#775).

Shared by ``scripts/task_events.py`` (board, repository activity) and
``.github/scripts/telegram_notify.py`` (run, pull requests, branches, tags).

Every request here only reads, so it is safe to repeat. A time-out, a dropped
connection, HTTP 429 and HTTP 5xx are tried again; every other answer is final.
Whatever goes wrong ends as one exception, :class:`LookupFailed`. The caller
catches it and sends the message without the part that was looked up.

Stdlib only. The token travels in the Authorization header and is never printed.
"""

from __future__ import annotations

import http.client
import json
import time
import urllib.error
import urllib.request
from collections.abc import Mapping

GITHUB_API = "https://api.github.com"
GITHUB_GRAPHQL = f"{GITHUB_API}/graphql"

# What task_events.py asks for: the board with its columns, and the last activity.
BOARD_ITEMS_QUERY = """
query($owner: String!, $number: Int!, $cursor: String) {
  user(login: $owner) {
    projectV2(number: $number) {
      items(first: 50, after: $cursor) {
        pageInfo { hasNextPage endCursor }
        nodes {
          id
          content {
            ... on Issue { number title url }
            ... on PullRequest { number title url }
          }
          fieldValues(first: 20) {
            nodes {
              ... on ProjectV2ItemFieldSingleSelectValue {
                name
                field { ... on ProjectV2SingleSelectField { name options { name color } } }
              }
            }
          }
        }
      }
    }
  }
}
"""

REPO_ACTIVITY_QUERY = """
query($owner: String!, $name: String!) {
  repository(owner: $owner, name: $name) { pushedAt updatedAt }
}
"""

LOOKUP_ATTEMPTS = 3
LOOKUP_TIMEOUT = 10.0
LOOKUP_BACKOFF_SECONDS = 1.0
# The jobs end after five minutes, and Telegram may ask the sender to wait for up
# to four of them. So the failed attempts of one process together may cost only
# this much time; after that a lookup fails at once. Answers do not count.
LOOKUP_LOST_SECONDS = 40.0
_lost_seconds = 0.0


class LookupFailed(Exception):
    """No usable answer. ``status`` is the HTTP status, 0 when there was none."""

    def __init__(self, reason: str, status: int = 0) -> None:
        super().__init__(reason)
        self.status = status


def _ask(request: urllib.request.Request, timeout: float) -> tuple[int, object]:
    """One attempt. Everything the network can raise becomes ``LookupFailed``."""
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            status = int(getattr(response, "status", None) or 200)
            return status, json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        raise LookupFailed(f"HTTP {exc.code}", int(exc.code)) from None
    except urllib.error.URLError as exc:
        raise LookupFailed(str(exc.reason)) from None
    except (OSError, ValueError, http.client.HTTPException) as exc:
        # A read time-out is a plain TimeoutError, a dropped connection a
        # ConnectionError or HTTPException: urllib does not wrap these.
        raise LookupFailed(type(exc).__name__) from None


def request_json(
    request: urllib.request.Request, timeout: float = LOOKUP_TIMEOUT
) -> tuple[int, object]:
    """``(HTTP status, parsed JSON)`` of a reading request, or ``LookupFailed``."""
    global _lost_seconds
    failure = LookupFailed("skipped: earlier lookups used up the time")
    for attempt in range(LOOKUP_ATTEMPTS):
        if _lost_seconds >= LOOKUP_LOST_SECONDS:
            break
        started = time.monotonic()
        try:
            if attempt:
                time.sleep(LOOKUP_BACKOFF_SECONDS)
            return _ask(request, timeout)
        except LookupFailed as exc:
            failure = exc
            _lost_seconds += time.monotonic() - started
        if failure.status and failure.status != 429 and failure.status < 500:
            break
    raise failure


def get_json(path: str, token: str) -> tuple[int, object]:
    """GET a path of the REST API; see :func:`request_json`."""
    return request_json(
        urllib.request.Request(
            f"{GITHUB_API}{path}",
            headers={
                "Authorization": f"Bearer {token}",
                "Accept": "application/vnd.github+json",
                "X-GitHub-Api-Version": "2022-11-28",
            },
        )
    )


def graphql(token: str, query: str, variables: Mapping | None = None) -> dict:
    """POST a GraphQL query; ``SystemExit`` with a clear line on any failure."""
    request = urllib.request.Request(
        GITHUB_GRAPHQL,
        data=json.dumps({"query": query, "variables": dict(variables or {})}).encode("utf-8"),
        headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
        method="POST",
    )
    try:
        _status, body = request_json(request, timeout=30)
    except LookupFailed as exc:
        raise SystemExit(f"GraphQL failed: {exc}") from None
    if not isinstance(body, dict):
        raise SystemExit("GraphQL failed: the answer is not a JSON object")
    if body.get("errors"):
        raise SystemExit(f"GraphQL errors: {str(body['errors'])[:300]}")
    return body
