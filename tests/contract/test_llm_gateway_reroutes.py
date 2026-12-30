"""``gateway_api_base`` wins over what LiteLLM uses to send a request elsewhere (#944).

``USE_LITELLM_PROXY`` sends every request to ``LITELLM_PROXY_API_BASE``. It can stand in
the environment, in a ``.env`` file and in the ``litellm:`` block, which can also name
other models. Stubs stand for the gateway, the proxy and a provider. The gateway must
get every request, with its own key and with the name it routes on.
"""

from __future__ import annotations

import contextlib
import signal
import sys

import litellm
import pytest
from agents import Agent, Runner
from litellm.litellm_core_utils.get_model_cost_map import GetModelCostMap
from litellm.responses.bridge_check import responses_api_bridge_check as _bridge
from test_llm_gateway_hosts import (
    KEY,
    _assert_only_the_gateway,
    _make_kb,
    _openkb,
    _pdf,
    servers,  # noqa: F401  (a fixture)
)
from test_server_credentials import ACTIONS, run_server

from openkb import indexer, llm_endpoint
from openkb.agent import compiler, query, retry_policy
from openkb.config import LlmCredentialBundle

pytestmark = pytest.mark.contract

MODEL = "anthropic/claude-sonnet-4-5"
RESPONSES_MODEL = "openai/gpt-5.4-pro"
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


def test_a_model_of_the_responses_api_stays_at_the_gateway_on_the_command_line(tmp_path, servers):  # noqa: F811
    """LiteLLM asks for these models on another path and looks up the address again."""
    env = "USE_LITELLM_PROXY=true\nLITELLM_PROXY_API_KEY=fake-proxy-key\n"
    kb = _gateway_kb(tmp_path, servers, RESPONSES_MODEL, env=env)
    _pdf(kb / "long.pdf", 25)
    for command in (
        ["add", str(kb / "notes.md")],
        ["query", "What?"],
        ["add", str(kb / "long.pdf")],
    ):
        servers["gateway"][1].clear()
        done, others = _openkb(tmp_path, kb, servers["provider"][0], command)
        assert others == servers["provider"][1] == servers["proxy"][1] == []
        sent = {(p, m, h.get("authorization")) for p, m, h in servers["gateway"][1]}
        assert sent == {("/v1/responses", "gpt-5.4-pro", f"Bearer {KEY}")}, done.stderr


@pytest.mark.parametrize("proxy_key", [{}, {"LITELLM_PROXY_API_KEY": "fake-proxy-key"}])
def test_over_rest_the_switch_counts_only_without_a_gateway(tmp_path, proxy_key):
    """One server: ``a``, ``b`` and ``d`` have a gateway, ``b`` has no key, ``c`` has no gateway."""

    def with_gateway(name, model, *env):
        config = f"{{model: {model}, gateway_api_base: '{{{name}}}/v1'}}"
        return {"config": config, "env": list(env)}

    kbs = {
        "a": with_gateway("a", MODEL, f"LLM_API_KEY={KEY}"),
        "b": with_gateway("b", "openai/o1-pro"),
        "c": {"config": "{model: openai/model-c}", "env": ["LLM_API_KEY=fake-key-c"]},
        "d": with_gateway("d", RESPONSES_MODEL, "LLM_API_KEY=fake-key-d"),
    }
    shell = {
        "USE_LITELLM_PROXY": "true",
        "LITELLM_PROXY_API_BASE": "http://proxy.example.com",
        **proxy_key,
    }
    expected = {
        "a": ("a", None, MODEL, KEY),
        # The key of the proxy is not for the gateway.
        "b": ("b", None, "o1-pro", "no-key"),
        "c": ("public", "proxy.example.com", "openai/model-c", "fake-key-c"),
        "d": ("d", None, "gpt-5.4-pro", "fake-key-d"),
    }
    steps = [[action, kb] for action in ACTIONS for kb in "ad"]
    steps += [[action, kb] for action in ("add", "query", "add_long") for kb in "bc"]
    wrong = {}
    for report in run_server(tmp_path, kbs, steps, shell):
        sent = {(r["stub"], r["host"], r["model"], r["key"]) for r in report["requests"]}
        if report["error"] or report["changed"] or sent != {expected[report["step"][1]]}:
            wrong[str(report["step"])] = (report["error"], report["changed"], sent)
    assert wrong == {}


@pytest.mark.parametrize("switch", ["true", "false"])
def test_over_rest_the_key_of_the_proxy_stays_away_from_an_address_of_a_knowledge_base(
    tmp_path, switch
):
    """The ``litellm:`` block or the ``.env`` names the address, with and without a key (#1089)."""

    def with_block(name, model, *env):
        config = f"{{model: {model}, litellm: {{api_base: '{{{name}}}/v1'}}}}"
        return {"config": config, "env": list(env)}

    kbs = {
        "a": with_block("a", "litellm_proxy/gpt-5.4-pro", f"LLM_API_KEY={KEY}"),
        "b": with_block("b", "litellm_proxy/gpt-5.4-pro"),
        "d": {"config": "{model: litellm_proxy/model-d}", "env": ["OPENAI_API_BASE={d}/v1"]},
    }
    shell = {
        "USE_LITELLM_PROXY": switch,
        "LITELLM_PROXY_API_BASE": "http://proxy.example.com",
        "LITELLM_PROXY_API_KEY": "fake-proxy-key",
    }
    keys = {"a": KEY, "b": "no-key", "d": "no-key"}
    steps = [[action, kb] for action in ("add", "query", "add_long") for kb in "abd"]
    wrong = {}
    for report in run_server(tmp_path, kbs, steps, shell):
        kb = report["step"][1]
        sent = {(r["stub"], r["key"]) for r in report["requests"]}
        if report["error"] or report["changed"] or sent != {(kb, keys[kb])}:
            wrong[str(report["step"])] = (report["error"], report["changed"], sent)
    assert wrong == {}


def _responses_names() -> list[str]:
    """Every name that LiteLLM moves to its Responses API by its installed list.

    OpenKB CE uses that list too. ``litellm.model_cost`` may be a downloaded one here.
    """
    installed = GetModelCostMap.load_local_model_cost_map()
    names = {name.split("/")[-1] for name in installed}
    found = [n for n in names if _bridge(n, "litellm_proxy")[0].get("mode") == "responses"]
    assert "gpt-5.4-pro" in found
    return sorted(found)


@contextlib.contextmanager
def _time_limit(seconds: int):
    """Raise ``TimeoutError`` in the test, also while it waits for an answer.

    Windows has no such signal: there the test runs without a limit.
    """

    def stop(*_):
        raise TimeoutError(f"no end after {seconds} seconds")

    if sys.platform == "win32":
        yield
        return
    before = signal.signal(signal.SIGALRM, stop)
    # Again every 5 seconds: a retry in a library may swallow the first one.
    signal.setitimer(signal.ITIMER_REAL, seconds, 5)
    try:
        yield
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
        signal.signal(signal.SIGALRM, before)


@pytest.mark.parametrize("name", _responses_names())
def test_each_way_to_the_model_keeps_the_address_of_the_request(
    tmp_path,
    servers,  # noqa: F811
    monkeypatch,
    real_model_check,
    name,
):
    """The compiler, an agent and the long documents, for a REST request."""
    monkeypatch.setenv("USE_LITELLM_PROXY", "true")
    monkeypatch.setenv("LITELLM_PROXY_API_BASE", servers["proxy"][0])
    monkeypatch.setenv("LITELLM_PROXY_API_KEY", "fake-proxy-key")
    monkeypatch.setattr(litellm, "api_base", None)
    model = f"openai/{name}"
    bundle = LlmCredentialBundle(KEY, base_url=f"{servers['gateway'][0]}/v1", gateway=True)
    messages = [{"role": "user", "content": "What restarts?"}]

    # The stubs do not speak every protocol: a new attempt would not help.
    monkeypatch.setattr(retry_policy, "MAX_LLM_ATTEMPTS", 1)
    failure = None
    try:
        with _time_limit(60):
            compiler._llm_call(model, messages, "test", bundle=bundle)
            run_config = query.build_run_config_from_bundle(model, bundle)
            Runner.run_sync(Agent(name="test"), "What restarts?", run_config=run_config)
            backend = indexer._index_backend(bundle)
            indexer._check_model(llm_endpoint.sent_model(model, bundle), backend)
    except Exception as exc:  # any error: a wrong host explains it better, see below
        failure = exc
    wrong = {host: servers[host][1] for host in ("proxy", "provider") if servers[host][1]}
    assert not wrong, f"wrong host: {[(h, path) for h, seen in wrong.items() for path, *_ in seen]}"
    if failure:
        raise failure

    assert len(servers["gateway"][1]) == 3
    _assert_only_the_gateway(servers, [], name)
