"""rgis_preview_features v0.2: with_count, nextBoxes, the dataset.geojson fallback, and the
recorded evidence that WFS STARTINDEX paging is unreliable upstream (D6).

All hermetic. Recorded bodies are re-routed with ``router.add`` where the tool's request
differs only in number formatting (``fmt_bbox`` writes ``-106.7`` where the recorder wrote
``-106.70``) or where a failure is simulated.
"""

from __future__ import annotations

import base64
import json
from collections.abc import Callable
from pathlib import Path
from typing import Any
from urllib.parse import parse_qsl, urlsplit

import httpx
import pytest

from rgis_mcp.access.geojson import parse_feature_page
from rgis_mcp.access.gml import GmlError, parse_feature_collection
from rgis_mcp.access.ogc import OgcError, parse_hits
from rgis_mcp.config import Config
from rgis_mcp.context import UpstreamStats
from rgis_mcp.errors import RgisApiError, ToolError
from rgis_mcp.gstore import endpoints as ep
from rgis_mcp.gstore.client import GstoreClient
from rgis_mcp.registry import get_tool
from rgis_mcp.sanitize import LEAK_MARKERS
from rgis_mcp.server import RgisServer
from rgis_mcp.tools.features import (
    STREAM_OFFSET_CAP,
    decode_cursor,
    encode_cursor,
    next_boxes,
)
from tests.fixture_router import (
    BASE,
    FIXTURES,
    IMAGE_UUID,
    MISSING_UUID,
    VECTOR_TYPENAME,
    VECTOR_UUID,
    FixtureRouter,
    Reply,
    key_for,
)
from tests.helpers import call_err, call_ok, output_schema

COUNTY_UUID = "1aa6acca-8b20-43cc-9463-1098d0b1e7f8"
COUNTY_TYPENAME = "tl_2020_35_county20"
LEGACY_UUID = "b6b22969-dfa9-41e5-a836-c483b099c8f7"
ABQ = [-106.70, 35.05, -106.60, 35.12]
ABQ_RECORDED = "-106.70,35.05,-106.60,35.12"
ABQ_SENT = "-106.7,35.05,-106.6,35.12"
COUNTIES_BOX = "-107.15,34.65,-106.25,35.55"


def wfs_url(uuid: str) -> str:
    return BASE + f"datasets/{uuid}/services/ogc/wfs"


def stream_url(uuid: str) -> str:
    return BASE + f"datasets/{uuid}/dataset.geojson"


def wfs_key(uuid: str, **params: str) -> str:
    return key_for("GET", wfs_url(uuid), {"SERVICE": "WFS", "VERSION": "1.0.0", **params})


def caps_key(uuid: str) -> str:
    return wfs_key(uuid, REQUEST="GetCapabilities")


def hits_key(uuid: str, typename: str, bbox: str) -> str:
    return wfs_key(
        uuid,
        VERSION="1.1.0",
        REQUEST="GetFeature",
        TYPENAME=typename,
        BBOX=bbox,
        RESULTTYPE="hits",
    )


def stream_key(uuid: str, **params: str) -> str:
    return key_for("GET", stream_url(uuid), params)


def recorded(router: FixtureRouter, key: str) -> Reply:
    """The recorded reply for ``key`` (to serve under another key)."""
    entry = router.manifest[key]
    body = (FIXTURES / entry["file"]).read_bytes()
    return Reply(entry["status"], body, entry.get("contentType") or "")


def recorded_text(router: FixtureRouter, key: str) -> str:
    return recorded(router, key).content.decode("iso-8859-1")


NM911_HITS_RECORDED = hits_key(VECTOR_UUID, VECTOR_TYPENAME, ABQ_RECORDED)
NM911_HITS_SENT = hits_key(VECTOR_UUID, VECTOR_TYPENAME, ABQ_SENT)
FAILED_520 = Reply(520, b"<html><body>Server Error</body></html>", "text/html")


def make(
    make_server: Callable[..., RgisServer], router: FixtureRouter, tmp_path: Path, **limits: Any
) -> RgisServer:
    upstream = limits.pop("upstream", {})
    cfg = Config.model_validate(
        {
            "cache": {"disk_dir": str(tmp_path / "c")},
            "upstream": {"requests_per_second": 5, "burst": 10, **upstream},
            "catalog": {"index_refresh": False},
            "limits": limits,
        }
    )
    return make_server(config=cfg, handler=router.handle)


# ====================================================================== D6 guard evidence


def _names(router: FixtureRouter, key: str, field: str) -> list[str | None]:
    parsed = parse_feature_collection(recorded_text(router, key), max_features=50)
    return [f["properties"].get(field) for f in parsed.features]


def test_startindex_is_inconsistent_on_the_county_layer(router: FixtureRouter) -> None:
    """Recorded 2026-12-03: STARTINDEX=1 starts where STARTINDEX=0 does (D6)."""
    common = {"TYPENAME": COUNTY_TYPENAME, "BBOX": COUNTIES_BOX, "PROPERTYNAME": "NAME20,GEOID20"}
    v100 = wfs_key(COUNTY_UUID, REQUEST="GetFeature", MAXFEATURES="2", **common)
    si0 = wfs_key(
        COUNTY_UUID,
        VERSION="1.1.0",
        REQUEST="GetFeature",
        MAXFEATURES="8",
        STARTINDEX="0",
        **common,
    )
    si1 = wfs_key(
        COUNTY_UUID,
        VERSION="1.1.0",
        REQUEST="GetFeature",
        MAXFEATURES="4",
        STARTINDEX="1",
        **common,
    )
    first = _names(router, si0, "NAME20")
    second = _names(router, si1, "NAME20")
    assert first == ["Torrance", "Bernalillo", "Valencia", "Sandoval", "Cibola"]
    assert second == ["Torrance", "Bernalillo", "Valencia", "Sandoval"]
    assert second[0] == first[0]  # neither a 0-based (Bernalillo) nor a 1-based offset
    # 1.0.0 orders the same box differently again.
    assert _names(router, v100, "NAME20") == ["Sandoval", "Cibola"]
    # And the client refuses to send any of these paging requests.
    for key in (si0, si1):
        query = parse_qsl(urlsplit("https://" + key.split(" ", 1)[1]).query)
        with pytest.raises(ep.EndpointRefused, match="STARTINDEX"):
            ep.check_params("wfs", query)


def test_startindex_is_inconsistent_on_nm911(router: FixtureRouter) -> None:
    """1.1.0 STARTINDEX=0 matches 1.0.0 (axes swapped), but STARTINDEX=4 is no slice of it."""
    common = {"TYPENAME": VECTOR_TYPENAME, "BBOX": ABQ_RECORDED}
    v100 = wfs_key(VECTOR_UUID, REQUEST="GetFeature", MAXFEATURES="11", **common)
    si0 = wfs_key(
        VECTOR_UUID,
        VERSION="1.1.0",
        REQUEST="GetFeature",
        MAXFEATURES="11",
        STARTINDEX="0",
        **common,
    )
    si4 = wfs_key(
        VECTOR_UUID,
        VERSION="1.1.0",
        REQUEST="GetFeature",
        MAXFEATURES="7",
        STARTINDEX="4",
        **common,
    )
    rows = {
        k: parse_feature_collection(recorded_text(router, k), max_features=50).features
        for k in (v100, si0, si4)
    }
    assert [r["properties"] for r in rows[v100]] == [r["properties"] for r in rows[si0]]
    # 1.1.0 answers in lat/lon (E16): the same points with their axes swapped.
    for a, b in zip(rows[v100], rows[si0], strict=True):
        x, y = a["geometry"]["coordinates"]
        assert b["geometry"]["coordinates"] == [y, x] and 35 < y < 35.2 and -107 < x < -106
    page = [r["properties"] for r in rows[si4]]
    base = [r["properties"] for r in rows[si0]]
    assert page != base[4:11] and page != base[3:10]
    assert not any(p in base[3:] for p in page)
    assert rows[si4][0]["properties"]["STR_NAME"] == "WESMECO"


# ====================================================================== pure parts


def test_parse_hits_on_the_recorded_counts(router: FixtureRouter) -> None:
    assert parse_hits(recorded_text(router, NM911_HITS_RECORDED)) == 36146
    plss = wfs_key(
        "c2bc5cff-3950-4eef-a757-d58f6ef8c596",
        VERSION="1.1.0",
        REQUEST="GetFeature",
        TYPENAME="PLSSTownship",
        RESULTTYPE="hits",
    )
    assert parse_hits(recorded_text(router, plss)) == 3302


@pytest.mark.parametrize(
    "body",
    [
        "<wfs:FeatureCollection xmlns:wfs='w'/>",
        "<wfs:FeatureCollection xmlns:wfs='w' numberOfFeatures='12a'/>",
        "<wfs:FeatureCollection xmlns:wfs='w' numberOfFeatures='-1'/>",
        "<wfs:FeatureCollection xmlns:wfs='w' numberOfFeatures='12345678901'/>",
        "<wfs:FeatureCollection xmlns:wfs='w' numberOfFeatures='2000000000'/>",
        "<Other numberOfFeatures='3'/>",
        "not xml",
        "<ows:ExceptionReport xmlns:ows='o'><ows:Exception exceptionCode='X'>"
        "<ows:ExceptionText>bad</ows:ExceptionText></ows:Exception></ows:ExceptionReport>",
    ],
)
def test_parse_hits_refuses_anything_else(body: str) -> None:
    with pytest.raises(OgcError):
        parse_hits(body)


def test_parse_stream_page_on_the_recorded_page(router: FixtureRouter) -> None:
    payload = json.loads(recorded(router, stream_key(VECTOR_UUID, limit="3")).content)
    parsed = parse_feature_page(payload, max_features=3, coord_precision=6)
    assert parsed.feature_count == 3 and len(parsed.features) == 3 and not parsed.warnings
    for feature in parsed.features:
        lon, lat = feature["geometry"]["coordinates"]
        assert feature["geometry"]["type"] == "Point"
        assert -109.1 < lon < -103 and 31.3 < lat < 37.1  # lon/lat, inside NM
        assert all(v is None or isinstance(v, str) for v in feature["properties"].values())
    first = parsed.features[0]["properties"]
    assert first["ADD_NUMBER"] == "3018" and first["STR_NAME"] == "DON BUCK"
    assert first["ZIPCODE"] is None  # "" -> None, as the WFS parser does
    attributes = parse_feature_page(payload, max_features=2, include_geometry=False)
    assert attributes.feature_count == 3 and len(attributes.features) == 2
    assert all(f["geometry"] is None for f in attributes.features)


def test_parse_stream_page_sanitizes_and_bounds() -> None:
    marker = LEAK_MARKERS[0]
    many = [[-106.0 + i * 1e-5, 35.0] for i in range(5001)]
    payload = {
        "features": [
            {
                "id": 7,
                "geometry": {"type": "LineString", "coordinates": many},
                "properties": {
                    f"a{marker}b": f"x {marker} y",
                    "n": 1.5,
                    "b": True,
                    "o": {"k": [1]},
                },
            },
            {"geometry": {"type": "Blob", "coordinates": [1, 2]}, "properties": {}},
            {"geometry": {"type": "Point", "coordinates": ["1", 2]}, "properties": None},
            {
                "geometry": {
                    "type": "GeometryCollection",
                    "geometries": [
                        {
                            "type": "GeometryCollection",
                            "geometries": [{"type": "GeometryCollection", "geometries": []}],
                        }
                    ],
                },
                "properties": {"long": "z" * 900},
            },
            "not a feature",
            {
                "geometry": {
                    "type": "GeometryCollection",
                    "geometries": [{"type": "Point", "coordinates": [-106.123456789, 35.1, 9]}],
                },
                "properties": {"k": None},
            },
        ]
    }
    parsed = parse_feature_page(payload, max_features=10, coord_precision=4)
    first, blob, text_coord, deep, junk, collection = parsed.features
    assert parsed.feature_count == 6
    assert first["geometry"] is None and len(first["bbox"]) == 4 and first["id"] == "7"
    assert all(marker not in k and marker not in (v or "") for k, v in first["properties"].items())
    assert first["properties"]["n"] == "1.5" and first["properties"]["b"] == "true"
    assert first["properties"]["o"] == '{"k":[1]}'
    assert blob["geometry"] is None and text_coord["geometry"] is None
    assert deep["geometry"] is None and deep["properties"]["long"].endswith("…")
    assert junk == {"type": "Feature", "id": None, "geometry": None, "properties": {}}
    assert collection["geometry"]["geometries"][0]["coordinates"] == [-106.1235, 35.1]
    assert collection["properties"] == {"k": None}
    text = " ".join(parsed.warnings)
    assert "5000 vertices" in text and "malformed" in text and "truncated" in text
    with pytest.raises(GmlError):
        parse_feature_page({"type": "FeatureCollection"})
    with pytest.raises(GmlError):
        parse_feature_page([1, 2])


def test_next_boxes_split_the_box_outward() -> None:
    boxes = next_boxes((-106.7, 35.05, -106.6, 35.12))
    assert boxes == [
        [-106.7, 35.085, -106.65, 35.12],
        [-106.65, 35.085, -106.6, 35.12],
        [-106.7, 35.05, -106.65, 35.085],
        [-106.65, 35.05, -106.6, 35.085],
    ]
    odd = next_boxes((-106.1234567, 35.0000001, -106.1, 35.0123457))
    assert odd is not None
    assert min(b[0] for b in odd) <= -106.1234567 and max(b[2] for b in odd) >= -106.1
    assert min(b[1] for b in odd) <= 35.0000001 and max(b[3] for b in odd) >= 35.0123457
    assert next_boxes((-106.0, 35.0, -105.99995, 35.00005)) is None


def test_cursor_round_trip_and_forgeries() -> None:
    cursor = encode_cursor(VECTOR_UUID, 2)
    assert "=" not in cursor and decode_cursor(cursor, VECTOR_UUID) == 2

    def forge(data: Any) -> str:
        raw = json.dumps(data).encode()
        return base64.urlsafe_b64encode(raw).decode().rstrip("=")

    good = {"v": 1, "k": "pf", "u": VECTOR_UUID, "m": "st", "o": 2}
    forged = [
        "!!!",
        "a" * 300,
        "e30",  # {}
        forge([1]),
        forge({**good, "v": 2}),
        forge({**good, "v": True}),
        forge({**good, "m": "si0"}),
        forge({**good, "o": 0}),
        forge({**good, "o": True}),
        forge({**good, "o": STREAM_OFFSET_CAP + 1}),
        forge({**good, "x": 1}),
        base64.urlsafe_b64encode(b"\xff\xfe").decode().rstrip("="),
    ]
    for value in forged:
        with pytest.raises(ToolError) as info:
            decode_cursor(value, VECTOR_UUID)
        assert info.value.code == "invalid_argument" and "not one this server" in info.value.message
    with pytest.raises(ToolError, match="another dataset"):
        decode_cursor(cursor, COUNTY_UUID)


# ====================================================================== with_count


async def test_with_count(srv: RgisServer, router: FixtureRouter) -> None:
    router.add(NM911_HITS_SENT, recorded(router, NM911_HITS_RECORDED))
    out = await call_ok(
        srv,
        "rgis_preview_features",
        {"uuid": VECTOR_UUID, "bbox": ABQ, "limit": 5, "withCount": True},
    )
    assert out["count"] == 36146 and out["countStatus"] == "ok" and out["returned"] == 5
    hits = router.calls[-1]
    assert hits.key == NM911_HITS_SENT and len(router.calls) == 3
    query = dict(parse_qsl(urlsplit(hits.url).query))
    # The recorded request shape (E16): 1.1.0, bare lon/lat BBOX, no SRSNAME/MAXFEATURES.
    assert query == {
        "SERVICE": "WFS",
        "VERSION": "1.1.0",
        "REQUEST": "GetFeature",
        "TYPENAME": VECTOR_TYPENAME,
        "BBOX": ABQ_SENT,
        "RESULTTYPE": "hits",
    }
    recorded_query = dict(parse_qsl(urlsplit("https://" + NM911_HITS_RECORDED[4:]).query))
    assert {k: v for k, v in recorded_query.items() if k != "BBOX"} == {
        k: v for k, v in query.items() if k != "BBOX"
    }
    assert [float(v) for v in recorded_query["BBOX"].split(",")] == ABQ
    # Cached (features family): a second call makes no count request.
    again = await call_ok(
        srv,
        "rgis_preview_features",
        {"uuid": VECTOR_UUID, "bbox": ABQ, "limit": 5, "with_count": True},
    )
    assert again["count"] == 36146 and len(router.calls) == 3


async def test_count_not_requested_by_default(srv: RgisServer) -> None:
    out = await call_ok(
        srv, "rgis_preview_features", {"uuid": VECTOR_UUID, "bbox": ABQ, "limit": 5}
    )
    assert out["countStatus"] == "notRequested" and "count" not in out
    assert out["via"] == "wfs" and out["areaApplied"] is True and "nextCursor" not in out


@pytest.mark.parametrize(
    ("responder", "reason"),
    [
        (httpx.ReadTimeout, "network error or timeout"),
        (FAILED_520, "HTTP 520"),
        (
            Reply(
                200,
                b"<ows:ExceptionReport xmlns:ows='http://www.opengis.net/ows'><ows:Exception>"
                b"<ows:ExceptionText>no hits here</ows:ExceptionText></ows:Exception>"
                b"</ows:ExceptionReport>",
                "text/xml",
            ),
            "OGC exception",
        ),
        (Reply(200, b"<wfs:FeatureCollection xmlns:wfs='w'/>", "text/xml"), "numberOfFeatures"),
        (Reply(200, b"<x numberOfFeatures='1'/>", "text/xml"), "FeatureCollection"),
    ],
)
async def test_count_failure_is_a_note(
    srv: RgisServer, router: FixtureRouter, responder: Any, reason: str
) -> None:
    router.add(NM911_HITS_SENT, responder)
    out = await call_ok(
        srv,
        "rgis_preview_features",
        {"uuid": VECTOR_UUID, "bbox": ABQ, "limit": 5, "with_count": True},
    )
    assert out["countStatus"] == "failed" and "count" not in out and out["returned"] == 5
    assert any("count failed" in n and reason in n for n in out["notes"])
    breakers = {b.family: b for b in srv.gstore.breaker_status()}
    assert breakers["wfs"].consecutive_failures == 0
    if responder is httpx.ReadTimeout:
        assert breakers["wfs-hits"].consecutive_failures == 1


async def test_count_smaller_than_the_page_is_dropped(
    srv: RgisServer, router: FixtureRouter
) -> None:
    router.add(
        NM911_HITS_SENT,
        Reply(200, b"<wfs:FeatureCollection xmlns:wfs='w' numberOfFeatures='2'/>", "text/xml"),
    )
    out = await call_ok(
        srv,
        "rgis_preview_features",
        {"uuid": VECTOR_UUID, "bbox": ABQ, "limit": 5, "with_count": True},
    )
    assert out["countStatus"] == "failed" and "count" not in out
    assert any("smaller than the features" in n for n in out["notes"])


async def test_count_skipped_when_the_budget_is_spent(
    make_server: Callable[..., RgisServer], router: FixtureRouter, tmp_path: Path
) -> None:
    server = make(make_server, router, tmp_path, upstream={"max_requests_per_call": 2})
    out = await call_ok(
        server,
        "rgis_preview_features",
        {"uuid": VECTOR_UUID, "bbox": ABQ, "limit": 5, "with_count": True},
    )
    assert out["countStatus"] == "skipped" and out["returned"] == 5
    assert any("with_count was skipped" in n for n in out["notes"])
    assert len(router.calls) == 2  # capabilities + GetFeature; no count request


# ====================================================================== nextBoxes


async def test_full_page_offers_next_boxes(srv: RgisServer) -> None:
    out = await call_ok(
        srv, "rgis_preview_features", {"uuid": VECTOR_UUID, "bbox": ABQ, "limit": 5}
    )
    assert out["truncated"] is True
    boxes = out["nextBoxes"]
    assert len(boxes) == 4
    assert min(b[0] for b in boxes) == -106.7 and max(b[2] for b in boxes) == -106.6
    assert min(b[1] for b in boxes) == 35.05 and max(b[3] for b in boxes) == 35.12
    assert out["nextSteps"][0].startswith("More features may exist")
    assert "nextBoxes" in out["nextSteps"][0] and "paging is unavailable" in out["nextSteps"][0]


async def test_counties_page_and_quadrants(
    srv_propertyname: RgisServer, router: FixtureRouter
) -> None:
    """The recorded attributes-only county page (1.0.0, MAXFEATURES=2) is full."""
    srv = srv_propertyname  # the recorded PROPERTYNAME fixture (old host, E30)
    out = await call_ok(
        srv,
        "rgis_preview_features",
        {
            "uuid": COUNTY_UUID,
            "bbox": [float(v) for v in COUNTIES_BOX.split(",")],
            "limit": 2,
            "properties": ["NAME20", "GEOID20"],
            "include_geometry": False,
        },
    )
    assert [f["properties"]["NAME20"] for f in out["features"]] == ["Sandoval", "Cibola"]
    assert out["truncated"] is True and len(out["nextBoxes"]) == 4
    assert out["nextBoxes"][0] == [-107.15, 35.1, -106.7, 35.55]
    assert not any("STARTINDEX" in c.url for c in router.calls)


async def test_no_next_boxes_when_the_page_is_not_full(srv_propertyname: RgisServer) -> None:
    srv = srv_propertyname  # the recorded PROPERTYNAME fixture (old host, E30)
    out = await call_ok(
        srv,
        "rgis_preview_features",
        {
            "uuid": COUNTY_UUID,
            "bbox": ABQ,
            "limit": 5,
            "properties": ["NAME20", "GEOID20"],
            "include_geometry": False,
        },
    )
    assert out["truncated"] is False and "nextBoxes" not in out


# ====================================================================== stream fallback


async def test_stream_fallback_when_capabilities_fail(
    srv: RgisServer, router: FixtureRouter
) -> None:
    router.add(caps_key(VECTOR_UUID), FAILED_520)
    out = await call_ok(
        srv, "rgis_preview_features", {"uuid": VECTOR_UUID, "bbox": ABQ, "limit": 2}
    )
    assert out["via"] == "stream" and out["areaApplied"] is False and out["returned"] == 2
    assert "typename" not in out and out["bbox"] == ABQ and out["truncated"] is True
    note = out["notes"][0]
    assert "HTTP 520" in note and "NOT limited to the area" in note
    assert "0 of the 2 features read fall inside the area" in note  # Las Cruces, ABQ box
    assert router.keys()[-1] == stream_key(VECTOR_UUID, limit="3")
    assert "nextBoxes" not in out and "<html>" not in json.dumps(out)
    assert decode_cursor(out["nextCursor"], VECTOR_UUID) == 2
    assert any("cursor=" in s for s in out["nextSteps"])
    first_page = [f["properties"]["ADD_NUMBER"] for f in out["features"]]

    page2 = await call_ok(
        srv,
        "rgis_preview_features",
        {"uuid": VECTOR_UUID, "limit": 2, "cursor": out["nextCursor"]},
    )
    assert router.keys()[-1] == stream_key(VECTOR_UUID, limit="3", offset="2")
    assert page2["via"] == "stream" and page2["areaApplied"] is False
    assert "bbox" not in page2 and page2["notes"][0].startswith("Continuing from the cursor")
    assert decode_cursor(page2["nextCursor"], VECTOR_UUID) == 4
    # offset is 0-based: page 2 starts with the 3rd feature of the limit=3 page.
    page1_raw = json.loads(recorded(router, stream_key(VECTOR_UUID, limit="3")).content)
    third = page1_raw["features"][2]["properties"]["ADD_NUMBER"]
    assert page2["features"][0]["properties"]["ADD_NUMBER"] == str(third)
    assert str(third) not in first_page
    # Only GET, no download route, no WFS on the cursor page.
    assert all(c.method == "GET" for c in router.calls)
    assert not any(".original." in c.path or ".derived." in c.path for c in router.calls)


@pytest.mark.parametrize(
    "responder",
    [
        FAILED_520,
        Reply(503, b"busy", "text/plain"),
        Reply(
            200,
            b"<ServiceExceptionReport><ServiceException>msWFSGetFeature(): bad"
            b"</ServiceException></ServiceExceptionReport>",
            "text/xml",
        ),
    ],
)
async def test_stream_fallback_when_get_feature_fails(
    srv: RgisServer, router: FixtureRouter, responder: Reply
) -> None:
    get_feature = wfs_key(
        VECTOR_UUID, REQUEST="GetFeature", TYPENAME=VECTOR_TYPENAME, BBOX=ABQ_SENT, MAXFEATURES="2"
    )
    router.add(get_feature, responder)
    out = await call_ok(
        srv,
        "rgis_preview_features",
        {"uuid": VECTOR_UUID, "bbox": ABQ, "limit": 2, "with_count": True},
    )
    assert out["via"] == "stream" and out["typename"] == VECTOR_TYPENAME
    assert out["countStatus"] == "skipped"
    assert any("counting needs the WFS" in n for n in out["notes"])
    assert router.keys()[-1] == stream_key(VECTOR_UUID, limit="3")
    assert len(router.calls) == 3


async def test_stream_fallback_properties_and_where(srv: RgisServer, router: FixtureRouter) -> None:
    router.add(caps_key(VECTOR_UUID), FAILED_520)
    router.add(
        stream_key(VECTOR_UUID, limit="51"),
        recorded(router, stream_key(VECTOR_UUID, limit="3")),
    )
    out = await call_ok(
        srv,
        "rgis_preview_features",
        {
            "uuid": VECTOR_UUID,
            "limit": 5,
            "properties": ["add_number", "nope"],
            "where": {"str_name": "don buck"},
            "include_geometry": False,
        },
    )
    assert out["partial"] is True and out["returned"] == 3 and out["truncated"] is False
    assert all(set(f["properties"]) == {"ADD_NUMBER", "STR_NAME"} for f in out["features"])
    assert any("Not fields of the stream page: nope" in n for n in out["notes"])
    assert "nextCursor" not in out and "bbox" not in out
    unknown = await call_ok(
        srv,
        "rgis_preview_features",
        {"uuid": VECTOR_UUID, "limit": 5, "where": {"missing": "x"}},
    )
    assert unknown["returned"] == 0 and any("nothing matched" in n for n in unknown["notes"])
    assert "nextCursor" not in unknown


async def test_stream_cursor_resumes_after_the_last_kept_row(
    make_server: Callable[..., RgisServer], router: FixtureRouter, tmp_path: Path
) -> None:
    server = make(make_server, router, tmp_path, max_feature_bytes=1024)
    router.add(caps_key(VECTOR_UUID), FAILED_520)
    big = {
        "type": "FeatureCollection",
        "features": [
            {
                "type": "Feature",
                "geometry": {"type": "Point", "coordinates": [-106.65, 35.08 + i / 1000]},
                "properties": {"n": str(i), "text": "w" * 450},
            }
            for i in range(4)
        ],
    }
    router.add(stream_key(VECTOR_UUID, limit="4"), Reply.json(big))
    out = await call_ok(
        server, "rgis_preview_features", {"uuid": VECTOR_UUID, "bbox": ABQ, "limit": 3}
    )
    assert 1 <= out["returned"] < 3 and out["truncated"] is True
    assert decode_cursor(out["nextCursor"], VECTOR_UUID) == out["returned"]
    assert "3 of the 3 features read fall inside the area" in out["notes"][0]


async def test_no_fallback_on_network_errors(srv: RgisServer, router: FixtureRouter) -> None:
    router.add(caps_key(VECTOR_UUID), httpx.ConnectTimeout)
    await call_err(
        srv,
        "rgis_preview_features",
        {"uuid": VECTOR_UUID, "bbox": ABQ},
        "upstream_unavailable",
    )
    assert router.calls_to("dataset.geojson") == []


async def test_no_fallback_on_not_found(srv: RgisServer, router: FixtureRouter) -> None:
    router.add(caps_key(VECTOR_UUID), Reply(404, b"no", "text/plain"))
    await call_err(srv, "rgis_preview_features", {"uuid": VECTOR_UUID, "bbox": ABQ}, "not_found")
    assert router.calls_to("dataset.geojson") == []


async def test_no_fallback_for_a_dataset_not_known_as_vector(
    srv: RgisServer, router: FixtureRouter
) -> None:
    """The legacy uuid is not in the local index: its broken WFS stays an error (E18)."""
    router.add(caps_key(LEGACY_UUID), FAILED_520)
    error = await call_err(
        srv, "rgis_preview_features", {"uuid": LEGACY_UUID, "bbox": ABQ}, "upstream_error"
    )
    assert "fallback" not in error["details"]
    assert router.calls_to("dataset.geojson") == []


async def test_both_fail_keeps_the_wfs_error(srv: RgisServer, router: FixtureRouter) -> None:
    router.add(caps_key(VECTOR_UUID), FAILED_520)
    # The recorded legacy failure (400 text/plain), served for NM911's stream.
    router.add(
        stream_key(VECTOR_UUID, limit="11"), recorded(router, stream_key(LEGACY_UUID, limit="3"))
    )
    error = await call_err(
        srv, "rgis_preview_features", {"uuid": VECTOR_UUID, "bbox": ABQ}, "upstream_error"
    )
    assert error["details"]["status"] == 520
    assert error["details"]["fallback"] == {"route": "dataset.geojson", "status": 400}
    assert "geojson" in error["details"]["formats"] and "shp" in error["details"]["formats"]
    assert "rgis_get_dataset" in error["hint"]
    assert all(c.method == "GET" for c in router.calls) and len(router.calls) == 2
    assert not any(".original." in c.path or ".derived." in c.path for c in router.calls)


async def test_recorded_legacy_stream_failure(
    make_client: Callable[..., GstoreClient], router: FixtureRouter
) -> None:
    """S8 as recorded: the legacy dataset's stream answers 400; no body is echoed."""
    with pytest.raises(RgisApiError) as info:
        await make_client().get_json(
            ep.STREAM,
            stats=UpstreamStats(max_requests=8),
            parts={"uuid": LEGACY_UUID, "fmt": "geojson"},
            params={"limit": 3},
            required=("features",),
            strict_numbers=True,
        )
    assert info.value.status == 400 and info.value.kind == "http"
    assert router.keys() == [stream_key(LEGACY_UUID, limit="3")]


async def test_fallback_can_be_turned_off(
    make_server: Callable[..., RgisServer], router: FixtureRouter, tmp_path: Path
) -> None:
    server = make(make_server, router, tmp_path, features_stream_fallback=False)
    router.add(caps_key(VECTOR_UUID), FAILED_520)
    error = await call_err(
        server, "rgis_preview_features", {"uuid": VECTOR_UUID, "bbox": ABQ}, "upstream_error"
    )
    assert "fallback" not in error["details"] and router.calls_to("dataset.geojson") == []
    await call_err(
        server,
        "rgis_preview_features",
        {"uuid": VECTOR_UUID, "cursor": encode_cursor(VECTOR_UUID, 2)},
        "invalid_argument",
    )


async def test_fallback_skipped_without_budget(
    make_server: Callable[..., RgisServer], router: FixtureRouter, tmp_path: Path
) -> None:
    server = make(make_server, router, tmp_path, upstream={"max_requests_per_call": 1})
    router.add(caps_key(VECTOR_UUID), FAILED_520)
    error = await call_err(
        server, "rgis_preview_features", {"uuid": VECTOR_UUID, "bbox": ABQ}, "upstream_error"
    )
    assert error["details"]["fallback"]["status"].startswith("skipped")
    assert router.calls_to("dataset.geojson") == []


async def test_fallback_byte_cap(
    make_server: Callable[..., RgisServer], router: FixtureRouter, tmp_path: Path
) -> None:
    server = make(make_server, router, tmp_path, features_stream_max_bytes=65_536)
    router.add(caps_key(VECTOR_UUID), FAILED_520)
    huge = {"type": "FeatureCollection", "features": [{"properties": {"x": "y" * 70_000}}]}
    router.add(stream_key(VECTOR_UUID, limit="11"), Reply.json(huge))
    error = await call_err(
        server, "rgis_preview_features", {"uuid": VECTOR_UUID, "bbox": ABQ}, "upstream_error"
    )
    assert error["details"]["fallback"]["status"] == "unreadable answer"


async def test_stream_with_nan_is_refused(srv: RgisServer, router: FixtureRouter) -> None:
    router.add(caps_key(VECTOR_UUID), FAILED_520)
    router.add(
        stream_key(VECTOR_UUID, limit="11"),
        Reply(200, b'{"features":[{"geometry":{"type":"Point","coordinates":[NaN,1]}}]}'),
    )
    error = await call_err(
        srv, "rgis_preview_features", {"uuid": VECTOR_UUID, "bbox": ABQ}, "upstream_error"
    )
    assert error["details"]["fallback"]["status"] == "unreadable answer"


async def test_cursor_errors(srv: RgisServer, router: FixtureRouter) -> None:
    await call_err(
        srv, "rgis_preview_features", {"uuid": VECTOR_UUID, "cursor": "nope!"}, "invalid_argument"
    )
    await call_err(
        srv,
        "rgis_preview_features",
        {"uuid": COUNTY_UUID, "cursor": encode_cursor(VECTOR_UUID, 2)},
        "invalid_argument",
    )
    over = base64.urlsafe_b64encode(
        json.dumps({"v": 1, "k": "pf", "u": VECTOR_UUID, "m": "st", "o": 5000}).encode()
    ).decode()
    await call_err(
        srv,
        "rgis_preview_features",
        {"uuid": VECTOR_UUID, "cursor": over.rstrip("=")},
        "invalid_argument",
    )
    assert router.calls == []


async def test_request_budget_worst_cases(
    make_server: Callable[..., RgisServer], router: FixtureRouter, tmp_path: Path
) -> None:
    """Capabilities, DescribeFeatureType, GetFeature and the count stay well under 8."""
    args = {
        "uuid": VECTOR_UUID,
        "bbox": ABQ,
        "properties": ["ADD_NUMBER", "STR_NAME"],
        "where": {"STR_NAME": "central"},
        "with_count": True,
    }
    router.add(NM911_HITS_SENT, recorded(router, NM911_HITS_RECORDED))
    # The recorded PROPERTYNAME GetFeature: upstream.wfs_propertyname on (old host, E30).
    old_host = make(make_server, router, tmp_path / "a", upstream={"wfs_propertyname": True})
    outcome = await old_host.call("rgis_preview_features", args)
    assert not outcome.is_error and outcome.payload["countStatus"] == "ok"
    assert len(router.calls) == 4 and outcome.stats.requests == 4
    # A failed GetFeature (default: no PROPERTYNAME) plus the stream, from a cold cache: 4.
    router.calls.clear()
    router.add(
        wfs_key(
            VECTOR_UUID,
            REQUEST="GetFeature",
            TYPENAME=VECTOR_TYPENAME,
            BBOX=ABQ_SENT,
            MAXFEATURES="50",
        ),
        FAILED_520,
    )
    router.add(
        stream_key(VECTOR_UUID, limit="51"), recorded(router, stream_key(VECTOR_UUID, limit="3"))
    )
    out = await call_ok(make(make_server, router, tmp_path / "b"), "rgis_preview_features", args)
    assert out["via"] == "stream" and out["countStatus"] == "skipped"
    assert len(router.calls) == 4


# ====================================================================== the advertised surface


def test_schema_description_and_endpoints() -> None:
    tool = get_tool("rgis_preview_features")
    assert len(tool.description) <= 600 and "Next: " in tool.description
    assert tool.description.rstrip().endswith(".")
    assert tool.description.split("Next: ")[-1].startswith("rgis_get_dataset")
    assert "GET gstore.edacnm.org/apps/rgis/datasets/{uuid}/dataset.geojson" in tool.endpoints
    props = output_schema("rgis_preview_features")["properties"]
    for name in ("count", "countStatus", "nextBoxes", "nextCursor", "via", "areaApplied"):
        assert name in props
    required = output_schema("rgis_preview_features").get("required", [])
    assert "typename" not in required and "bbox" not in required
    inputs = tool.input_model.model_json_schema()["properties"]
    assert "with_count" in inputs and "cursor" in inputs


# ====================================================================== remaining branches


async def test_cursor_for_a_dataset_outside_the_index(
    srv: RgisServer, router: FixtureRouter
) -> None:
    """Not in the index: the (recorded) record decides; imagery has no stream to continue."""
    await call_err(
        srv,
        "rgis_preview_features",
        {"uuid": IMAGE_UUID, "cursor": encode_cursor(IMAGE_UUID, 2)},
        "invalid_argument",
    )
    await call_err(
        srv,
        "rgis_preview_features",
        {"uuid": MISSING_UUID, "cursor": encode_cursor(MISSING_UUID, 2)},
        "not_found",
    )
    assert router.calls_to("dataset.geojson") == []


async def test_vector_wfs_with_no_feature_types_falls_back(
    srv: RgisServer, router: FixtureRouter
) -> None:
    empty = (
        b"<WFS_Capabilities xmlns='http://www.opengis.net/wfs' version='1.0.0'>"
        b"<FeatureTypeList/></WFS_Capabilities>"
    )
    router.add(caps_key(VECTOR_UUID), Reply(200, empty, "text/xml"))
    router.add(
        stream_key(VECTOR_UUID, limit="3"), recorded(router, stream_key(VECTOR_UUID, limit="3"))
    )
    out = await call_ok(srv, "rgis_preview_features", {"uuid": VECTOR_UUID, "limit": 2})
    assert out["via"] == "stream" and "no feature types" in out["notes"][0]
    assert "bbox" not in out and "fall inside" not in out["notes"][0]


async def test_unreadable_get_feature_is_not_a_fallback(
    srv: RgisServer, router: FixtureRouter
) -> None:
    get_feature = wfs_key(
        VECTOR_UUID, REQUEST="GetFeature", TYPENAME=VECTOR_TYPENAME, BBOX=ABQ_SENT, MAXFEATURES="2"
    )
    router.add(get_feature, Reply(200, b"<not-closed", "text/xml"))
    await call_err(
        srv,
        "rgis_preview_features",
        {"uuid": VECTOR_UUID, "bbox": ABQ, "limit": 2},
        "upstream_error",
    )
    assert router.calls_to("dataset.geojson") == []


async def test_count_with_an_open_breaker(srv: RgisServer, router: FixtureRouter) -> None:
    for _ in range(3):
        srv.gstore.breakers.record("wfs-hits", 0, "ReadTimeout")
    out = await call_ok(
        srv,
        "rgis_preview_features",
        {"uuid": VECTOR_UUID, "bbox": ABQ, "limit": 5, "with_count": True},
    )
    assert out["countStatus"] == "failed" and out["returned"] == 5
    assert any("upstream_unavailable" in n for n in out["notes"])
    assert len(router.calls) == 2
