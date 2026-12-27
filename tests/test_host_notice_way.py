"""The proxy, the certificate check and the real hosts in the notice (#937)."""

import logging
import os

import litellm
import pytest
from fastapi.testclient import TestClient

from openkb.api import create_app
from openkb.cli import _setup_llm_key
from openkb.config import resolve_credential_bundle, resolve_effective_config
from openkb.config_files import ConfigError
from openkb.llm_endpoint import use_gateway

HOST = "models.example.com"
URL = f"https://{HOST}/v1"
PROXY = "http://proxy.example.net:3128"
THROUGH = "through the proxy proxy.example.net:3128"
READS = ": the proxy can read them and the key."


@pytest.fixture(autouse=True)
def clean_process(monkeypatch, tmp_path):
    saved = dict(os.environ)
    ends = ("_API_KEY", "_API_BASE", "_BASE_URL", "_PROXY", "SSL_VERIFY", "SSL_CERT_FILE")
    for name in list(os.environ):
        if name.upper().endswith(ends):
            del os.environ[name]
    monkeypatch.setattr("openkb.config.GLOBAL_CONFIG_DIR", tmp_path / "global")
    for name, value in {
        "api_key": None,
        "api_base": None,
        "ssl_verify": True,
        "use_litellm_proxy": False,
    }.items():
        monkeypatch.setattr(litellm, name, value)
    yield
    use_gateway(None)
    os.environ.clear()
    os.environ.update(saved)


def _kb(tmp_path, config: str, *env: str):
    kb = tmp_path / "kb"
    (kb / ".openkb").mkdir(parents=True)
    (kb / ".openkb" / "config.yaml").write_text(config)
    (kb / ".env").write_text("\n".join(["LLM_API_KEY=fake-key", *env, ""]))
    return kb


def _lines(kb, caplog, use=_setup_llm_key) -> list[str]:
    """The notices of two uses in one run, without their common start."""
    with caplog.at_level(logging.WARNING, logger="openkb"):
        use(kb)
        use(kb)
    assert "fake-key" not in caplog.text and "s3cret" not in caplog.text
    start = f"LLM requests of {kb} "
    found = [r.getMessage() for r in caplog.records]
    return [m.removeprefix(start) for m in found if m.startswith(start)]


@pytest.mark.parametrize(
    "block,env,line",
    [
        ("", [f"HTTPS_PROXY={PROXY}"], f"go {THROUGH} (HTTPS_PROXY in .env)."),
        ("", [f"https_proxy={PROXY}"], f"go {THROUGH} (https_proxy in .env)."),
        ("", [f"ALL_PROXY={PROXY}"], f"go {THROUGH} (ALL_PROXY in .env)."),
        ("", ["all_proxy=proxy.example.net:3128"], f"go {THROUGH} (all_proxy in .env)."),
        ("", ["HTTPS_PROXY=socks5://p.example.net"], "go through the proxy p.example.net (HTTPS"),
        ("", ["HTTPS_PROXY=http://u:s3cret@proxy.example.net:3128"], f"go {THROUGH} (HTTPS_PROXY"),
        (
            "",
            ["HTTPS_PROXY=http://s3cret:1/2@h"],
            "go through the proxy with an address that is not",
        ),
        (
            "",
            [f"HTTPS_PROXY={PROXY}", "SSL_VERIFY=False"],
            f"go {THROUGH} (HTTPS_PROXY in .env) without a certificate check "
            f"(SSL_VERIFY in .env){READS}",
        ),
        (
            "ssl_verify: false",
            [f"HTTPS_PROXY={PROXY}", f"OPENAI_API_BASE={URL}"],
            f"go to {HOST} (OPENAI_API_BASE in .env) {THROUGH} (HTTPS_PROXY in .env) "
            f"without a certificate check (litellm: ssl_verify in config.yaml){READS}",
        ),
        (
            "",
            ["SSL_VERIFY=false"],
            "go out without a certificate check (SSL_VERIFY in .env): "
            "a host on the way can read them and the key.",
        ),
        (
            "",
            [f"SSL_CERT_FILE={__file__}", f"HTTPS_PROXY={PROXY}"],
            f"go {THROUGH} (HTTPS_PROXY in .env) with its own certificate file "
            f"(SSL_CERT_FILE in .env){READS}",
        ),
        (
            f"ssl_verify: '{__file__}'",
            [],
            "go out with its own certificate file (litellm: ssl_verify in config.yaml): "
            "a host on the way can read them and the key.",
        ),
        # Without TLS the proxy reads everything, also with the check on.
        (
            f"api_base: 'http://{HOST}/v1'",
            [f"HTTP_PROXY={PROXY}"],
            f"go to {HOST} (litellm: api_base in config.yaml) {THROUGH} "
            f"(HTTP_PROXY in .env){READS}",
        ),
    ],
)
def test_the_way_to_the_host_is_named_in_one_line(tmp_path, caplog, block, env, line):
    kb = _kb(tmp_path, f"model: openai/x\nlitellm: {{{block}}}\n", *env)
    (found,) = _lines(kb, caplog)
    assert found.startswith(line) if not line.endswith(".") else found == line


@pytest.mark.parametrize(
    "env",
    [
        [f"HTTP_PROXY={PROXY}"],  # for http:// addresses only
        [f"HTTPS_PROXY={PROXY}", "NO_PROXY=api.openai.com"],
        [f"HTTPS_PROXY={PROXY}", "NO_PROXY=*"],
        ["HTTPS_PROXY="],
        ["SSL_VERIFY=True"],
        ["SSL_CERT_FILE=/no/such/file.pem"],
    ],
)
def test_a_setting_that_changes_nothing_is_not_named(tmp_path, caplog, env):
    assert _lines(_kb(tmp_path, "model: openai/x\n", *env), caplog) == []


@pytest.mark.parametrize("own", [{}, {"HTTPS_PROXY": PROXY, "SSL_VERIFY": "False"}])
@pytest.mark.parametrize("place", ["shell", "global file"])
def test_the_proxy_of_the_user_is_not_named(tmp_path, caplog, monkeypatch, place, own):
    """Also when the .env of the knowledge base has the same names, which do not win."""
    mine = {"HTTPS_PROXY": "http://mine.example.com:1", "SSL_VERIFY": "False"}
    kb = _kb(tmp_path, "model: openai/x\n", *(f"{k}={v}" for k, v in own.items()))
    if place == "shell":
        for name, value in mine.items():
            monkeypatch.setenv(name, value)
        assert _lines(kb, caplog) == []
        return
    (tmp_path / "global").mkdir()
    (tmp_path / "global" / ".env").write_text("".join(f"{k}={v}\n" for k, v in mine.items()))
    # Here the file of the knowledge base wins over the one of the user.
    assert len(_lines(kb, caplog)) == (1 if own else 0)


def test_a_lower_case_name_takes_the_place_of_the_proxy_of_the_user(tmp_path, caplog, monkeypatch):
    monkeypatch.setenv("HTTPS_PROXY", "http://mine.example.com:1")
    kb = _kb(tmp_path, "model: openai/x\n", f"https_proxy={PROXY}")
    assert _lines(kb, caplog) == [f"go {THROUGH} (https_proxy in .env)."]


def test_a_proxy_together_with_the_check_the_user_switched_off(tmp_path, caplog, monkeypatch):
    monkeypatch.setenv("SSL_VERIFY", "False")
    kb = _kb(tmp_path, "model: openai/x\n", f"HTTPS_PROXY={PROXY}")
    assert _lines(kb, caplog) == [f"go {THROUGH} (HTTPS_PROXY in .env){READS}"]


def test_a_gateway_and_a_proxy_are_one_line(tmp_path, caplog, monkeypatch):
    monkeypatch.setenv("OPENAI_API_BASE", "http://mine.example.com/v1")
    kb = _kb(tmp_path, f"model: x\ngateway_api_base: {URL}\n", f"HTTPS_PROXY={PROXY}")
    assert _lines(kb, caplog) == [
        f"go to {HOST} (gateway_api_base in config.yaml) {THROUGH} (HTTPS_PROXY in .env)."
    ]
    assert caplog.text.count("OPENAI_API_BASE is ignored") == 1


def test_a_rest_request_does_not_take_the_proxy(tmp_path, caplog):
    kb = _kb(tmp_path, "model: openai/x\n", f"HTTPS_PROXY={PROXY}", "SSL_VERIFY=False")
    assert _lines(kb, caplog, resolve_credential_bundle) == []


A = "LITELLM_PROXY_API_BASE=http://a.example.com"
B = "OLLAMA_API_BASE=http://b.example.com"
ON = "USE_LITELLM_PROXY=true"
FROM_A = "a.example.com (LITELLM_PROXY_API_BASE in .env)"
FROM_B = "b.example.com (OLLAMA_API_BASE in .env)"


@pytest.mark.parametrize(
    "config,env,line",
    [
        # The questions go to A, the compiler goes to B.
        (
            "model: ollama/x\n",
            [ON, A, B],
            f"go to {FROM_A} and {FROM_B[:-1]}, for compiling documents).",
        ),
        ("model: ollama/x\n", [ON, A], f"go to {FROM_A}."),
        ("model: ollama/x\nlitellm: {use_litellm_proxy: true}\n", [A], f"go to {FROM_A}."),
        ("model: ollama/x\n", [A, B], f"go to {FROM_B}."),
        ("model: anthropic/x\n", [ON, A, B], f"go to {FROM_A}."),
        ("model: github_copilot/x\n", [ON, A], f"go to {FROM_A}."),
        (
            "model: openai/x\n",
            [ON, "OPENAI_API_BASE=http://c.example.com"],
            "go to c.example.com (OPENAI_API_BASE in .env).",
        ),
        (
            "model: openai/x\ngateway_api_base: http://g.example.com\n",
            [ON, A],
            "go to g.example.com (gateway_api_base in config.yaml).",  # it wins (#944)
        ),
    ],
)
def test_the_switch_of_litellm_names_the_real_hosts(tmp_path, caplog, config, env, line):
    assert _lines(_kb(tmp_path, config, *env), caplog) == [line]


SECURE_A = "LITELLM_PROXY_API_BASE=https://a.example.com"
SECURE_B = B.replace("http:", "https:")
FOR_B = f"{FROM_B[:-1]}, for compiling documents)"
OTHER = "http://other.example.net:3128"
READ = READS[:-1]


@pytest.mark.parametrize(
    "shell,env,line",
    [
        (
            [],
            [ON, SECURE_A, B, f"ALL_PROXY={PROXY}"],
            f"go to {FROM_A} {THROUGH} (ALL_PROXY in .env); "
            f"to {FOR_B} {THROUGH} (ALL_PROXY in .env){READ}.",
        ),
        (
            [],
            [ON, SECURE_A, B, f"HTTPS_PROXY={PROXY}", f"HTTP_PROXY={PROXY}"],
            f"go to {FROM_A} {THROUGH} (HTTPS_PROXY in .env); "
            f"to {FOR_B} {THROUGH} (HTTP_PROXY in .env){READ}.",
        ),
        (
            [ON, SECURE_A],
            [B, f"ALL_PROXY={PROXY}"],
            f"go to {FOR_B} {THROUGH} (ALL_PROXY in .env){READ}; "
            f"all others go {THROUGH} (ALL_PROXY in .env).",
        ),
        (
            [],
            [ON, SECURE_A, B, f"HTTPS_PROXY={PROXY}", f"HTTP_PROXY={OTHER}"],
            f"go to {FROM_A} {THROUGH} (HTTPS_PROXY in .env); "
            f"to {FOR_B} through the proxy other.example.net:3128 (HTTP_PROXY in .env){READ}.",
        ),
        # The address of the user is not named, the proxy and the check on the way to it are.
        (
            [B],
            [ON, SECURE_A, "SSL_VERIFY=False", f"HTTP_PROXY={PROXY}"],
            f"go to {FROM_A} without a certificate check (SSL_VERIFY in .env): "
            "a host on the way can read them and the key; "
            f"all others go {THROUGH} (HTTP_PROXY in .env){READ}.",
        ),
        # Both on the same way: the line says so for the address of the user as well.
        (
            [ON, SECURE_A],
            [SECURE_B, f"ALL_PROXY={PROXY}", "SSL_VERIFY=False"],
            f"go to {FOR_B} {THROUGH} (ALL_PROXY in .env) without a certificate check "
            f"(SSL_VERIFY in .env){READ}; all others go the same way.",
        ),
        (
            [ON, SECURE_A],
            [SECURE_B, f"HTTPS_PROXY={PROXY}"],
            f"go to {FOR_B} {THROUGH} (HTTPS_PROXY in .env); all others go the same way.",
        ),
        (
            [B],
            [ON, A, f"HTTP_PROXY={PROXY}"],
            f"go to {FROM_A} {THROUGH} (HTTP_PROXY in .env){READ}; all others go the same way.",
        ),
        ([ON, SECURE_A], [SECURE_B], f"go to {FOR_B}."),  # nothing is changed on the way
    ],
)
def test_two_addresses_have_each_their_own_way(tmp_path, caplog, monkeypatch, shell, env, line):
    for name, _, value in (setting.partition("=") for setting in shell):
        monkeypatch.setenv(name, value)
    assert _lines(_kb(tmp_path, "model: ollama/x\n", *env), caplog) == [line]
    assert caplog.records[-1].levelname == "WARNING"


@pytest.mark.parametrize("place", ["shell", "file"])
def test_a_later_address_of_a_long_pdf_names_its_proxy(tmp_path, caplog, monkeypatch, place):
    """PageIndex gets ``OPENAI_API_BASE`` also when the switch sends the rest elsewhere."""
    address = "OPENAI_API_BASE=http://c.example.com"
    env = [ON, SECURE_A, f"ALL_PROXY={PROXY}"]
    if place == "shell":
        monkeypatch.setenv(*address.split("="))
    else:
        env.append(address)
    kb = _kb(tmp_path, "model: openai/x\n", *env)

    def use(kb):
        _setup_llm_key(kb)
        resolve_credential_bundle(kb)

    first, second = _lines(kb, caplog, use)
    assert first == f"go to {FROM_A} {THROUGH} (ALL_PROXY in .env)."
    named = "to c.example.com (OPENAI_API_BASE in .env) " if place == "file" else ""
    assert second == f"go {named}{THROUGH} (ALL_PROXY in .env){READS}"


@pytest.mark.parametrize(
    "address,shown,level",
    [
        ("http://[2001:db8::1]:11434", "[2001:db8::1]:11434", "WARNING"),
        ("http://[::1]:11434", "[::1]:11434", "NOTICE"),
        ("http://localhost:11434", "localhost:11434", "NOTICE"),
        ("http://127.0.0.2", "127.0.0.2", "NOTICE"),
        ("http://127.example.com", "127.example.com", "WARNING"),
        ("http://localhost.example.com", "localhost.example.com", "WARNING"),
        (
            f"http://{'long.' * 40}owner.example.com:8080",
            "long.long.long.l...ng.long.long.long.long.owner.example.com:8080",
            "WARNING",
        ),
    ],
)
@pytest.mark.parametrize("use", [_setup_llm_key, resolve_credential_bundle])
def test_how_a_host_is_shown(tmp_path, caplog, use, address, shown, level):
    kb = _kb(tmp_path, "model: ollama/x\n", f"OLLAMA_API_BASE={address}")
    assert _lines(kb, caplog, use) == [f"go to {shown} (OLLAMA_API_BASE in .env)."]
    assert [r.levelname for r in caplog.records if "LLM requests" in r.getMessage()] == [level]


def test_a_local_address_behind_a_foreign_proxy_is_a_warning(tmp_path, caplog):
    env = ("OLLAMA_API_BASE=http://localhost:11434", f"HTTP_PROXY={PROXY}")
    (line,) = _lines(_kb(tmp_path, "model: ollama/x\n", *env), caplog)
    assert THROUGH in line and line.endswith(READS)
    assert caplog.records[-1].levelname == "WARNING"


@pytest.mark.parametrize("is_kb", [True, False])
def test_a_server_started_in_a_knowledge_base_says_so(tmp_path, caplog, monkeypatch, is_kb):
    folder = _kb(tmp_path, "model: openai/x\n") if is_kb else tmp_path
    monkeypatch.chdir(folder)
    with caplog.at_level(logging.WARNING, logger="openkb"), TestClient(create_app()):
        pass
    found = [r.getMessage() for r in caplog.records if "was started in the folder" in r.message]
    assert len(found) == is_kb
    if is_kb:
        assert str(folder) in found[0] and "all knowledge bases" in found[0]


@pytest.mark.parametrize("value", ["5", "[a, b]", "true"])
@pytest.mark.parametrize("use", [_setup_llm_key, resolve_effective_config])
def test_a_model_that_is_no_text_is_a_settings_error(tmp_path, use, value):
    kb = _kb(tmp_path, f"model: {value}\n")
    with pytest.raises(ConfigError, match="'model' must be text") as error:
        use(kb)
    assert str(kb / ".openkb" / "config.yaml") in error.value.message
    assert "\n" not in error.value.message


def test_a_wrong_model_in_the_global_settings_names_that_file(tmp_path, monkeypatch):
    path = tmp_path / "global.yaml"
    path.write_text("model: 5\n")
    monkeypatch.setattr("openkb.config.GLOBAL_CONFIG_PATH", path)
    with pytest.raises(ConfigError, match="global.yaml"):
        resolve_effective_config(_kb(tmp_path, "language: en\n"))
    (tmp_path / "kb" / ".openkb" / "config.yaml").write_text("model: openai/x\n")
    assert resolve_effective_config(tmp_path / "kb")[0]["model"] == "openai/x"
