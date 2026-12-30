"""The advice for a missing connector library keeps the web interface (#1008).

Only a release file holds the built interface. ``pip install`` from the git
address replaces the package of a release file and removes the interface.
"""

from __future__ import annotations

import sys

import pytest

import openkb.connectors.backend as backend
from openkb.connectors.backend import ProviderError
from openkb.connectors.gdrive import _load_google
from openkb.connectors.model import S3Binding
from openkb.connectors.onedrive import _load_msal
from openkb.connectors.s3 import _load_boto3, client_kwargs

_GIT = "git+https://github.com/mike-011/OpenKB.git"


def _s3_client_options() -> None:
    client_kwargs(S3Binding(name="b", region="us-east-1", bucket="acme"))


@pytest.fixture(
    params=[
        ("s3", "boto3", _load_boto3),
        ("s3", "botocore.config", _s3_client_options),
        ("gdrive", "google.oauth2.credentials", _load_google),
        ("onedrive", "msal", _load_msal),
    ],
    ids=["s3", "s3-options", "gdrive", "onedrive"],
)
def hint(request, monkeypatch):
    """(extra, function that gives the hint for an installed version)."""
    extra, library, load = request.param
    monkeypatch.setitem(sys.modules, library, None)  # blocks the import, installed or not

    def text(version: str) -> str:
        monkeypatch.setattr(backend, "__version__", version)
        with pytest.raises(ProviderError) as caught:
            load()
        return str(caught.value)

    return extra, text


def test_a_release_is_pointed_at_its_own_file(hint):
    extra, text = hint
    shown = text("0.7.0")
    assert (
        f'pip install "openkb[{extra}] @ https://github.com/mike-011/OpenKB/releases/'
        'download/v0.7.0/openkb-0.7.0-py3-none-any.whl"'
    ) in shown
    assert _GIT not in shown


@pytest.mark.parametrize("version", ["0.7.0rc1", "0.7.1.dev3+gb8a18d288", "0.0.0+unknown"])
def test_another_build_is_told_what_the_git_address_costs(hint, version):
    extra, text = hint
    shown = text(version)
    assert "releases/download" not in shown  # the address cannot be known from this version
    assert f'pip install -e ".[{extra}]"' in shown
    assert "https://github.com/mike-011/OpenKB#install" in shown
    before, git_command, _ = shown.partition(f'pip install "openkb[{extra}] @ {_GIT}"')
    assert git_command
    assert before.endswith("WITHOUT the web interface: ")
