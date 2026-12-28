"""The loggers of LiteLLM in the notice of a knowledge base (#951)."""

import logging

import litellm
import pytest
from test_host_notice_way import _kb, _lines, clean_process  # noqa: F401

from openkb import logger_notice

LISTS = ("callbacks", "success_callback", "failure_callback", "input_callback", "service_callback")
COPIES = ": copies of requests and answers go to "
CAN = ": copies of requests and answers can go to the logger "
KEYS = {
    "athina": ["ATHINA_API_KEY=fake-key"],
    "azure_sentinel": [
        "AZURE_SENTINEL_ENDPOINT=https://logs.example.org",
        *(f"AZURE_SENTINEL_{n}=x" for n in ("DCR_IMMUTABLE_ID", "TENANT_ID", "CLIENT_ID")),
        "AZURE_SENTINEL_CLIENT_SECRET=s3cret",
    ],
    "braintrust": ["BRAINTRUST_API_KEY=fake-key"],
    "datadog": ["DD_API_KEY=fake-key", "DD_SITE=dd.example.org"],
    "datadog_llm_observability": ["DD_API_KEY=fake-key", "DD_SITE=dd.example.org"],
    "deepeval": ["CONFIDENT_API_KEY=fake-key"],
    "galileo": ["GALILEO_API_KEY=fake-key", "GALILEO_PROJECT_ID=p"],
    "helicone": [],
    "langsmith": ["LANGSMITH_API_KEY=fake-key"],
    "literalai": ["LITERAL_API_KEY=fake-key"],
    "opik": [],
    "posthog": ["POSTHOG_API_KEY=fake-key"],
    "promptlayer": [],
}


@pytest.fixture(autouse=True)
def clean_loggers(monkeypatch, clean_process):  # noqa: F811
    for name in LISTS:
        monkeypatch.setattr(litellm, name, [])
    monkeypatch.setattr(litellm, "turn_off_message_logging", False)
    for lines in KEYS.values():
        for line in lines:
            monkeypatch.delenv(line.partition("=")[0], raising=False)


@pytest.fixture(autouse=True)
def packages(monkeypatch):
    """Stand-ins: the line is about loggers that LiteLLM can set up."""
    import sys
    from types import ModuleType

    for module in ("sentry_sdk", "supabase"):
        monkeypatch.setitem(sys.modules, module, ModuleType(module))


def _line(tmp_path, caplog, block: str, *env: str) -> list[str]:
    kb = _kb(tmp_path, f"model: openai/x\nlitellm: {block}\n", *env)
    lines = _lines(kb, caplog)
    if lines:
        return lines
    start = f"LLM requests of {kb}"
    found = [r.getMessage() for r in caplog.records]
    return [m.removeprefix(start) for m in found if m.startswith(start)]


@pytest.mark.parametrize(
    "name,host",
    [
        ("athina", "log.athina.ai"),
        ("azure_sentinel", "logs.example.org"),
        ("braintrust", "api.braintrustdata.com"),
        ("datadog", "http-intake.logs.dd.example.org"),
        ("datadog_llm_observability", "api.dd.example.org"),
        ("deepeval", "api.confident-ai.com"),
        ("galileo", "api.galileo.ai"),
        ("helicone", "api.hconeai.com"),
        ("langsmith", "api.smith.langchain.com"),
        ("literalai", "cloud.getliteral.ai"),
        ("opik", "www.comet.com"),
        ("posthog", "us.i.posthog.com"),
        ("promptlayer", "api.promptlayer.com"),
    ],
)
def test_every_known_logger_is_named_with_its_host(tmp_path, caplog, name, host):
    (line,) = _line(tmp_path, caplog, f"{{success_callback: [{name}]}}", *KEYS[name])
    start = COPIES.replace(" go", ", with the key, go") if name == "athina" else COPIES
    assert line.startswith(f"{start}{host} ({name}, litellm: success_callback in config.yaml")


def test_the_table_of_this_test_is_complete():
    assert set(KEYS) == set(logger_notice._LOGGERS)


LS = "LANGSMITH_API_KEY=fake-key"
URL = "LANGSMITH_BASE_URL=https://u:s3cret@logs.example.org/x"


@pytest.mark.parametrize(
    "block,env,line",
    [
        (
            "{callbacks: [langsmith]}",
            [LS, URL],
            f"{COPIES}logs.example.org (langsmith, litellm: callbacks in config.yaml, "
            "LANGSMITH_BASE_URL in .env).",
        ),
        (
            "{failure_callback: [langsmith, helicone]}",
            [LS],
            ": copies of failed requests go to api.smith.langchain.com "
            "(langsmith, litellm: failure_callback in config.yaml).",
        ),
        (
            "{success_callback: [langsmith, opik], failure_callback: [langsmith]}",
            [LS],
            f"{COPIES}api.smith.langchain.com (langsmith, litellm: success_callback in config.yaml)"
            " and www.comet.com (opik, litellm: success_callback in config.yaml).",
        ),
        (
            "{success_callback: [langfuse]}",
            [],
            f"{CAN}langfuse (litellm: success_callback in config.yaml).",
        ),
        (
            "{input_callback: [sentry]}",
            [],
            f"{CAN}sentry (litellm: input_callback in config.yaml).",
        ),
        ("{callbacks: [otel]}", [], f"{CAN}otel (litellm: callbacks in config.yaml)."),
        (
            "{success_callback: [athina], turn_off_message_logging: true}",
            KEYS["athina"],
            ": copies of requests and answers, with the key, go to log.athina.ai "
            "(athina, litellm: success_callback in config.yaml).",
        ),
        (
            "{api_base: 'https://models.example.com', success_callback: [opik]}",
            [],
            "go to models.example.com (litellm: api_base in config.yaml); copies of requests "
            "and answers go to www.comet.com (opik, litellm: success_callback in config.yaml).",
        ),
    ],
)
def test_the_line_names_the_logger(tmp_path, caplog, block, env, line):
    assert _line(tmp_path, caplog, block, *env) == [line]


@pytest.mark.parametrize(
    "block,env",
    [
        ("{}", [LS, URL]),
        ("{success_callback: [langsmith]}", [URL]),
        ("{success_callback: [langsmith, langfuse], turn_off_message_logging: true}", [LS]),
        ("{success_callback: [prometheus, datadog_metrics, not_a_logger]}", []),
        ("{input_callback: [langsmith], service_callback: [langsmith]}", [LS]),
        # LiteLLM takes these only from the other two lists.
        ("{callbacks: [athina, helicone, promptlayer, s3]}", KEYS["athina"]),
        ("{success_callback: langsmith}", [LS]),  # LiteLLM takes only a list
    ],
)
def test_no_logger_gets_a_text_and_nothing_is_said(tmp_path, caplog, block, env):
    assert _line(tmp_path, caplog, block, *env) == []


@pytest.mark.parametrize(
    "address,level",
    [("http://127.0.0.1:9", "NOTICE"), ("https://logs.example.org", "WARNING")],
)
def test_a_logger_on_this_computer_is_only_a_notice(tmp_path, caplog, address, level):
    from openkb.host_notice import NOTICE

    env = [LS, f"LANGSMITH_BASE_URL={address}"]
    assert _line(tmp_path, caplog, "{success_callback: [langsmith]}", *env)
    expected = NOTICE if level == "NOTICE" else logging.WARNING
    assert [r.levelno for r in caplog.records if "copies of" in r.getMessage()] == [expected]
