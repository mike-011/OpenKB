"""Which loggers of LiteLLM get copies of the texts, for the host notice (#951).

The ``litellm:`` block of ``config.yaml`` can switch on a logger, for example
``success_callback: [langsmith]``. It gets a copy of the requests and answers,
also when a gateway is set. That is a feature of LiteLLM: the notice names it
and nothing is blocked. Only the command line uses the block; the API server
does not, so no logger gets a copy there.

``_LOGGERS`` was measured with the pinned LiteLLM and a local stub for every
address (tests/contract/test_logger_notice_requests.py). A test fails when LiteLLM is
bumped, so that somebody measures again. The rule: a logger that can get a text is named.
Where it is not certain, the line says "can go to".
"""

from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Any, NamedTuple

from openkb import host_notice


class _Logger(NamedTuple):
    """Where a logger sends its copies; the first address with all its variables set counts."""

    addresses: tuple[str, ...]
    # Without them it sends nothing. "A|B": one of the two is enough.
    needs: tuple[str, ...] = ()
    # ``failure_callback`` copies requests that failed. None: LiteLLM has code for it, but
    # no copy was seen.
    on_failure: bool | None = False
    with_key: bool = False  # the copy holds the key, and no setting takes the texts out


_LOGGERS = {
    "athina": _Logger(
        ("{ATHINA_BASE_URL}", "https://log.athina.ai"), ("ATHINA_API_KEY",), with_key=True
    ),
    "azure_sentinel": _Logger(
        ("{AZURE_SENTINEL_ENDPOINT}",),
        (
            "AZURE_SENTINEL_ENDPOINT",
            "AZURE_SENTINEL_DCR_IMMUTABLE_ID",
            "AZURE_SENTINEL_TENANT_ID|AZURE_TENANT_ID",
            "AZURE_SENTINEL_CLIENT_ID|AZURE_CLIENT_ID",
            "AZURE_SENTINEL_CLIENT_SECRET|AZURE_CLIENT_SECRET",
        ),
        on_failure=True,
    ),
    "braintrust": _Logger(
        ("{BRAINTRUST_API_BASE}", "https://api.braintrustdata.com"), ("BRAINTRUST_API_KEY",)
    ),
    "datadog": _Logger(
        (
            "{DD_BASE_URL}",
            "http://{LITELLM_DD_AGENT_HOST}",
            "https://http-intake.logs.{DD_SITE}",
        ),
        ("DD_API_KEY|LITELLM_DD_AGENT_HOST", "DD_SITE|LITELLM_DD_AGENT_HOST"),
        on_failure=True,
    ),
    "datadog_llm_observability": _Logger(
        ("{DD_BASE_URL}", "http://{LITELLM_DD_AGENT_HOST}", "https://api.{DD_SITE}"),
        ("DD_API_KEY|LITELLM_DD_AGENT_HOST", "DD_SITE|LITELLM_DD_AGENT_HOST"),
        on_failure=True,
    ),
    "deepeval": _Logger(("https://api.confident-ai.com",), ("CONFIDENT_API_KEY",), on_failure=True),
    "galileo": _Logger(
        ("{GALILEO_BASE_URL}", "https://api.galileo.ai"),
        ("GALILEO_PROJECT_ID", "GALILEO_API_KEY|GALILEO_USERNAME"),
    ),
    "helicone": _Logger(("{HELICONE_API_BASE}", "https://api.hconeai.com")),
    "langsmith": _Logger(
        ("{LANGSMITH_BASE_URL}", "https://api.smith.langchain.com"),
        ("LANGSMITH_API_KEY",),
        on_failure=True,
    ),
    "literalai": _Logger(
        ("{LITERAL_API_URL}", "https://cloud.getliteral.ai"),
        ("LITERAL_API_KEY",),
        on_failure=None,
    ),
    "opik": _Logger(("{OPIK_URL_OVERRIDE}", "https://www.comet.com")),
    "posthog": _Logger(
        ("{POSTHOG_API_URL}", "https://us.i.posthog.com"), ("POSTHOG_API_KEY",), on_failure=True
    ),
    "promptlayer": _Logger(("https://api.promptlayer.com",)),
}

# Loggers that LiteLLM knows by an own test, not in its list of names.
_OLDER = {"dynamodb", "lunary", "s3", "sentry", "slack", "supabase", "traceloop", "wandb"}
# The lists of LiteLLM, and the only names that work there (None means all). The lists with
# an underscore are internal, but the ``litellm:`` block can set them too. Nothing gets a
# text from ``service_callback``.
_LISTS: dict[str, set[str] | None] = {
    "callbacks": None,
    "success_callback": None,
    "failure_callback": None,
    "input_callback": {"sentry", "supabase"},
    "_async_success_callback": {"dynamodb", "openmeter"},
}
# ``callbacks`` takes only the names that LiteLLM has in a list; these do nothing there.
_NOT_IN_CALLBACKS = _OLDER | {"athina", "helicone", "promptlayer"}
# Names of that list that get no text: they change a request, count or bill.
_NO_TEXTS = {
    "anthropic_cache_control_hook",
    "bitbucket",
    "cloudzero",
    "compression_interception",
    "datadog_metrics",
    "dotprompt",
    "dynamic_rate_limiter",
    "dynamic_rate_limiter_v3",
    "focus",
    "gitlab",
    "lago",
    "litellm_agent",
    "mavvrik",
    "openmeter",
    "prefix_block_hashes",
    "prometheus",
    "resend_email",
    "sendgrid_email",
    "smtp_email",
    "ternary",
    "vantage",
    "vector_store_pre_call_hook",
}


def copies(kb_dir: Path) -> tuple[str, bool]:
    """The part of the notice about loggers, and whether every copy stays on this computer.

    The text is empty when no logger of the knowledge base gets a copy.
    """
    groups: dict[str, list[str]] = {}
    local, seen = True, set()
    for setting, only in _LISTS.items():
        for name in _names(setting):
            if name in seen or (only is not None and name not in only):
                continue
            start, item, here = _copy(kb_dir, setting, name)
            if start:
                seen.add(name)
                groups.setdefault(start, []).append(item)
                local = local and here
    return "; ".join(f"{start} {' and '.join(items)}" for start, items in groups.items()), local


def _names(setting: str) -> list[str]:
    """The names in a list of LiteLLM, in the forms that it accepts.

    ``callbacks`` can also be a mapping or a set. With such a form in another list, and with
    a plain text or a nested list, LiteLLM refuses the request or finds no logger.
    """
    import litellm

    names = getattr(litellm, setting, None)
    forms = (list, dict, set) if setting == "callbacks" else (list,)
    # After its first request LiteLLM adds objects to these lists.
    return [name for name in names if isinstance(name, str)] if isinstance(names, forms) else []


def _copy(kb_dir: Path, setting: str, name: str) -> tuple[str, str, bool]:
    """``(start, logger, whether it is on this computer)``; the start is empty for no copy."""
    import litellm

    source = f"litellm: {setting} in config.yaml"
    # ``sentry`` notes every request, whichever list names it.
    failed = setting == "failure_callback" and name != "sentry"
    known, sure = _LOGGERS.get(name), False
    if setting == "callbacks" and name in _NOT_IN_CALLBACKS:
        return "", "", True
    if known:
        if not _sends(known, failed):
            return "", "", True
        sure = not failed or known.on_failure is True
        # Measured: the setting takes the texts out for all of them but ``athina``. It does
        # not for ``supabase`` in ``input_callback``, so the others are named all the same.
        if sure and litellm.turn_off_message_logging is True and not known.with_key:
            return "", "", True
    elif not _may_send(name):
        return "", "", True
    what = "copies of failed requests" if failed else "copies of requests and answers"
    if known is None or not sure:
        # It needs a package or settings that are not checked here, or was not measured.
        return f"{what} can go to the logger", f"{name} ({source})", False
    address, own = _address(kb_dir, known)
    key = ", with the key," if known.with_key else ""
    item = f"{host_notice.shown_address(address)} ({', '.join([name, source, *own])})"
    return f"{what}{key} go to", item, host_notice.is_local(address)


def _sends(known: _Logger, failed: bool) -> bool:
    if failed and known.on_failure is False:
        return False
    return all(any(os.environ.get(name) for name in need.split("|")) for need in known.needs)


def _may_send(name: str) -> bool:
    import litellm

    if name in _OLDER:
        return True
    if name not in litellm._known_custom_logger_compatible_callbacks:
        return False
    # ``callback_settings`` can give a name an address of its own (seen for ``openmeter``).
    settings = litellm.callback_settings
    return name not in _NO_TEXTS or (isinstance(settings, dict) and name in settings)


def _address(kb_dir: Path, known: _Logger) -> tuple[str, list[str]]:
    """The address, and the source of its variable when that is the knowledge base."""
    for template in known.addresses:
        names = re.findall(r"\{(\w+)\}", template)
        if all(os.environ.get(name) for name in names):
            own = [f"{name} in .env" for name in names if host_notice.is_own(kb_dir, name)]
            return template.format_map(os.environ), own
    return "", []


# Where LiteLLM keeps its loggers. From a name in one list it makes an object and puts
# it into the others.
_ALL_LISTS = (
    "callbacks",
    "input_callback",
    "success_callback",
    "failure_callback",
    "service_callback",
    "_async_input_callback",
    "_async_success_callback",
    "_async_failure_callback",
)
_loggers_before: dict[str, list[Any]] = {}
_configured = ""


def _loggers_in(setting: str) -> list[Any]:
    """The loggers of a list of LiteLLM; none for a value like ``true`` (#1105)."""
    import litellm

    value = getattr(litellm, setting, None)
    return list(value) if isinstance(value, (list, tuple, set, dict)) else []


def forget_loggers(settings: dict[str, Any]) -> None:
    """Take the loggers of the last config out of LiteLLM when *settings* has other ones.

    Without this ``openkb watch`` sends copies of the texts to a logger that the user
    has taken out of the config. The loggers of OpenKB itself stay.
    """
    global _configured
    import litellm

    from openkb.context_length import callbacks_lock

    # As text: LiteLLM changes the lists of the config.
    wanted = repr({name: settings[name] for name in _ALL_LISTS if name in settings})
    if not _loggers_before:
        _loggers_before.update({name: _loggers_in(name) for name in _ALL_LISTS})
    elif wanted != _configured:
        with callbacks_lock:
            for name in _ALL_LISTS:
                kept = [
                    logger
                    for logger in _loggers_in(name)
                    if logger in _loggers_before[name]
                    or type(logger).__module__.startswith("openkb.")
                ]
                setattr(litellm, name, kept)
    _configured = wanted
