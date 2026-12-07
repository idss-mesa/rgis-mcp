"""PLSS resolution (v0.2): the parser, grid math, township snapshot, live section lookup.

Townships come from a small table injected with monkeypatch: the one real row recorded
in the v0.2 facts (T10N R4E NMPM, from its feature ``gml:boundedBy``) plus clearly
synthetic rows (other meridians and duplicate surveys placed at made-up boxes). Section
lookups are served the recorded First Division sample (section 15 of T10N R4E) or
synthetic GetFeature bodies through ``router.add``; no request leaves the test.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any
from urllib.parse import parse_qsl, urlsplit

import pytest

from rgis_mcp.access.gml import GmlError
from rgis_mcp.access.ogc_fetch import fmt_bbox, wfs_capabilities_params
from rgis_mcp.access.services import fmt_bbox as services_fmt_bbox
from rgis_mcp.access.services import wfs_capabilities
from rgis_mcp.errors import ToolError
from rgis_mcp.places import plss
from rgis_mcp.places.plss import (
    PlssError,
    PlssRef,
    aliquot_box,
    build_table,
    decode_plssid,
    encode_plssid,
    match_townships,
    parse_frstdivid,
    parse_plss,
    place_label,
    section_cell,
    section_cell_index,
    section_id,
    section_probe_box,
    section_window_box,
)
from rgis_mcp.places.plss_wfs import (
    PROBE_MAX_FEATURES,
    WINDOW_MAX_FEATURES,
    match_section,
    section_params,
)
from rgis_mcp.places.resolve import (
    PLSS_UNAVAILABLE,
    TRIBAL_ALIASES,
    counties,
    split_kind,
    tribal_areas,
)
from rgis_mcp.server import RgisServer
from rgis_mcp.snapshots import snapshot_exists
from scripts import record_fixtures as rf
from tests.fixture_router import (
    BASE,
    FIXTURES,
    VECTOR_UUID,
    Call,
    FixtureRouter,
    Reply,
    key_for,
)
from tests.helpers import call_err, call_ok

#: T10N R4E NMPM as recorded (v02 facts): feature gml:boundedBy of the township sample.
REAL_ID = "NM230100N0040E0"
REAL_BOX = (-106.568799, 35.042578, -106.462556, 35.130765)  # BLM CadNSDI snapshot
#: Section 15 of T10N R4E as recorded (A7 sample).
SECTION_15_BOX = (-106.515488, 35.086504, -106.497686, 35.10134)
SECTION_URL = BASE + f"datasets/{plss.SECTION_UUID}/services/ogc/wfs"

#: Synthetic rows (made-up boxes; only the PLSSID layout is real).
SYNTHETIC_ROWS = [
    [REAL_ID, "10N 4E", "23", *REAL_BOX],
    ["NM220100N0040E0", "10N 4E", "22", -108.9, 36.5, -108.8, 36.59],  # Navajo Meridian
    ["NM230190S0150W0", "19S 15W", "23", -108.0, 32.6, -107.9, 32.69],
    ["NM230190S0150W1", "19S 15W", "23", -108.1, 32.6, -108.0, 32.69],  # duplicate survey
    ["NM230102N0040E0", "10 1/2N 4E", "23", -106.6, 35.2, -106.5, 35.25],  # half township
    ["NOT-A-PLSSID", "x", "23", -106.0, 35.0, -105.9, 35.1],  # skipped
    ["NM230200N0040E0", "20N 4E", "23", 10.0, 10.0, 11.0, 11.0],  # outside NM: skipped
]


def synthetic_table() -> plss.PlssTable:
    table = build_table(SYNTHETIC_ROWS, retrieved="2026-12-05", source="synthetic")
    return plss.PlssTable(
        table.by_id, table.by_trs, table.retrieved, table.source, table.meridians, {"hits": 5}
    )


@pytest.fixture
def table(monkeypatch: pytest.MonkeyPatch) -> plss.PlssTable:
    t = synthetic_table()
    monkeypatch.setattr(plss, "townships", lambda: t)
    return t


def recorded_body(name: str) -> bytes:
    return (FIXTURES / "wfs" / name).read_bytes()


def section_sample() -> bytes:
    """The recorded A7 GetFeature: one feature, section 15 of T10N R4E, with geometry."""
    key = key_for(
        "GET",
        SECTION_URL,
        {
            "SERVICE": "WFS",
            "VERSION": "1.0.0",
            "REQUEST": "GetFeature",
            "TYPENAME": "PLSSFirstDivision",
            "BBOX": rf.PLSS_SAMPLE_BOX,
            "MAXFEATURES": "1",
        },
    )
    entry = FixtureRouter().manifest[key]
    return (FIXTURES / entry["file"]).read_bytes()


def gml(features: list[tuple[str, tuple[float, float, float, float]]]) -> bytes:
    """A synthetic WFS 1.0.0 FeatureCollection of sections (FRSTDIVID + polygon)."""
    members = []
    for frstdivid, (w, s, e, n) in features:
        members.append(
            "<gml:featureMember><ms:PLSSFirstDivision>"
            f"<gml:boundedBy><gml:Box><gml:coordinates>{w},{s} {e},{n}</gml:coordinates>"
            "</gml:Box></gml:boundedBy><ms:msGeometry><gml:Polygon><gml:outerBoundaryIs>"
            f"<gml:LinearRing><gml:coordinates>{w},{s} {e},{s} {e},{n} {w},{n} {w},{s}"
            "</gml:coordinates></gml:LinearRing></gml:outerBoundaryIs></gml:Polygon>"
            f"</ms:msGeometry><ms:FRSTDIVID>{frstdivid}</ms:FRSTDIVID>"
            "</ms:PLSSFirstDivision></gml:featureMember>"
        )
    return (
        '<?xml version="1.0" encoding="ISO-8859-1"?>'
        '<wfs:FeatureCollection xmlns:ms="http://mapserver.gis.umn.edu/mapserver" '
        'xmlns:wfs="http://www.opengis.net/wfs" xmlns:gml="http://www.opengis.net/gml">'
        + "".join(members)
        + "</wfs:FeatureCollection>"
    ).encode("latin-1")


def probe_key(section: int = 15, box: tuple[float, float, float, float] = REAL_BOX) -> str:
    params = section_params(
        "PLSSFirstDivision", section_probe_box(box, section), PROBE_MAX_FEATURES
    )
    return key_for("GET", SECTION_URL, params)


def window_key(section: int = 15, box: tuple[float, float, float, float] = REAL_BOX) -> str:
    params = section_params(
        "PLSSFirstDivision", section_window_box(box, section), WINDOW_MAX_FEATURES
    )
    return key_for("GET", SECTION_URL, params)


def xml(body: bytes) -> Reply:
    return Reply(200, body, "application/xml")


# ---------------------------------------------------------------------- parser


def ref(twp: int, td: str, rng: int, rd: str, **kw: Any) -> PlssRef:
    return PlssRef(twp=twp, twp_dir=td, rng=rng, rng_dir=rd, **kw)  # type: ignore[arg-type]


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("T10N R4E", ref(10, "N", 4, "E")),
        ("t10n r4e", ref(10, "N", 4, "E")),
        ("T10N R4E S15", ref(10, "N", 4, "E", section=15)),
        ("T 10 N, R 4 E, Sec. 15", ref(10, "N", 4, "E", section=15)),
        ("T.10N., R.4E., Sec. 15", ref(10, "N", 4, "E", section=15)),
        ("Township 10 North Range 4 East Section 15", ref(10, "N", 4, "E", section=15)),
        ("Section 15, Township 10 North, Range 4 East", ref(10, "N", 4, "E", section=15)),
        ("10N 4E", ref(10, "N", 4, "E")),
        ("19s15w", ref(19, "S", 15, "W")),
        ("10N 4E 15", ref(10, "N", 4, "E", section=15)),
        ("T10N R04E S15 NMPM", ref(10, "N", 4, "E", section=15, meridian="23")),
        ("T010N R004E", ref(10, "N", 4, "E")),
        ("Sec 15 T10N R4E N.M.P.M.", ref(10, "N", 4, "E", section=15, meridian="23")),
        ("T10N R4E New Mexico Principal Meridian", ref(10, "N", 4, "E", meridian="23")),
        ("T10N R4E, New Mexico Meridian", ref(10, "N", 4, "E", meridian="23")),
        ("T10N R4E Navajo", ref(10, "N", 4, "E", meridian="22")),
        ("T10N R4E Navajo Meridian", ref(10, "N", 4, "E", meridian="22")),
        ("T10N R4E Gila and Salt River Meridian", ref(10, "N", 4, "E", meridian="14")),
        ("T10N R4E PM 22", ref(10, "N", 4, "E", meridian="22")),
        ("Township 19 South Range 15 West", ref(19, "S", 15, "W")),
        ("§ 15 T10N R4E", ref(10, "N", 4, "E", section=15)),
        ("T10N R4E S15, New Mexico", ref(10, "N", 4, "E", section=15)),
        ("NE4 S15 T10N R4E", ref(10, "N", 4, "E", section=15, aliquot=("NE",))),
        ("NE1/4 SW1/4 Sec 15 T10N R4E", ref(10, "N", 4, "E", section=15, aliquot=("NE", "SW"))),
        ("NESW S15 T10N R4E", ref(10, "N", 4, "E", section=15, aliquot=("NE", "SW"))),
        ("NW4SE4 S15 T10N R4E", ref(10, "N", 4, "E", section=15, aliquot=("NW", "SE"))),
        ("NE¼ S15 T10N R4E", ref(10, "N", 4, "E", section=15, aliquot=("NE",))),
        (
            "NE 1/4 of the SW 1/4 of Section 15, T10N, R4E",
            ref(10, "N", 4, "E", section=15, aliquot=("NE", "SW")),
        ),
        ("N2 S15 T10N R4E", ref(10, "N", 4, "E", section=15, aliquot=("N",))),
        ("N/2 Sec 15 T10N R4E", ref(10, "N", 4, "E", section=15, aliquot=("N",))),
        ("S2 S15 T10N R4E", ref(10, "N", 4, "E", section=15, aliquot=("S",))),
        ("E2NE4 Sec 15 T10N R4E", ref(10, "N", 4, "E", section=15, aliquot=("E", "NE"))),
        ("T10 1/2N R4E", ref(10, "N", 4, "E", twp_frac=2)),
        ("NM230100N0040E0", ref(10, "N", 4, "E", meridian="23", plssid=REAL_ID)),
        (
            "NM230100N0040E0SN150",
            ref(10, "N", 4, "E", meridian="23", plssid=REAL_ID, section=15, section_dup=0),
        ),
    ],
)
def test_parser_table(text: str, expected: PlssRef) -> None:
    assert parse_plss(text) == expected
    assert parse_plss(text, strict=True) == expected


@pytest.mark.parametrize(
    "text",
    [
        "Albuquerque",
        "35106-A5",
        "US 550",
        "NM 14",
        "I-25",
        "Section 8 housing",
        "T10N",
        "R4E",
        "S15",
        "10N",
        "T10N R4E S37",
        "T10N R4E S0",
        "T0N R4E",
        "T10N R4E Sandia Peak",
        "NE4 T10N R4E",
        "N2 NE4 SW4 S15 T10N R4E",
        "",
    ],
)
def test_not_plss_in_auto(text: str) -> None:
    assert parse_plss(text) is None


def test_no_place_name_parses_as_plss() -> None:
    names = [name for name, _box in counties().values()]
    names += [a.name for a in tribal_areas()] + [a.short for a in tribal_areas()]
    names += list(TRIBAL_ALIASES)
    assert [n for n in names if parse_plss(n) is not None] == []


@pytest.mark.parametrize(
    ("text", "message"),
    [
        ("T10N R4E S37", "Section 37"),
        ("T10N R4E S0", "Section 0"),
        ("N2 NE4 SW4 S15 T10N R4E", "two aliquot"),
        ("NE4 T10N R4E", "need a section"),
        ("T10N S15", "township and a range"),
        ("T0N R4E", "1 to 99"),
        ("NM230000N0040E0", "1 to 99"),
    ],
)
def test_strict_errors(text: str, message: str) -> None:
    with pytest.raises(PlssError, match=message):
        parse_plss(text, strict=True)


def test_strict_keeps_leftover_words() -> None:
    parsed = parse_plss("T10N R4E near Sandia Peak", strict=True)
    assert parsed is not None and parsed.ignored == "near sandia peak"
    assert parse_plss("Albuquerque", strict=True) is None


# ---------------------------------------------------------------------- codec, grid math


def test_plssid_codec_and_labels(table: plss.PlssTable) -> None:
    for plssid, twp in table.by_id.items():
        d = decode_plssid(plssid)
        assert d is not None
        assert (
            encode_plssid(
                d["meridian"],
                d["twp"],
                d["twp_dir"],
                d["rng"],
                d["rng_dir"],
                twp_frac=d["twp_frac"],
                rng_frac=d["rng_frac"],
                dup=d["dup"],
            )
            == plssid
        )
        assert twp.meridian == plssid[2:4]
    assert set(table.by_id) == {r[0] for r in SYNTHETIC_ROWS[:5]}
    assert table.meridians == {"22": 1, "23": 4}
    real = table.by_id[REAL_ID]
    assert place_label(real) == "T10N R4E, New Mexico Principal Meridian"
    assert place_label(real, 15) == "T10N R4E S15, New Mexico Principal Meridian"
    assert (
        place_label(real, 15, ("NE", "SW"))
        == "T10N R4E S15 NE1/4 SW1/4, New Mexico Principal Meridian"
    )
    assert place_label(table.by_id["NM230102N0040E0"]).startswith("T10 1/2N R4E")
    assert place_label(table.by_id["NM230190S0150W1"]).endswith("(duplicate survey 1)")
    assert plss.meridian_name("99") == "Meridian 99"
    assert section_id(REAL_ID, 15) == "NM230100N0040E0SN150"
    assert parse_frstdivid("NM230100N0040E0SN150") == (REAL_ID, 15, 0)
    assert parse_frstdivid("NM230100N0040E0SN371") is None
    assert parse_frstdivid("NM230100N0040E0QQ150") is None
    assert decode_plssid("nm230100n0040e0") is None


def test_section_numbering_is_boustrophedon() -> None:
    grid = [[0] * 6 for _ in range(6)]
    for sec in range(1, 37):
        row, col = section_cell_index(sec)
        grid[row][col] = sec
    assert grid == [
        [6, 5, 4, 3, 2, 1],
        [7, 8, 9, 10, 11, 12],
        [18, 17, 16, 15, 14, 13],
        [19, 20, 21, 22, 23, 24],
        [30, 29, 28, 27, 26, 25],
        [31, 32, 33, 34, 35, 36],
    ]
    with pytest.raises(ValueError):
        section_cell_index(37)


def test_section_boxes_on_a_synthetic_township() -> None:
    box = (0.0, 0.0, 6.0, 6.0)
    assert section_cell(box, 1) == (5.0, 5.0, 6.0, 6.0)
    assert section_cell(box, 6) == (0.0, 5.0, 1.0, 6.0)
    assert section_cell(box, 36) == (5.0, 0.0, 6.0, 1.0)
    assert section_cell(box, 15) == (3.0, 3.0, 4.0, 4.0)
    assert section_probe_box(box, 15) == pytest.approx((3 + 1 / 3, 3 + 1 / 3, 4 - 1 / 3, 4 - 1 / 3))
    assert section_window_box(box, 15) == (2.0, 2.0, 5.0, 5.0)
    assert section_window_box(box, 1) == (4.0, 4.0, 6.0, 6.0)  # clamped at the corner
    assert section_window_box(box, 31) == (0.0, 0.0, 2.0, 2.0)


def test_computed_section_15_is_close_to_the_served_polygon() -> None:
    cell = section_cell(REAL_BOX, 15)
    assert cell == pytest.approx(SECTION_15_BOX, abs=0.0005)
    w, s, e, n = section_probe_box(REAL_BOX, 15)
    sw, ss_, se, sn = SECTION_15_BOX
    assert sw < w < e < se and ss_ < s < n < sn  # the probe lies inside the real section


def test_aliquot_boxes() -> None:
    box = (0.0, 0.0, 4.0, 4.0)
    assert aliquot_box(box, ("NE",)) == (2.0, 2.0, 4.0, 4.0)
    assert aliquot_box(box, ("N",)) == (0.0, 2.0, 4.0, 4.0)
    assert aliquot_box(box, ("W",)) == (0.0, 0.0, 2.0, 4.0)
    # NW quarter of the SE quarter: right to left.
    assert aliquot_box(box, ("NW", "SE")) == (2.0, 1.0, 3.0, 2.0)
    assert aliquot_box(box, ("SE", "NW")) == (1.0, 2.0, 2.0, 3.0)
    assert aliquot_box(box, ("E", "NE")) == (3.0, 2.0, 4.0, 4.0)
    assert aliquot_box(box, ()) == box


def test_fmt_bbox_is_shared() -> None:
    assert (
        fmt_bbox(REAL_BOX)
        == services_fmt_bbox(REAL_BOX)
        == "-106.568799,35.042578,-106.462556,35.130765"
    )


# ---------------------------------------------------------------------- township matching


def test_meridian_and_duplicate_ranking(table: plss.PlssTable) -> None:
    found, notes = match_townships(table, ref(10, "N", 4, "E"))
    assert [(m.township.plssid, m.confidence) for m in found] == [
        (REAL_ID, 1.0),
        ("NM220100N0040E0", 0.8),
    ]
    assert "2 meridians" in notes[0]
    found, notes = match_townships(table, ref(10, "N", 4, "E", meridian="22"))
    assert [m.township.plssid for m in found] == ["NM220100N0040E0"] and notes == []
    found, _ = match_townships(table, ref(19, "S", 15, "W"))
    assert [(m.township.plssid, m.confidence) for m in found] == [
        ("NM230190S0150W0", 1.0),
        ("NM230190S0150W1", 0.9),
    ]
    found, notes = match_townships(table, ref(10, "N", 4, "E", meridian="31"))
    assert found == [] and "Ute Meridian has no townships" in notes[0]
    found, notes = match_townships(table, ref(40, "N", 4, "E"))
    assert found == [] and "T40N R4E is not a New Mexico PLSS township" in notes[0]
    found, notes = match_townships(table, ref(1, "N", 1, "E", plssid="NM230010N0010E0"))
    assert found == [] and "NM230010N0010E0" in notes[0]


async def test_township_needs_no_request(
    srv: RgisServer, router: FixtureRouter, table: plss.PlssTable
) -> None:
    out = await call_ok(srv, "rgis_resolve_place", {"name": "T10N R4E"})
    best = out["candidates"][0]
    assert best["kind"] == "plss" and best["source"] == "snapshot"
    assert best["label"] == "T10N R4E, New Mexico Principal Meridian"
    assert best["bbox"] == list(REAL_BOX) and best["confidence"] == 1.0
    assert best["plssId"] == REAL_ID and best["approximate"] is False
    assert out["candidates"][1]["plssId"] == "NM220100N0040E0"
    assert out["source"] == {"endpoints": [], "backend": "local", "cached": False, "derived": []}
    assert any("bundled snapshot (2026-12-05)" in n for n in out["notes"])
    assert any("eab0d833" in s for s in out["nextSteps"])
    assert router.calls == []


async def test_unknown_township_consults_no_gazetteer(
    srv: RgisServer, router: FixtureRouter, table: plss.PlssTable
) -> None:
    out = await call_ok(srv, "rgis_resolve_place", {"name": "T40N R3E"})
    assert out["candidates"] == []
    assert any("T40N R3E is not a New Mexico PLSS township" in n for n in out["notes"])
    assert router.calls == []


async def test_kind_plss_errors(
    srv: RgisServer, router: FixtureRouter, table: plss.PlssTable
) -> None:
    for name in ("T10N R4E S37", "N2 NE4 SW4 S15 T10N R4E", "Albuquerque"):
        error = await call_err(
            srv, "rgis_resolve_place", {"name": name, "kind": "plss"}, "invalid_argument"
        )
        assert error["details"]["field"] == "name" and "T10N R4E" in error["hint"]
    error = await call_err(
        srv, "rgis_resolve_place", {"name": "plss:Albuquerque"}, "invalid_argument"
    )
    assert router.calls == []
    with pytest.raises(ToolError):
        split_kind("plss:T10N R4E", "county")
    assert split_kind("plss:T10N R4E", "auto") == ("T10N R4E", "plss")


async def test_ignored_words_with_kind_plss(srv: RgisServer, table: plss.PlssTable) -> None:
    out = await call_ok(
        srv, "rgis_resolve_place", {"name": "T10N R4E near the river", "kind": "plss"}
    )
    assert out["candidates"][0]["plssId"] == REAL_ID
    assert any("Ignored in the PLSS description: 'near river'" in n for n in out["notes"])


async def test_snapshot_not_bundled(
    srv: RgisServer, router: FixtureRouter, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(plss, "townships", lambda: None)
    out = await call_ok(srv, "rgis_resolve_place", {"name": "T10N R4E S15", "kind": "plss"})
    assert out["candidates"] == [] and PLSS_UNAVAILABLE in out["notes"]
    out = await call_ok(srv, "rgis_resolve_place", {"name": "T10N R4E"})
    assert out["candidates"] == []
    error = await call_err(
        srv, "rgis_search_datasets", {"place": "T10N R4E", "data_type": "vector"}, "not_found"
    )
    assert "T10N R4E" in error["message"]
    assert error["details"]["reason"] == PLSS_UNAVAILABLE and PLSS_UNAVAILABLE in error["hint"]
    assert router.calls == []


# ---------------------------------------------------------------------- sections (WFS)


async def test_section_found_by_the_probe(
    srv: RgisServer, router: FixtureRouter, table: plss.PlssTable
) -> None:
    router.add(probe_key(), xml(section_sample()))
    out = await call_ok(srv, "rgis_resolve_place", {"name": "T10N R4E S15 NMPM"})
    best = out["candidates"][0]
    assert best["source"] == "wfs" and best["confidence"] == 1.0
    assert best["label"] == "T10N R4E S15, New Mexico Principal Meridian"
    assert best["bbox"] == list(SECTION_15_BOX)
    assert best["firstDivisionId"] == "NM230100N0040E0SN150"
    assert best["plssId"] == REAL_ID and best["approximate"] is False
    assert out["source"]["backend"] == "ogc"
    assert len(router.calls) == 2  # capabilities + probe
    caps = router.calls[0]
    assert caps.key == key_for("GET", SECTION_URL, wfs_capabilities_params())
    assert dict(parse_qsl(urlsplit(router.calls[1].url).query))["MAXFEATURES"] == "10"
    assert all("FILTER" not in c.url and "FEATUREID" not in c.url for c in router.calls)
    # A repeat is served from the cache.
    again = await call_ok(srv, "rgis_resolve_place", {"name": "T10N R4E S15"})
    assert again["candidates"][0]["bbox"] == list(SECTION_15_BOX)
    assert len(router.calls) == 2 and again["source"]["cached"] is True


async def test_section_found_by_the_window(
    srv: RgisServer, router: FixtureRouter, table: plss.PlssTable
) -> None:
    neighbour = section_cell(REAL_BOX, 14)
    router.add(probe_key(), xml(gml([("NM230100N0040E0SN140", neighbour)])))
    router.add(window_key(), xml(section_sample()))
    out = await call_ok(srv, "rgis_resolve_place", {"name": "Sec. 15, T. 10 N., R. 4 E."})
    best = out["candidates"][0]
    assert best["source"] == "wfs" and best["bbox"] == list(SECTION_15_BOX)
    assert len(router.calls) == 3


async def test_section_not_found_is_computed(
    srv: RgisServer, router: FixtureRouter, table: plss.PlssTable
) -> None:
    router.add(probe_key(), xml(gml([])))
    router.add(window_key(), xml(gml([])))
    out = await call_ok(srv, "rgis_resolve_place", {"name": "T10N R4E S15"})
    best = out["candidates"][0]
    assert best["source"] == "grid" and best["approximate"] is True
    assert best["confidence"] == 0.6 and best["label"].endswith("(approximate)")
    assert best["bbox"] == list(section_cell(REAL_BOX, 15))
    assert "was not found in the PLSS First Division layer" in best["notes"][0]
    assert len(router.calls) == 3


async def test_section_wfs_failure_is_computed(
    srv: RgisServer, router: FixtureRouter, table: plss.PlssTable
) -> None:
    router.add(probe_key(), Reply(520, b"<html>GSToRE failure</html>", "text/html"))
    out = await call_ok(srv, "rgis_resolve_place", {"name": "T10N R4E S15"})
    best = out["candidates"][0]
    assert best["source"] == "grid" and best["approximate"] is True
    assert "PLSS sections WFS lookup failed (http 520)" in best["notes"][0]
    assert "<html>" not in str(out)
    assert len(router.calls) == 2
    breakers = {b.family: b.state for b in srv.gstore.breaker_status()}
    assert breakers.get("wfs", "closed") == "closed"


async def test_section_unreadable_answer_is_computed(
    srv: RgisServer, router: FixtureRouter, table: plss.PlssTable
) -> None:
    router.add(probe_key(), xml(b"<wfs:Other xmlns:wfs='http://www.opengis.net/wfs'/>"))
    out = await call_ok(srv, "rgis_resolve_place", {"name": "T10N R4E S15"})
    assert "unreadable answer" in out["candidates"][0]["notes"][0]


async def test_section_layer_missing_from_capabilities(
    srv: RgisServer, router: FixtureRouter, table: plss.PlssTable, monkeypatch: pytest.MonkeyPatch
) -> None:
    caps_key = key_for("GET", SECTION_URL, wfs_capabilities_params())
    body = (FIXTURES / router.manifest[caps_key]["file"]).read_bytes()
    body = body.replace(b"PLSSFirstDivision", b"OtherLayer").replace(
        b"</FeatureTypeList>", b"<FeatureType><Name>Second</Name></FeatureType></FeatureTypeList>"
    )
    router.add(caps_key, xml(body))
    out = await call_ok(srv, "rgis_resolve_place", {"name": "T10N R4E S15"})
    assert "its layer is not listed" in out["candidates"][0]["notes"][0]
    assert len(router.calls) == 1


async def test_section_within_a_tight_budget_degrades(
    make_server: Any, router: FixtureRouter, table: plss.PlssTable, tmp_path: Path
) -> None:
    from rgis_mcp.config import Config

    cfg = Config.model_validate(
        {
            "cache": {"disk_dir": str(tmp_path / "c")},
            "upstream": {"requests_per_second": 5, "burst": 10, "max_requests_per_call": 1},
            "catalog": {"index_refresh": False},
        }
    )
    server = make_server(config=cfg, handler=router.handle)
    out = await call_ok(server, "rgis_resolve_place", {"name": "T10N R4E S15"})
    best = out["candidates"][0]
    assert best["source"] == "grid" and "call_budget_exceeded" in best["notes"][0]
    assert len(router.calls) == 1


async def test_aliquot_on_a_found_section(
    srv: RgisServer, router: FixtureRouter, table: plss.PlssTable
) -> None:
    router.add(probe_key(), xml(section_sample()))
    out = await call_ok(srv, "rgis_resolve_place", {"name": "NE1/4 SW1/4 Sec 15 T10N R4E"})
    best = out["candidates"][0]
    assert best["bbox"] == list(aliquot_box(SECTION_15_BOX, ("NE", "SW")))
    assert best["confidence"] == 0.9 and best["approximate"] is True
    assert best["source"] == "wfs"
    assert best["label"] == (
        "T10N R4E S15 NE1/4 SW1/4, New Mexico Principal Meridian (approximate)"
    )
    assert any("halving the section's box" in n for n in best["notes"])
    assert len(router.calls) == 2


async def test_other_meridians_get_computed_sections(
    srv: RgisServer, router: FixtureRouter, table: plss.PlssTable
) -> None:
    router.add(probe_key(), xml(section_sample()))
    out = await call_ok(srv, "rgis_resolve_place", {"name": "T10N R4E S15", "pad_km": 1})
    first, second = out["candidates"]
    assert first["source"] == "wfs" and second["source"] == "grid"
    assert second["plssId"] == "NM220100N0040E0" and second["confidence"] == 0.5
    assert first["bbox"][0] < SECTION_15_BOX[0]  # padded
    assert len(router.calls) == 2


async def test_literal_frstdivid(
    srv: RgisServer, router: FixtureRouter, table: plss.PlssTable
) -> None:
    router.add(probe_key(), xml(section_sample()))
    out = await call_ok(srv, "rgis_resolve_place", {"name": "NM230100N0040E0SN150"})
    assert out["candidates"][0]["firstDivisionId"] == "NM230100N0040E0SN150"


def test_match_section_prefers_the_regular_section_and_ignores_hostile_ids() -> None:
    a = (-106.52, 35.08, -106.51, 35.09)
    b = (-106.51, 35.09, -106.50, 35.10)
    body = gml(
        [
            ("NM230100N0040E0SN151", (-106.6, 35.0, -106.59, 35.01)),
            ("NM230100N0040E0SN150", a),
            ("NM230100N0040E0SN150", b),
            ("NM230100N0040E0SN150 129.24.1.1", (-1.0, 1.0, 2.0, 3.0)),
            ("NM230100N0040E0SN160", (-106.0, 35.0, -105.9, 35.1)),
        ]
    ).decode("latin-1")
    found = match_section(body, REAL_ID, 15)
    assert found == ((-106.52, 35.08, -106.5, 35.1), "NM230100N0040E0SN150", 0)
    dup_only = gml([("NM230100N0040E0SN152", a)]).decode("latin-1")
    assert match_section(dup_only, REAL_ID, 15) == (a, "NM230100N0040E0SN152", 2)
    assert match_section(gml([]).decode("latin-1"), REAL_ID, 15) is None
    with pytest.raises(GmlError):
        match_section("not xml", REAL_ID, 15)


async def test_capabilities_cache_is_shared_with_the_access_tools(
    srv: RgisServer, router: FixtureRouter, table: plss.PlssTable
) -> None:
    router.add(probe_key(), xml(section_sample()))
    await call_ok(srv, "rgis_resolve_place", {"name": "T10N R4E S15"})
    calls = len(router.calls)
    ctx = srv.tool_context("rgis_preview_features")
    caps = await wfs_capabilities(ctx, plss.SECTION_UUID)
    assert [ft.name for ft in caps.feature_types] == ["PLSSFirstDivision"]
    assert len(router.calls) == calls and ctx.stats.requests == 0


def test_recorder_scenarios_match_the_tool() -> None:
    """The two PLSS section scenarios are exactly the probe and window keys."""
    assert rf.PLSS_TEST_TOWNSHIP_BOX == REAL_BOX
    keys = list(rf.scenario_keys())
    assert probe_key() in keys and window_key() in keys
    assert probe_key() in rf.PENDING_KEYS or probe_key() in FixtureRouter().manifest
    assert fmt_bbox(section_probe_box(REAL_BOX, 15)) == "-106.509775,35.09157,-106.503873,35.09647"


# ---------------------------------------------------------------------- callers' budgets


async def test_search_with_a_township_place_makes_no_request(
    srv: RgisServer, router: FixtureRouter, table: plss.PlssTable
) -> None:
    out = await call_ok(srv, "rgis_search_datasets", {"place": "T10N R4E", "data_type": "vector"})
    assert out["resolvedPlace"]["label"] == "T10N R4E, New Mexico Principal Meridian"
    assert out["resolvedPlace"]["kind"] == "plss"
    assert router.calls == []


def _dispatch(router: FixtureRouter, overrides: dict[str, Reply]) -> Any:
    hits = b'<wfs:FeatureCollection xmlns:wfs="http://www.opengis.net/wfs" numberOfFeatures="3"/>'

    def respond(call: Call) -> Reply:
        if call.key in overrides:
            return overrides[call.key]
        if call.key in router.manifest:
            return FixtureRouter._from_entry(router.manifest[call.key])
        query = dict(parse_qsl(urlsplit(call.url).query))
        if query.get("RESULTTYPE") == "hits":
            return xml(hits)
        if query.get("REQUEST") == "GetFeature":
            return xml(gml([]))
        raise AssertionError(f"no synthetic answer for {call.key}")

    return respond


async def test_preview_with_a_section_place_and_count_stays_in_budget(
    srv: RgisServer, router: FixtureRouter, table: plss.PlssTable
) -> None:
    """Worst case: the probe misses, the window finds the section (3 requests), then the
    preview's capabilities, field list, GetFeature and count (4): 7 of 8."""
    overrides = {probe_key(): xml(gml([])), window_key(): xml(section_sample())}
    router.inject(_dispatch(router, overrides), times=12)
    out = await call_ok(
        srv,
        "rgis_preview_features",
        {
            "uuid": VECTOR_UUID,
            "place": "T10N R4E S15",
            "with_count": True,
            "properties": ["ADD_NUMBER"],
        },
    )
    assert "T10N R4E S15" in out["resolvedPlace"]
    assert len(router.calls) == 7
    assert out.get("countStatus") != "skipped"
    assert not [c for c in router.calls if "FILTER" in c.url or "STARTINDEX" in c.url]


# ---------------------------------------------------------------------- reference resource


async def test_plss_reference(server: RgisServer, table: plss.PlssTable) -> None:
    from rgis_mcp.resources import read_resource

    content = await read_resource(
        "rgis://reference/plss", server.tool_context("resources/read"), server=server
    )
    import json

    doc = json.loads(content.text)
    assert doc["available"] is True and doc["townships"] == 5 and doc["hits"] == 5
    assert doc["retrieved"] == "2026-12-05"
    assert {m["code"] for m in doc["meridians"]} == {"22", "23"}
    assert doc["sectionsDataset"]["uuid"] == plss.SECTION_UUID


async def test_plss_reference_not_bundled(
    server: RgisServer, monkeypatch: pytest.MonkeyPatch
) -> None:
    from rgis_mcp.resources import read_resource

    monkeypatch.setattr(plss, "townships", lambda: None)
    content = await read_resource(
        "rgis://reference/plss", server.tool_context("resources/read"), server=server
    )
    assert '"available": false' in content.text and "refresh plss" in content.text


@pytest.mark.skipif(not snapshot_exists(plss.SNAPSHOT_NAME), reason="snapshot not bundled")
def test_bundled_snapshot_sanity() -> None:  # pragma: no cover - runs once the lead builds it
    plss.townships.cache_clear()
    table = plss.townships()
    assert table is not None and len(table.by_id) >= 3000
    real = table.by_id[REAL_ID]
    assert real.bbox == pytest.approx(REAL_BOX, abs=1e-5)
    assert set(table.meridians) <= set(plss.MERIDIANS)
    assert probe_key(15, real.bbox) == probe_key()  # the recorded keys still match
