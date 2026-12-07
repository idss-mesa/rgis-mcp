"""Regression tests for the M4 review findings on rgis_get_dataset and access/services.py.

Findings #1 (index fallback loses derived services), #2 (tribal note on 'national'),
#7 and #13 (download format and name not sanitized), #14 (unfiltered metadata-standard
and index service keys) and #25 (the description overstated the licence block). Upstream
bodies here are synthetic, served with ``router.add`` (no network).
"""

from __future__ import annotations

import dataclasses
import json
from types import SimpleNamespace
from typing import Any

from rgis_mcp.access.services import LoadedRecord, known_services, services_or_derived
from rgis_mcp.catalog.records import from_hit
from rgis_mcp.registry import get_tool
from rgis_mcp.sanitize import LEAK_MARKERS
from rgis_mcp.server import RgisServer
from rgis_mcp.tools.dataset import TRIBAL_NOTE, _tribal
from tests.fixture_router import VECTOR_UUID, FixtureRouter, Reply
from tests.helpers import call_ok

#: A vector record in the bundled index whose services[] is empty (E12).
NO_SERVICES_UUID = "10dacb39-4410-4b51-876a-c5753f2d9766"
SYNTH_UUID = "00000000-0000-4000-8000-0000000000aa"
BASE = "gstore.edacnm.org/apps/rgis"


def _hit(uuid: str = SYNTH_UUID, **over: Any) -> dict[str, Any]:
    hit: dict[str, Any] = {
        "uuid": uuid,
        "name": "synthetic_layer",
        "taxonomy": "vector",
        "description": "Synthetic layer",
        "lastupdate": "20260101",
        "services": [],
        "downloads": [
            {"zip": f"https://{BASE}/datasets/{uuid}/synthetic_layer.original.zip"},
        ],
        "metadata": [],
        "categories": [{"theme": "Boundaries", "subtheme": "General", "groupname": "NM"}],
        "spatial": {"epsg": 4326, "bbox": [-109.05, 31.33, -103.0, 37.0]},
    }
    hit.update(over)
    return hit


def _serve(router: FixtureRouter, hit: dict[str, Any]) -> None:
    router.add(f"GET {BASE}/datasets/{hit['uuid']}/services.json", Reply.json(hit))


def _no_leaks(payload: dict[str, Any]) -> None:
    text = json.dumps(payload)
    for marker in LEAK_MARKERS:
        assert marker not in text, marker
    assert "10.1.2.3" not in text and "10.0.0.5" not in text
    assert "<b>" not in text


def _fail_record(router: FixtureRouter, uuid: str) -> None:
    router.add(f"GET {BASE}/datasets/{uuid}/services.json", Reply(520, b"busy", "text/plain"))
    router.add(
        f"GET {BASE}/search/datasets.json?limit=1&uuid={uuid}&version=3",
        Reply(520, b"busy", "text/plain"),
    )


# ---------------------------------------------------------------- #1 index fallback services


async def test_index_fallback_derives_services_for_a_record_without_them(
    srv: RgisServer, router: FixtureRouter
) -> None:
    assert srv.index.current().by_uuid[NO_SERVICES_UUID].services == ()
    _fail_record(router, NO_SERVICES_UUID)
    out = await call_ok(srv, "rgis_get_dataset", {"uuid": NO_SERVICES_UUID, "include": []})
    assert out["recordSource"] == "index" and out["type"] == "vector"
    assert [s["type"] for s in out["services"]] == ["wms", "wfs"]
    assert all(s["derived"] for s in out["services"])
    assert any("inferred from the data type" in n for n in out["notes"])
    assert any("rgis_render_map" in s for s in out["nextSteps"])


# ---------------------------------------------------------------- #2 tribal note


def _loaded(title: str, name: str = "layer", categories: Any = ()) -> LoadedRecord:
    rec = from_hit(_hit(description=title, name=name, categories=list(categories)))
    assert rec is not None
    return LoadedRecord({}, rec, "services")


def _meta(originators: list[str], keywords: list[str] | None = None) -> Any:
    return SimpleNamespace(
        originators=originators, theme_keywords=keywords or [], place_keywords=[]
    )


def test_tribal_note_ignores_national_and_similar_words() -> None:
    for title in (
        "National Land Cover Data for New Mexico",
        "National Park Service Boundaries",
        "Blood Donation Centers",
        "Data Acquisition Coordination Committee",
        "International Boundary",
        "Wilderness Designation Areas",
        "TIGER/Line 2010 nation ZIP Code Tabulation Areas",
    ):
        assert not _tribal(_loaded(title), None), title
    usgs = _meta(["U.S. Geological Survey, National Geospatial Program"], ["Contamination"])
    assert not _tribal(_loaded("Elevation"), usgs)


def test_tribal_note_still_fires_for_tribal_datasets() -> None:
    for title, name in (
        ("Navajo Nation Chapters", "chapters"),
        ("Pueblo boundaries", "x"),
        ("Tribal Lands", "x"),
        ("Indian Reservations", "x"),
        ("Jicarilla Apache lands", "x"),
        ("American Indian areas 2020", "tl_2020_35_aiannh20"),
        ("Hopi Nation", "x"),
    ):
        assert _tribal(_loaded(title, name), None), title
    assert _tribal(_loaded("Areas"), _meta(["Navajo Nation Division of Natural Resources"]))


async def test_national_dataset_gets_no_tribal_note(srv: RgisServer, router: FixtureRouter) -> None:
    _serve(router, _hit(description="National Land Cover Data for New Mexico"))
    out = await call_ok(srv, "rgis_get_dataset", {"uuid": SYNTH_UUID, "include": []})
    assert TRIBAL_NOTE not in out["notes"]


# ---------------------------------------------------------------- #7 / #13 downloads


async def test_download_format_key_is_sanitized(srv: RgisServer, router: FixtureRouter) -> None:
    url = f"https://{BASE}/datasets/{SYNTH_UUID}/synthetic_layer"
    hit = _hit(
        downloads=[
            {"<b>:9300</b>": f"{url}.original.zip", "/geodata/abc": f"{url}.derived.shp"},
            {
                "SearchPhaseExecutionException": f"{url}.derived.kml",
                "GeoJSON": f"{url}.derived.geojson",
            },
        ]
    )
    _serve(router, hit)
    out = await call_ok(srv, "rgis_get_dataset", {"uuid": SYNTH_UUID, "include": []})
    _no_leaks(out)
    formats = [d["format"] for d in out["downloads"]]
    assert formats == ["zip", "shp", "kml", "geojson"]


async def test_download_with_an_address_as_name_is_left_out(
    srv: RgisServer, router: FixtureRouter
) -> None:
    base = f"https://{BASE}/datasets/{SYNTH_UUID}"
    hit = _hit(
        downloads=[
            {
                "zip": f"{base}/10.1.2.3:9300.original.zip",
                "shp": f"{base}/es-node:9300.derived.shp",
                "kml": f"{base}/synthetic_layer.derived.kml",
            }
        ]
    )
    _serve(router, hit)
    out = await call_ok(srv, "rgis_get_dataset", {"uuid": SYNTH_UUID, "include": []})
    _no_leaks(out)
    assert [d["format"] for d in out["downloads"]] == ["kml"]
    assert any("2 download link(s)" in n for n in out["notes"])


# ---------------------------------------------------------------- #14 metadata keys, services


async def test_unknown_metadata_standard_keys_are_dropped(
    srv: RgisServer, router: FixtureRouter
) -> None:
    hit = _hit(metadata=[{"..": "x"}, {"10.0.0.5:9300": "x"}, {"esri": "x"}])
    _serve(router, hit)
    out = await call_ok(srv, "rgis_get_dataset", {"uuid": SYNTH_UUID, "include": []})
    _no_leaks(out)
    assert out["metadataStandards"] == []
    assert "/metadata/" not in out["citation"] and "RGIS" in out["citation"]


async def test_index_services_are_filtered_to_ogc_names(
    srv: RgisServer, router: FixtureRouter
) -> None:
    index = srv.index.current()
    rec = index.by_uuid[VECTOR_UUID]
    index.by_uuid[VECTOR_UUID] = dataclasses.replace(rec, services=("WMS", "esri", "wms"))
    _fail_record(router, VECTOR_UUID)
    out = await call_ok(srv, "rgis_get_dataset", {"uuid": VECTOR_UUID, "include": []})
    assert out["recordSource"] == "index"
    assert [s["type"] for s in out["services"]] == ["wms"]
    assert not out["services"][0]["derived"]


def test_service_key_helpers() -> None:
    assert known_services(["WMS", "esri", "wms", 3, "WCS"]) == ["wms", "wcs"]
    assert services_or_derived(("esri",), "geoimage") == (["wms", "wcs"], True)
    assert services_or_derived(("WFS",), "vector") == (["wfs"], False)
    assert services_or_derived((), "file") == ([], True)


# ---------------------------------------------------------------- #25 description


def test_description_says_licence_fields_need_metadata() -> None:
    description = get_tool("rgis_get_dataset").description
    assert len(description) <= 600 and "Next: " in description
    assert "with the originator's use constraints and disclaimer)" not in description
    assert "include has 'metadata'" in description


async def test_metadata_failure_explains_the_empty_licence(
    srv: RgisServer, router: FixtureRouter
) -> None:
    hit = _hit(metadata=[{"FGDC-STD-001-1998": "x"}])
    _serve(router, hit)
    router.add(
        f"GET {BASE}/datasets/{SYNTH_UUID}/metadata/FGDC-STD-001-1998.xml",
        Reply(200, b"<html><body>oops</body></html>", "text/html"),
    )
    out = await call_ok(srv, "rgis_get_dataset", {"uuid": SYNTH_UUID})
    assert "disclaimer" not in out["licence"]
    assert any("licence block has no use constraints" in n for n in out["notes"])
