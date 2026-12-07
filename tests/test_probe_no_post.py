"""scripts/probe_api.py must never write upstream and never leave the allow-list (D1)."""

from __future__ import annotations

import ast
import importlib.util
import re
import urllib.request
from pathlib import Path
from types import ModuleType

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "probe_api.py"


def _load() -> ModuleType:
    spec = importlib.util.spec_from_file_location("probe_api", SCRIPT)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def probe(monkeypatch: pytest.MonkeyPatch) -> ModuleType:
    module = _load()

    def no_network(*args: object, **kwargs: object) -> None:
        raise AssertionError("the probe opened a connection")

    monkeypatch.setattr(urllib.request, "urlopen", no_network)
    return module


def test_source_never_names_post() -> None:
    source = SCRIPT.read_text(encoding="utf-8")
    hits = [
        n for n, line in enumerate(source.splitlines(), 1) if re.search(r"\bpost\b", line, re.I)
    ]
    assert not hits, f"probe_api.py names POST on line(s) {hits}"


def test_no_request_body_anywhere() -> None:
    tree = ast.parse(SCRIPT.read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        assert all(kw.arg != "data" for kw in node.keywords), (
            f"line {node.lineno}: a call passes data="
        )
        name = node.func.attr if isinstance(node.func, ast.Attribute) else None
        if name == "Request":
            assert len(node.args) == 1, f"line {node.lineno}: Request() given a positional body"
        if name == "urlopen":
            assert len(node.args) == 1, f"line {node.lineno}: urlopen() given a positional body"


def test_allowed_methods_are_read_only(probe: ModuleType) -> None:
    assert frozenset({"GET", "HEAD"}) == probe.ALLOWED_METHODS


@pytest.mark.parametrize("method", ["POST", "post", "PUT", "DELETE", "PATCH", "OPTIONS"])
def test_write_methods_refused_before_any_socket(probe: ModuleType, method: str) -> None:
    with pytest.raises(probe.ProbeRefused):
        probe.http(method, "https://gstore.edacnm.org/apps/rgis/folders.json")


@pytest.mark.parametrize(
    "url",
    [
        "http://gstore.unm.edu/apps/rgis/folders.json",
        "https://example.org/apps/rgis/folders.json",
        "https://gstore.unm.edu/apps/epscor/search/datasets.json",
        "https://gstore.unm.edu/apps/rgis/../rgisarchive/search/datasets.json",
        "https://rgis.unm.edu/wp-json/wp/v2/pages",
        "https://edacarc20.unm.edu/arcgis/rest/services/RGIS",
        "http://gstore.edacnm.org/apps/rgis/folders.json",
        "https://gstore.edacnm.org/apps/epscor/search/datasets.json",
        "https://rgis.unm.edu/gstoredevx/folders.json",
        "https://edacnm.org/apps/rgis/folders.json",
    ],
)
def test_hosts_and_paths_outside_allow_list_refused(probe: ModuleType, url: str) -> None:
    with pytest.raises(probe.ProbeRefused):
        probe.http("GET", url)


def test_allow_list_admits_gstore_and_proxy(probe: ModuleType) -> None:
    probe.check_request("GET", "https://gstore.unm.edu/apps/rgis/search/datasets.json?version=3")
    probe.check_request("HEAD", "https://rgis.unm.edu/gstore/folders.json")
    probe.check_request("GET", "https://gstore.edacnm.org/apps/rgis/search/datasets.json")
    probe.check_request("HEAD", "https://rgis.unm.edu/gstoredev/folders.json")


def test_probe_defaults_to_the_new_host_and_matches_the_server(probe: ModuleType) -> None:
    from rgis_mcp.gstore.endpoints import ALLOWED_PATHS, GSTORE_BASES

    assert probe.BASE == GSTORE_BASES[0] == "https://gstore.edacnm.org/apps/rgis/"
    assert probe.ALLOWED_PATHS == ALLOWED_PATHS
    assert set(probe.PAIRED_BASES) == set(GSTORE_BASES)
    assert probe.PAIRED_BASES[probe.BASE] == "https://rgis.unm.edu/gstoredev/"
    assert all(probe.PAIRED_BASES[probe.PAIRED_BASES[b]] == b for b in GSTORE_BASES)


def test_selftest_passes(probe: ModuleType, capsys: pytest.CaptureFixture[str]) -> None:
    assert probe.selftest() == 0
    assert "selftest ok" in capsys.readouterr().out
