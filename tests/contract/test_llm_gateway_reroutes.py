"""``gateway_api_base`` wins over what LiteLLM uses to send a request elsewhere (#944).

``USE_LITELLM_PROXY`` sends every request to ``LITELLM_PROXY_API_BASE``. It can stand in
the environment, in a ``.env`` file and in the ``litellm:`` block, which can also name
other models. Stubs stand for the gateway, the proxy and a provider. The gateway must
get every request, with its own key and with the name it routes on.
"""

from __future__ import annotations

import pytest
from test_llm_gateway_hosts import (
    KEY,
    _assert_only_the_gateway,
    _make_kb,
    _openkb,
    _pdf,
    servers,  # noqa: F401  (a fixture)
)
from test_server_credentials import ACTIONS, run_server

pytestmark = pytest.mark.contract

MODEL = "anthropic/claude-sonnet-4-5"
COMMANDS = {
    "add short": ["add", "{kb}/notes.md"],
    "query": ["query", "What restarts?"],
    "chat": ["chat"],
    "lint": ["lint"],
    "recompile": ["recompile", "--all", "--yes"],
    "skill": ["skill", "new", "sample-skill", "Explain the sample device"],
    "deck": ["deck", "new", "sample-deck", "Show the sample device"],
    "add long": ["add", "{kb}/long.pdf"],
}


def _gateway_kb(tmp_path, servers, model=MODEL, block="{}", env=""):  # noqa: F811
    config = f"model: {model}\ngateway_api_base: {servers['gateway'][0]}/v1\nlitellm: {block}\n"
    kb = _make_kb(tmp_path, config)
    with (kb / ".env").open("a") as file:
        file.write(f"LITELLM_PROXY_API_BASE={servers['proxy'][0]}\n{env}")
    return kb


def test_every_command_with_the_proxy_switch_asks_only_the_gateway(tmp_path, servers):  # noqa: F811
    switch = "USE_LITELLM_PROXY=true\nLITELLM_PROXY_API_KEY=fake-proxy-key\n"
    kb = _gateway_kb(tmp_path, servers, env=switch)
    _pdf(kb / "long.pdf", 25)
    wrong, seen = {}, servers["gateway"][1]
    for name, command in COMMANDS.items():
        for _, requests in servers.values():
            requests.clear()
        args = [part.format(kb=kb) for part in command]
        stdin = "What restarts?\n" if name == "chat" else ""
        done, others = _openkb(tmp_path, kb, servers["provider"][0], args, stdin=stdin)
        try:
            _assert_only_the_gateway(servers, others, MODEL)
        except AssertionError:
            hosts = {host for host, (_, requests) in servers.items() if requests}
            wrong[name] = (hosts, {(m, h.get("authorization")) for _, m, h in seen}, others)
        assert done.stderr.count("USE_LITELLM_PROXY is ignored") == 1 or name in wrong
    assert wrong == {}


@pytest.mark.parametrize(
    "model,block",
    [
        (MODEL, "{{use_litellm_proxy: true}}"),
        ("missing", "{{model_fallbacks: [{{model: openai/x, api_base: '{proxy}/v1'}}]}}"),
        ("missing", "{{model_fallbacks: [mistral/x]}}"),
        ("known", "{{model_alias_map: {{openai/known: mistral/x}}}}"),
    ],
    ids=["switch", "fallback address", "fallback model", "alias"],
)
def test_the_litellm_block_does_not_lead_past_the_gateway(tmp_path, servers, model, block):  # noqa: F811
    kb = _gateway_kb(tmp_path, servers, model, block.format(proxy=servers["proxy"][0]))
    commands = ["add", str(kb / "notes.md")], ["query", "What restarts?"]
    done, others = _openkb(tmp_path, kb, servers["provider"][0], *commands)
    _assert_only_the_gateway(servers, others, model)
    name = block.strip("{").split(":")[0]
    assert done.stderr.count(f"litellm: {name} is ignored") == 1, done.stderr


def test_over_rest_the_switch_counts_only_without_a_gateway(tmp_path):
    """One server: ``a`` and ``b`` have a gateway, ``b`` has no key, ``c`` has no gateway."""
    kbs = {
        "a": {
            "config": f"{{model: {MODEL}, gateway_api_base: '{{a}}/v1'}}",
            "env": [f"LLM_API_KEY={KEY}"],
        },
        "b": {"config": "{model: openai/model-b, gateway_api_base: '{b}/v1'}", "env": []},
        "c": {"config": "{model: openai/model-c}", "env": ["LLM_API_KEY=fake-key-c"]},
    }
    shell = {
        "USE_LITELLM_PROXY": "true",
        "LITELLM_PROXY_API_BASE": "http://proxy.example.com",
        "LITELLM_PROXY_API_KEY": "fake-proxy-key",
    }
    expected = {
        "a": ("a", None, MODEL, KEY),
        # The key of the proxy is not for the gateway.
        "b": ("b", None, "model-b", "no-key"),
        "c": ("public", "proxy.example.com", "openai/model-c", "fake-key-c"),
    }
    steps = [[action, "a"] for action in ACTIONS]
    steps += [[action, kb] for action in ("add", "query", "add_long") for kb in "bc"]
    wrong = {}
    for report in run_server(tmp_path, kbs, steps, shell):
        sent = {(r["stub"], r["host"], r["model"], r["key"]) for r in report["requests"]}
        if report["error"] or report["changed"] or sent != {expected[report["step"][1]]}:
            wrong[str(report["step"])] = (report["error"], report["changed"], sent)
    assert wrong == {}
