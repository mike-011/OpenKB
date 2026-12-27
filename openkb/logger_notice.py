"""Which loggers of LiteLLM get copies of the texts, for the host notice (#951).

The ``litellm:`` block of ``config.yaml`` can switch on a logger, for example
``success_callback: [langsmith]``. It gets a copy of the requests and answers,
also when a gateway is set. That is a feature of LiteLLM: the notice names it
and nothing is blocked. Only the command line uses the block; the API server
does not, so no logger gets a copy there.

``_LOGGERS`` was measured with the pinned LiteLLM and a local stub for every
address (tests/contract/test_logger_notice_requests.py). Check it when LiteLLM is bumped.
"""

from __future__ import annotations

import os
import re
from pathlib import Path
from typing import NamedTuple

from openkb import host_notice


class _Logger(NamedTuple):
    """Where a logger sends its copies; the first address with all its variables set counts."""

    addresses: tuple[str, ...]
    # Without them it sends nothing. "A|B": one of the two is enough.
    needs: tuple[str, ...] = ()
    on_failure: bool = False  # ``failure_callback`` copies requests that failed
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
    "deepeval": _Logger(("https://api.confident-ai.com",), ("CONFIDENT_API_KEY",)),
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
        ("{LITERAL_API_URL}", "https://cloud.getliteral.ai"), ("LITERAL_API_KEY",)
    ),
    "opik": _Logger(("{OPIK_URL_OVERRIDE}", "https://www.comet.com")),
    "posthog": _Logger(
        ("{POSTHOG_API_URL}", "https://us.i.posthog.com"), ("POSTHOG_API_KEY",), on_failure=True
    ),
    "promptlayer": _Logger(("https://api.promptlayer.com",)),
}

# Loggers that LiteLLM knows by an own test, not in its list of names.
_OLDER = {"dynamodb", "lunary", "s3", "sentry", "slack", "supabase", "traceloop", "wandb"}
# ``callbacks`` takes only the names of that list; these do nothing there.
_NOT_IN_CALLBACKS = _OLDER | {"athina", "helicone", "promptlayer"}
_BEFORE = {"sentry", "supabase"}  # ``input_callback`` gives the request only to these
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

_ALL = "copies of requests and answers"


def copies(kb_dir: Path) -> tuple[str, bool]:
    """The part of the notice about loggers, and whether every copy stays on this computer.

    The text is empty when no logger of the knowledge base gets a copy.
    """
    import litellm

    texts_off = litellm.turn_off_message_logging is True
    groups: dict[str, list[str]] = {}
    local, seen = True, set()
    for setting in ("callbacks", "success_callback", "failure_callback", "input_callback"):
        names = getattr(litellm, setting, None)
        # After its first request LiteLLM adds objects to these lists.
        for name in names if isinstance(names, list) else ():
            if not isinstance(name, str) or name in seen:
                continue
            if setting == "callbacks" and name in _NOT_IN_CALLBACKS:
                continue
            if setting == "input_callback" and name not in _BEFORE:
                continue
            source = f"litellm: {setting} in config.yaml"
            failed = setting == "failure_callback"
            if known := _LOGGERS.get(name):
                if not _sends(known, failed) or (texts_off and not known.with_key):
                    continue
                address, own = _address(kb_dir, known)
                start = "copies of failed requests" if failed else _ALL
                start += ", with the key, go to" if known.with_key else " go to"
                host = host_notice.shown_address(address)
                item = f"{host} ({', '.join([name, source, *own])})"
                local = local and host_notice.is_local(address)
            elif not texts_off and _may_send(name):
                # It needs a package or settings that are not checked here.
                start, item, local = f"{_ALL} can go to the logger", f"{name} ({source})", False
            else:
                continue
            seen.add(name)
            groups.setdefault(start, []).append(item)
    return "; ".join(f"{start} {' and '.join(items)}" for start, items in groups.items()), local


def _sends(known: _Logger, failed: bool) -> bool:
    if failed and not known.on_failure:
        return False
    return all(any(os.environ.get(name) for name in need.split("|")) for need in known.needs)


def _may_send(name: str) -> bool:
    import litellm

    return name in _OLDER or (
        name in litellm._known_custom_logger_compatible_callbacks and name not in _NO_TEXTS
    )


def _address(kb_dir: Path, known: _Logger) -> tuple[str, list[str]]:
    """The address, and the source of its variable when that is the knowledge base."""
    for template in known.addresses:
        names = re.findall(r"\{(\w+)\}", template)
        if all(os.environ.get(name) for name in names):
            own = [f"{name} in .env" for name in names if host_notice.is_own(kb_dir, name)]
            return template.format_map(os.environ), own
    return "", []
