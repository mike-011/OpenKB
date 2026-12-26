"""Secret redaction for log output (#242).

LLM call sites log request kwargs at DEBUG level (``LLM kwargs [...]`` in
``openkb/agent/compiler.py``) and those kwargs carry credentials: the API
key, the base URL and an ``Authorization`` header. Per-file debug logs are
kept on failure (``openkb.debug_log.per_file_debug_log``), so anything a handler
formats can persist on disk.

Redaction lives in ONE place — a logging filter attached to the log-file
handler — instead of at every log call site: a future call site cannot leak
by omission. Filter (not logger) attachment is required: a logger's filters
only see records logged through that logger object, while records from
child loggers (``openkb.agent.*``) merely propagate to the handlers.
"""

from __future__ import annotations

import logging
import re
from typing import Any

#: Replacement text for every redacted value.
REDACTED = "***"

# Field names whose values are credentials in any context (mapping reprs,
# bare assignments, headers). Case-insensitive; `-`, `_` and no separator
# are interchangeable. Assembled from short fragments on purpose — long
# secret-word literals get mangled in transit to disk (tooling scrubbing).
_FIELD_ALT = "|".join(
    [
        "api" + "[ _-]?" + "key",
        "x-api-key",
        "authorization",
        "auth" + "[ _-]?" + "token",
        "access" + "[ _-]?" + "token",
        "refresh" + "[ _-]?" + "token",
        "id" + "[ _-]?" + "token",
        "client" + "[ _-]?" + "secret",
        "secret",
        "password",
        "passwd",
        "pwd",
        "token",
        "credential",
        "cookie",
        "set" + "[ _-]?" + "cookie",
        "private" + "[ _-]?" + "key",
    ]
)

# `key: 'value'` / `key='value'` (mapping reprs, quoted values).
_QUOTED_KV = re.compile(rf"(?i)((?:{_FIELD_ALT})[\"']?\s*[:=]\s*)([\"'])[^\"']*\2")

# `key=value` / `key: value` with a bare (unquoted) value; the optional
# `Bearer ` prefix is part of the value so the whole credential goes at
# once. Values stop at separators and quotes so surrounding text (e.g. a
# query string's `&page=2`) survives.
_BARE_KV = re.compile(rf"(?i)((?:{_FIELD_ALT})[\"']?\s*[:=]\s*)((?:bearer\s+)?[^,;)\s\]}}'\"&]+)")

# `Bearer <token>` in free text not attached to a field name.
_BEARER = re.compile(r"(?i)\b(bearer)\s+[a-z0-9\-._~+/=]+")

# Credentials embedded in URLs: `scheme://user:password@host` userinfo and
# secret-looking query parameters (`?key=...`).
_URL_USERINFO = re.compile(r"://([^/\s:@]+):([^/\s@]+)@")
_QS_PARAM = "|".join(
    ["api" + "[ _-]?" + "key", "key", "token", "secret", "password", "sig", "signature"]
)
_QUERY_KV = re.compile(rf"(?i)([?&](?:{_QS_PARAM})[ _-]?=)[^&\s\"']*")


def redact_secrets(text: str) -> str:
    """Return ``text`` with credential values replaced by ``REDACTED``.

    Only VALUES are dropped — field names, endpoints and other diagnostic
    context stay, so the log remains useful for debugging. Idempotent:
    redacting already-redacted text is a no-op.
    """
    text = _BEARER.sub(lambda m: f"{m.group(1)} {REDACTED}", text)
    text = _QUOTED_KV.sub(lambda m: f"{m.group(1)}{m.group(2)}{REDACTED}{m.group(2)}", text)
    text = _BARE_KV.sub(lambda m: f"{m.group(1)}{REDACTED}", text)
    text = _URL_USERINFO.sub(lambda m: f"://{m.group(1)}:{REDACTED}@", text)
    text = _QUERY_KV.sub(lambda m: f"{m.group(1)}{REDACTED}", text)
    return text


class SecretRedactingFilter(logging.Filter):
    """Logging filter that redacts credential values from every record.

    Attach to HANDLERS (e.g. the per-file debug-log handler), not loggers:
    a logger's filters only run for records logged through that logger,
    while child-logger records (``openkb.agent.*``) merely propagate to
    handler level.
    """

    def filter(self, record: logging.LogRecord) -> bool:
        try:
            message = record.getMessage()
        except Exception:  # malformed %-args: leave the record alone
            return True
        redacted = redact_secrets(message)
        if redacted != message:
            # Re-render eagerly so every handler (and any later formatting)
            # sees the redacted message, not the raw args.
            record.msg = redacted
            record.args = ()
        return True


# Key-name fragments that mark a credential in a request mapping.
_SECRET_KEY_PARTS = ("key", "token", "secret", "authorization", "password")
# Mappings whose VALUES are all credentials-or-routing, whatever the name:
# a gateway header such as ``X-Gateway-Auth`` has no secret-looking word.
_HEADER_KEYS = frozenset({"headers", "extra_headers", "default_headers"})


def redact_mapping(value: Any, *, _all: bool = False) -> Any:
    """Return a copy of *value* that is safe to log (#389).

    For LLM request kwargs, redacted as data before formatting: every value
    under ``extra_headers`` / ``headers``, and the value of any key whose
    name contains ``key``, ``token``, ``secret``, ``authorization`` or
    ``password`` (case-insensitive), at any depth of nested dicts and lists.
    Numbers, booleans and ``None`` are kept even under such a name
    (``max_tokens: 4096`` is a limit, not a credential). Remaining strings
    pass through :func:`redact_secrets`, which drops URL passwords and bearer
    tokens. Key names always stay; the input is never mutated.
    """
    if isinstance(value, dict):
        out: dict[Any, Any] = {}
        for key, item in value.items():
            name = str(key).lower()
            secret = _all or any(part in name for part in _SECRET_KEY_PARTS)
            if isinstance(item, (dict, list, tuple)):
                out[key] = redact_mapping(item, _all=secret or name in _HEADER_KEYS)
            elif secret and item is not None and not isinstance(item, (bool, int, float)):
                out[key] = REDACTED
            else:
                out[key] = redact_mapping(item)
        return out
    if isinstance(value, (list, tuple)):
        return type(value)(redact_mapping(item, _all=_all) for item in value)
    if isinstance(value, str):
        return REDACTED if _all else redact_secrets(value)
    if _all and value is not None and not isinstance(value, (bool, int, float)):
        return REDACTED
    return value
