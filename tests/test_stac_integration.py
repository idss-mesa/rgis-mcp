"""M5: the STAC crosswalk wired into the server (rgis_get_dataset as_stac and the resources).

Covers ``as_stac`` on recorded fixtures (NM911 with FGDC metadata and WMS capabilities, a
county whose ``services`` list is empty, a NAIP mosaic), the index fallback, a failed or
skipped GetCapabilities, crosswalk errors as notes, the budget trimmer leaving the Item
alone, ``rgis://dataset/{uuid}/stac`` and ``rgis://reference/stac-profile``, and leaks.
Synthetic GSToRE bodies below live in test code only (never in ``tests/fixtures``).
"""

from __future__ import annotations

import copy
import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from rgis_mcp import resources
from rgis_mcp.access.metadata import MetadataSummary, TimePeriod
from rgis_mcp.config import Config
from rgis_mcp.crosswalk import PROFILE_VERSION, STAC_VERSION, WEB_MAP_LINKS_EXT, Enrichment
from rgis_mcp.errors import ToolError
from rgis_mcp.registry import fit_to_budget, json_size
from rgis_mcp.sanitize import LEAK_MARKERS
from rgis_mcp.server import RgisServer
from rgis_mcp.tools.dataset import GetDatasetOut, _enrichment, _stac_item
from tests.crosswalk.test_schema import _validate
from tests.fixture_router import IMAGE_LAYER, IMAGE_UUID, VECTOR_UUID, FixtureRouter, Reply
from tests.helpers import call_ok
from tests.helpers.asgi import AppHarness, rpc

GOLDEN = Path(__file__).resolve().parent / "golden"
BASE = "gstore.edacnm.org/apps/rgis"
COUNTY_UUID = "1aa6acca-8b20-43cc-9463-1098d0b1e7f8"
SYNTH_UUID = "00000000-0000-4000-8000-0000000000bb"


def _caps_key(uuid: str) -> str:
    return (
        f"GET {BASE}/datasets/{uuid}/services/ogc/wms"
        "?REQUEST=GetCapabilities&SERVICE=WMS&VERSION=1.1.1"
    )


def _wms_caps(*names: str) -> Reply:
    layers = "".join(
        f"<Layer queryable='1'><Name>{n}</Name><Title>{n}</Title></Layer>" for n in names
    )
    body = (
        '<WMT_MS_Capabilities version="1.1.1"><Service><Name>OGC:WMS</Name></Service>'
        f"<Capability><Layer><Title>root</Title>{layers}</Layer></Capability>"
        "</WMT_MS_Capabilities>"
    )
    return Reply(200, body.encode("utf-8"), "application/vnd.ogc.wms_xml")


def _fail_record(router: FixtureRouter, uuid: str) -> None:
    router.add(f"GET {BASE}/datasets/{uuid}/services.json", Reply(520, b"busy", "text/plain"))
    router.add(
        f"GET {BASE}/search/datasets.json?limit=1&uuid={uuid}&version=3",
        Reply(520, b"busy", "text/plain"),
    )


def _hit(**over: Any) -> dict[str, Any]:
    hit: dict[str, Any] = {
        "uuid": SYNTH_UUID,
        "name": "synthetic_layer",
        "taxonomy": "vector",
        "description": "Synthetic layer 2021",
        "author": "Synthetic Agency",
        "lastupdate": "20260101",
        "services": [{"wms": "x"}, {"wfs": "y"}],
        "downloads": [
            {"zip": f"https://{BASE}/datasets/{SYNTH_UUID}/synthetic_layer.original.zip"},
        ],
        "metadata": [],
        "categories": [{"theme": "Boundaries", "subtheme": "General", "groupname": "NM"}],
        "spatial": {"epsg": 4326, "bbox": [-109.05, 31.33, -103.0, 37.0]},
    }
    hit.update(over)
    return hit


def _no_leaks(obj: Any) -> None:
    text = json.dumps(obj)
    for marker in LEAK_MARKERS:
        assert marker.lower() not in text.lower(), marker
    assert "10.1.2.3" not in text and "<b>" not in text


def _rels(item: dict[str, Any]) -> list[str]:
    return [link["rel"] for link in item["links"]]


# ====================================================================== rgis_get_dataset


async def test_nm911_as_stac_with_metadata_and_wms_layer(
    srv: RgisServer, router: FixtureRouter
) -> None:
    out = await call_ok(srv, "rgis_get_dataset", {"uuid": VECTOR_UUID, "asStac": True})
    item = out["stac"]
    _validate(item)
    assert item["stac_version"] == STAC_VERSION and item["id"] == VECTOR_UUID
    assert WEB_MAP_LINKS_EXT in item["stac_extensions"]
    wms = item["links"][0]
    assert wms["rel"] == "wms" and wms["wms:layers"] == ["NM911_Address_202611"]
    props = item["properties"]
    assert props["sci:citation"] == out["citation"]
    # The FGDC time period (20261130) is marked "publication date" (review M5 #5): the
    # title's "November 2026" is the content's time and wins.
    assert out["metadata"]["timePeriod"]["reference"] == "publication date"
    assert props["rgis:datetime_source"] == "title"
    assert props["datetime"] is None
    assert props["start_datetime"] == "2026-11-01T00:00:00Z"
    assert props["end_datetime"] == "2026-11-30T23:59:59Z"
    assert any("marked 'publication date'" in n for n in out["notes"])
    assert props["description"] == out["metadata"]["abstract"]
    assert props["rgis:license_status"] == "unverified" and "proj:code" not in props
    # services.json + FGDC + WMS GetCapabilities.
    assert len(router.calls) == 3 and "GetCapabilities" in router.calls[2].url
    assert any("services/ogc/wms" in e for e in out["source"]["endpoints"])
    # The server's Item is the crosswalk golden built from the same fixtures, but for the
    # access date inside the citation.
    golden = json.loads((GOLDEN / "stac_nm911_vector_enriched.json").read_text("utf-8"))
    mine = copy.deepcopy(item)
    for doc in (golden, mine):
        doc["properties"].pop("sci:citation")
    assert mine == golden
    _no_leaks(out)


@pytest.mark.parametrize(
    "legacy", ["https://gstore.unm.edu/apps/rgis/", "https://rgis.unm.edu/gstore/"]
)
async def test_a_fallback_base_rebuilds_every_href_on_itself(
    make_server: Callable[..., RgisServer], router: FixtureRouter, tmp_path: Path, legacy: str
) -> None:
    """upstream.base_url switched back to a pre-move base: requests and hrefs follow it."""
    cfg = Config.model_validate(
        {
            "cache": {"disk_dir": str(tmp_path / "legacy-cache")},
            "upstream": {"base_url": legacy, "requests_per_second": 5, "burst": 10},
            "catalog": {"index_refresh": False},
        }
    )
    server = make_server(config=cfg, handler=router.handle)
    out = await call_ok(server, "rgis_get_dataset", {"uuid": VECTOR_UUID, "asStac": True})
    item = out["stac"]
    hrefs = [a["href"] for a in item["assets"].values()] + [x["href"] for x in item["links"]]
    assert hrefs and all(h.startswith(legacy) for h in hrefs)
    assert out["downloads"] and all(d["url"].startswith(legacy) for d in out["downloads"])
    assert all(c.url.startswith(legacy) for c in router.calls)
    ctx = server.tool_context("resources/read")
    content = await resources.read_resource("rgis://reference/stac-profile", ctx, server=server)
    assert json.loads(content.text)["base"] == legacy


async def test_nm911_as_stac_without_metadata_dates_from_title(srv: RgisServer) -> None:
    out = await call_ok(
        srv, "rgis_get_dataset", {"uuid": VECTOR_UUID, "include": [], "as_stac": True}
    )
    item = out["stac"]
    _validate(item)
    props = item["properties"]
    assert props["rgis:datetime_source"] == "title"
    assert "rgis:temporal_metadata" not in props and "description" not in props
    assert props["sci:citation"] == out["citation"]
    assert item["links"][0]["wms:layers"] == ["NM911_Address_202611"]


async def test_no_stac_unless_asked(srv: RgisServer, router: FixtureRouter) -> None:
    out = await call_ok(srv, "rgis_get_dataset", {"uuid": VECTOR_UUID, "include": []})
    assert "stac" not in out
    assert len(router.calls) == 1  # no GetCapabilities without as_stac


async def test_county_without_services_gets_derived_links(
    srv: RgisServer, router: FixtureRouter
) -> None:
    router.add(_caps_key(COUNTY_UUID), _wms_caps("tl_2020_35_county20"))
    out = await call_ok(
        srv, "rgis_get_dataset", {"uuid": COUNTY_UUID, "include": [], "as_stac": True}
    )
    assert all(s["derived"] for s in out["services"])
    item = out["stac"]
    _validate(item)
    derived = [link for link in item["links"] if link.get("rgis:derived")]
    assert [link["rel"] for link in derived] == ["wms", "rgis:wfs"]
    assert derived[0]["wms:layers"] == ["tl_2020_35_county20"]


async def test_imagery_as_stac_has_proj_code(srv: RgisServer) -> None:
    out = await call_ok(
        srv, "rgis_get_dataset", {"uuid": IMAGE_UUID, "include": [], "as_stac": True}
    )
    item = out["stac"]
    _validate(item)
    props = item["properties"]
    assert props["proj:code"] == f"EPSG:{out['epsg']}" and "rgis:serving_epsg" not in props
    assert props["rgis:taxonomy"] == "geoimage"
    assert item["links"][0]["wms:layers"] == [IMAGE_LAYER]
    assert "attributes" not in item["assets"]


async def test_index_fallback_returns_a_note_and_no_item(
    srv: RgisServer, router: FixtureRouter
) -> None:
    _fail_record(router, VECTOR_UUID)
    out = await call_ok(
        srv, "rgis_get_dataset", {"uuid": VECTOR_UUID, "include": [], "as_stac": True}
    )
    assert out["recordSource"] == "index" and "stac" not in out
    assert any("as_stac needs the full GSToRE record" in n for n in out["notes"])
    assert not router.calls_to("services/ogc/wms")


async def test_caps_failure_is_a_note(srv: RgisServer, router: FixtureRouter) -> None:
    router.add(_caps_key(VECTOR_UUID), Reply(520, b"<html>boom</html>", "text/html"))
    out = await call_ok(srv, "rgis_get_dataset", {"uuid": VECTOR_UUID, "as_stac": True})
    item = out["stac"]
    _validate(item)
    assert _rels(item)[:2] == ["rgis:wms", "rgis:wfs"]
    assert "GetCapabilities" in item["links"][0]["href"]
    assert WEB_MAP_LINKS_EXT not in item["stac_extensions"]
    assert item["properties"]["rgis:datetime_source"] == "title"
    assert any("WMS capabilities could not be read" in n for n in out["notes"])
    _no_leaks(out)


async def test_caps_skipped_when_the_budget_is_spent(
    make_server: Callable[..., RgisServer], router: FixtureRouter, tmp_path: Path
) -> None:
    cfg = Config.model_validate(
        {
            "cache": {"disk_dir": str(tmp_path / "budget-cache")},
            "upstream": {"requests_per_second": 5, "burst": 10, "max_requests_per_call": 2},
            "catalog": {"index_refresh": False},
        }
    )
    server = make_server(config=cfg, handler=router.handle)
    out = await call_ok(server, "rgis_get_dataset", {"uuid": VECTOR_UUID, "as_stac": True})
    assert len(router.calls) == 2  # services.json + FGDC; GetCapabilities skipped
    assert any("request budget is spent" in n for n in out["notes"])
    assert _rels(out["stac"])[0] == "rgis:wms"
    _validate(out["stac"])


async def test_caps_come_before_sizes(srv: RgisServer, router: FixtureRouter) -> None:
    dl = f"HEAD {BASE}/datasets/{VECTOR_UUID}/NM911_Address_202611"
    for ext in ("shp", "geojson", "gml"):
        router.add(f"{dl}.derived.{ext}", Reply(200, b"", None, {"content-length": "10"}))
    out = await call_ok(
        srv,
        "rgis_get_dataset",
        {"uuid": VECTOR_UUID, "include": ["metadata", "fields", "sizes"], "as_stac": True},
    )
    paths = [c.path for c in router.calls]
    caps = next(i for i, p in enumerate(paths) if p.endswith("/services/ogc/wms"))
    heads = [i for i, c in enumerate(router.calls) if c.method == "HEAD"]
    assert heads and caps < min(heads)
    assert len(router.calls) <= 8
    assert out["stac"]["links"][0]["rel"] == "wms"


async def test_crosswalk_error_is_a_note(srv: RgisServer, router: FixtureRouter) -> None:
    hit = _hit(description="Synthetic layer", lastupdate="unknown")
    router.add(f"GET {BASE}/datasets/{SYNTH_UUID}/services.json", Reply.json(hit))
    router.add(_caps_key(SYNTH_UUID), _wms_caps("synthetic_layer"))
    out = await call_ok(
        srv, "rgis_get_dataset", {"uuid": SYNTH_UUID, "include": [], "as_stac": True}
    )
    assert "stac" not in out
    assert any("STAC Item could not be built" in n for n in out["notes"])


async def test_upstream_text_is_sanitized_in_the_item(
    srv: RgisServer, router: FixtureRouter
) -> None:
    hit = _hit(
        description="Roads 2021 <b>see</b> /geodata/secret_dir/roads.shp at 10.1.2.3:9300",
        author="SearchPhaseExecutionException shardFailures",
        name="synthetic_layer",
        categories=[{"theme": "No mapping found", "subtheme": "releaseDate", "groupname": "x"}],
    )
    router.add(f"GET {BASE}/datasets/{SYNTH_UUID}/services.json", Reply.json(hit))
    router.add(_caps_key(SYNTH_UUID), _wms_caps("synthetic_layer"))
    out = await call_ok(
        srv, "rgis_get_dataset", {"uuid": SYNTH_UUID, "include": [], "as_stac": True}
    )
    _validate(out["stac"])
    assert out["stac"]["properties"]["rgis:datetime_source"] == "title"
    _no_leaks(out)


# ====================================================================== helpers


async def test_enrichment_from_metadata() -> None:
    notes: list[str] = []
    meta = MetadataSummary(
        standard="ISO-19115:2003",
        abstract="An abstract.",
        originators=["Org A"],
        time_period=TimePeriod(start="2020-03", end="2021"),
    )
    got = _enrichment(meta, "Citation.", ("layer",), notes)
    assert got == Enrichment(
        abstract="An abstract.",
        start="2020-03",
        end="2021",
        temporal_source="iso",
        originators=("Org A",),
        citation="Citation.",
        wms_layers=("layer",),
    )
    assert notes == []
    assert _enrichment(None, "C.", (), notes) == Enrichment(citation="C.")


async def test_ongoing_time_period_falls_back_with_a_note() -> None:
    notes: list[str] = []
    meta = MetadataSummary(
        standard="FGDC-STD-001-1998", time_period=TimePeriod(start="2019", end=None, ongoing=True)
    )
    got = _enrichment(meta, "C.", (), notes)
    assert got.start is None and got.end is None and got.temporal_source is None
    assert any("ongoing" in n for n in notes)


async def test_refused_metadata_dates_are_dropped_with_a_note(srv: RgisServer) -> None:
    ctx = srv.tool_context("tools/call")
    notes: list[str] = []
    enrichment = Enrichment(start="1500", end="1501", temporal_source="fgdc", citation="C.")
    item = _stac_item(ctx, _hit(), enrichment, notes)
    assert item is not None
    assert item["properties"]["rgis:datetime_source"] == "title"
    assert "rgis:temporal_metadata" not in item["properties"]
    assert any("time period could not be used" in n for n in notes)
    _validate(item)

    notes = []
    assert _stac_item(ctx, _hit(spatial={}), enrichment, notes) is None
    assert len(notes) == 1 and "could not be built" in notes[0]


def test_budget_trimming_never_touches_the_item() -> None:
    item = json.loads((GOLDEN / "stac_nm911_vector_enriched.json").read_text("utf-8"))
    downloads = [
        {"format": f"f{i}", "kind": "derived", "url": "https://example.invalid/" + "x" * 200}
        for i in range(40)
    ]
    payload: dict[str, Any] = {"uuid": VECTOR_UUID, "downloads": downloads, "stac": item}
    original = copy.deepcopy(item)
    budget = json_size(item) + 2_000
    out = fit_to_budget(payload, GetDatasetOut, budget)
    assert out["stac"] == original
    assert 0 < len(out["downloads"]) < 40 and json_size(out) <= budget


# ====================================================================== resources


async def test_stac_resource_returns_only_the_item(srv: RgisServer, router: FixtureRouter) -> None:
    ctx = srv.tool_context("resources/read")
    content = await resources.read_resource(f"rgis://dataset/{VECTOR_UUID}/stac", ctx, server=srv)
    assert content.mime_type == "application/geo+json"
    assert content.ttl_ms == resources.DATASET_TTL_MS
    item = json.loads(content.text)
    assert item["type"] == "Feature" and item["id"] == VECTOR_UUID
    assert "citation" not in item and "notes" not in item  # only the Item
    assert item["properties"]["rgis:datetime_source"] == "title"  # FGDC: publication date
    _validate(item)
    _no_leaks(item)
    assert any("FGDC-STD-001-1998.xml" in c.path for c in router.calls)


async def test_stac_resource_on_the_index_fallback_is_an_error(
    srv: RgisServer, router: FixtureRouter
) -> None:
    _fail_record(router, VECTOR_UUID)
    ctx = srv.tool_context("resources/read")
    with pytest.raises(ToolError) as info:
        await resources.read_resource(f"rgis://dataset/{VECTOR_UUID}/stac", ctx, server=srv)
    assert info.value.code == "upstream_unavailable"
    assert info.value.details["uri"].endswith("/stac") and info.value.details["notes"]


async def test_stac_profile_resource(server: RgisServer) -> None:
    ctx = server.tool_context("resources/read")
    content = await resources.read_resource("rgis://reference/stac-profile", ctx, server=server)
    doc = json.loads(content.text)
    assert content.mime_type == "application/json"
    assert content.ttl_ms == resources.STATIC_TTL_MS
    assert doc["profileVersion"] == PROFILE_VERSION and doc["stacVersion"] == STAC_VERSION
    assert doc["base"] == "https://gstore.edacnm.org/apps/rgis/"
    assert "rgis:serving_epsg" in doc["properties"]


def test_stac_template_is_listed_as_geojson() -> None:
    templates = {str(t.uri_template): t for t in resources.list_resource_templates()}
    assert templates["rgis://dataset/{uuid}/stac"].mime_type == "application/geo+json"
    assert templates["rgis://dataset/{uuid}"].mime_type == "application/json"


async def test_stac_resources_over_http(
    make_server: Callable[..., RgisServer], router: FixtureRouter, tmp_path: Path
) -> None:
    cfg = Config.model_validate(
        {
            "cache": {"disk_dir": str(tmp_path / "http-cache")},
            "upstream": {"requests_per_second": 5, "burst": 10},
            "catalog": {"index_refresh": False},
        }
    )
    server = make_server(transport="http", config=cfg, handler=router.handle)
    async with AppHarness(server) as client:
        _, prof = await rpc(client, "resources/read", {"uri": "rgis://reference/stac-profile"})
        uri = f"rgis://dataset/{VECTOR_UUID}/stac"
        _, stac = await rpc(client, "resources/read", {"uri": uri})
    content = prof["result"]["contents"][0]
    assert content["mimeType"] == "application/json"
    assert json.loads(content["text"])["stacVersion"] == STAC_VERSION
    item_content = stac["result"]["contents"][0]
    assert item_content["mimeType"] == "application/geo+json" and item_content["uri"] == uri
    item = json.loads(item_content["text"])
    assert item["id"] == VECTOR_UUID and item["links"][0]["rel"] == "wms"
    _validate(item)
