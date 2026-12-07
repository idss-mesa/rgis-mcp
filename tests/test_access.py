"""M4 access tools on recorded fixtures: rgis_get_dataset, rgis_render_map, rgis_preview_features.

The last test is the M4 exit check: an end-to-end agent flow (place -> search -> dataset ->
map -> features) answered entirely from fixtures and the bundled index.
"""

from __future__ import annotations

import base64
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from rgis_mcp.config import Config
from rgis_mcp.places.tm import forward
from rgis_mcp.server import RgisServer
from tests.fixture_router import (
    IMAGE_LAYER,
    IMAGE_UUID,
    MISSING_UUID,
    VECTOR_TYPENAME,
    VECTOR_UUID,
    FixtureRouter,
    Reply,
)
from tests.helpers import call_err, call_ok
from tests.helpers.asgi import AppHarness, rpc

COUNTY_UUID = "1aa6acca-8b20-43cc-9463-1098d0b1e7f8"
ROADS_UUID = "2e56a573-84f2-470a-bcc0-d52084fb95ba"
DOQQ_INDEX_UUID = "5609a747-5ef2-42ca-a979-338e30f9fd4a"
FILE_UUID = "29ab1953-4d19-4885-8db6-e99b90c56eda"
ABQ = [-106.70, 35.05, -106.60, 35.12]
DL = f"gstore.edacnm.org/apps/rgis/datasets/{VECTOR_UUID}/{VECTOR_TYPENAME}"
PNG = b"\x89PNG\r\n\x1a\n"


# ====================================================================== rgis_get_dataset


async def test_dataset_with_metadata_citation_and_licence(
    srv: RgisServer, router: FixtureRouter
) -> None:
    out = await call_ok(srv, "rgis_get_dataset", {"uuid": VECTOR_UUID})
    assert out["name"] == VECTOR_TYPENAME and out["type"] == "vector"
    assert out["added"] == "2026-12-01" and out["recordSource"] == "services"
    assert [s["type"] for s in out["services"]] == ["wms", "wfs"]
    assert not any(s["derived"] for s in out["services"])
    assert all(
        s["capabilitiesUrl"].startswith("https://gstore.edacnm.org/apps/rgis/")
        for s in out["services"]
    )
    formats = {d["format"]: d for d in out["downloads"]}
    assert formats["zip"]["kind"] == "original" and formats["zip"]["sizeStatus"] == "not_checked"
    assert formats["zip"]["url"].endswith(f"{VECTOR_TYPENAME}.original.zip")
    meta = out["metadata"]
    assert meta["standard"] == "FGDC-STD-001-1998" and meta["title"]
    assert meta["originators"] and meta["abstract"]
    licence = out["licence"]
    assert licence["status"] == "unverified" and licence["disclaimer"]
    assert licence["originators"] == meta["originators"]
    assert "RGIS" in out["citation"] and VECTOR_UUID in out["citation"]
    assert out["metadataStandards"][0] == "FGDC-STD-001-1998"
    assert len(router.calls) == 2  # services.json + FGDC
    assert any("rgis_render_map" in s for s in out["nextSteps"])


async def test_dataset_fields_and_sizes(srv: RgisServer, router: FixtureRouter) -> None:
    router.add(f"HEAD {DL}.derived.shp", Reply(200, b"", None, {"content-length": "1234"}))
    router.add(f"HEAD {DL}.derived.geojson", Reply(504, b"", None))
    router.add(f"HEAD {DL}.derived.gml", Reply(200, b"", None, {"content-length": "x"}))
    out = await call_ok(
        srv, "rgis_get_dataset", {"uuid": VECTOR_UUID, "include": ["fields", "sizes"]}
    )
    assert out.get("metadata") is None and len(out["fields"]) == 18
    assert out["fields"][1]["name"] == "ADD_NUMBER" and out["fields"][1]["type"] == "int"
    sizes = {d["format"]: (d["sizeStatus"], d.get("sizeBytes")) for d in out["downloads"]}
    assert sizes["zip"] == ("ok", 35_007_795)
    assert sizes["shp"] == ("ok", 1234)
    assert sizes["geojson"][0] == "unknown" and sizes["gml"][0] == "unknown"
    assert sum(1 for c in router.calls if c.method == "HEAD") == 4
    assert any("4 of 8 downloads" in n for n in out["notes"])
    assert not any(c.method == "GET" and "/metadata/" in c.path for c in router.calls)


async def test_dataset_with_no_listed_services(srv: RgisServer, router: FixtureRouter) -> None:
    out = await call_ok(srv, "rgis_get_dataset", {"uuid": COUNTY_UUID, "include": []})
    assert [s["type"] for s in out["services"]] == ["wms", "wfs"]
    assert all(s["derived"] for s in out["services"])
    assert any("inferred from the data type" in n for n in out["notes"])
    assert out["licence"]["status"] == "unverified" and "metadata" not in out
    assert len(router.calls) == 1


async def test_file_dataset(srv: RgisServer) -> None:
    out = await call_ok(srv, "rgis_get_dataset", {"uuid": FILE_UUID, "include": ["fields"]})
    assert out["type"] == "file" and out["services"] == [] and out["downloads"]
    assert any("Only vector layers" in n for n in out["notes"])


async def test_dataset_errors(srv: RgisServer) -> None:
    await call_err(srv, "rgis_get_dataset", {"uuid": "not-a-uuid"}, "invalid_argument")
    error = await call_err(srv, "rgis_get_dataset", {"uuid": MISSING_UUID}, "not_found")
    assert error["details"]["identifier"] == MISSING_UUID


async def test_dataset_falls_back_to_search(srv: RgisServer, router: FixtureRouter) -> None:
    router.add(
        f"GET gstore.edacnm.org/apps/rgis/datasets/{VECTOR_UUID}/services.json",
        Reply(520, b"busy", "text/plain"),
    )
    out = await call_ok(srv, "rgis_get_dataset", {"uuid": VECTOR_UUID, "include": []})
    assert out["recordSource"] == "search" and out["name"] == VECTOR_TYPENAME
    assert any("GSToRE search" in n for n in out["notes"])


async def test_dataset_falls_back_to_the_index(srv: RgisServer, router: FixtureRouter) -> None:
    services = f"GET gstore.edacnm.org/apps/rgis/datasets/{VECTOR_UUID}/services.json"
    search = (
        f"GET gstore.edacnm.org/apps/rgis/search/datasets.json?limit=1&uuid={VECTOR_UUID}&version=3"
    )
    router.add(services, Reply(520, b"busy", "text/plain"))
    router.add(search, Reply(520, b"busy", "text/plain"))
    out = await call_ok(srv, "rgis_get_dataset", {"uuid": VECTOR_UUID, "include": []})
    assert out["recordSource"] == "index" and out["name"] == VECTOR_TYPENAME
    assert out["downloads"] == [] and out["licence"]["status"] == "unverified"
    assert [s["type"] for s in out["services"]] == ["wms", "wfs"]


async def test_dataset_unavailable_everywhere(srv: RgisServer, router: FixtureRouter) -> None:
    uuid = "00000000-0000-4000-8000-000000000001"
    router.add(
        f"GET gstore.edacnm.org/apps/rgis/datasets/{uuid}/services.json",
        Reply(520, b"busy", "text/plain"),
    )
    router.add(
        f"GET gstore.edacnm.org/apps/rgis/search/datasets.json?limit=1&uuid={uuid}&version=3",
        Reply.json({"results": [], "total": 0}),
    )
    error = await call_err(srv, "rgis_get_dataset", {"uuid": uuid}, "upstream_unavailable")
    assert error["details"]["uuid"] == uuid


async def test_imagery_dataset_with_sizes(srv: RgisServer, router: FixtureRouter) -> None:
    out = await call_ok(
        srv, "rgis_get_dataset", {"uuid": IMAGE_UUID, "include": ["sizes", "fields"]}
    )
    assert out["type"] == "imagery" and {"wms", "wcs"} <= {s["type"] for s in out["services"]}
    original = next(d for d in out["downloads"] if d["kind"] == "original")
    assert original["sizeBytes"] == 23_714_807_719 and original["sizeStatus"] == "ok"
    assert "fields" not in out or out["fields"] in (None, [])
    assert not any(c.method == "GET" and "/attributes.json" in c.path for c in router.calls)


async def test_dataset_metadata_failure_is_a_note(srv: RgisServer, router: FixtureRouter) -> None:
    router.add(
        f"GET gstore.edacnm.org/apps/rgis/datasets/{VECTOR_UUID}/metadata/FGDC-STD-001-1998.xml",
        Reply(200, b"<html><body>oops</body></html>", "text/html"),
    )
    router.add(
        f"GET gstore.edacnm.org/apps/rgis/datasets/{VECTOR_UUID}/metadata/ISO-19115:2003.xml",
        Reply(404, b"", None),
    )
    out = await call_ok(srv, "rgis_get_dataset", {"uuid": VECTOR_UUID})
    assert "metadata" not in out and any("could not be read" in n for n in out["notes"])
    assert out["licence"]["status"] == "unverified"


# ====================================================================== rgis_render_map


async def test_render_map_returns_a_png(srv: RgisServer, router: FixtureRouter) -> None:
    outcome = await srv.call("rgis_render_map", {"uuid": VECTOR_UUID, "bbox": ABQ, "width": 128})
    assert not outcome.is_error, outcome.payload
    out = outcome.payload
    assert out["layer"] == VECTOR_TYPENAME and (out["width"], out["height"]) == (128, 109)
    [image] = outcome.attachments
    assert image.mime_type == "image/png" and image.data.startswith(PNG)
    assert out["imageBytes"] == len(image.data) and out.get("identify") is None
    assert len(router.calls) == 2  # GetCapabilities + GetMap
    assert all("GetMap" not in c.url or "TRANSPARENT" not in c.url for c in router.calls)


async def test_render_map_identifies_features(srv: RgisServer) -> None:
    out = await call_ok(
        srv,
        "rgis_render_map",
        {"uuid": VECTOR_UUID, "bbox": ABQ, "width": 128, "point": [-106.67623, 35.095554]},
    )
    [hit] = out["identify"][:1]
    assert hit["layer"] == VECTOR_TYPENAME and hit["properties"]["COMNAME"] == "ALBUQUERQUE"


async def test_identify_edge_cases(srv: RgisServer, router: FixtureRouter) -> None:
    # A point outside the map: no GetFeatureInfo request, an empty list and a note.
    out = await call_ok(
        srv,
        "rgis_render_map",
        {"uuid": VECTOR_UUID, "bbox": ABQ, "width": 128, "point": [-105.0, 35.0]},
    )
    assert out["identify"] == [] and any("outside the map" in n for n in out["notes"])
    assert not any("GetFeatureInfo" in c.url for c in router.calls)
    # Imagery is not queryable: the map (1 km around the point) comes back without identify.
    await call_ok(srv, "rgis_render_map", {"uuid": IMAGE_UUID, "width": 128})  # caps cached
    router.inject(Reply(200, PNG + b"rest", "image/png"))
    out = await call_ok(
        srv, "rgis_render_map", {"uuid": IMAGE_UUID, "width": 128, "point": [-108.0, 34.0]}
    )
    assert out.get("identify") is None and any("not queryable" in n for n in out["notes"])


def test_plain_text_feature_info() -> None:
    from rgis_mcp.tools.maps import _parse_info_gml, _parse_info_text

    text = (
        "GetFeatureInfo results:\n\nLayer 'roads'\n  Feature 12: \n    NAME = 'Central'\n"
        "    NOTE = 'see /geodata/x/y.shp at 10.1.2.3:9300'\n    EMPTY = ''\n"
        "  Feature 13: \n    NAME = 'Gold'\n"
    )
    first, second = _parse_info_text(text)
    assert first.layer == "roads" and first.properties["NAME"] == "Central"
    assert first.properties["EMPTY"] is None
    assert "/geodata/" not in str(first.properties["NOTE"]) and "10.1" not in str(
        first.properties["NOTE"]
    )
    assert second.properties == {"NAME": "Gold"}
    many = "Layer 'a'\n" + "".join(f"Feature {i}:\n  N = '{i}'\n" for i in range(9))
    assert len(_parse_info_text(many)) == 5
    assert _parse_info_gml("<not xml") == []
    assert _parse_info_gml('<!DOCTYPE x [<!ENTITY e "boom">]><x>&e;</x>') == []


async def test_render_map_transparent_and_failed_identify(
    srv: RgisServer, router: FixtureRouter
) -> None:
    await call_ok(srv, "rgis_render_map", {"uuid": VECTOR_UUID, "bbox": ABQ, "width": 128})
    router.inject(Reply(200, PNG + b"rest", "image/png"))
    router.inject(Reply(520, b"<html>boom</html>", "text/html"))
    out = await call_ok(
        srv,
        "rgis_render_map",
        {
            "uuid": VECTOR_UUID,
            "bbox": ABQ,
            "width": 100,
            "height": 80,
            "transparent": True,
            "point": [-106.65, 35.08],
        },
    )
    assert (out["width"], out["height"]) == (100, 80) and out.get("identify") is None
    assert any("Identify failed" in n for n in out["notes"])
    getmap = next(c for c in router.calls if "GetMap" in c.url and "WIDTH=100" in c.url)
    assert "TRANSPARENT=TRUE" in getmap.url


async def test_render_imagery_at_its_own_extent(srv: RgisServer) -> None:
    out = await call_ok(srv, "rgis_render_map", {"uuid": IMAGE_UUID, "width": 128})
    assert out["layer"] == IMAGE_LAYER and out["height"] == 165
    assert out["bbox"] == [-109.097, 33.1289, -107.637, 34.6864]


async def test_render_map_errors(
    srv: RgisServer,
    router: FixtureRouter,
    make_server: Callable[..., RgisServer],
    tmp_path: Path,
) -> None:
    await call_err(srv, "rgis_render_map", {"uuid": FILE_UUID}, "invalid_argument")
    # The schema maximum (2048) is rejected by argument validation.
    error = await call_err(
        srv, "rgis_render_map", {"uuid": VECTOR_UUID, "width": 4096}, "invalid_argument"
    )
    assert error["details"]["errors"][0]["loc"] == ["width"]
    # Under the schema maximum but over the default limits.max_map_pixels (1024).
    error = await call_err(
        srv,
        "rgis_render_map",
        {"uuid": VECTOR_UUID, "bbox": ABQ, "width": 1500},
        "invalid_argument",
    )
    assert error["details"]["max"] == 1024 and "1024" in error["message"]
    # A deployment that lowers the cap is held to it, for height as well as width.
    capped = make_server(
        config=Config.model_validate(
            {
                "cache": {"disk_dir": str(tmp_path / "capped")},
                "upstream": {"requests_per_second": 5, "burst": 10},
                "catalog": {"index_refresh": False},
                "limits": {"max_map_pixels": 256},
            }
        ),
        handler=router.handle,
    )
    for size in ({"width": 300}, {"width": 128, "height": 300}):
        error = await call_err(
            capped,
            "rgis_render_map",
            {"uuid": VECTOR_UUID, "bbox": ABQ, **size},
            "invalid_argument",
        )
        assert error["details"]["max"] == 256
    await call_err(
        srv,
        "rgis_render_map",
        {"uuid": VECTOR_UUID, "bbox": ABQ, "bbox_crs": 26713},
        "invalid_argument",
    )
    await call_err(
        srv,
        "rgis_render_map",
        {"uuid": VECTOR_UUID, "bbox": ABQ, "layer": "nope"},
        "invalid_argument",
    )
    assert all("GetMap" not in c.url for c in router.calls)


async def test_render_map_rejects_a_non_png(srv: RgisServer, router: FixtureRouter) -> None:
    await call_ok(srv, "rgis_render_map", {"uuid": IMAGE_UUID, "width": 128})  # caps cached
    router.inject(Reply(200, b"GIF89a....", "image/gif"))
    error = await call_err(
        srv, "rgis_render_map", {"uuid": IMAGE_UUID, "width": 96}, "upstream_error"
    )
    assert "PNG" in error["message"]


async def test_image_content_over_mcp(
    make_server: Callable[..., RgisServer], router: FixtureRouter, tmp_path: Path
) -> None:
    cfg = Config.model_validate(
        {
            "cache": {"disk_dir": str(tmp_path / "c")},
            "upstream": {"requests_per_second": 5, "burst": 10},
            "catalog": {"index_refresh": False},
        }
    )
    server = make_server(transport="http", config=cfg, handler=router.handle)
    async with AppHarness(server) as client:
        _, message = await rpc(
            client,
            "tools/call",
            {
                "name": "rgis_render_map",
                "arguments": {"uuid": VECTOR_UUID, "bbox": ABQ, "width": 128},
            },
        )
    result = message["result"]
    text, image = result["content"]
    assert text["type"] == "text" and image["type"] == "image"
    assert image["mimeType"] == "image/png"
    assert base64.b64decode(image["data"]).startswith(PNG)
    assert "data" not in result["structuredContent"]


# ====================================================================== rgis_preview_features


async def test_preview_points(srv: RgisServer, router: FixtureRouter) -> None:
    out = await call_ok(
        srv, "rgis_preview_features", {"uuid": VECTOR_UUID, "bbox": ABQ, "limit": 5}
    )
    assert out["type"] == "FeatureCollection" and out["typename"] == VECTOR_TYPENAME
    assert out["returned"] == 5 and out["truncated"] is True and out["partial"] is False
    first = out["features"][0]
    assert first["geometry"]["type"] == "Point" and len(first["geometry"]["coordinates"]) == 2
    assert "STR_NAME" in first["properties"]
    assert len(router.calls) == 2  # GetCapabilities + GetFeature
    assert "FILTER" not in router.calls[-1].url and "FEATUREID" not in router.calls[-1].url


async def test_preview_properties_and_where(
    srv_propertyname: RgisServer, router: FixtureRouter
) -> None:
    srv = srv_propertyname  # the recorded PROPERTYNAME fixture (old host, E30)
    out = await call_ok(
        srv,
        "rgis_preview_features",
        {
            "uuid": VECTOR_UUID,
            "bbox": ABQ,
            "properties": ["add_number", "str_name"],
            "where": {"str_name": "central"},
            "limit": 10,
        },
    )
    assert out["partial"] is True and out["features"]
    for feature in out["features"]:
        assert set(feature["properties"]) == {"ADD_NUMBER", "STR_NAME"}
        assert feature["properties"]["STR_NAME"] == "CENTRAL"
    assert out["geometryType"] == "Geometry" and len(out["fields"]) == 18
    assert "PROPERTYNAME=ADD_NUMBER%2CSTR_NAME%2CmsGeometry" in router.calls[-1].url
    assert any("where was applied" in n for n in out["notes"])


async def test_preview_attributes_only(srv_propertyname: RgisServer, router: FixtureRouter) -> None:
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
    [county] = out["features"]
    assert county["properties"] == {"GEOID20": "35001", "NAME20": "Bernalillo"}
    assert county.get("geometry") is None and out["truncated"] is False


async def test_preview_lines_and_polygons(srv: RgisServer) -> None:
    roads = await call_ok(
        srv,
        "rgis_preview_features",
        {"uuid": ROADS_UUID, "bbox": [-106.652, 35.084, -106.648, 35.087], "limit": 3},
    )
    assert {f["geometry"]["type"] for f in roads["features"]} == {"LineString"}
    grid = await call_ok(srv, "rgis_preview_features", {"uuid": DOQQ_INDEX_UUID})
    assert grid["typename"] == "g_2003usgsdoqqindex"  # D7: never the raw name
    assert grid["features"] and grid["features"][0]["geometry"]["type"] == "Polygon"
    ring = grid["features"][0]["geometry"]["coordinates"][0]
    assert ring[0] == ring[-1]
    assert any("No area given" in n for n in grid["notes"])


async def test_preview_errors(srv: RgisServer, router: FixtureRouter) -> None:
    await call_err(srv, "rgis_preview_features", {"uuid": FILE_UUID}, "invalid_argument")
    error = await call_err(
        srv,
        "rgis_preview_features",
        {"uuid": VECTOR_UUID, "bbox": [-107.5, 34.0, -106.0, 35.5]},
        "invalid_argument",
    )
    assert error["details"]["spanDegrees"] == 1.5
    error = await call_err(
        srv,
        "rgis_preview_features",
        {"uuid": VECTOR_UUID, "bbox": ABQ, "properties": ["STR_NAM"]},
        "invalid_argument",
    )
    assert error["details"]["didYouMean"][0] == "STR_NAME"
    assert not any("GetFeature" in c.url for c in router.calls)
    await call_err(
        srv, "rgis_preview_features", {"uuid": VECTOR_UUID, "limit": 51}, "invalid_argument"
    )


async def test_preview_state_plane_bbox(srv: RgisServer, router: FixtureRouter) -> None:
    """A Central-zone (EPSG:32113) box is converted to lon/lat before the request."""
    west, south = forward(32113, -106.69, 35.06)
    east, north = forward(32113, -106.61, 35.11)
    seen: list[str] = []

    def answer(call: Any) -> Reply:
        seen.append(call.url)
        return Reply(
            200,
            b"<wfs:FeatureCollection xmlns:wfs='http://www.opengis.net/wfs'/>",
            "text/xml",
        )

    await call_ok(srv, "rgis_preview_features", {"uuid": VECTOR_UUID, "bbox": ABQ, "limit": 5})
    router.inject(answer)
    out = await call_ok(
        srv,
        "rgis_preview_features",
        {"uuid": VECTOR_UUID, "bbox": [west, south, east, north], "bbox_crs": 32113},
    )
    w, _s, _e, n = out["bbox"]
    # The converted box encloses the projected one, so it is a hair larger.
    assert w == pytest.approx(-106.69, abs=1e-3) and n == pytest.approx(35.11, abs=1e-3)
    assert w <= -106.69 and n >= 35.11
    assert any("EPSG:32113" in note for note in out["notes"])
    assert seen and "BBOX=-106.69" in seen[0]
    assert out["returned"] == 0


async def test_preview_fits_the_byte_cap(
    make_server: Callable[..., RgisServer], router: FixtureRouter, tmp_path: Path
) -> None:
    cfg = Config.model_validate(
        {
            "cache": {"disk_dir": str(tmp_path / "c")},
            "limits": {"max_feature_bytes": 1500},
            "catalog": {"index_refresh": False},
        }
    )
    server = make_server(config=cfg, handler=router.handle)
    out = await call_ok(
        server, "rgis_preview_features", {"uuid": VECTOR_UUID, "bbox": ABQ, "limit": 5}
    )
    assert 1 <= out["returned"] < 5 and out["truncated"] is True


# ====================================================================== the M4 exit check


async def test_end_to_end_agent_flow(srv: RgisServer, router: FixtureRouter) -> None:
    """Place -> search -> dataset -> map -> features, on fixtures and the bundled index."""
    place = await call_ok(srv, "rgis_resolve_place", {"name": "Bernalillo County"})
    assert place["candidates"][0]["kind"] == "county"
    found = await call_ok(
        srv, "rgis_search_datasets", {"query": "NM911_Address", "latest_only": True}
    )
    uuid = found["results"][0]["uuid"]
    assert uuid == VECTOR_UUID
    dataset = await call_ok(srv, "rgis_get_dataset", {"uuid": uuid})
    assert dataset["licence"]["status"] == "unverified" and dataset["citation"]
    outcome = await srv.call("rgis_render_map", {"uuid": uuid, "bbox": ABQ, "width": 128})
    assert not outcome.is_error and outcome.attachments
    features = await call_ok(srv, "rgis_preview_features", {"uuid": uuid, "bbox": ABQ, "limit": 5})
    assert features["returned"] == 5
    assert router.unexpected == []
    assert all(c.method in ("GET", "HEAD") for c in router.calls)
