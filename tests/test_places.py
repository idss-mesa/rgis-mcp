"""rgis_resolve_place and the place sources (D17): local snapshots, quad grid, gazetteers."""

from __future__ import annotations

import pytest

from rgis_mcp.errors import ToolError
from rgis_mcp.places.quads import parse_quad_code, quad_code_at
from rgis_mcp.places.resolve import (
    counties,
    pad,
    parse_gazetteer,
    split_kind,
    state_bbox,
    tribal_areas,
)
from rgis_mcp.server import RgisServer
from tests.fixture_router import FixtureRouter, Reply
from tests.helpers import call_err, call_ok

# ---------------------------------------------------------------------- quad grid


@pytest.mark.parametrize(
    ("code", "canonical", "box"),
    [
        ("35106-A5", "35106-A5", (-106.625, 35.0, -106.5, 35.125)),
        ("35106a6", "35106-A6", (-106.75, 35.0, -106.625, 35.125)),
        ("36105 H8", "36105-H8", (-106.0, 36.875, -105.875, 37.0)),
        ("35106-A5-NE", "35106-A5-NE", (-106.5625, 35.0625, -106.5, 35.125)),
        ("35106A5sw", "35106-A5-SW", (-106.625, 35.0, -106.5625, 35.0625)),
    ],
)
def test_quad_codes(code: str, canonical: str, box: tuple[float, ...]) -> None:
    parsed = parse_quad_code(code)
    assert parsed is not None and parsed[0] == canonical
    assert parsed[1] == pytest.approx(box)


@pytest.mark.parametrize("text", ["35106-I5", "35106-A9", "3510-A5", "Albuquerque", ""])
def test_not_quad_codes(text: str) -> None:
    assert parse_quad_code(text) is None


def test_point_to_quad_round_trip() -> None:
    assert quad_code_at(-106.55, 35.08) == "35106-A5"
    assert quad_code_at(-106.0001, 36.9999) == "36106-H1"
    assert quad_code_at(-105.9999, 36.9999) == "36105-H8"
    assert quad_code_at(10.0, 35.0) is None
    code = quad_code_at(-107.31, 33.13)
    assert code is not None
    parsed = parse_quad_code(code)
    assert parsed is not None
    west, south, east, north = parsed[1]
    assert west <= -107.31 <= east and south <= 33.13 <= north


def test_gazetteer_quad_boxes_match_the_grid() -> None:
    rows = [
        {
            "box": [-106.625007629395, 34.9999961853027, -106.499992370605, 35.125],
            "text": "Albuquerque East - 35106-A5",
        }
    ]
    [cand] = parse_gazetteer("nm_quads", rows)
    grid = parse_quad_code(cand.quad_code or "")
    assert grid is not None and cand.bbox == pytest.approx(grid[1], abs=1e-4)


# ---------------------------------------------------------------------- local sources


def test_snapshots_load() -> None:
    assert len(counties()) == 33 and len(tribal_areas()) == 38
    west, south, east, north = state_bbox()
    assert -109.1 < west < -109.0 and 31.3 < south < 31.4 and -103.1 < east < -102.9
    assert 36.9 < north < 37.1


def test_pad_and_split_kind() -> None:
    box = pad((-106.0, 35.0, -106.0, 35.0), 1.0)
    assert box[0] < -106.0 < box[2] and box[1] < 35.0 < box[3]
    assert round(box[3] - 35.0, 4) == round(1 / 111.32, 4)
    assert split_kind("tribal: San Juan", "auto") == ("San Juan", "tribal")
    assert split_kind("tribal:Zuni", "tribal") == ("Zuni", "tribal")
    with pytest.raises(ToolError):
        split_kind("tribal:San Juan", "county")


def test_gazetteer_parsing_flags_garbled_text() -> None:
    rows = [
        {"box": [-106.1, 36.0, -106.1, 36.0], "text": "Ca?ito Reservation - Civil - 123"},
        {"box": "bad", "text": "x"},
        {"box": [-106.1, 36.0, -106.0, 36.1], "text": "<b>Odd</b> name"},
        "junk",
    ]
    out = parse_gazetteer("nm_gnis", rows)
    assert [c.label for c in out] == ["Ca?ito Reservation", "Odd name"]
    assert out[0].text_garbled and out[0].is_point and out[0].gnis_id == "123"
    assert out[0].feature_class == "Civil" and not out[1].is_point


# ---------------------------------------------------------------------- the tool


async def test_county_with_accent_needs_no_request(srv: RgisServer, router: FixtureRouter) -> None:
    out = await call_ok(srv, "rgis_resolve_place", {"name": "Doña Ana County"})
    best = out["candidates"][0]
    assert best["label"] == "Dona Ana County" and best["kind"] == "county"
    assert best["confidence"] == 1.0 and best["source"] == "snapshot"
    assert router.calls == [] and out["source"]["backend"] == "local"
    assert any("kind='gnis'" in n for n in out["notes"])


async def test_tribal_area_with_trust_lands(srv: RgisServer) -> None:
    out = await call_ok(srv, "rgis_resolve_place", {"name": "Pueblo of Zuni"})
    labels = [c["label"] for c in out["candidates"]]
    assert labels[:3] == [
        "Zuni Reservation",
        "Zuni (all lands in New Mexico)",
        "Zuni Off-Reservation Trust Land",
    ]
    whole = out["candidates"][1]["bbox"]
    for cand in (out["candidates"][0], out["candidates"][2]):
        w, s, e, n = cand["bbox"]
        assert whole[0] <= w and whole[1] <= s and e <= whole[2] and n <= whole[3]
    assert any("data sovereignty" in n for n in out["notes"])


@pytest.mark.parametrize(
    ("name", "label"),
    [
        ("San Juan Pueblo", "Ohkay Owingeh"),
        ("tribal:San Juan", "Ohkay Owingeh"),
        ("Kewa Pueblo", "Santo Domingo Pueblo"),
        ("Diné", "Navajo Nation Reservation"),
        ("Haak'u", "Acoma Pueblo"),
        ("Jicarilla", "Jicarilla Apache Nation Reservation"),
        ("Pueblo de Cochiti", "Pueblo de Cochiti"),
    ],
)
async def test_tribal_name_variants(srv: RgisServer, name: str, label: str) -> None:
    out = await call_ok(srv, "rgis_resolve_place", {"name": name, "kind": "auto"})
    assert out["candidates"][0]["label"] == label


async def test_ambiguous_names_are_flagged(srv: RgisServer) -> None:
    out = await call_ok(srv, "rgis_resolve_place", {"name": "San Juan"})
    kinds = {c["kind"] for c in out["candidates"] if c["confidence"] == 1.0}
    assert kinds == {"county", "tribal"}
    assert any("more than one kind" in n for n in out["notes"])


async def test_quad_code_and_state(srv: RgisServer, router: FixtureRouter) -> None:
    quad = await call_ok(srv, "rgis_resolve_place", {"name": "35106-A5"})
    assert quad["candidates"][0]["quadCode"] == "35106-A5"
    assert quad["candidates"][0]["source"] == "grid"
    state = await call_ok(srv, "rgis_resolve_place", {"name": "New Mexico", "kind": "state"})
    assert state["candidates"][0]["kind"] == "state"
    assert router.calls == []


async def test_gnis_lookup_folds_accents(srv: RgisServer, router: FixtureRouter) -> None:
    out = await call_ok(srv, "rgis_resolve_place", {"name": "Española", "limit": 3})
    [call] = router.calls
    assert "query=Espanola" in call.url and "limit=10" in call.url
    best = out["candidates"][0]
    assert best["label"] == "City of Espanola" and best["featureClass"] == "Civil"
    assert best["isPoint"] and best["gnisId"] == "2410456" and best["confidence"] == 0.9
    assert len(out["candidates"]) == 3
    assert any("Accents were removed" in n for n in out["notes"])
    assert any("pad_km" in s for s in out["nextSteps"])
    assert out["source"]["backend"] == "gstore"


async def test_quad_names_by_gazetteer(srv: RgisServer, router: FixtureRouter) -> None:
    out = await call_ok(srv, "rgis_resolve_place", {"name": "Albuquerque", "kind": "quad"})
    codes = [c["quadCode"] for c in out["candidates"]]
    assert codes == ["35106-A5", "35106-A6"] and router.keys()[0].count("nm_quads") == 1


async def test_gazetteer_failure_keeps_local_matches(
    srv: RgisServer, router: FixtureRouter
) -> None:
    router.inject(Reply(520, b"<html>520 Unknown Error</html>", "text/html"))
    out = await call_ok(srv, "rgis_resolve_place", {"name": "San M"})
    assert [c["label"] for c in out["candidates"]][:1] == ["San Miguel County"]
    assert any("nm_gnis failed" in n for n in out["notes"])


async def test_gazetteer_failure_without_local_matches_is_an_error(
    srv: RgisServer, router: FixtureRouter
) -> None:
    router.inject(Reply(503, b"busy", "text/plain"), times=2)
    error = await call_err(srv, "rgis_resolve_place", {"name": "Zzyzx"}, "upstream_unavailable")
    assert error["details"]["status"] == 503 and len(router.calls) == 2


async def test_no_match_and_padding(srv: RgisServer) -> None:
    none = await call_ok(srv, "rgis_resolve_place", {"name": "Atlantis", "kind": "county"})
    assert none["candidates"] == [] and "Nothing matched" in none["nextSteps"][0]
    padded = await call_ok(srv, "rgis_resolve_place", {"name": "Bernalillo", "padKm": 10})
    plain = await call_ok(srv, "rgis_resolve_place", {"name": "Bernalillo"})
    assert padded["candidates"][0]["bbox"][0] < plain["candidates"][0]["bbox"][0]
