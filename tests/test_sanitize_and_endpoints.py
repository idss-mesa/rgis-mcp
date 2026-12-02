"""The sanitizer removes upstream internals; the allow-list refuses everything else."""

from __future__ import annotations

import pytest

from rgis_mcp.errors import RgisApiError, map_api_error
from rgis_mcp.gstore.endpoints import (
    ROUTES,
    SEARCH_DATASETS,
    SERVICES,
    EndpointRefused,
    check_url,
)
from rgis_mcp.sanitize import LEAK_MARKERS, sanitize

LEAKY_520 = (
    "<html><body><h1>520</h1><pre>SearchPhaseExecutionException[Failed to execute phase "
    "[query]] at org.elasticsearch.search.Foo(Foo.java:12) transport 10.20.30.40:9300 "
    "file /geodata/rgis/lidar/abc.tif missing</pre></body></html>"
)


def test_sanitize_removes_every_leak_marker() -> None:
    out = sanitize(LEAKY_520)
    for marker in (*LEAK_MARKERS, "10.20.30.40", "<pre>", "org.elasticsearch"):
        assert marker not in out, marker
    assert "<upstream-exception>" in out and "<host>" in out and "<path>" in out


def test_sanitize_handles_empty() -> None:
    assert sanitize(None) == "" and sanitize("") == ""


def test_map_api_error_520_is_sanitized() -> None:
    err = map_api_error(
        RgisApiError(520, LEAKY_520, "https://gstore.unm.edu/apps/rgis/search/nm_x.json")
    )
    text = str(err.to_payload())
    assert err.code == "upstream_error"
    for marker in (*LEAK_MARKERS, "10.20.30.40"):
        assert marker not in text


@pytest.mark.parametrize(
    ("status", "kind", "code"),
    [
        (0, "transport", "upstream_unavailable"),
        (200, "decode", "upstream_error"),
        (200, "drift", "upstream_error"),
        (200, "ows", "upstream_error"),
        (403, "http", "upstream_forbidden"),
        (404, "http", "not_found"),
        (400, "http", "invalid_argument"),
        (429, "http", "rate_limited"),
        (500, "http", "upstream_error"),
        (302, "http", "upstream_error"),
    ],
)
def test_map_api_error_codes(status: int, kind: str, code: str) -> None:
    exc = RgisApiError(status, "x", "https://gstore.unm.edu/apps/rgis/x", kind=kind)  # type: ignore[arg-type]
    assert map_api_error(exc, entity="dataset", identifier="abc").code == code


def test_search_always_sends_version_3() -> None:
    assert ("version", "3") in SEARCH_DATASETS.fixed_params


@pytest.mark.parametrize("route", ROUTES, ids=lambda r: r.template)
def test_every_route_is_allow_listed(route: object) -> None:
    parts = {"uuid": "u", "name": "nm_counties", "standard": "GSTORE", "fmt": "xml"}
    parts |= {"kind": "original", "ext": "zip"}
    check_url("GET", "https://gstore.unm.edu/apps/rgis/" + route.path(**parts))  # type: ignore[attr-defined]


@pytest.mark.parametrize(
    ("method", "url"),
    [
        ("POST", "https://gstore.unm.edu/apps/rgis/folders.json"),
        ("GET", "http://gstore.unm.edu/apps/rgis/folders.json"),
        ("GET", "https://evil.example/apps/rgis/folders.json"),
        ("GET", "https://gstore.unm.edu/apps/epscor/search/datasets.json"),
        ("GET", "https://gstore.unm.edu/apps/rgis/../epscor/x"),
        ("GET", "https://gstore.unm.edu/apps/rgis/search/tileindexes.json"),
        ("GET", "https://rgis.unm.edu/wp-json/"),
    ],
)
def test_check_url_refuses(method: str, url: str) -> None:
    with pytest.raises(EndpointRefused):
        check_url(method, url)


@pytest.mark.parametrize(
    ("status", "kind"), [(400, "http"), (422, "http"), (200, "ows"), (0, "transport")]
)
def test_echoed_upstream_detail_is_sanitized(status: int, kind: str) -> None:
    exc = RgisApiError(status, LEAKY_520, "https://gstore.unm.edu/apps/rgis/x", kind=kind)  # type: ignore[arg-type]
    text = str(map_api_error(exc).to_payload())
    for marker in (*LEAK_MARKERS, "10.20.30.40", "org.elasticsearch"):
        assert marker not in text, marker


def test_rgis_api_error_str_is_sanitized() -> None:
    text = str(RgisApiError(520, LEAKY_520, "https://gstore.unm.edu/apps/rgis/x"))
    for marker in (*LEAK_MARKERS, "10.20.30.40"):
        assert marker not in text, marker


@pytest.mark.parametrize(
    "text",
    [
        "gstore-es01.unm.edu:9300 down",
        "http://es-internal:9200/gstore/_search",
        "[fe80::1]:9200",
        "/data/gstore/foo.shp",
        "/tmp/ms_tmp/abc.map",
        "/geodata/rgis/my file.tif missing",
        "at org.elasticsearch.Foo$Bar.baz(Unknown Source)",
        'Failed to parse source [{"query":{"bool":{}}}]',
        "inet[/10.0.0.1:9300]",
    ],
)
def test_sanitize_bypasses_found_in_review(text: str) -> None:
    out = sanitize(text)
    for marker in (
        ":9300",
        ":9200",
        "fe80",
        "/data/",
        "/tmp/",
        "/geodata/",
        "file.tif",
        "org.elasticsearch",
        '"query"',
        "10.0.0.1",
    ):
        assert marker not in out, (text, out)


def test_sanitize_keeps_public_urls_and_plain_words() -> None:
    url = "see https://gstore.unm.edu/apps/rgis/datasets/x/services.json"
    assert sanitize(url) == url
    assert sanitize("Error 404") == "Error 404"


@pytest.mark.parametrize(
    "url",
    [
        "https://gstore.unm.edu/apps/rgis/%2e%2e/%2e%2e/etc",
        "https://gstore.unm.edu/apps/rgis/%2E%2E/admin",
        "https://gstore.unm.edu/apps/rgis/..%2fadmin",
        "https://gstore.unm.edu/apps/rgis/..\\..\\x",
        "https://user:pw@gstore.unm.edu/apps/rgis/x",
        "https://gstore.unm.edu:8443/apps/rgis/x",
        "https://gstore.unm.edu/apps/rgis/search/tileindexes.json/",
    ],
)
def test_check_url_refuses_encoded_and_credentialed(url: str) -> None:
    with pytest.raises(EndpointRefused):
        check_url("GET", url)


def test_check_url_allows_explicit_443_and_upper_case_host() -> None:
    check_url("HEAD", "https://GSTORE.unm.edu:443/apps/rgis/folders.json")


@pytest.mark.parametrize("bad", ["..", ".", "a/b", "x?y=1", "x#y", "%2e%2e", ""])
def test_route_parts_are_validated(bad: str) -> None:
    with pytest.raises(EndpointRefused):
        SERVICES.path(uuid=bad)


def test_route_parts_are_quoted() -> None:
    assert SERVICES.path(uuid="500d30ed-17c4") == "datasets/500d30ed-17c4/services.json"
