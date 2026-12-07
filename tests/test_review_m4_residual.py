"""Regression tests for what the M4 fix verifiers still found (after the review fixes).

- preview: oversized features become bboxes before small ones are dropped; an unreadable
  schema no longer breaks attributes-only previews; a WFS with no feature types is refused
  as invalid_argument; the record routes are advertised.
- render_map: small layer extents are padded for MapServer's rounding; a widened box that
  hits the globe's edge says the image is stretched; the WMS MaxWidth is enforced.
- client: Content-Type and HEAD headers are validated where they are read (D11).
- gml: rejoining coordinate tokens is linear.
"""

from __future__ import annotations

import time

import httpx

from rgis_mcp.access.gml import _join_around
from rgis_mcp.access.services import wms_capabilities
from rgis_mcp.gstore.client import _content_type, _head_value
from rgis_mcp.registry import get_tool
from rgis_mcp.server import RgisServer
from rgis_mcp.tools.features import Feature, _fit
from rgis_mcp.tools.maps import (
    EXTENT_ROUNDING_DEG,
    SMALL_EXTENT_DEG,
    _fit_image,
    pad_degrees,
)
from tests.fixture_router import (
    BASE,
    FIXTURES,
    IMAGE_UUID,
    Call,
    FixtureRouter,
    Reply,
    key_for,
)
from tests.helpers import call_err, call_ok

ABQ = [-106.70, 35.05, -106.60, 35.12]
COUNTY_UUID = "1aa6acca-8b20-43cc-9463-1098d0b1e7f8"
WFS_CAPS = {"SERVICE": "WFS", "VERSION": "1.0.0", "REQUEST": "GetCapabilities"}
WMS_CAPS = {"SERVICE": "WMS", "VERSION": "1.1.1", "REQUEST": "GetCapabilities"}


def _line(n: int) -> dict[str, object]:
    return {"type": "LineString", "coordinates": [[-106.6 + i * 1e-5, 35.0] for i in range(n)]}


def _point(i: int) -> Feature:
    return Feature(
        id=f"p{i}",
        geometry={"type": "Point", "coordinates": [-106.6, 35.0 + i * 1e-4]},
        properties={"N": str(i)},
    )


# ---------------------------------------------------------------- preview


def test_oversized_feature_becomes_a_bbox_before_others_are_dropped() -> None:
    big = Feature(id="big", geometry=_line(3000), properties={"N": "big"})
    kept, dropped, degraded = _fit([big] + [_point(i) for i in range(5)], 45_000, 6)
    assert dropped == 0 and len(kept) == 6 and degraded
    assert kept[0].geometry is None and kept[0].bbox is not None
    assert all(f.geometry is not None for f in kept[1:])


async def test_attributes_only_survives_an_unreadable_schema(
    srv: RgisServer, router: FixtureRouter
) -> None:
    dft = key_for(
        "GET",
        f"{BASE}datasets/{COUNTY_UUID}/services/ogc/wfs",
        {
            "SERVICE": "WFS",
            "VERSION": "1.0.0",
            "REQUEST": "DescribeFeatureType",
            "TYPENAME": "tl_2020_35_county20",
        },
    )
    router.add(dft, Reply(200, b"<schema/>", "text/xml"))
    getfeature = key_for(
        "GET",
        f"{BASE}datasets/{COUNTY_UUID}/services/ogc/wfs",
        {
            "SERVICE": "WFS",
            "VERSION": "1.0.0",
            "REQUEST": "GetFeature",
            "TYPENAME": "tl_2020_35_county20",
            "BBOX": "-106.7,35.05,-106.6,35.12",
            "MAXFEATURES": "5",
        },
    )
    router.add(
        getfeature,
        Reply(
            200,
            b"<wfs:FeatureCollection xmlns:wfs='http://www.opengis.net/wfs'/>",
            "text/xml",
        ),
    )
    out = await call_ok(
        srv,
        "rgis_preview_features",
        {"uuid": COUNTY_UUID, "bbox": ABQ, "limit": 5, "include_geometry": False},
    )
    assert out["returned"] == 0
    assert any("schema could not be read" in n for n in out["notes"])


async def test_wfs_without_feature_types_is_not_a_vector_layer(
    srv: RgisServer, router: FixtureRouter
) -> None:
    caps = (
        b"<WFS_Capabilities version='1.0.0' xmlns='http://www.opengis.net/wfs'>"
        b"<Service><Name>MapServer WFS</Name></Service><FeatureTypeList/></WFS_Capabilities>"
    )
    router.add(
        key_for("GET", f"{BASE}datasets/{IMAGE_UUID}/services/ogc/wfs", WFS_CAPS),
        Reply(200, caps, "text/xml"),
    )
    error = await call_err(
        srv, "rgis_preview_features", {"uuid": IMAGE_UUID, "bbox": ABQ}, "invalid_argument"
    )
    assert "only vector layers" in error["message"]
    assert not any("GetFeature" in c.url for c in router.calls)


def test_preview_advertises_the_record_routes() -> None:
    endpoints = get_tool("rgis_preview_features").endpoints
    assert "GET gstore.edacnm.org/apps/rgis/datasets/{uuid}/services.json" in endpoints
    assert "GET gstore.edacnm.org/apps/rgis/search/datasets.json" in endpoints


# ---------------------------------------------------------------- render_map


async def test_small_layer_extent_is_padded(srv: RgisServer, router: FixtureRouter) -> None:
    caps = (FIXTURES / "wms" / "wms_GetCapabilities_200_e4b93bc6.xml").read_bytes()
    caps = caps.replace(
        b'minx="-109.097" miny="33.1289" maxx="-107.637" maxy="34.6864"',
        b'minx="-106.652" miny="35.084" maxx="-106.648" maxy="35.087"',
    )
    router.add(
        key_for("GET", f"{BASE}datasets/{IMAGE_UUID}/services/ogc/wms", WMS_CAPS),
        Reply(200, caps, "application/vnd.ogc.wms_xml"),
    )
    await wms_capabilities(srv.tool_context("test"), IMAGE_UUID)  # cache the caps
    seen: list[str] = []

    def answer(call: Call) -> Reply:
        seen.append(call.url)
        return Reply(200, b"\x89PNG\r\n\x1a\nrest", "image/png")

    router.inject(answer)
    out = await call_ok(srv, "rgis_render_map", {"uuid": IMAGE_UUID, "width": 128})
    west, _south, _east, north = out["bbox"]
    assert west <= -106.652 - EXTENT_ROUNDING_DEG + 1e-9
    assert north >= 35.087 + EXTENT_ROUNDING_DEG - 1e-9
    assert seen and "GetMap" in seen[0]


def test_large_layer_extent_is_not_padded() -> None:
    box = (-109.097, 33.1289, -107.637, 34.6864)
    assert min(box[2] - box[0], box[3] - box[1]) >= SMALL_EXTENT_DEG
    assert pad_degrees(box, EXTENT_ROUNDING_DEG)[0] < box[0]


def test_box_widened_to_the_pole_is_reported_as_stretched() -> None:
    box, height, widened = _fit_image((-109.0, 31.3, -103.0, 37.0), 64, 2048, 2048)
    assert widened and box[3] == 90.0
    # The handler compares the result again; the ratio is off, so it must not claim
    # true proportions (see the note in rgis_render_map).
    from rgis_mcp.tools.maps import ASPECT_TOLERANCE, _ground_ratio

    assert abs((height / 64) / _ground_ratio(box) - 1) > ASPECT_TOLERANCE


async def test_wms_max_width_is_enforced(srv: RgisServer, router: FixtureRouter) -> None:
    caps = (FIXTURES / "wms" / "wms_GetCapabilities_200_e4b93bc6.xml").read_bytes()
    caps = caps.replace(
        b"</Service>", b"<MaxWidth>100</MaxWidth><MaxHeight>100</MaxHeight></Service>", 1
    )
    router.add(
        key_for("GET", f"{BASE}datasets/{IMAGE_UUID}/services/ogc/wms", WMS_CAPS),
        Reply(200, caps, "application/vnd.ogc.wms_xml"),
    )
    error = await call_err(
        srv, "rgis_render_map", {"uuid": IMAGE_UUID, "width": 128}, "invalid_argument"
    )
    assert error["details"]["field"] == "width" and "100x100" in error["message"]
    assert not any("GetMap" in c.url for c in router.calls)


# ---------------------------------------------------------------- client


def test_content_type_is_validated_at_the_source() -> None:
    def ct(value: str) -> str | None:
        return _content_type(httpx.Response(200, headers={"content-type": value}))

    assert ct("image/png; charset=x") == "image/png"
    assert ct("text/html/10.0.0.12:9300") is None
    assert ct("<b>x</b>") is None
    assert _head_value("content-length", "35007795") == "35007795"
    assert _head_value("content-length", "10.0.0.12") is None
    assert _head_value("last-modified", "Tue, 01 Dec 2026 23:00:22 GMT") is not None
    assert _head_value("last-modified", "see /geodata/x on 10.0.0.1:9300") is None


# ---------------------------------------------------------------- gml


def test_join_around_is_linear() -> None:
    assert _join_around(["1,", "2", "3", ",4", "5"], ",") == ["1,2", "3,4", "5"]
    start = time.perf_counter()
    assert len(_join_around(["1"] + [","] * 400_000, ",")) == 1
    assert time.perf_counter() - start < 1.0
