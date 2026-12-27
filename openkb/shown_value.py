"""How a refusal names a value that the client sent (#968)."""

from __future__ import annotations

# One limit for every refusal of the REST API. It makes an accident harmless: a key of a
# provider, pasted into a field for a name, does not come back. It is no protection for
# short secrets, such as the password of a gateway; what a field that is no name holds is
# therefore never repeated at all (``openkb/api_unwritable.py``).
MAX_SHOWN = 16
_START = 8


def shown(value: str) -> str:
    """``value``, or its start and its length when it is longer than a short name."""
    if len(value) <= MAX_SHOWN:
        return value
    return f"{value[:_START]}… ({len(value)} characters)"
