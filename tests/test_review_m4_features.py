"""Regression tests for the M4 review findings on rgis_preview_features (#0, #5/#28, #6, #22).

Synthetic GetFeature bodies are injected after a warm-up call on the recorded fixtures, so
only the GetFeature request of the second call reaches the router queue.
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from rgis_mcp.access.ogc import FeatureSchema, FieldInfo
from rgis_mcp.config import Config
from rgis_mcp.registry import json_size
from rgis_mcp.server import RgisServer
from rgis_mcp.tools.features import (
    PreviewFeaturesOut,
    _auto_propertyname,
    _default_box,
)
from tests.fixture_router import VECTOR_TYPENAME, VECTOR_UUID, Call, FixtureRouter, Reply
from tests.helpers import call_ok

COUNTY_UUID = "1aa6acca-8b20-43cc-9463-1098d0b1e7f8"
ABQ = [-106.70, 35.05, -106.60, 35.12]

_HEAD = (
    "<?xml version='1.0' encoding='UTF-8'?>"
    "<wfs:FeatureCollection xmlns:ms='http://mapserver.gis.umn.edu/mapserver' "
    "xmlns:wfs='http://www.opengis.net/wfs' xmlns:gml='http://www.opengis.net/gml'>"
)
_TAIL = "</wfs:FeatureCollection>"


def _member(geometry: str, number: int) -> str:
    return (
        f"<gml:featureMember><ms:{VECTOR_TYPENAME}>"
        f"<ms:msGeometry>{geometry}</ms:msGeometry>"
        f"<ms:ADD_NUMBER>{number}</ms:ADD_NUMBER><ms:STR_NAME>TEST</ms:STR_NAME>"
        f"</ms:{VECTOR_TYPENAME}></gml:featureMember>"
    )


def _point(i: int) -> str:
    return (
        "<gml:Point srsName='EPSG:4326'><gml:coordinates>"
        f"{-106.65 + i * 1e-4:.6f},35.08</gml:coordinates></gml:Point>"
    )


def _collection(members: list[str]) -> Reply:
    return Reply(200, (_HEAD + "".join(members) + _TAIL).encode("utf-8"), "text/xml")


async def _warm(srv: RgisServer) -> None:
    """Cache the dataset record and WFS capabilities from the recorded fixtures."""
    await call_ok(srv, "rgis_preview_features", {"uuid": VECTOR_UUID, "bbox": ABQ, "limit": 5})


def _capture(reply: Reply, seen: list[str]) -> Callable[[Call], Reply]:
    def answer(call: Call) -> Reply:
        seen.append(call.url)
        return reply

    return answer


# ---------------------------------------------------------------- #0: never rely on the trim


async def test_single_oversized_feature_keeps_its_bbox(
    srv: RgisServer, router: FixtureRouter
) -> None:
    """One ~75 KB LineString (under gml's 5000 vertices) is over the 45 KB feature cap."""
    await _warm(srv)
    coords = " ".join(f"{-106.69 + i * 2.5e-5:.6f},{35.06 + i * 1.5e-5:.6f}" for i in range(3000))
    line = f"<gml:LineString srsName='EPSG:4326'><gml:coordinates>{coords}</gml:coordinates></gml:LineString>"
    seen: list[str] = []
    router.inject(_capture(_collection([_member(line, 1)]), seen))
    out = await call_ok(
        srv, "rgis_preview_features", {"uuid": VECTOR_UUID, "bbox": ABQ, "limit": 1}
    )
    assert seen and "GetFeature" in seen[0]
    assert out["returned"] == len(out["features"]) == 1
    [feature] = out["features"]
    assert feature.get("geometry") is None
    west, south, east, north = feature["bbox"]
    assert west == -106.69 and south == 35.06 and east > west and north > south
    assert any("replaced by its bbox" in w for w in out["warnings"])
    assert not any("Result trimmed" in s for s in out["nextSteps"])
    assert json_size(out) <= 50_000


async def test_assembled_payload_is_measured_not_assumed(
    make_server: Callable[..., RgisServer], router: FixtureRouter, tmp_path: Path
) -> None:
    """fields, notes and warnings count against max_result_bytes, so `returned` stays exact."""
    cfg = Config.model_validate(
        {
            "cache": {"disk_dir": str(tmp_path / "c")},
            "limits": {"max_result_bytes": 4000},
            "catalog": {"index_refresh": False},
            "upstream": {"wfs_propertyname": True},  # the recorded fixture (old host, E30)
        }
    )
    server = make_server(config=cfg, handler=router.handle)
    args = {
        "uuid": VECTOR_UUID,
        "bbox": ABQ,
        "properties": ["add_number", "str_name"],
        "where": {"str_name": "central"},
        "limit": 10,
    }
    await call_ok(server, "rgis_preview_features", args)  # caches capabilities and schema
    long_name = "X" * 300
    members = [
        _member(_point(i), i).replace("<ms:STR_NAME>TEST<", f"<ms:STR_NAME>{long_name}<")
        for i in range(10)
    ]
    router.inject(_collection(members))
    out = await call_ok(
        server,
        "rgis_preview_features",
        {"uuid": VECTOR_UUID, "bbox": ABQ, "properties": ["add_number", "str_name"], "limit": 9},
    )
    assert len(out["fields"]) == 18  # ~600 B of schema, the old fixed overhead on its own
    assert out["returned"] == len(out["features"]) >= 1
    assert out["truncated"] is True
    assert not any("Result trimmed" in s for s in out["nextSteps"])
    assert json_size(out) <= 4000


# ---------------------------------------------------------------- #5 / #28: honest truncated


async def test_full_page_says_more_may_exist(srv: RgisServer, router: FixtureRouter) -> None:
    await _warm(srv)
    router.inject(_collection([_member(_point(i), i) for i in range(3)]))
    full = await call_ok(
        srv, "rgis_preview_features", {"uuid": VECTOR_UUID, "bbox": ABQ, "limit": 3}
    )
    assert full["returned"] == 3 and full["truncated"] is True
    assert any("page is full" in n and "may exist" in n for n in full["notes"])
    assert full["nextSteps"][0].startswith("More features may exist")

    router.inject(_collection([_member(_point(i), i) for i in range(2)]))
    short = await call_ok(
        srv, "rgis_preview_features", {"uuid": VECTOR_UUID, "bbox": ABQ, "limit": 4}
    )
    assert short["returned"] == 2 and short["truncated"] is False
    assert not any("page is full" in n for n in short["notes"])
    assert not short["nextSteps"][0].startswith("More features")

    description = PreviewFeaturesOut.model_json_schema(by_alias=True)["properties"]["truncated"][
        "description"
    ]
    assert "may exist" in description


# ---------------------------------------------------------------- #6: attributes only, no geometry


async def test_attributes_only_requests_no_geometry(
    srv_propertyname: RgisServer, router: FixtureRouter
) -> None:
    srv = srv_propertyname  # PROPERTYNAME on: the old host's behaviour (E30)
    # Warm-up on recorded fixtures caches the record, capabilities and DescribeFeatureType.
    await call_ok(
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
    body = (
        _HEAD + "<gml:featureMember><ms:tl_2020_35_county20>"
        "<ms:GEOID20>35001</ms:GEOID20><ms:NAME20>Bernalillo</ms:NAME20>"
        "</ms:tl_2020_35_county20></gml:featureMember>" + _TAIL
    ).encode("utf-8")
    seen: list[str] = []
    before = len(router.calls)
    router.inject(_capture(Reply(200, body, "text/xml"), seen))
    out = await call_ok(
        srv,
        "rgis_preview_features",
        {"uuid": COUNTY_UUID, "bbox": ABQ, "limit": 4, "include_geometry": False},
    )
    assert len(router.calls) - before == 1  # only the GetFeature; the schema was cached
    query = parse_qs(urlsplit(seen[0]).query)
    [propertyname] = query["PROPERTYNAME"]
    names = propertyname.split(",")
    assert "NAME20" in names and "GEOID20" in names and len(names) == 18
    assert "msGeometry" not in names
    assert "FILTER" not in query and "FEATUREID" not in query
    [county] = out["features"]
    assert county["properties"]["NAME20"] == "Bernalillo" and county.get("geometry") is None
    assert out["fields"] and len(out["fields"]) == 18


def test_auto_propertyname_skips_unsafe_names() -> None:
    plain = FeatureSchema("t", "msGeometry", "Geometry", (FieldInfo("A", "string"),))
    assert _auto_propertyname(plain) == "A"
    odd = FeatureSchema("t", "msGeometry", "Geometry", (FieldInfo("A B", "string"),))
    assert _auto_propertyname(odd) is None
    empty = FeatureSchema("t", "msGeometry", "Geometry", ())
    assert _auto_propertyname(empty) is None


# ---------------------------------------------------------------- #22: no inward clamp


def test_default_box_is_not_clamped_to_the_rounded_extent() -> None:
    true_extent = (-105.692364, 35.31412, -105.681721, 35.32891)
    rounded = (-105.692, 35.3141, -105.682, 35.3289)  # MapServer's %g capabilities extent
    box = _default_box(rounded)
    assert box is not None
    assert box[0] < true_extent[0] and box[1] < true_extent[1]
    assert box[2] > true_extent[2] and box[3] > true_extent[3]

    point = _default_box((-106.5, 35.1, -106.5, 35.1))
    assert point is not None
    assert point[2] - point[0] > 0.04 and point[3] - point[1] > 0.04
