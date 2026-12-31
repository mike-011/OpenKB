import json
import os
import urllib.request
from pathlib import Path

import network_guard
import pytest
from document_tests import READS_DOCUMENTS


# Before the selection by `-m`, which pytest does in the same hook.
@pytest.hookimpl(tryfirst=True)
def pytest_collection_modifyitems(items):
    marked = {Path(__file__).parent / name for name in READS_DOCUMENTS}
    for item in items:
        if item.path in marked:
            item.add_marker("docs")


def pytest_configure(config):
    """Before any test module is imported: no keys and no way out (#957)."""
    if network_guard.only_live_tests(config.option.markexpr):
        return  # the live tests need both
    network_guard.remove_private_names(os.environ)
    # LiteLLM would load its price list when it is imported, in compiled code.
    os.environ["LITELLM_LOCAL_MODEL_COST_MAP"] = "True"
    network_guard.use_packaged_token_files()
    config.stash[_GUARDED] = network_guard.start()


_GUARDED = pytest.StashKey[bool]()  # this run has started the guard and must stop it


def pytest_unconfigure(config):
    if config.stash.get(_GUARDED, False):  # not a run inside a test
        network_guard.stop()


def _fail_if_refused():
    """Around one phase of a test: fail it if it tried to reach another machine."""
    error = None
    try:
        result = yield
    except Exception as exc:
        error = exc
    hosts = network_guard.refused_hosts()
    if hosts:
        raise pytest.fail.Exception(
            f"The test tried to reach {', '.join(hosts)}. Tests must stay on this machine: "
            "use a stand-in or a server on 127.0.0.1.",
            pytrace=error is not None,
        ) from error
    if error:
        raise error
    return result


@pytest.hookimpl(wrapper=True)
def pytest_runtest_setup():
    return (yield from _fail_if_refused())


@pytest.hookimpl(wrapper=True)
def pytest_runtest_call():
    return (yield from _fail_if_refused())


@pytest.hookimpl(wrapper=True)
def pytest_runtest_teardown():
    return (yield from _fail_if_refused())


@pytest.fixture(autouse=True)
def _no_keys_of_another_test(request):
    """The code under test puts keys into the environment and leaves them there."""
    if "live" not in request.keywords:
        network_guard.remove_private_names(os.environ)


@pytest.fixture(autouse=True)
def _temporary_global_settings(monkeypatch, tmp_path_factory):
    """Keep every test away from the developer's global settings (#649)."""
    home = tmp_path_factory.mktemp("home")
    folder = home / ".config" / "openkb"
    # HOME covers child processes; the paths below are fixed at import time.
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.setattr("openkb.config.GLOBAL_CONFIG_DIR", folder)
    monkeypatch.setattr("openkb.config.GLOBAL_CONFIG_PATH", folder / "global.yaml")
    monkeypatch.setattr("openkb.config.GLOBAL_CONFIG_LOCK_PATH", folder / "global.lock")
    monkeypatch.setattr("openkb.connectors.credentials.GLOBAL_CONFIG_DIR", folder)


@pytest.fixture(autouse=True)
def _reset_extra_headers():
    """Keep the process-wide LLM extra-headers / timeout / parallel-tool-calls /
    address stashes from leaking across tests."""
    from openkb.block_address import use_block_address
    from openkb.config import set_extra_headers, set_parallel_tool_calls, set_timeout

    yield
    set_extra_headers({})
    set_timeout(None)
    set_parallel_tool_calls(None, False)
    use_block_address(None)


@pytest.fixture(autouse=True)
def _no_outcome_of_the_last_add():
    """A test with a mock of the add must not see how an earlier add ended (#1202)."""
    from openkb.add_failure import forget_failure

    forget_failure()


@pytest.fixture(autouse=True)
def _model_answers(request, monkeypatch):
    """Tests replace PageIndex and its model; skip the question asked before."""
    if "real_model_check" not in request.fixturenames:
        monkeypatch.setattr("openkb.indexer._check_model", lambda *args: None)


@pytest.fixture
def real_model_check():
    """Ask for this fixture to test the check itself."""


@pytest.fixture
def kb_dir(tmp_path):
    """Create a minimal knowledge base directory structure for testing."""
    # Raw documents
    (tmp_path / "raw").mkdir()

    # Wiki sub-directories
    (tmp_path / "wiki" / "sources" / "images").mkdir(parents=True)
    (tmp_path / "wiki" / "summaries").mkdir(parents=True)
    (tmp_path / "wiki" / "concepts").mkdir(parents=True)
    (tmp_path / "wiki" / "explorations").mkdir(parents=True)
    (tmp_path / "wiki" / "reports").mkdir(parents=True)

    # .openkb state directory
    openkb_dir = tmp_path / ".openkb"
    openkb_dir.mkdir()

    config_yaml = """\
version: "0.1.0"
embedding_model: text-embedding-3-small
llm_model: gpt-4o-mini
chunk_size: 512
chunk_overlap: 64
"""
    (openkb_dir / "config.yaml").write_text(config_yaml)
    (openkb_dir / "hashes.json").write_text(json.dumps({}))

    return tmp_path


@pytest.fixture(autouse=True)
def _url_guard(monkeypatch):
    """Tests replace ``urllib.request.urlopen`` or serve from this computer;
    ``tests/test_url_private_address.py`` overrides this to test the check."""
    monkeypatch.setattr(
        "openkb.url_ingest.open_url",
        lambda request, *, timeout: urllib.request.urlopen(request, timeout=timeout),
    )


@pytest.fixture
def sample_tree():
    """Return a sample PageIndex tree structure dict for testing."""
    return {
        "doc_name": "Sample Document",
        "doc_description": "A sample document used for unit testing.",
        "structure": [
            {
                "title": "Introduction",
                "node_id": "node-1",
                "start_index": 0,
                "end_index": 120,
                "summary": "Overview of the document topic.",
                "text": "This document introduces the core concepts of the system.",
                "nodes": [
                    {
                        "title": "Background",
                        "node_id": "node-1-1",
                        "start_index": 0,
                        "end_index": 60,
                        "summary": "Historical context.",
                        "text": "Background information on the subject.",
                        "nodes": [],
                    },
                    {
                        "title": "Motivation",
                        "node_id": "node-1-2",
                        "start_index": 61,
                        "end_index": 120,
                        "summary": "Why this work matters.",
                        "text": "Explanation of the motivation behind this work.",
                        "nodes": [],
                    },
                ],
            },
            {
                "title": "Conclusion",
                "node_id": "node-2",
                "start_index": 121,
                "end_index": 200,
                "summary": "Summary of findings.",
                "text": "The system performs well under the described conditions.",
                "nodes": [],
            },
        ],
    }
