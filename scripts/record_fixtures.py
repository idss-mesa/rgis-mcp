#!/usr/bin/env python3
"""Maintainer tool for the hermetic GSToRE fixtures in ``tests/fixtures/``.

    uv run python scripts/record_fixtures.py check          # CI: the rules below
    uv run python scripts/record_fixtures.py list           # print the scenarios (no network)
    uv run python scripts/record_fixtures.py record         # LIVE: re-record everything
    uv run python scripts/record_fixtures.py record --add   # LIVE: only scenarios not recorded
    uv run python scripts/record_fixtures.py promote        # retry promoting tests/fixtures/_raw

``record`` sends a fixed list of small GET requests (and one HEAD) to EDAC GSToRE
(:data:`SCENARIOS`, about 66 requests), each checked against the allow-list with
:func:`rgis_mcp.gstore.endpoints.check_url` and paced at one request per second
(DESIGN.md D9). No download body is ever fetched (D4). Run it sparingly.

Before anything is written, each response is transformed:

* error bodies (HTTP 4xx/5xx) pass through :func:`rgis_mcp.sanitize.sanitize`, which
  strips HTML and every upstream internal (DESIGN.md D11);
* JSON is re-serialized compactly, and search-hit ``description`` text is cut to
  :data:`DESC_CHARS` characters;
* binary bodies (WMS PNGs) are stored as they came.

Recordings land in ``tests/fixtures/_raw/`` (gitignored) and replace the committed set
only if ``check`` passes on them.

Requests go to the configured ``upstream.base_url`` (default ``gstore.edacnm.org``; set
``RGIS_MCP_UPSTREAM__BASE_URL`` to record elsewhere). Keys name the base in the canonical
form of :data:`tests.fixture_router.BASE`, so a recording serves every allow-listed GSToRE
base; each manifest entry stores the host it was really recorded on in ``host``.

Rules checked: every manifest file present and referenced; no file without a manifest
entry; each fixture <= 64 KiB and all <= 1 MiB; every key an allow-listed GET or HEAD
on the canonical base, with the allow-listed host it was recorded on;
**no upstream leak** in any fixture (internal addresses, Elasticsearch exception names,
server paths, the markers in ``sanitize.LEAK_MARKERS``).

Adapted from ``idss-mesa/ameriflux-mcp`` ``scripts/record_fixtures.py`` (MIT; see NOTICE).
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import re
import shutil
import sys
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import httpx

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "src"))

from rgis_mcp.config import load_config  # noqa: E402
from rgis_mcp.gstore import endpoints as ep  # noqa: E402
from rgis_mcp.gstore.client import user_agent  # noqa: E402
from rgis_mcp.places.plss import (  # noqa: E402
    section_probe_box,
    section_window_box,
)
from rgis_mcp.places.plss_wfs import (  # noqa: E402
    PROBE_MAX_FEATURES,
    WINDOW_MAX_FEATURES,
    section_params,
)
from rgis_mcp.sanitize import LEAK_MARKERS, sanitize  # noqa: E402
from tests.fixture_router import (  # noqa: E402
    BASE,
    IMAGE_LAYER,
    IMAGE_UUID,
    MISSING_UUID,
    VECTOR_TYPENAME,
    VECTOR_UUID,
    canonical_key,
    load_manifest,
)

FIXTURES = ROOT / "tests" / "fixtures"
RAW = FIXTURES / "_raw"
MAX_FIXTURE_BYTES = 64 * 1024
MAX_TOTAL_BYTES = 1024 * 1024
MAX_REQUESTS = 90  # v0.2: 76 scenarios + 1 HEAD follow-up + PLSS/stream additions
PACE_S = 1.0
DESC_CHARS = 400
#: Root of the theme tree (RESEARCH.md E9).
ROOT_FOLDER = "d2b7bf1e-d466-11e7-8325-cf521938ae66"
#: A small box inside Albuquerque (WGS84), used to pin the box-inside semantics (E6).
ABQ_BOX = "-106.70,35.05,-106.60,35.12"
#: A box inside the sample NAIP tile.
NAIP_BOX = "-108.5,33.9,-108.4,34.0"
#: M3 discovery: the Climate theme's two folders and Bernalillo County's box as the tools
#: send it (6 decimals, from the bundled county snapshot).
PRISM_FOLDER = "004f77d3-2335-40ea-bbec-d2615d8020b7"
SCAN_FOLDER = "f74ad567-03ae-41ca-949a-24fe9b43da28"
PLSS_TOWNSHIP_UUID = "c2bc5cff-3950-4eef-a757-d58f6ef8c596"
PLSS_SECTION_UUID = "eab0d833-1e19-4c79-8008-ee622983fbe7"
#: A legacy vector whose WFS answers 500 and whose stream fails (research, E18).
LEGACY_UUID = "b6b22969-dfa9-41e5-a836-c483b099c8f7"
PLSS_SAMPLE_BOX = "-106.505,35.095,-106.5,35.1"
#: T10N R4E NMPM (PLSSID NM230100N0040E0) as the bundled township snapshot has it (BLM
#: CadNSDI, built 2026-12-06), and the test section. The section lookups below are built by
#: the tool's own functions from this box so their keys match what rgis_resolve_place sends.
PLSS_TEST_TOWNSHIP_BOX = (-106.568799, 35.042578, -106.462556, 35.130765)
#: The same township's box from the RGIS WFS sample (old host, 2026-12-03), from which the
#: E30 evidence recordings below were computed.
PLSS_E30_EVIDENCE_BOX = (-106.568909, 35.042572, -106.462546, 35.130777)
PLSS_TEST_SECTION = 15
COUNTIES_BOX = "-107.15,34.65,-106.25,35.55"
BERNALILLO_BOX = "-107.196175,34.869022,-106.149574,35.219643"
#: M4 access: a county layer whose record lists no services (E12), a roads (line) layer,
#: a DOQQ index grid whose name starts with a digit (the g_ prefix, E14), a file record.
COUNTY_UUID = "1aa6acca-8b20-43cc-9463-1098d0b1e7f8"
ROADS_UUID = "2e56a573-84f2-470a-bcc0-d52084fb95ba"
DOQQ_INDEX_UUID = "5609a747-5ef2-42ca-a979-338e30f9fd4a"
FILE_UUID = "29ab1953-4d19-4885-8db6-e99b90c56eda"
#: The ABQ box as the access tools format it (minimal digits), and the map it draws.
ABQ_MAP_BOX = "-106.7,35.05,-106.6,35.12"

#: Patterns that must never appear in a committed fixture (DESIGN.md D11).
LEAK_PATTERNS: tuple[re.Pattern[str], ...] = (
    *(re.compile(re.escape(m)) for m in LEAK_MARKERS),
    re.compile(r"129\.24\.\d{1,3}\.\d{1,3}"),
    re.compile(r"inet\["),
    re.compile(
        r"[A-Za-z]{0,60}(?:Transport|SearchParse|SearchPhaseExecution|QueryParsing)Exception"
    ),
    re.compile(r"org\.elasticsearch"),
    re.compile(r"Parse Failure|all shards failed|search/phase/"),
    re.compile(r"\[[A-Za-z0-9_-]{22}\]\["),  # an Elasticsearch node id before an index
)

Scenario = tuple[str, ep.Route, dict[str, str], dict[str, str]]


def _wms(**kw: str) -> dict[str, str]:
    return {"SERVICE": "WMS", "VERSION": "1.1.1", **kw}


def _wfs(version: str = "1.0.0", **kw: str) -> dict[str, str]:
    return {"SERVICE": "WFS", "VERSION": version, **kw}


#: (method, route, route parts, query) of every recorded request. Some are recorded on
#: purpose to pin GSToRE's failure modes (RESEARCH.md section 2).
SCENARIOS: list[Scenario] = [
    # search (version=3 is the route's fixed parameter, D3)
    ("GET", ep.SEARCH_DATASETS, {}, {"taxonomy": "vector", "limit": "1"}),
    ("GET", ep.SEARCH_DATASETS, {}, {"taxonomy": "vector", "limit": "5"}),
    ("GET", ep.SEARCH_DATASETS, {}, {"taxonomy": "vector", "limit": "5", "offset": "5"}),
    (
        "GET",
        ep.SEARCH_DATASETS,
        {},
        {"taxonomy": "geoimage", "limit": "2", "sort": "lastupdate", "dir": "desc"},
    ),
    ("GET", ep.SEARCH_DATASETS, {}, {"taxonomy": "file", "limit": "2"}),
    ("GET", ep.SEARCH_DATASETS, {}, {"title": "County Boundaries", "limit": "3"}),
    ("GET", ep.SEARCH_DATASETS, {}, {"title": "AIANNH", "limit": "2"}),  # duplicates (E8)
    ("GET", ep.SEARCH_DATASETS, {}, {"uuid": VECTOR_UUID, "limit": "1"}),
    ("GET", ep.SEARCH_DATASETS, {}, {"query": "lidar", "limit": "2"}),
    ("GET", ep.SEARCH_DATASETS, {}, {"box": ABQ_BOX, "taxonomy": "geoimage", "limit": "2"}),
    (
        "GET",
        ep.SEARCH_DATASETS,
        {},
        {"title": "New Mexico Address Points", "box": ABQ_BOX, "limit": "5"},
    ),  # 0 hits: box means "inside" (E6)
    ("GET", ep.SEARCH_DATASETS, {}, {"taxonomy": "vector", "start_time": "20260101", "limit": "2"}),
    ("GET", ep.SEARCH_DATASETS, {}, {"folders": ROOT_FOLDER, "taxonomy": "vector", "limit": "1"}),
    # An unknown gazetteer name: HTTP 520 with leaked internals (E11, E20), sanitized below.
    # (The projected-epsg search of E19 answered 200 on 2026-12-02, so it no longer pins a 520.)
    ("GET", ep.GAZETTEER, {"name": "nm_places"}, {"query": "x", "limit": "1"}),
    # M3 search shapes, exactly as rgis_search_datasets sends them
    ("GET", ep.SEARCH_DATASETS, {}, {"query": "lidar", "limit": "10"}),
    (
        "GET",
        ep.SEARCH_DATASETS,
        {},
        {"taxonomy": "vector", "sort": "lastupdate", "dir": "desc", "limit": "5"},
    ),
    ("GET", ep.SEARCH_DATASETS, {}, {"taxonomy": "geoimage", "box": BERNALILLO_BOX, "limit": "1"}),
    ("GET", ep.SEARCH_DATASETS, {}, {"query": "lidar", "taxonomy": "vector", "limit": "100"}),
    ("GET", ep.SEARCH_DATASETS, {}, {"query": "lidar", "taxonomy": "file", "limit": "100"}),
    (
        "GET",
        ep.SEARCH_DATASETS,
        {},
        {"query": "lidar", "taxonomy": "geoimage", "box": BERNALILLO_BOX, "limit": "1"},
    ),
    (
        "GET",
        ep.SEARCH_DATASETS,
        {},
        {"folders": PRISM_FOLDER, "sort": "lastupdate", "dir": "desc", "limit": "10"},
    ),
    ("GET", ep.SEARCH_DATASETS, {}, {"folders": PRISM_FOLDER, "limit": "1"}),
    ("GET", ep.SEARCH_DATASETS, {}, {"folders": SCAN_FOLDER, "limit": "1"}),
    # folders and categories
    ("GET", ep.FOLDERS, {}, {}),
    ("GET", ep.CATEGORIES, {}, {}),
    ("GET", ep.CATEGORIES, {}, {"node": "Climate"}),
    # gazetteers (E11)
    ("GET", ep.GAZETTEER, {"name": "nm_counties"}, {"query": "bernalillo", "limit": "5"}),
    ("GET", ep.GAZETTEER, {"name": "nm_counties"}, {"query": "Dona", "limit": "5"}),
    ("GET", ep.GAZETTEER, {"name": "nm_counties"}, {"query": "Doña", "limit": "5"}),
    ("GET", ep.GAZETTEER, {"name": "nm_quads"}, {"query": "albuquerque", "limit": "3"}),
    ("GET", ep.GAZETTEER, {"name": "nm_gnis"}, {"query": "Espanola", "limit": "3"}),
    ("GET", ep.GAZETTEER, {"name": "nm_gnis"}, {"query": "Espanola", "limit": "10"}),
    ("GET", ep.GAZETTEER, {"name": "nm_quads"}, {"query": "Albuquerque", "limit": "10"}),
    # records (E12)
    ("GET", ep.SERVICES, {"uuid": VECTOR_UUID}, {}),
    ("GET", ep.SERVICES, {"uuid": IMAGE_UUID}, {}),
    ("GET", ep.SERVICES, {"uuid": MISSING_UUID}, {}),  # HTML 404
    ("GET", ep.ATTRIBUTES, {"uuid": VECTOR_UUID}, {}),
    ("GET", ep.ATTRIBUTES, {"uuid": IMAGE_UUID}, {}),  # HTML 404 for imagery
    # metadata (E13): FGDC (the ISO document is 76 KB)
    ("GET", ep.METADATA, {"uuid": VECTOR_UUID, "standard": "FGDC-STD-001-1998", "fmt": "xml"}, {}),
    # WMS (E14)
    ("GET", ep.WMS, {"uuid": IMAGE_UUID}, _wms(REQUEST="GetCapabilities")),
    (
        "GET",
        ep.WMS,
        {"uuid": IMAGE_UUID},
        _wms(
            REQUEST="GetMap",
            LAYERS=IMAGE_LAYER,
            STYLES="",
            SRS="EPSG:4326",
            BBOX=NAIP_BOX,
            WIDTH="64",
            HEIGHT="64",
            FORMAT="image/png",
        ),
    ),
    # WFS (E16)
    ("GET", ep.WFS, {"uuid": VECTOR_UUID}, _wfs(REQUEST="GetCapabilities")),
    (
        "GET",
        ep.WFS,
        {"uuid": VECTOR_UUID},
        _wfs(REQUEST="DescribeFeatureType", TYPENAME=VECTOR_TYPENAME),
    ),
    (
        "GET",
        ep.WFS,
        {"uuid": VECTOR_UUID},
        _wfs(REQUEST="GetFeature", TYPENAME=VECTOR_TYPENAME, MAXFEATURES="2", BBOX=ABQ_BOX),
    ),
    # HTTP 200 ExceptionReport (E15)
    (
        "GET",
        ep.WFS,
        {"uuid": VECTOR_UUID},
        _wfs("2.0.0", REQUEST="GetFeature", TYPENAMES=VECTOR_TYPENAME, COUNT="1"),
    ),
    # M4 access, exactly as the tools send them
    ("GET", ep.WMS, {"uuid": VECTOR_UUID}, _wms(REQUEST="GetCapabilities")),
    ("GET", ep.SERVICES, {"uuid": COUNTY_UUID}, {}),
    ("GET", ep.WFS, {"uuid": COUNTY_UUID}, _wfs(REQUEST="GetCapabilities")),
    ("GET", ep.SERVICES, {"uuid": FILE_UUID}, {}),
    ("GET", ep.WMS, {"uuid": DOQQ_INDEX_UUID}, _wms(REQUEST="GetCapabilities")),
    ("GET", ep.WFS, {"uuid": DOQQ_INDEX_UUID}, _wfs(REQUEST="GetCapabilities")),
    ("GET", ep.WFS, {"uuid": ROADS_UUID}, _wfs(REQUEST="GetCapabilities")),
    (
        "GET",
        ep.WMS,
        {"uuid": VECTOR_UUID},
        _wms(
            REQUEST="GetMap",
            LAYERS=VECTOR_TYPENAME,
            STYLES="",
            SRS="EPSG:4326",
            BBOX=ABQ_MAP_BOX,
            WIDTH="128",
            HEIGHT="109",
            FORMAT="image/png",
        ),
    ),
    (
        "GET",
        ep.WMS,
        {"uuid": VECTOR_UUID},
        _wms(
            REQUEST="GetFeatureInfo",
            LAYERS=VECTOR_TYPENAME,
            QUERY_LAYERS=VECTOR_TYPENAME,
            STYLES="",
            SRS="EPSG:4326",
            BBOX=ABQ_MAP_BOX,
            WIDTH="128",
            HEIGHT="109",
            X="30",
            Y="38",
            INFO_FORMAT="application/vnd.ogc.gml",
            FEATURE_COUNT="5",
        ),
    ),
    (
        "GET",
        ep.WMS,
        {"uuid": IMAGE_UUID},
        _wms(
            REQUEST="GetMap",
            LAYERS=IMAGE_LAYER,
            STYLES="",
            SRS="EPSG:4326",
            BBOX="-109.097,33.1289,-107.637,34.6864",
            WIDTH="128",
            HEIGHT="165",
            FORMAT="image/png",
        ),
    ),
    (
        "GET",
        ep.WFS,
        {"uuid": VECTOR_UUID},
        _wfs(REQUEST="GetFeature", TYPENAME=VECTOR_TYPENAME, BBOX=ABQ_MAP_BOX, MAXFEATURES="5"),
    ),
    (
        "GET",
        ep.WFS,
        {"uuid": VECTOR_UUID},
        _wfs(
            REQUEST="GetFeature",
            TYPENAME=VECTOR_TYPENAME,
            BBOX=ABQ_MAP_BOX,
            MAXFEATURES="50",
            PROPERTYNAME="ADD_NUMBER,STR_NAME,msGeometry",
        ),
    ),
    (
        "GET",
        ep.WFS,
        {"uuid": COUNTY_UUID},
        _wfs(REQUEST="DescribeFeatureType", TYPENAME="tl_2020_35_county20"),
    ),
    (
        "GET",
        ep.WFS,
        {"uuid": ROADS_UUID},
        _wfs(
            REQUEST="GetFeature",
            TYPENAME="NM911_RCL_202611",
            BBOX="-106.652,35.084,-106.648,35.087",
            MAXFEATURES="3",
        ),
    ),
    (
        "GET",
        ep.WFS,
        {"uuid": DOQQ_INDEX_UUID},
        _wfs(
            REQUEST="GetFeature",
            TYPENAME="g_2003usgsdoqqindex",
            BBOX="-105.525,32.475,-105.475,32.525",
            MAXFEATURES="10",
        ),
    ),
    (
        "HEAD",
        ep.DOWNLOAD,
        {"uuid": VECTOR_UUID, "name": VECTOR_TYPENAME, "kind": "original", "ext": "zip"},
        {},
    ),
    (
        "GET",
        ep.WFS,
        {"uuid": COUNTY_UUID},
        _wfs(
            REQUEST="GetFeature",
            TYPENAME="tl_2020_35_county20",
            BBOX=ABQ_MAP_BOX,
            MAXFEATURES="5",
            PROPERTYNAME="NAME20,GEOID20",
        ),
    ),  # attributes only: no geometry property requested
    # M5: a quarter-quad imagery record for the STAC crosswalk golden tests (DESIGN.md 6).
    # Imagery inside one 7.5' quad (Albuquerque West, padded): quarter-quad tiles among them.
    (
        "GET",
        ep.SEARCH_DATASETS,
        {},
        {"box": "-106.76,34.99,-106.615,35.135", "taxonomy": "geoimage", "limit": "10"},
    ),
    # v0.2 PLSS (BLM CadNSDI 2021 on RGIS): township and section layers (D7 names)
    ("GET", ep.WFS, {"uuid": PLSS_TOWNSHIP_UUID}, _wfs(REQUEST="GetCapabilities")),
    ("GET", ep.WFS, {"uuid": PLSS_SECTION_UUID}, _wfs(REQUEST="GetCapabilities")),
    # One township and one section near Albuquerque, all attributes and geometry.
    (
        "GET",
        ep.WFS,
        {"uuid": PLSS_TOWNSHIP_UUID},
        _wfs(REQUEST="GetFeature", TYPENAME="PLSSTownship", BBOX=PLSS_SAMPLE_BOX, MAXFEATURES="1"),
    ),
    (
        "GET",
        ep.WFS,
        {"uuid": PLSS_SECTION_UUID},
        _wfs(
            REQUEST="GetFeature",
            TYPENAME="PLSSFirstDivision",
            BBOX=PLSS_SAMPLE_BOX,
            MAXFEATURES="1",
        ),
    ),
    # Township count (WFS 1.1.0 resultType=hits, whole layer).
    (
        "GET",
        ep.WFS,
        {"uuid": PLSS_TOWNSHIP_UUID},
        _wfs("1.1.0", REQUEST="GetFeature", TYPENAME="PLSSTownship", RESULTTYPE="hits"),
    ),
    # v0.2 WFS 1.1.0 paging (D6): STARTINDEX base and axis order against a 1.0.0 slice.
    (
        "GET",
        ep.WFS,
        {"uuid": VECTOR_UUID},
        _wfs(
            "1.1.0",
            REQUEST="GetFeature",
            TYPENAME=VECTOR_TYPENAME,
            BBOX=ABQ_BOX,
            MAXFEATURES="7",
            STARTINDEX="4",
        ),
    ),
    (
        "GET",
        ep.WFS,
        {"uuid": VECTOR_UUID},
        _wfs(REQUEST="GetFeature", TYPENAME=VECTOR_TYPENAME, BBOX=ABQ_BOX, MAXFEATURES="11"),
    ),
    # Opt-in count inside a box on a ~1M-feature layer.
    (
        "GET",
        ep.WFS,
        {"uuid": VECTOR_UUID},
        _wfs(
            "1.1.0", REQUEST="GetFeature", TYPENAME=VECTOR_TYPENAME, BBOX=ABQ_BOX, RESULTTYPE="hits"
        ),
    ),
    # Attributes-only paging on the county layer: 1.0.0 page 1, 1.1.0 page 2.
    (
        "GET",
        ep.WFS,
        {"uuid": COUNTY_UUID},
        _wfs(
            REQUEST="GetFeature",
            TYPENAME="tl_2020_35_county20",
            BBOX=COUNTIES_BOX,
            MAXFEATURES="2",
            PROPERTYNAME="NAME20,GEOID20",
        ),
    ),
    (
        "GET",
        ep.WFS,
        {"uuid": COUNTY_UUID},
        _wfs(
            "1.1.0",
            REQUEST="GetFeature",
            TYPENAME="tl_2020_35_county20",
            BBOX=COUNTIES_BOX,
            MAXFEATURES="4",
            STARTINDEX="1",
            PROPERTYNAME="NAME20,GEOID20",
        ),
    ),
    # 1.1.0 baselines from STARTINDEX=0, to read the index base (1.0.0 orders differently).
    (
        "GET",
        ep.WFS,
        {"uuid": COUNTY_UUID},
        _wfs(
            "1.1.0",
            REQUEST="GetFeature",
            TYPENAME="tl_2020_35_county20",
            BBOX=COUNTIES_BOX,
            MAXFEATURES="8",
            STARTINDEX="0",
            PROPERTYNAME="NAME20,GEOID20",
        ),
    ),
    (
        "GET",
        ep.WFS,
        {"uuid": VECTOR_UUID},
        _wfs(
            "1.1.0",
            REQUEST="GetFeature",
            TYPENAME=VECTOR_TYPENAME,
            BBOX=ABQ_BOX,
            MAXFEATURES="11",
            STARTINDEX="0",
        ),
    ),
    # v0.2 WFS fallback: the feature stream, always with a small limit (E18).
    ("GET", ep.STREAM, {"uuid": VECTOR_UUID, "fmt": "geojson"}, {"limit": "3"}),
    ("GET", ep.STREAM, {"uuid": VECTOR_UUID, "fmt": "geojson"}, {"limit": "3", "offset": "2"}),
    ("GET", ep.STREAM, {"uuid": LEGACY_UUID, "fmt": "geojson"}, {"limit": "3"}),
    # E30 bug evidence (recorded 2026-12-06 on the relocated host): the PLSS section probe
    # and window WITH PROPERTYNAME=FRSTDIVID,msGeometry, as the tool sent them before the
    # workaround (and still does with upstream.wfs_propertyname on). Both answer HTTP 520
    # with a 'utf-8' codec error; kept as evidence of the bug, not used by the default path.
    (
        "GET",
        ep.WFS,
        {"uuid": PLSS_SECTION_UUID},
        section_params(
            "PLSSFirstDivision",
            section_probe_box(PLSS_E30_EVIDENCE_BOX, PLSS_TEST_SECTION),
            PROBE_MAX_FEATURES,
            propertyname=True,
        ),
    ),
    (
        "GET",
        ep.WFS,
        {"uuid": PLSS_SECTION_UUID},
        section_params(
            "PLSSFirstDivision",
            section_window_box(PLSS_E30_EVIDENCE_BOX, PLSS_TEST_SECTION),
            WINDOW_MAX_FEATURES,
            propertyname=True,
        ),
    ),
    # v0.2 PLSS section lookup of "T10N R4E S15" exactly as rgis_resolve_place sends it by
    # default (upstream.wfs_propertyname off, no PROPERTYNAME, E30): the probe (central
    # third of the computed section cell), then the 3 x 3-cell window. Full attributes.
    (
        "GET",
        ep.WFS,
        {"uuid": PLSS_SECTION_UUID},
        section_params(
            "PLSSFirstDivision",
            section_probe_box(PLSS_TEST_TOWNSHIP_BOX, PLSS_TEST_SECTION),
            PROBE_MAX_FEATURES,
        ),
    ),
    (
        "GET",
        ep.WFS,
        {"uuid": PLSS_SECTION_UUID},
        section_params(
            "PLSSFirstDivision",
            section_window_box(PLSS_TEST_TOWNSHIP_BOX, PLSS_TEST_SECTION),
            WINDOW_MAX_FEATURES,
        ),
    ),
]

EXTENSIONS = {
    "application/json": "json",
    "text/html": "html",
    "text/plain": "txt",
    "text/xml": "xml",
    "application/xml": "xml",
    "application/vnd.ogc.wms_xml": "xml",
    "application/vnd.ogc.se_xml": "xml",
    "image/png": "png",
}
BINARY = frozenset({"image/png"})
HEAD_HEADERS = ("content-length", "last-modified")


# ---------------------------------------------------------------------- scenarios


def record_base() -> str:
    """The base recordings are made against: the configured ``upstream.base_url``."""
    return load_config().upstream.base_url


def scenario_url(route: ep.Route, parts: dict[str, str], base: str = BASE) -> str:
    return base + route.path(**parts)


def scenario_request(scenario: Scenario, base: str = BASE) -> httpx.Request:
    method, route, parts, query = scenario
    params = [*route.fixed_params, *query.items()]
    return httpx.Request(method, scenario_url(route, parts, base), params=params)


def scenario_keys() -> Iterator[str]:
    for scenario in SCENARIOS:
        request = scenario_request(scenario)
        yield canonical_key(request.method, request.url)


#: Scenarios not recorded yet (empty: everything is recorded). ``record --add`` records new
#: scenarios; list their keys here meanwhile (``test_every_scenario_is_recorded`` tolerates
#: only these keys).
PENDING_KEYS: frozenset[str] = frozenset()


# ---------------------------------------------------------------------- transforms


def leaks(text: str) -> list[str]:
    return [p.pattern for p in LEAK_PATTERNS if p.search(text)]


def _cut_descriptions(payload: Any) -> bool:
    cut = False
    rows = payload.get("results") if isinstance(payload, dict) else None
    for row in rows if isinstance(rows, list) else []:
        desc = row.get("description") if isinstance(row, dict) else None
        if isinstance(desc, str) and len(desc) > DESC_CHARS:
            row["description"] = desc[:DESC_CHARS].rstrip() + "…"
            cut = True
    return cut


def transform(status: int, content_type: str | None, body: bytes) -> tuple[bytes, str | None]:
    """Make one response safe and small; returns (body, description of what changed)."""
    if content_type in BINARY:
        return body, None
    text = body.decode("utf-8", "replace")
    if status >= 400:
        return sanitize(text).encode("utf-8"), "sanitized (DESIGN.md D11)"
    if content_type == "application/json":
        try:
            payload = json.loads(text)
        except ValueError:
            return body, None  # stored as it came (pins non-JSON answers)
        note = (
            f"descriptions cut to {DESC_CHARS} characters" if _cut_descriptions(payload) else None
        )
        return json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode(), note
    return body, None


# ---------------------------------------------------------------------- check


def _allowed(key: str) -> bool:
    method, _, rest = key.partition(" ")
    if method not in ("GET", "HEAD"):
        return False
    try:
        ep.check_url(method, "https://" + rest)
    except ep.EndpointRefused:
        return False
    return True


def _canonical(key: str) -> bool:
    """The key names its base in the canonical form (:data:`BASE`)."""
    return key.partition(" ")[2].startswith(BASE.removeprefix("https://"))


def _host_problem(entry: dict[str, Any]) -> str | None:
    host = entry.get("host")
    if not isinstance(host, str) or host not in ep.ALLOWED_PATHS:
        return f"manifest: no allow-listed recording host for {entry['key'][:90]}"
    return None


def check(directory: Path = FIXTURES) -> list[str]:
    problems: list[str] = []
    manifest_path = directory / "manifest.json"
    if not manifest_path.exists():
        return [f"{manifest_path.name}: missing"]
    entries = json.loads(manifest_path.read_text(encoding="utf-8"))
    referenced: set[str] = set()
    for entry in entries:
        if not _allowed(entry["key"]):
            problems.append(f"manifest: not an allow-listed GET/HEAD: {entry['key'][:90]}")
        elif not _canonical(entry["key"]):
            problems.append(f"manifest: key not on the canonical base: {entry['key'][:90]}")
        if (problem := _host_problem(entry)) is not None:
            problems.append(problem)
        if entry.get("file"):
            referenced.add(entry["file"])
            if not (directory / entry["file"]).exists():
                problems.append(f"manifest: {entry['file']} is missing")
    manifest_text = manifest_path.read_text(encoding="utf-8")
    for pattern in leaks(manifest_text):
        problems.append(f"manifest.json: upstream leak /{pattern}/")
    total = 0
    for path in sorted(p for p in directory.rglob("*") if p.is_file()):
        rel = path.relative_to(directory)
        if "_raw" in rel.parts and directory == FIXTURES:
            continue
        size = path.stat().st_size
        total += size
        name = str(rel)
        if size > MAX_FIXTURE_BYTES:
            problems.append(f"{name}: {size} bytes > {MAX_FIXTURE_BYTES}")
        if path.suffix != ".png":
            for pattern in leaks(path.read_text(encoding="utf-8", errors="replace")):
                problems.append(f"{name}: upstream leak /{pattern}/")
        if path.name != "manifest.json" and name not in referenced:
            problems.append(f"{name}: not referenced by the manifest")
    if total > MAX_TOTAL_BYTES:
        problems.append(f"fixtures total {total} bytes > {MAX_TOTAL_BYTES}")
    return problems


# ---------------------------------------------------------------------- recording


def _folder(path: str) -> str:
    rel = path.split(BASE.removeprefix("https://"), 1)[-1].split("/apps/rgis/", 1)[-1]
    if rel.startswith("search/nm_"):
        return "gazetteer"
    if rel.startswith("search/"):
        return "search"
    if rel.startswith("folders"):
        return "folders"
    if "/services/ogc/" in rel:
        return rel.rsplit("/", 1)[-1]
    if "/metadata/" in rel:
        return "metadata"
    if re.search(r"/dataset\.[a-z]+$", rel):
        return "stream"
    if rel.endswith(("services.json", "attributes.json")):
        return "records"
    return "downloads"


def fixture_name(key: str, status: int, content_type: str | None) -> str:
    """``<family>/<readable slug>_<status>_<hash>.<ext>``."""
    rest = key.split(" ", 1)[1]
    path, _, query = rest.partition("?")
    tail = path.rsplit("/", 1)[-1]
    operation = re.search(r"(?i)(?:^|&)request=([A-Za-z]+)", query)
    label = f"{tail}_{operation.group(1) if operation else ''}"
    slug = re.sub(r"[^A-Za-z0-9]+", "_", label).strip("_")[-50:]
    digest = hashlib.sha1(key.encode(), usedforsecurity=False).hexdigest()[:8]
    ext = EXTENSIONS.get(content_type or "", "txt")
    return f"{_folder(path)}/{slug or 'root'}_{status}_{digest}.{ext}"


def _find_download(payload: Any, uuid: str, base: str = BASE) -> str | None:
    """A download URL of ``uuid`` from a services.json body (never fetched, only HEAD).

    The link may name any allow-listed GSToRE base; it is rebuilt on ``base`` (the one
    being recorded against).
    """
    stack = [payload]
    while stack:
        item = stack.pop()
        if isinstance(item, dict):
            stack.extend(item.values())
        elif isinstance(item, list):
            stack.extend(item)
        elif isinstance(item, str) and ".original." in item:
            split = ep.split_base(item)
            if split is not None and split[1].startswith(f"datasets/{uuid}/"):
                return base + split[1]
    return None


async def _record(
    out: Path, skip: frozenset[str] = frozenset(), base: str = BASE
) -> dict[str, dict[str, Any]]:
    entries: dict[str, dict[str, Any]] = {}
    sent = 0
    async with httpx.AsyncClient(
        headers={"User-Agent": user_agent("fixture-recorder")},
        timeout=httpx.Timeout(60.0, connect=15.0),
        follow_redirects=False,
    ) as client:
        queue: list[httpx.Request] = [scenario_request(s, base) for s in SCENARIOS]
        image_services_key = canonical_key(
            "GET", httpx.URL(scenario_url(ep.SERVICES, {"uuid": IMAGE_UUID}, base))
        )
        while queue:
            request = queue.pop(0)
            key = canonical_key(request.method, request.url)
            if key in skip:
                continue
            ep.check_url(request.method, str(request.url))  # raises EndpointRefused
            if sent >= MAX_REQUESTS:
                raise SystemExit(f"request budget of {MAX_REQUESTS} exhausted")
            sent += 1
            response = await client.send(request)
            await asyncio.sleep(PACE_S)
            content_type = (response.headers.get("content-type") or "").split(";")[0].strip()
            entry: dict[str, Any] = {
                "key": key,
                "host": request.url.host,
                "status": response.status_code,
                "contentType": content_type or None,
            }
            if request.method == "HEAD":
                entry["headers"] = {
                    h: response.headers[h] for h in HEAD_HEADERS if h in response.headers
                }
            body, note = transform(response.status_code, content_type or None, response.content)
            if note:
                entry["transform"] = note
            if body:
                name = fixture_name(key, response.status_code, content_type or None)
                target = out / name
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(body)
                entry["file"] = name
            entries[key] = entry
            print(f"  {response.status_code} {key[:140]}")
            if key == image_services_key and response.status_code == 200:
                link = _find_download(response.json(), IMAGE_UUID, base)
                if link:
                    queue.append(httpx.Request("HEAD", link))
                else:
                    print("  (no original download link found; HEAD scenario skipped)")
    return entries


def _write_manifest(directory: Path, entries: dict[str, dict[str, Any]]) -> None:
    (directory / "manifest.json").write_text(
        json.dumps([entries[k] for k in sorted(entries)], indent=1, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )


def _promote(entries: dict[str, dict[str, Any]], *, merge: bool) -> int:
    staged = FIXTURES.parent / "_staged_fixtures"
    if staged.exists():
        shutil.rmtree(staged)
    if merge:
        shutil.copytree(FIXTURES, staged, ignore=shutil.ignore_patterns("_raw"))
        entries = {**load_manifest(), **entries}
    else:
        staged.mkdir()
    for child in RAW.rglob("*"):
        if child.is_file():
            target = staged / child.relative_to(RAW)
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(child, target)
    _write_manifest(staged, entries)
    problems = check(staged)
    if problems:
        for problem in problems:
            print("FIXTURE:", problem)
        print(f"{len(problems)} problem(s); recordings left in {RAW} and NOT promoted")
        shutil.rmtree(staged)
        return 1
    if FIXTURES.exists():
        shutil.rmtree(FIXTURES)
    shutil.move(str(staged), FIXTURES)
    print(f"promoted {len(entries)} recordings to {FIXTURES}")
    return 0


def record(add: bool) -> int:
    skip = frozenset(load_manifest()) if add else frozenset()
    if RAW.exists():
        shutil.rmtree(RAW)
    RAW.mkdir(parents=True)
    base = record_base()
    print(f"recording against {base} (GET/HEAD only, {PACE_S:.0f} request/s):")
    entries = asyncio.run(_record(RAW, skip, base))
    _write_manifest(RAW, entries)  # kept, so a failed promotion can be retried offline
    if not entries:
        shutil.rmtree(RAW)
        print("nothing to record")
        return 0
    code = _promote(entries, merge=add)
    if code == 0 and RAW.exists():
        shutil.rmtree(RAW)
    return code


def promote(add: bool) -> int:
    """Promote ``tests/fixtures/_raw`` again (after fixing a check failure), no network."""
    raw_manifest = RAW / "manifest.json"
    if not raw_manifest.exists():
        print(f"{raw_manifest} is missing; record first")
        return 1
    entries = load_manifest(raw_manifest)
    code = _promote(entries, merge=add)
    if code == 0 and RAW.exists():
        shutil.rmtree(RAW)
    return code


def list_scenarios() -> int:
    for key in scenario_keys():
        print(key)
    return 0


COMMANDS: dict[str, Callable[[list[str]], int]] = {
    "check": lambda _a: _report(check()),
    "list": lambda _a: list_scenarios(),
    "record": lambda a: record("--add" in a),
    "promote": lambda a: promote("--add" in a),
}


def _report(problems: list[str]) -> int:
    for problem in problems:
        print("FIXTURE:", problem)
    print(f"{len(problems)} problem(s)")
    return 1 if problems else 0


def main(argv: list[str]) -> int:
    if not argv or argv[0] in ("-h", "--help") or argv[0] not in COMMANDS:
        print(__doc__)
        return 0 if not argv or argv[0] in ("-h", "--help") else 2
    return COMMANDS[argv[0]](argv[1:])


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
