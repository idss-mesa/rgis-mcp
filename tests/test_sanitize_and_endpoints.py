"""The sanitizer removes upstream internals; the allow-list refuses everything else."""

from __future__ import annotations

import json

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
    # An Elasticsearch failure is withheld whole (its node ids, index and query are internal).
    assert out == "520 <search-backend-error>"


def test_sanitize_non_search_errors_keep_their_shape() -> None:
    out = sanitize(
        "<p>mapserv IOError at 10.20.30.40:8080 reading /geodata/rgis/lidar/abc.tif "
        "at org.osgeo.Foo.bar(Foo.java:3)</p>"
    )
    assert out == "mapserv <upstream-exception> at <host> reading <path>"
    assert sanitize("msWMSLoadGetMapParams(): WMS server error. Failed to parse BBOX") == (
        "msWMSLoadGetMapParams(): WMS server error. Failed to parse BBOX"
    )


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
        (502, "http", "upstream_unavailable"),
        (503, "http", "upstream_unavailable"),
        (504, "http", "upstream_unavailable"),
        (520, "http", "upstream_error"),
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


@pytest.mark.parametrize(
    "blob",
    [
        "x" * 65536,
        "[a" * 32768,
        "inet[" * 13000,
        "source [{" * 7000,
        '{"query"' * 8000,
        "/geodata/" * 7000,
        "at a(" * 13000,
        "org.a" * 13000,
        "aException" * 6000,
    ],
)
def test_sanitize_is_linear_on_hostile_bodies(blob: str) -> None:
    """Error bodies are read up to 64 KiB; no pattern may go quadratic on them."""
    import time

    started = time.perf_counter()
    sanitize(blob)
    assert time.perf_counter() - started < 0.5


@pytest.mark.parametrize(
    "text",
    [
        "GDAL: /vsizip//geodata/rgis/x.zip/y.shp not recognised",
        "open file:/geodata/rgis/x.tif failed",
        "open file:///geodata/rgis/x.tif failed",
        "msDrawMap(): /geodata/rgis/my file.tif",
        "path=/geodata/rgis/x",
    ],
)
def test_sanitize_removes_geodata_in_every_form(text: str) -> None:
    assert "/geodata/" not in sanitize(text) and "geodata/rgis" not in sanitize(text)


# ---------------------------------------------------------------- M4 hardening


@pytest.mark.parametrize("marker", LEAK_MARKERS)
@pytest.mark.parametrize("shape", ["x {m} y", "a{m}b", "{m_nl}", "{m_upper}"])
def test_no_marker_survives_in_any_shape(marker: str, shape: str) -> None:
    text = shape.format(m=marker, m_nl=marker.replace(" ", "\n"), m_upper=marker.upper())
    assert marker.lower() not in sanitize(text).lower()


def test_removing_a_marker_cannot_rebuild_another() -> None:
    out = sanitize("release:9300Date /geo:9300data/x No :9300mapping found")
    for marker in LEAK_MARKERS:
        assert marker.lower() not in out.lower()


@pytest.mark.parametrize(
    "bomb",
    ['{"query" ' * 120_000, "source [{" * 120_000, "a" * 2_000_000, "1.2.3." * 200_000],
)
def test_sanitize_is_fast_on_hostile_input(bomb: str) -> None:
    import time

    start = time.perf_counter()
    out = sanitize(bomb)
    assert time.perf_counter() - start < 3.0
    assert len(out) <= 100_010


def test_bare_query_dsl_is_replaced() -> None:
    assert sanitize('error {"query": {"bool": {"must": 1}}} tail') == "error <query> tail"


def test_a_cut_drops_the_split_token() -> None:
    from rgis_mcp.sanitize import MAX_INPUT_CHARS

    text = "w " * ((MAX_INPUT_CHARS - 4) // 2) + "10.20.30.40:9300"
    out = sanitize(text)
    assert out.endswith("…") and "10." not in out and ":93" not in out


# ---------------------------------------------------------------- 2026-12 move (E28)


def test_an_outage_status_is_upstream_unavailable_with_a_working_hint() -> None:
    """A 503 maintenance page (the old hosts since 2026-12-04) is an outage, not a failure."""
    body = "<html><h1>Service Unavailable</h1><address>Apache Server at 10.9.8.7 Port 443"
    for status in (502, 503, 504):
        exc = RgisApiError(status, body, "https://gstore.edacnm.org/apps/rgis/search/x.json")
        err = map_api_error(exc)
        assert err.code == "upstream_unavailable" and err.details["status"] == status
        text = json.dumps(err.to_payload())
        assert "10.9.8.7" not in text and "<html" not in text
        # The hint names only what works without GSToRE (bundled data and ping), never
        # the tools that need it.
        hint = err.hint or ""
        assert "rgis_ping" in hint and "rgis_browse_themes" in hint
        for tool in ("rgis_render_map", "rgis_preview_features", "rgis_get_dataset"):
            assert tool not in hint


@pytest.mark.parametrize(
    ("text", "gone"),
    [
        ("upstream 10.10.1.5:8000 failed", "10.10.1.5"),
        ("connect to 192.168.0.12 refused", "192.168"),
        ("via 172.31.4.5", "172.31"),
        ("public 198.51.100.7:443", "198.51.100.7"),
        ("bad gateway fe80::1%eth0", "fe80"),
        ("peer 2001:db8::7 reset", "2001:db8"),
        ("bind ::1", "::1"),
        ("peer dead:beef:0:0:0:0:0:1 reset", "dead:beef"),
        ("mapped ::ffff:10.0.0.1", "10.0.0.1"),
        ("gunicorn worker on web01.internal:8000", "web01"),
        ("served by app-3.local", "app-3"),
        ("db at pg.lan and nas.home.arpa", ".lan"),
        ("proxy localhost:8080", "localhost"),
        ("box.corp.example.localdomain", "localdomain"),
    ],
)
def test_sanitize_redacts_any_address_and_private_names(text: str, gone: str) -> None:
    out = sanitize(text)
    assert gone not in out and "<host>" in out
    assert sanitize(out) == out


def test_sanitize_keeps_times_codes_and_public_hosts() -> None:
    text = (
        "at 12:30:45 ISO-19115:2003 EPSG:4326 ratio 1:2:3 std::vector version 1.1.0 "
        "https://gstore.edacnm.org/apps/rgis/ and rgis.unm.edu/gstoredev/ Next: rgis_ping"
    )
    assert sanitize(text) == text


@pytest.mark.parametrize("bomb", ["a." * 60_000, "a:" * 60_000, "1::" * 40_000, "f:" * 60_000])
def test_new_host_patterns_stay_fast(bomb: str) -> None:
    import time

    start = time.perf_counter()
    sanitize(bomb)
    assert time.perf_counter() - start < 1.0
