"""Regression tests for the M4 adversarial review, parsers and client group (#9-#12, #16, #21).

Hermetic: synthetic bodies only, served through ``FixtureRouter.inject``.
"""

from __future__ import annotations

import json
import time
from collections.abc import Callable

import pytest

from rgis_mcp.access.gml import GmlError, parse_feature_collection
from rgis_mcp.context import UpstreamStats
from rgis_mcp.errors import RgisApiError, map_api_error
from rgis_mcp.gstore import endpoints as ep
from rgis_mcp.gstore.client import Fetched, GstoreClient
from rgis_mcp.places.tm import CrsError, bbox_to_wgs84, forward, inverse
from rgis_mcp.sanitize import LEAK_MARKERS, sanitize
from tests.fixture_router import BASE, FixtureRouter, Reply

MakeClient = Callable[..., GstoreClient]

_FC = (
    '<wfs:FeatureCollection xmlns:wfs="http://www.opengis.net/wfs" '
    'xmlns:gml="http://www.opengis.net/gml" xmlns:ms="http://mapserver.gis.umn.edu/mapserver">'
    '<gml:featureMember><ms:roads fid="roads.1"><ms:msGeometry>{geom}</ms:msGeometry>'
    "<ms:name>{name}</ms:name></ms:roads></gml:featureMember></wfs:FeatureCollection>"
)


def _fc(geom: str, name: str = "Main St") -> str:
    return _FC.format(geom=geom, name=name)


def _no_marker(text: str) -> bool:
    return not any(marker.lower() in text.lower() for marker in LEAK_MARKERS)


# ------------------------------------------------------------------- #9 nested markers


@pytest.mark.parametrize("depth", [11, 50, 2000])
def test_nested_no_mapping_found_never_survives_sanitize(depth: int) -> None:
    text = "No mapping " * depth + "found " * depth
    out = sanitize(text)
    assert _no_marker(out)
    assert _no_marker(sanitize(out))  # and stays clean when sanitized again


def test_nested_markers_with_mixed_blanks_never_survive() -> None:
    text = "No\tmapping\n" * 30 + "found  " * 30 + "release" * 5 + "Date" * 5
    out = sanitize(text)
    assert _no_marker(out)


def test_nested_marker_in_a_wfs_property_value_is_removed() -> None:
    value = "No mapping " * 11 + "found " * 11
    result = parse_feature_collection(_fc("<gml:Point><gml:pos>1 2</gml:pos></gml:Point>", value))
    assert _no_marker(json.dumps(result.features))


# --------------------------------------------------------------------- #10 charsets


def _decoded(charset: str, body: bytes) -> str:
    ct = f"text/xml; charset={charset}"
    return Fetched(body, 200, ct, "GET x", {"content-type": ct}).text


@pytest.mark.parametrize(
    ("charset", "body"),
    [
        ("base64", b"<a>hello</a>"),
        ("hex", b"<a>hello</a>"),
        ("rot13", b"<a>hello</a>"),
        ("zlib", b"<a>hello</a>"),
        ("idna", b"<a>hello</a>"),
        ("utf-7", b"+2AA-"),
        ("unicode_escape", b"\\ud800"),
    ],
)
def test_hostile_charset_falls_back_to_utf8_and_encodes(charset: str, body: bytes) -> None:
    text = _decoded(charset, body)
    assert isinstance(text, str)
    text.encode("utf-8")  # no lone surrogates
    assert text == body.decode("utf-8", "replace")


def test_hostile_xml_declaration_encoding_falls_back() -> None:
    body = b'<?xml version="1.0" encoding="hex"?><a>x</a>'
    assert Fetched(body, 200, "text/xml", "GET x", {}).text == body.decode("utf-8")


@pytest.mark.parametrize(
    ("charset", "raw", "expected"),
    [
        ("ISO-8859-1", "Doña Ana".encode("latin-1"), "Doña Ana"),
        ("windows-1252", "Doña Ana".encode("cp1252"), "Doña Ana"),
        ("UTF-8", "Doña Ana".encode(), "Doña Ana"),
        ("us-ascii", b"Socorro", "Socorro"),
        ("utf-16-le", "Doña Ana".encode("utf-16-le"), "Doña Ana"),
    ],
)
def test_allowed_charsets_still_decode(charset: str, raw: bytes, expected: str) -> None:
    assert _decoded(charset, raw) == expected


def test_utf16_with_an_unpaired_surrogate_never_yields_one() -> None:
    _decoded("utf-16-le", b"\x00\xd8a\x00").encode("utf-8")


# ------------------------------------------------------------- #11 linear coordinates


def test_long_blank_run_in_coordinates_is_linear() -> None:
    geom = "<gml:Point><gml:coordinates>1" + " " * 1_000_000 + "x</gml:coordinates></gml:Point>"
    start = time.perf_counter()
    result = parse_feature_collection(_fc(geom))
    assert time.perf_counter() - start < 2.0  # was ~10 minutes (quadratic re.sub)
    assert result.features[0]["geometry"] is None
    assert any("malformed" in w for w in result.warnings)


def test_blanks_around_the_coordinate_separator_are_still_tolerated() -> None:
    geom = (
        "<gml:LineString><gml:coordinates>1, 2 3 ,4 5 , 6\n7,8</gml:coordinates></gml:LineString>"
    )
    result = parse_feature_collection(_fc(geom))
    assert result.features[0]["geometry"] == {
        "type": "LineString",
        "coordinates": [[1.0, 2.0], [3.0, 4.0], [5.0, 6.0], [7.0, 8.0]],
    }


# -------------------------------------------------------------- #12 bounded recursion


def test_deep_point_property_nesting_is_malformed_not_recursion_error() -> None:
    inner = "<gml:pos>1 2</gml:pos>"
    for _ in range(3000):
        inner = f"<gml:Point><gml:pointProperty>{inner}</gml:pointProperty></gml:Point>"
    geom = f"<gml:LineString><gml:pointProperty>{inner}</gml:pointProperty></gml:LineString>"
    result = parse_feature_collection(_fc(geom))
    assert result.features[0]["geometry"] is None
    assert any("malformed" in w for w in result.warnings)


def test_shallow_point_property_still_parses() -> None:
    geom = (
        "<gml:LineString><gml:pointProperty><gml:Point><gml:pos>1 2</gml:pos></gml:Point>"
        "</gml:pointProperty><gml:pos>3 4</gml:pos></gml:LineString>"
    )
    result = parse_feature_collection(_fc(geom))
    assert result.features[0]["geometry"]["coordinates"] == [[1.0, 2.0], [3.0, 4.0]]


def test_recursion_error_becomes_gml_error(monkeypatch: pytest.MonkeyPatch) -> None:
    from rgis_mcp.access import gml

    def boom(*_a: object, **_k: object) -> None:
        raise RecursionError

    monkeypatch.setattr(gml, "_parse_root", boom)
    with pytest.raises(GmlError):
        parse_feature_collection("<x/>")


# -------------------------------------------------------- #16 redirect family pinning


async def test_wfs_get_redirected_to_a_download_is_refused(
    make_client: MakeClient, router: FixtureRouter
) -> None:
    uuid = "0b5e4c1a-1111-2222-3333-444455556666"
    router.inject(
        Reply(302, b"", "", {"location": f"/apps/rgis/datasets/{uuid}/roads.original.zip"})
    )
    url = BASE + f"datasets/{uuid}/services/ogc/wfs"
    with pytest.raises(RgisApiError) as info:
        await make_client().request(
            "GET",
            url,
            family="wfs",
            stats=UpstreamStats(max_requests=8),
            # v0.2: the WFS family's parameter rules need a well-formed request.
            params=[("SERVICE", "WFS"), ("VERSION", "1.0.0"), ("REQUEST", "GetCapabilities")],
        )
    assert len(router.calls) == 1  # the zip was never requested
    assert "outside the allow-list" in info.value.detail
    assert "roads.original" not in json.dumps(map_api_error(info.value).to_payload())


@pytest.mark.parametrize(
    ("family", "start", "target"),
    [
        ("metadata", "datasets/u1/metadata/FGDC-STD-001-1998.xml", "datasets/u1/x.original.zip"),
        ("wms", "datasets/u1/services/ogc/wms", "datasets/u1/services/ogc/wfs"),
        ("records", "datasets/u1/services.json", "datasets/u1/dataset.geojson"),
        ("folders", "folders.json", "datasets/u1/services.json"),
    ],
)
async def test_redirect_leaving_the_route_family_is_refused(
    make_client: MakeClient, router: FixtureRouter, family: ep.Family, start: str, target: str
) -> None:
    router.inject(Reply(302, b"", "", {"location": BASE + target}))
    with pytest.raises(RgisApiError):
        await make_client().request(
            "GET", BASE + start, family=family, stats=UpstreamStats(max_requests=8)
        )
    assert len(router.calls) == 1


async def test_download_head_may_redirect_only_to_a_download(
    make_client: MakeClient, router: FixtureRouter
) -> None:
    start = BASE + "datasets/u1/roads.original.zip"
    router.inject(Reply(302, b"", "", {"location": BASE + "datasets/u1/services/ogc/wms"}))
    with pytest.raises(RgisApiError):
        await make_client().request(
            "HEAD", start, family="downloads-head", stats=UpstreamStats(max_requests=8)
        )
    assert len(router.calls) == 1

    router.calls.clear()
    router.inject(Reply(302, b"", "", {"location": BASE + "datasets/u1/roads.original.shp.zip"}))
    router.inject(Reply(200, b"", "application/zip", {"content-length": "10"}))
    fetched = await make_client().request(
        "HEAD", start, family="downloads-head", stats=UpstreamStats(max_requests=8)
    )
    assert fetched.status == 200 and len(router.calls) == 2


def test_route_families() -> None:
    # v0.2: the hits count is its own family on the same URL.
    assert ep.route_families(BASE + "datasets/u/services/ogc/wfs?x=1") == {"wfs", "wfs-hits"}
    assert ep.route_families(BASE + "datasets/u/r.original.zip") == {"downloads-head"}
    assert ep.route_families(BASE + "datasets/u/dataset.geojson") == {"stream"}  # v0.2
    assert ep.route_families(BASE + "datasets/u/data.json") == frozenset()
    assert ep.route_families("https://rgis.unm.edu/gstore/folders.json") == {"folders"}
    assert ep.route_families("https://example.org/apps/rgis/folders.json") == frozenset()


# ------------------------------------------------------------- #21 over-the-pole TM


@pytest.mark.parametrize(
    ("code", "box"),
    [
        (32113, (500000, 12795000, 600000, 12900000)),
        (26913, (600000, 12795000, 700000, 12900000)),
    ],
)
def test_over_the_pole_northings_raise_crs_error(
    code: int, box: tuple[float, float, float, float]
) -> None:
    with pytest.raises(CrsError, match="axis order"):
        bbox_to_wgs84(code, box)


def test_inverse_refuses_past_the_pole_point() -> None:
    with pytest.raises(CrsError):
        inverse(26913, 500000, 10500000)


def test_inverse_still_round_trips_near_the_pole() -> None:
    lon, lat = inverse(26913, *forward(26913, -106.0, 89.9))
    assert lon == pytest.approx(-106.0, abs=1e-6) and lat == pytest.approx(89.9, abs=1e-6)
