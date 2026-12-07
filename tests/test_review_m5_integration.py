"""Regression tests for the M5 review, integration group (findings 5, 11 and 13).

- 5: an FGDC time period marked "publication date" no longer overrides a content date in
  the title or name (``Enrichment.temporal_reference``), and the tool says so in a note.
- 11: :func:`rgis_mcp.sanitize.sanitize` is idempotent, so text sanitized twice (once by
  the tool, once by the crosswalk) reads the same in ``citation`` and ``sci:citation``.
- 13: ``rgis://dataset/{uuid}/stac`` reports a record the crosswalk refuses as a
  non-retryable error, not as ``upstream_error`` with "Retry later".

Every GSToRE body below is synthetic and lives in test code (never in ``tests/fixtures``).
"""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from rgis_mcp import resources
from rgis_mcp.access.metadata import MetadataSummary, TimePeriod
from rgis_mcp.config import Config
from rgis_mcp.errors import ToolError
from rgis_mcp.sanitize import LEAK_MARKERS, PLACEHOLDERS, sanitize
from rgis_mcp.server import RgisServer, resource_error_code
from rgis_mcp.tools.dataset import _enrichment
from tests.crosswalk.test_schema import _validate
from tests.fixture_router import FixtureRouter, Reply
from tests.helpers import call_ok
from tests.helpers.asgi import AppHarness, rpc

BASE = "gstore.edacnm.org/apps/rgis"
SYNTH_UUID = "00000000-0000-4000-8000-0000000000cc"
FGDC_KEY = f"GET {BASE}/datasets/{SYNTH_UUID}/metadata/FGDC-STD-001-1998.xml"
CAPS_KEY = (
    f"GET {BASE}/datasets/{SYNTH_UUID}/services/ogc/wms"
    "?REQUEST=GetCapabilities&SERVICE=WMS&VERSION=1.1.1"
)


def _hit(**over: Any) -> dict[str, Any]:
    hit: dict[str, Any] = {
        "uuid": SYNTH_UUID,
        "name": "synthetic_roads",
        "taxonomy": "vector",
        "description": "NMDOT Official Road Map of NM, 1931",
        "author": "Synthetic Agency",
        "lastupdate": "20200101",
        "services": [{"wms": "x"}, {"wfs": "y"}],
        "downloads": [
            {"zip": f"https://{BASE}/datasets/{SYNTH_UUID}/synthetic_roads.original.zip"},
        ],
        "metadata": [{"FGDC-STD-001-1998": "x"}],
        "categories": [{"theme": "Transportation", "subtheme": "Roads", "groupname": "NM"}],
        "spatial": {"epsg": 4326, "bbox": [-109.05, 31.33, -103.0, 37.0]},
    }
    hit.update(over)
    return hit


def _wms_caps(name: str) -> Reply:
    body = (
        '<WMT_MS_Capabilities version="1.1.1"><Service><Name>OGC:WMS</Name></Service>'
        f"<Capability><Layer><Title>root</Title><Layer queryable='1'><Name>{name}</Name>"
        f"<Title>{name}</Title></Layer></Layer></Capability></WMT_MS_Capabilities>"
    )
    return Reply(200, body.encode("utf-8"), "application/vnd.ogc.wms_xml")


def _fgdc(
    *,
    title: str = "NMDOT Official Road Map of NM, 1931",
    abstract: str = "A scanned road map.",
    origin: str = "Synthetic Agency",
    caldate: str = "20140512",
    current: str = "publication date",
) -> Reply:
    body = (
        "<metadata><idinfo><citation><citeinfo>"
        f"<origin>{origin}</origin><pubdate>2014</pubdate><title>{title}</title>"
        "</citeinfo></citation>"
        f"<descript><abstract>{abstract}</abstract><purpose>Testing.</purpose></descript>"
        f"<timeperd><timeinfo><sngdate><caldate>{caldate}</caldate></sngdate></timeinfo>"
        f"<current>{current}</current></timeperd>"
        "<accconst>None.</accconst><useconst>None.</useconst>"
        "</idinfo></metadata>"
    )
    return Reply(200, body.encode("utf-8"), "text/xml")


def _serve(router: FixtureRouter, hit: dict[str, Any], fgdc: Reply) -> None:
    router.add(f"GET {BASE}/datasets/{SYNTH_UUID}/services.json", Reply.json(hit))
    router.add(FGDC_KEY, fgdc)
    router.add(CAPS_KEY, _wms_caps(hit["name"]))


# ====================================================================== finding 5


def test_enrichment_carries_the_time_period_reference() -> None:
    notes: list[str] = []
    meta = MetadataSummary(
        standard="FGDC-STD-001-1998",
        time_period=TimePeriod(start="2014-05-12", end="2014-05-12", reference="publication date"),
    )
    got = _enrichment(meta, "C.", (), notes)
    assert got.temporal_reference == "publication date"
    assert got.start == "2014-05-12" and got.temporal_source == "fgdc"
    assert any("marked 'publication date'" in n for n in notes)

    notes = []
    meta = MetadataSummary(
        standard="FGDC-STD-001-1998",
        time_period=TimePeriod(start="2014", end="2015", reference="ground condition"),
    )
    got = _enrichment(meta, "C.", (), notes)
    assert got.temporal_reference == "ground condition" and notes == []


async def test_publication_date_does_not_override_the_title_year(
    srv: RgisServer, router: FixtureRouter
) -> None:
    _serve(router, _hit(), _fgdc())
    out = await call_ok(srv, "rgis_get_dataset", {"uuid": SYNTH_UUID, "as_stac": True})
    assert out["metadata"]["timePeriod"]["reference"] == "publication date"
    item = out["stac"]
    _validate(item)
    props = item["properties"]
    assert props["rgis:datetime_source"] == "title"
    assert props["start_datetime"].startswith("1931-01-01")
    assert props["end_datetime"].startswith("1931-12-31")
    assert any("marked 'publication date'" in n for n in out["notes"])


async def test_a_content_time_period_still_wins_over_the_title(
    srv: RgisServer, router: FixtureRouter
) -> None:
    _serve(router, _hit(), _fgdc(current="ground condition"))
    out = await call_ok(srv, "rgis_get_dataset", {"uuid": SYNTH_UUID, "as_stac": True})
    props = out["stac"]["properties"]
    assert props["rgis:datetime_source"] == "metadata"
    assert props["datetime"].startswith("2014-05-12")
    assert not any("publication date" in n for n in out["notes"])


async def test_publication_date_is_used_when_nothing_else_dates_the_record(
    srv: RgisServer, router: FixtureRouter
) -> None:
    hit = _hit(description="NMDOT road map", name="synthetic_roads", lastupdate="unknown")
    _serve(router, hit, _fgdc(title="NMDOT road map"))
    out = await call_ok(srv, "rgis_get_dataset", {"uuid": SYNTH_UUID, "as_stac": True})
    item = out["stac"]
    _validate(item)
    assert item["properties"]["datetime"].startswith("2014-05-12")
    assert item["properties"]["rgis:temporal_reference"] == "publication date"


# ====================================================================== finding 11


@pytest.mark.parametrize("placeholder", PLACEHOLDERS)
def test_placeholders_survive_a_second_pass(placeholder: str) -> None:
    assert sanitize(placeholder) == placeholder
    assert sanitize(f"a {placeholder} b") == f"a {placeholder} b"


@pytest.mark.parametrize(
    "text",
    [
        "GPS v 2.1.0.4 accuracy",
        "RMSError of 2 m",
        "Release 1.0.2.3 of roads",
        "see /data/roads/x.shp and java.lang.Foo",
        "Exception/data/foo xException/data/bar",
        "Failed at 10.1.2.3:9300 [xO-4_6hnQ6mFLV0H4pIZNg] [gstore][2]",
        "<b>bold</b> <host> <<host>script> <path >",
        "SearchPhaseExecutionException shardFailures No mapping found releaseDate",
    ],
)
def test_sanitize_is_idempotent_on_known_cases(text: str) -> None:
    once = sanitize(text)
    assert sanitize(once) == once


def test_real_tags_are_still_removed() -> None:
    out = sanitize("<b>x</b> <script>alert(1)</script> <hostx> <host >")
    assert "<b>" not in out and "<script>" not in out and "<hostx>" not in out
    assert "<host >" not in out


_HOSTILE = st.lists(
    st.sampled_from(
        [
            *"<>[]{}()/.:-_ $\"'\n",
            *"aeEhoqrstx019",
            "host",
            "path",
            "Error",
            "Exception",
            "java.",
            "at a()",
            "10.1.2.3",
            "/data/",
            "/geodata/",
            "file:",
            ":9300",
            "inet[",
            '{"query"',
            "source [{",
            "shardFailures",
            "No mapping found",
            "releaseDate",
            "SearchPhaseExecutionException",
            *PLACEHOLDERS,
        ]
    ),
    max_size=40,
).map("".join)


@settings(max_examples=1000, deadline=None, suppress_health_check=[HealthCheck.too_slow])
@given(_HOSTILE)
def test_sanitize_is_idempotent_and_leak_free(text: str) -> None:
    once = sanitize(text)
    assert sanitize(once) == once
    for marker in LEAK_MARKERS:
        assert marker.lower() not in once.lower()


async def test_double_sanitized_citation_and_abstract_agree(
    srv: RgisServer, router: FixtureRouter
) -> None:
    _serve(
        router,
        _hit(),
        _fgdc(
            title="NM Roads Release 1.0.2.3, 1931",
            abstract="Positional RMSError 2 m; GPS v 2.1.0.4. Release 1.0.2.3 of roads.",
            origin="Dept 10.0.0.1 office",
        ),
    )
    out = await call_ok(srv, "rgis_get_dataset", {"uuid": SYNTH_UUID, "as_stac": True})
    props = out["stac"]["properties"]
    assert "<host>" in out["citation"] and "<upstream-exception>" in out["metadata"]["abstract"]
    assert props["sci:citation"] == out["citation"]
    assert props["description"] == out["metadata"]["abstract"]
    producers = [p["name"] for p in props["providers"] if p["roles"] == ["producer"]]
    assert producers == out["licence"]["originators"] == ["Dept <host> office"]
    assert "10.0.0.1" not in json.dumps(out)


# ====================================================================== finding 13


async def test_stac_resource_refusal_is_not_retryable(
    srv: RgisServer, router: FixtureRouter
) -> None:
    hit = _hit(description="Synthetic layer", lastupdate="unknown", metadata=[])
    router.add(f"GET {BASE}/datasets/{SYNTH_UUID}/services.json", Reply.json(hit))
    router.add(CAPS_KEY, _wms_caps(hit["name"]))
    ctx = srv.tool_context("resources/read")
    with pytest.raises(ToolError) as info:
        await resources.read_resource(f"rgis://dataset/{SYNTH_UUID}/stac", ctx, server=srv)
    err = info.value
    assert err.code not in ("upstream_error", "upstream_unavailable")
    assert err.code == "invalid_argument"
    assert err.hint is not None and "Retry later" not in err.hint
    assert "retrying will not help" in err.hint
    assert "could not be built" in err.message and "no usable date" in err.message
    assert err.details["uri"].endswith("/stac") and err.details["notes"]


async def test_stac_resource_refusal_over_http(
    make_server: Callable[..., RgisServer], router: FixtureRouter, tmp_path: Path
) -> None:
    hit = _hit(description="Synthetic layer", lastupdate="unknown", metadata=[])
    router.add(f"GET {BASE}/datasets/{SYNTH_UUID}/services.json", Reply.json(hit))
    router.add(CAPS_KEY, _wms_caps(hit["name"]))
    cfg = Config.model_validate(
        {
            "cache": {"disk_dir": str(tmp_path / "m5-cache")},
            "upstream": {"requests_per_second": 5, "burst": 10},
            "catalog": {"index_refresh": False},
        }
    )
    server = make_server(transport="http", config=cfg, handler=router.handle)
    async with AppHarness(server) as client:
        _, body = await rpc(client, "resources/read", {"uri": f"rgis://dataset/{SYNTH_UUID}/stac"})
    error = body["error"]
    assert error["code"] == resource_error_code("invalid_argument")
    assert error["data"]["code"] == "invalid_argument"
    assert "Retry later" not in error["data"]["hint"]
