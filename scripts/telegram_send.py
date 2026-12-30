"""Telegram ``sendMessage`` with bounded retries (#204).

Shared by ``scripts/task_events.py`` (board/task alerts) and
``.github/scripts/telegram_notify.py`` (CI alerts, #389): one retry policy
for every alert the bot sends.

Stdlib only. The request URL carries the bot token -- it is never printed;
neither is the message text (retry lines name the attempt and the error
kind only), and neither is a chat id from Telegram's answer (``error_text``).
"""

from __future__ import annotations

import http.client
import json
import os
import re
import socket
import time
import urllib.error
import urllib.request
from collections.abc import Mapping

TELEGRAM_API = "https://api.telegram.org"

# Delivery reliability (#204): bounded retries for transient send failures.
SEND_ATTEMPTS = 3
SEND_BACKOFF_SECONDS = 2.0
RETRY_AFTER_CAP = 120.0

# Raised RAW by urlopen()/read() once the request is on the wire (#389):
# urllib wraps only connect/request errors into URLError, so a read timeout
# or a dropped connection while waiting for the answer arrives as one of
# these. Transient, same bounded policy as a network error. ``socket.timeout``
# is ``TimeoutError`` itself on Python 3.10+; listed for the reader.
TRANSIENT_ERRORS = (TimeoutError, socket.timeout, ConnectionError, http.client.HTTPException)


def in_github_actions() -> bool:
    """True in a workflow run, whose log is public (#250)."""
    return os.environ.get("GITHUB_ACTIONS", "").strip().lower() == "true"


def _parse_retry_after(raw: str) -> float | None:
    """Telegram's ``parameters.retry_after`` (seconds) from a 429 body.

    ``None`` when the body carries no usable value -- the caller then falls
    back to the flat backoff.
    """
    try:
        body = json.loads(raw)
    except ValueError:
        return None
    params = body.get("parameters") if isinstance(body, Mapping) else None
    value = params.get("retry_after") if isinstance(params, Mapping) else None
    if isinstance(value, (int, float)) and not isinstance(value, bool) and value >= 0:
        return float(value)
    return None


def error_text(raw: str) -> str:
    """What the public log may show of Telegram's error answer (#776).

    Only ``error_code`` and ``description``: ``parameters`` can hold the new chat
    id of a group that was upgraded, and GitHub masks only the stored, old id.
    Long numbers are masked too, also in an answer that is not JSON.
    """
    try:
        body = json.loads(raw)
    except ValueError:
        return re.sub(r"\d{6,}", "<number>", raw)[:300]
    if not isinstance(body, Mapping):
        return "unexpected answer"
    text = f"{body.get('error_code', '')} {body.get('description', '')}".strip()
    text = re.sub(r"\d{6,}", "<number>", text)[:300]
    params = body.get("parameters")
    if isinstance(params, Mapping) and "migrate_to_chat_id" in params:
        text += " -- the group has a new id: update the repository secret TELEGRAM_CHAT_ID"
    return text or "no description"


def retry_delay(error_code: int, error_body: str) -> float | None:
    """Seconds to wait before retrying sendMessage (``None`` = permanent).

    HTTP 429 honours the server's ``retry_after`` exactly (capped at
    ``RETRY_AFTER_CAP`` so one flood wait cannot pin the CI job for hours);
    5xx are transient with a flat backoff; every other code is permanent
    (bad chat id, parse error -- retrying cannot help).
    """
    if error_code == 429:
        return min(_parse_retry_after(error_body) or SEND_BACKOFF_SECONDS, RETRY_AFTER_CAP)
    if 500 <= error_code < 600:
        return SEND_BACKOFF_SECONDS
    return None


def send_message(token: str, payload: Mapping, dry_run: bool = False, *, opener=None, sleep=None):
    """POST to Telegram sendMessage; return the response JSON (has message_id).

    Transient failures retry up to ``SEND_ATTEMPTS`` attempts, each wait
    chosen by :func:`retry_delay` (#204) -- a 429 sleeps the server's
    ``retry_after`` before the next attempt. Exhausted retries and permanent
    failures raise SystemExit; the caller keeps the per-message delivery
    state around that boundary (``task_events.deliver_messages``). ``opener`` /
    ``sleep`` are test seams (production: urllib, time.sleep). The worst case
    is bounded: ``SEND_ATTEMPTS`` requests of 30 s each plus
    ``SEND_ATTEMPTS - 1`` waits of at most ``RETRY_AFTER_CAP`` seconds. Each
    retried attempt logs one line -- attempt number, error kind, wait; never
    the token or the message text.

    Timeouts and dropped connections (``TRANSIENT_ERRORS``, #389) are retried
    the same way. After one of them the message MAY already have been
    delivered -- only the answer was lost -- so the retry can DUPLICATE it.
    That is accepted (owner rule: a duplicate is fine, a lost alert is not).
    What never happens is the reverse: success is returned, and the caller
    records the message as delivered, only after Telegram answered
    ``ok: true``.

    Dry run: print the payload, send nothing, return ``None``. In GitHub Actions
    the log is public, so the payload is not printed there (#250). The request
    URL carries the bot token -- never echo it on failure.
    """
    if dry_run and in_github_actions():
        print("dry-run: message text not shown in GitHub Actions")
        return None
    if dry_run:
        print("dry-run payload:")
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        return None
    open_url = opener or urllib.request.urlopen
    wait = sleep or time.sleep
    request = urllib.request.Request(
        f"{TELEGRAM_API}/bot{token}/sendMessage",
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )

    def retry(attempt: int, kind: str, delay: float) -> None:
        print(
            f"sendMessage attempt {attempt}/{SEND_ATTEMPTS} failed: {kind}; retrying in {delay:g}s"
        )
        wait(delay)

    for attempt in range(1, SEND_ATTEMPTS + 1):
        try:
            with open_url(request, timeout=30) as response:
                body = json.loads(response.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            raw = exc.read().decode("utf-8", errors="replace")
            delay = retry_delay(exc.code, raw)
            if delay is None or attempt == SEND_ATTEMPTS:
                raise SystemExit(f"sendMessage failed: HTTP {exc.code} {error_text(raw)}") from None
            retry(attempt, f"HTTP {exc.code}", delay)
        except urllib.error.URLError as exc:
            if attempt == SEND_ATTEMPTS:
                raise SystemExit(f"sendMessage failed: {exc.reason}") from None
            retry(attempt, "URLError", SEND_BACKOFF_SECONDS)
        except TRANSIENT_ERRORS as exc:
            kind = type(exc).__name__
            if attempt == SEND_ATTEMPTS:
                raise SystemExit(f"sendMessage failed: {kind} (delivery unconfirmed)") from None
            retry(attempt, kind, SEND_BACKOFF_SECONDS)
        else:
            if not isinstance(body, Mapping) or not body.get("ok"):
                raise SystemExit(f"sendMessage rejected: {error_text(json.dumps(body))}")
            return body
    raise SystemExit("sendMessage failed")  # unreachable: exits above
