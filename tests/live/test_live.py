"""Nightly drift checks: does GSToRE still behave as RESEARCH.md says?

Run with ``RGIS_LIVE=1 uv run pytest -q tests/live -m live -p no:randomly --no-cov``.
The tests share one server and run in file order, so responses cached by an earlier test
(the county's services.json) are reused by later ones. Each test is held to its entry in
:data:`PLAN`; the session to 12 requests (``conftest.py``).

Messages:

* ``UPSTREAM OUTAGE`` (a skip, then one session failure at the end): a request's last
  attempt answered 429 or 502-504, or failed on the network; or any 5xx once the search
  health probe in ``test_ping_reaches_search`` has failed. GSToRE is down or overloaded;
  every later test skips without sending anything (``conftest.py``).
* ``DRIFT (<fact>)``: GSToRE answered, but with a different shape or behaviour than the
  research recorded (fact ids refer to RESEARCH.md). That includes a lone 500 or 520 from
  a per-dataset route while search answers (an unknown uuid, a rejected parameter: E15,
  E25), which the tools absorb with fallbacks. Never used for an outage.
* ``UPSTREAM``: a tool call failed outright without an outage status (for example a
  change the tool could not absorb).
"""

from __future__ import annotations

import json
import re
from typing import Any
from urllib.parse import parse_qs, urlsplit

import jsonschema
import pytest

from rgis_mcp.registry import get_tool
from rgis_mcp.sanitize import LEAK_MARKERS
from rgis_mcp.server import CallOutcome, RgisServer
from tests.live.conftest import MAX_REQUESTS, GuardTransport, Sent, active_guard, outage_gate

pytestmark = [pytest.mark.live, pytest.mark.asyncio(loop_scope="session")]

#: Upstream requests each test may make (cache misses only). Sum: 11 of 12.
PLAN: dict[str, int] = {
    "test_ping_reaches_search": 1,  # search/datasets.json (uncached)
    "test_gnis_gazetteer": 1,  # search/nm_gnis.json
    "test_text_search": 1,  # search/datasets.json
    "test_folder_tree": 1,  # folders.json
    "test_county_record_and_fgdc": 2,  # services.json + FGDC XML
    "test_county_map": 2,  # WMS GetCapabilities + GetMap
    "test_county_features": 3,  # WFS GetCapabilities + DescribeFeatureType + GetFeature
}
assert sum(PLAN.values()) <= MAX_REQUESTS

COUNTY_UUID = "1aa6acca-8b20-43cc-9463-1098d0b1e7f8"
COUNTY_NAME = "tl_2020_35_county20"
#: A small box inside Bernalillo County (Albuquerque).
ABQ = [-106.70, 35.05, -106.60, 35.12]
#: New Mexico, generously (RESEARCH.md E3 county extent is -109.05..-103.00, 31.33..37.00).
NM = (-109.2, 31.2, -102.9, 37.1)
PNG_MAGIC = b"\x89PNG\r\n\x1a\n"
UUID_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")
#: UNM's internal network prefix (RESEARCH.md E20), built so no address literal is committed.
INTERNAL_PREFIX = ".".join(["129", "24", ""])


def drift(ok: bool, fact: str, message: str) -> None:
    """Fail with a message naming the RESEARCH.md fact that no longer holds.

    Only reached after :func:`call` passed :func:`~tests.live.conftest.outage_gate`, so
    the response behind it was not an outage (429, 502-504, a network error, or a 5xx
    after the search health probe failed).
    """
    if not ok:
        pytest.fail(f"DRIFT ({fact}): {message}", pytrace=False)


def assert_clean(payload: Any, tool: str) -> None:
    """No leak marker, internal address or upstream HTML in a tool's output (D11)."""
    text = json.dumps(payload, ensure_ascii=False)
    lower = text.lower()
    for marker in LEAK_MARKERS:
        assert marker.lower() not in lower, f"LEAK (D11): {tool} output carries {marker!r}"
    assert INTERNAL_PREFIX not in text, f"LEAK (D11): {tool} output carries an internal address"
    for tag in ("<html", "<!doctype", "<body"):
        assert tag not in lower, f"LEAK (D11): {tool} output carries upstream HTML ({tag})"


async def call(server: RgisServer, name: str, args: dict[str, Any]) -> CallOutcome:
    """Call a tool; skip on an upstream outage; fail clearly on an error; check its
    outputSchema and leaks."""
    outcome = await server.call(name, args)
    guard = active_guard()
    outage_gate(guard, guard.current_test if guard else "")  # an outage is never DRIFT
    assert outcome.input_required is None, f"{name} unexpectedly asked for input"
    if outcome.is_error:
        error = outcome.payload.get("error", {})
        pytest.fail(
            f"UPSTREAM: {name} failed with {error.get('code')}: {error.get('message')}",
            pytrace=False,
        )
    schema = server.output_schema(get_tool(name))
    try:
        jsonschema.Draft202012Validator(schema).validate(outcome.payload)
    except jsonschema.ValidationError as exc:
        pytest.fail(f"{name} output no longer matches its outputSchema: {exc.message}")
    assert_clean(outcome.payload, name)
    return outcome


def inside_nm(box: list[float]) -> bool:
    west, south, east, north = box
    return NM[0] <= west <= east <= NM[2] and NM[1] <= south <= north <= NM[3]


def query_of(url: str) -> dict[str, list[str]]:
    return parse_qs(urlsplit(url).query)


def check_search_version(sent: list[Sent]) -> None:
    """D3: every search/datasets.json request carries version=3 (a retry included)."""
    searches = [s for s in sent if urlsplit(s.url).path.endswith("/search/datasets.json")]
    assert searches, "D3: no search/datasets.json request was recorded: " + ", ".join(
        f"{s.method} {s.url}" for s in sent
    )
    for s in searches:
        assert query_of(s.url).get("version") == ["3"], (
            f"D3: search sent without version=3: {s.url}"
        )


# ---------------------------------------------------------------------------- discovery


async def test_ping_reaches_search(live_server: RgisServer) -> None:
    out = (await call(live_server, "rgis_ping", {"check_api": True})).payload
    upstream = out["upstream"]
    drift(upstream["ok"], "E5", f"the search health check failed: {upstream.get('error')}")
    count = upstream["vectorDatasets"]
    # E3: 956 vector records on 2026-12-02; a big swing means a re-platform or an outage.
    drift(
        isinstance(count, int) and 500 <= count <= 5000,
        "E3",
        f"search reports {count} vector datasets (956 on 2026-12-02)",
    )


async def test_gnis_gazetteer(live_server: RgisServer) -> None:
    # E11: unaccented names work ("Espanola"); GNIS text is "<name> - <class> - <id>".
    out = (
        await call(live_server, "rgis_resolve_place", {"name": "Espanola", "kind": "gnis"})
    ).payload
    candidates = out["candidates"]
    drift(bool(candidates), "E11", "nm_gnis.json returned nothing for 'Espanola'")
    best = candidates[0]
    drift(best["source"] == "gazetteer", "E11", f"candidate source is {best['source']!r}")
    drift(
        bool(best.get("gnisId")) and bool(best.get("featureClass")),
        "E11",
        f"GNIS text no longer parses as '<name> - <class> - <id>': {best}",
    )
    drift(best["isPoint"] and inside_nm(best["bbox"]), "E11", f"bbox {best['bbox']}")
    drift("espanola" in best["label"].lower(), "E11", f"best match is {best['label']!r}")


async def test_text_search(live_server: RgisServer, guard: GuardTransport) -> None:
    out = (
        await call(live_server, "rgis_search_datasets", {"query": "county boundaries", "limit": 2})
    ).payload
    drift(
        out["strategy"] == "gstore",
        "E5",
        f"GSToRE full-text search was not used (strategy {out['strategy']!r}; "
        f"notes {out.get('notes')})",
    )
    check_search_version(guard.by_test("test_text_search"))
    drift(isinstance(out.get("total"), int) and out["total"] >= 1, "E5", f"total {out['total']}")
    drift(1 <= out["returned"] <= 2, "E5", f"returned {out['returned']} with limit 2")
    for hit in out["results"]:
        drift(bool(UUID_RE.match(hit["uuid"])), "E5", f"hit uuid {hit['uuid']!r}")
        drift(bool(hit["name"]), "E5", f"hit without a name: {hit}")


async def test_folder_tree(live_server: RgisServer) -> None:
    out = (await call(live_server, "rgis_browse_themes", {})).payload
    drift(
        out["treeSource"] == "live",
        "E9",
        f"folders.json was not usable; the snapshot answered ({out.get('notes')})",
    )
    children = out["children"]
    # E9: 22 themes on 2026-12-02.
    drift(10 <= len(children) <= 60, "E9", f"{len(children)} top-level themes (22 recorded)")
    drift(all(c["id"] and c["name"] for c in children), "E9", "a theme lacks an id or a name")


# ---------------------------------------------------------------------------- access


async def test_county_record_and_fgdc(live_server: RgisServer) -> None:
    out = (
        await call(live_server, "rgis_get_dataset", {"uuid": COUNTY_UUID, "include": ["metadata"]})
    ).payload
    drift(
        out["recordSource"] == "services",
        "E12",
        f"services.json did not answer; the record came from {out['recordSource']!r} "
        f"({out.get('notes')})",
    )
    drift(out["name"] == COUNTY_NAME, "E12", f"name is {out['name']!r}")
    drift(out["type"] == "vector", "E12", f"type is {out['type']!r}")
    drift(bool(out["bbox"]) and inside_nm(out["bbox"]), "E24", f"bbox {out['bbox']}")
    drift(out.get("epsg") == 4326, "E24", f"epsg {out.get('epsg')}")
    types = {s["type"] for s in out["services"]}
    drift({"wms", "wfs"} <= types, "E12", f"services {sorted(types)}")
    drift(
        all(s.get("derived") for s in out["services"]),
        "E12",
        "services.json now lists the county's services (it listed none); update RESEARCH.md "
        "E12 and the fixtures",
    )
    drift(
        any(d["format"] == "zip" and d["kind"] == "original" for d in out["downloads"]),
        "E18",
        f"downloads {out['downloads']}",
    )
    meta = out.get("metadata")
    drift(meta is not None, "E13", f"the FGDC metadata could not be read ({out.get('notes')})")
    assert meta is not None
    drift(meta["standard"] == "FGDC-STD-001-1998", "E13", f"standard {meta['standard']!r}")
    drift(bool(meta.get("title")) and bool(meta.get("originators")), "E13", f"metadata {meta}")
    assert out["licence"]["status"] == "unverified", "D10: licence must stay unverified"


async def test_county_map(live_server: RgisServer) -> None:
    outcome = await call(
        live_server, "rgis_render_map", {"uuid": COUNTY_UUID, "bbox": ABQ, "width": 64}
    )
    out = outcome.payload
    drift(out["layer"] == COUNTY_NAME, "E14", f"WMS layer is {out['layer']!r}")
    drift(out["width"] == 64 and out["height"] > 0, "E14", f"{out['width']}x{out['height']}")
    drift(len(outcome.attachments) == 1, "E14", f"{len(outcome.attachments)} attachments")
    [image] = outcome.attachments
    drift(image.mime_type == "image/png", "E14", f"mime type {image.mime_type!r}")
    drift(image.data.startswith(PNG_MAGIC), "E14", "GetMap did not return a PNG")
    drift(out["imageBytes"] == len(image.data), "E14", "imageBytes differs from the attachment")


async def test_county_features(live_server: RgisServer) -> None:
    # By default no PROPERTYNAME is sent (the relocated host answers it with a 520, E30):
    # the GetFeature fetches the full county feature, polygon included, and the tool picks
    # NAME20 and GEOID20 locally and drops the geometry. Still 3 requests; this also checks
    # DescribeFeatureType (field names are validated against it).
    out = (
        await call(
            live_server,
            "rgis_preview_features",
            {
                "uuid": COUNTY_UUID,
                "bbox": ABQ,
                "limit": 1,
                "properties": ["NAME20", "GEOID20"],
                "include_geometry": False,
            },
        )
    ).payload
    drift(out["typename"] == COUNTY_NAME, "E16", f"typename {out['typename']!r}")
    drift(out["returned"] == 1, "E16", f"returned {out['returned']} with limit 1")
    [county] = out["features"]
    props = county["properties"]
    drift(
        props.get("NAME20") == "Bernalillo" and props.get("GEOID20") == "35001",
        "E16",
        f"properties {props}",
    )
    drift(county.get("geometry") is None, "E16", "attributes-only preview carried a geometry")
    drift(set(props) == {"NAME20", "GEOID20"}, "E30", f"local field selection gave {sorted(props)}")
    names = {f["name"] for f in out.get("fields") or []}
    drift({"NAME20", "GEOID20"} <= names, "E16", f"DescribeFeatureType fields {sorted(names)}")
