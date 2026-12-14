"""Secret redaction for log output (#242).

LLM call sites log request kwargs at DEBUG level (``LLM kwargs [...]`` in
``openkb/agent/compiler.py``) and those kwargs carry credentials: the API
key, the base URL and an ``Authorization`` header. Per-file debug logs are
kept on failure (``openkb.cli._per_file_debug_log``), so anything a handler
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
