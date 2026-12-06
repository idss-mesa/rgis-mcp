"""v0.2 review, round 3 (PLSS): regression tests for confirmed #0, #1, #2, #3 and #5.

#0 a literal FRSTDIVID's duplicate digit is honoured; #1 a trailing south half ("S2",
"S 1/2") is not taken as the section; #2 a ``place`` that resolves to nothing passes the
resolver's note (snapshot missing, unknown township) through as ``details.reason`` and in
the hint; #3 a window answer that fills MAXFEATURES is reported as cut off, not as a
missing section; #5 agent-facing text says PLSS needs the bundled township snapshot.

All upstream bodies are synthetic (the ``gml`` helper of tests/test_plss.py) and are
served through ``router.add``; no request leaves the test.
"""

from __future__ import annotations

from typing import Any

import pytest

from rgis_mcp import resources
from rgis_mcp.access.services import resolve_area
from rgis_mcp.errors import ToolError
from rgis_mcp.places import plss
from rgis_mcp.places.plss import parse_plss, section_cell
from rgis_mcp.places.plss_wfs import WINDOW_MAX_FEATURES, match_section, scan_section
from rgis_mcp.places.resolve import PLSS_UNAVAILABLE, no_place_error
from rgis_mcp.registry import get_tool
from rgis_mcp.server import RgisServer
from tests.fixture_router import FixtureRouter
from tests.helpers import call_err, call_ok
from tests.test_plss import REAL_BOX, REAL_ID, gml, probe_key, synthetic_table, window_key, xml

SN150 = f"{REAL_ID}SN150"
SN151 = f"{REAL_ID}SN151"
REGULAR_BOX = (-106.5, 35.0, -106.49, 35.01)
DUPLICATE_BOX = (-106.6, 35.1, -106.59, 35.11)


@pytest.fixture
def table(monkeypatch: pytest.MonkeyPatch) -> plss.PlssTable:
    t = synthetic_table()
    monkeypatch.setattr(plss, "townships", lambda: t)
    return t


@pytest.fixture
def no_snapshot(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(plss, "townships", lambda: None)


def _flat(text: str) -> str:
    return " ".join(text.split())


# ---------------------------------------------------------------------- #0 duplicate digit


def test_match_section_honours_a_requested_duplicate_digit() -> None:
    body = gml([(SN150, REGULAR_BOX), (SN151, DUPLICATE_BOX)]).decode("latin-1")
    assert match_section(body, REAL_ID, 15, 1) == (DUPLICATE_BOX, SN151, 1)
    assert match_section(body, REAL_ID, 15, 0) == (REGULAR_BOX, SN150, 0)
    assert match_section(body, REAL_ID, 15) == (REGULAR_BOX, SN150, 0)  # no digit: prefer 0
    only_regular = gml([(SN150, REGULAR_BOX)]).decode("latin-1")
    assert match_section(only_regular, REAL_ID, 15, 1) is None


async def test_literal_duplicate_frstdivid_returns_that_feature(
    srv: RgisServer, router: FixtureRouter, table: plss.PlssTable
) -> None:
    router.add(probe_key(), xml(gml([(SN150, REGULAR_BOX), (SN151, DUPLICATE_BOX)])))
    out = await call_ok(srv, "rgis_resolve_place", {"name": SN151})
    best = out["candidates"][0]
    assert best["firstDivisionId"] == SN151
    assert best["bbox"] == list(DUPLICATE_BOX)
    assert best["source"] == "wfs" and best["approximate"] is False
    assert best["confidence"] == 1.0  # asked for exactly this duplicate: no substitution
    assert len(router.calls) == 2  # capabilities + probe


async def test_missing_requested_duplicate_falls_back_to_the_grid(
    srv: RgisServer, router: FixtureRouter, table: plss.PlssTable
) -> None:
    router.add(probe_key(), xml(gml([(SN150, REGULAR_BOX)])))
    router.add(window_key(), xml(gml([(SN150, REGULAR_BOX)])))
    out = await call_ok(srv, "rgis_resolve_place", {"name": SN151})
    best = out["candidates"][0]
    assert best["source"] == "grid" and best["approximate"] is True
    assert best["bbox"] == list(section_cell(REAL_BOX, 15))
    assert best.get("firstDivisionId") is None
    assert f"requested FRSTDIVID {SN151} was not found" in best["notes"][0]
    assert len(router.calls) == 3


# ---------------------------------------------------------------------- #1 south half


@pytest.mark.parametrize(
    ("text", "aliquot"),
    [
        ("T10N R4E S15 S2", ("S",)),
        ("T10N R4E S15 S 1/2", ("S",)),
        ("T10N R4E S15 SW4 S2", ("SW", "S")),
        ("T10N R4E S2 S15", ("S",)),
        ("S 1/2 S15 T10N R4E", ("S",)),
    ],
)
@pytest.mark.parametrize("strict", [True, False])
def test_a_south_half_is_not_the_section(text: str, aliquot: tuple[str, ...], strict: bool) -> None:
    ref = parse_plss(text, strict=strict)
    assert ref is not None, text
    assert ref.section == 15 and ref.aliquot == aliquot and ref.ignored is None


def test_a_lone_s2_is_still_section_2() -> None:
    ref = parse_plss("T10N R4E S2")
    assert ref is not None and ref.section == 2 and ref.aliquot == ()


# ---------------------------------------------------------------------- #2 reason passed on


async def test_search_error_says_the_snapshot_is_missing(
    srv: RgisServer, router: FixtureRouter, no_snapshot: None
) -> None:
    error = await call_err(
        srv, "rgis_search_datasets", {"place": "T10N R4E S15", "data_type": "vector"}, "not_found"
    )
    assert error["details"] == {"place": "T10N R4E S15", "reason": PLSS_UNAVAILABLE}
    assert PLSS_UNAVAILABLE in error["hint"] and "rgis_resolve_place" in error["hint"]
    assert router.calls == []


async def test_search_error_names_an_unknown_township(
    srv: RgisServer, router: FixtureRouter, table: plss.PlssTable
) -> None:
    error = await call_err(
        srv, "rgis_search_datasets", {"place": "T40N R3E", "data_type": "vector"}, "not_found"
    )
    assert "T40N R3E is not a New Mexico PLSS township" in error["details"]["reason"]
    assert "T40N R3E is not a New Mexico PLSS township" in error["hint"]
    assert router.calls == []


async def test_resolve_area_error_says_the_snapshot_is_missing(
    srv: RgisServer, router: FixtureRouter, no_snapshot: None
) -> None:
    ctx = srv.tool_context("rgis_preview_features")
    with pytest.raises(ToolError) as info:
        await resolve_area(ctx, bbox=None, place="T10N R4E", crs=None)
    assert info.value.code == "not_found"
    assert info.value.details["reason"] == PLSS_UNAVAILABLE
    assert info.value.hint is not None and PLSS_UNAVAILABLE in info.value.hint
    assert router.calls == []


async def test_render_map_error_says_the_snapshot_is_missing(
    srv: RgisServer, router: FixtureRouter, no_snapshot: None
) -> None:
    error = await call_err(
        srv,
        "rgis_render_map",
        {"uuid": plss.SECTION_UUID, "place": "T10N R4E S15"},
        "not_found",
    )
    assert error["details"]["reason"] == PLSS_UNAVAILABLE
    assert PLSS_UNAVAILABLE in error["hint"]


def test_no_place_error_without_notes_keeps_the_generic_hint() -> None:
    error = no_place_error("Nowhere", [])
    assert error.details == {"place": "Nowhere"}
    assert error.hint == "rgis_resolve_place shows candidates; or pass bbox."


# ---------------------------------------------------------------------- #3 truncation


def _filler(n: int) -> list[tuple[str, tuple[float, float, float, float]]]:
    """``n`` sections of another township (never section 15 of T10N R4E)."""
    return [
        (f"NM230110N0040E0SN{(i % 36) + 1:02d}0", (-106.5 + i * 0.001, 35.0, -106.49, 35.01))
        for i in range(n)
    ]


def test_scan_section_reports_the_feature_count() -> None:
    body = gml(_filler(WINDOW_MAX_FEATURES)).decode("latin-1")
    assert scan_section(body, REAL_ID, 15) == (None, WINDOW_MAX_FEATURES)


async def test_full_window_answer_is_reported_as_cut_off(
    srv: RgisServer, router: FixtureRouter, table: plss.PlssTable
) -> None:
    router.add(probe_key(), xml(gml([])))
    router.add(window_key(), xml(gml(_filler(WINDOW_MAX_FEATURES))))
    out = await call_ok(srv, "rgis_resolve_place", {"name": "T10N R4E S15"})
    best = out["candidates"][0]
    assert best["source"] == "grid" and best["approximate"] is True
    note = best["notes"][0]
    assert f"cut off at {WINDOW_MAX_FEATURES} features" in note
    assert "was not found in the PLSS First Division layer" not in note


async def test_window_answer_below_the_cap_is_a_real_miss(
    srv: RgisServer, router: FixtureRouter, table: plss.PlssTable
) -> None:
    router.add(probe_key(), xml(gml(_filler(10))))  # a full probe does not matter
    router.add(window_key(), xml(gml(_filler(WINDOW_MAX_FEATURES - 1))))
    out = await call_ok(srv, "rgis_resolve_place", {"name": "T10N R4E S15"})
    note = out["candidates"][0]["notes"][0]
    assert "was not found in the PLSS First Division layer" in note
    assert "cut off" not in note


def test_window_cap_leaves_room_for_a_ring_of_sections() -> None:
    assert WINDOW_MAX_FEATURES > 25


# ---------------------------------------------------------------------- #5 static wording

CONDITION = "when the township snapshot is bundled"


def test_resolve_place_texts_say_plss_needs_the_snapshot() -> None:
    tool = get_tool("rgis_resolve_place")
    description = tool.description
    assert len(description) <= 600 and description.split("Next: ")[-1].startswith("pass ")
    assert CONDITION in description and "rgis://reference/plss" in description
    assert "PLSS townships ('T10N R4E'), all without a request" not in description
    fields: Any = tool.input_model.model_fields
    assert "rgis://reference/plss" in fields["name"].description
    assert "rgis://reference/plss" in fields["kind"].description
    assert "snapshot" in fields["name"].description and "snapshot" in fields["kind"].description


async def test_guides_say_plss_needs_the_snapshot(server: RgisServer) -> None:
    ctx = server.tool_context("resources/read")
    params = await resources.read_resource("rgis://reference/search-parameters", ctx, server=server)
    assert CONDITION in _flat(params.text)
    workflow = _flat(
        (await resources.read_resource("rgis://guide/agent-workflow", ctx, server=server)).text
    )
    assert "PLSS legal descriptions resolve " + CONDITION in workflow
    for term in ("`T10N R4E`", "`T10N R4E S15`", "`kind='plss'`", "`plss:`", "approximate"):
        assert term in workflow, term
