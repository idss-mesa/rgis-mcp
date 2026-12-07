"""rgis_browse_themes and rgis_search_datasets on recorded fixtures and the bundled index."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

import pytest

from rgis_mcp.catalog.records import inside, overlaps
from rgis_mcp.catalog.search import decode_cursor, encode_cursor
from rgis_mcp.config import Config
from rgis_mcp.places.resolve import counties
from rgis_mcp.server import RgisServer
from tests.fixture_router import FixtureRouter, Reply
from tests.helpers import call_err, call_ok

BERNALILLO = list(counties()["bernalillo"][1])
PRISM = "004f77d3-2335-40ea-bbec-d2615d8020b7"
COMPACT_KEYS = {"uuid", "name", "title", "type", "added"}

# ====================================================================== browse


async def test_browse_top_level(srv: RgisServer, router: FixtureRouter) -> None:
    out = await call_ok(srv, "rgis_browse_themes", {})
    assert out["scheme"] == "folders" and out["treeSource"] == "live"
    assert out["node"]["name"] == "RGIS" and len(out["children"]) == 22
    climate = next(c for c in out["children"] if c["name"] == "Climate")
    assert climate["path"] == "Climate" and climate["hasChildren"] and "children" not in climate
    assert len(router.calls) == 1


async def test_browse_path_with_counts(srv: RgisServer, router: FixtureRouter) -> None:
    out = await call_ok(srv, "rgis_browse_themes", {"path": "climate", "with_counts": True})
    names = {c["name"]: c for c in out["children"]}
    assert set(names) == {"PRISM", "SCAN"} and out["countsComplete"] is True
    assert all(isinstance(c["datasetCount"], int) for c in names.values())
    assert any("folder='Climate'" in s for s in out["nextSteps"])
    counts = [c for c in router.calls if "limit=1" in c.url]
    assert len(counts) == 2 and all("version=3" in c.url for c in counts)


async def test_browse_depth_two_and_folder_id(srv: RgisServer) -> None:
    deep = await call_ok(srv, "rgis_browse_themes", {"path": "Climate", "depth": 2})
    prism = next(c for c in deep["children"] if c["name"] == "PRISM")
    assert {g["name"] for g in prism["children"]} >= {"Precipitation"}
    by_id = await call_ok(srv, "rgis_browse_themes", {"folderId": PRISM})
    assert by_id["node"]["path"] == "Climate/PRISM"


async def test_browse_unknown_path(srv: RgisServer) -> None:
    error = await call_err(srv, "rgis_browse_themes", {"path": "Climat/PRSIM"}, "not_found")
    assert error["details"]["didYouMean"]


async def test_browse_falls_back_to_snapshot(srv: RgisServer, router: FixtureRouter) -> None:
    router.inject(Reply(503, b"busy", "text/plain"), times=2)
    out = await call_ok(srv, "rgis_browse_themes", {"path": "Climate/PRISM"})
    assert out["treeSource"] == "snapshot" and out["treeRetrieved"]
    assert any("bundled snapshot" in n for n in out["notes"])


async def test_browse_categories(srv: RgisServer) -> None:
    top = await call_ok(srv, "rgis_browse_themes", {"scheme": "categories"})
    assert len(top["children"]) == 19
    climate = await call_ok(srv, "rgis_browse_themes", {"scheme": "categories", "path": "Climate"})
    assert [c["id"] for c in climate["children"]] == [
        "Climate__|__General",
        "Climate__|__PRISM",
        "Climate__|__SCAN",
    ]
    await call_err(
        srv,
        "rgis_browse_themes",
        {"scheme": "categories", "folderId": PRISM},
        "invalid_argument",
    )


# ====================================================================== search: gstore


async def test_full_text_goes_to_gstore(srv: RgisServer, router: FixtureRouter) -> None:
    out = await call_ok(srv, "rgis_search_datasets", {"query": "lidar"})
    assert out["strategy"] == "gstore" and out["total"] == 23 and out["returned"] == 10
    assert all(set(r) <= COMPACT_KEYS for r in out["results"])
    assert out["appliedFilters"]["query"] == "lidar (GSToRE)"
    assert out["appliedFilters"]["sort"] == "relevance"
    assert out["nextCursor"] and "EDAC" in out["attribution"]
    [call] = router.calls
    assert "version=3" in call.url and "sort=" not in call.url
    q, offset = decode_cursor(out["nextCursor"])
    assert q.query == "lidar" and offset == 10


async def test_newest_by_default_and_standard_view(srv: RgisServer, router: FixtureRouter) -> None:
    out = await call_ok(
        srv, "rgis_search_datasets", {"data_type": "vector", "limit": 5, "view": "standard"}
    )
    assert "sort=lastupdate" in router.calls[0].url and "dir=desc" in router.calls[0].url
    first = out["results"][0]
    assert first["type"] == "vector" and len(first["bbox"]) == 4
    assert "wms" in first["services"] and first["categories"]
    added = [r["added"] for r in out["results"]]
    assert added == sorted(added, reverse=True)


async def test_folder_filter(srv: RgisServer, router: FixtureRouter) -> None:
    out = await call_ok(srv, "rgis_search_datasets", {"folder": "Climate/PRISM"})
    assert out["strategy"] == "gstore" and out["appliedFilters"]["folder"].startswith(
        "Climate/PRISM"
    )
    assert any(f"folders={PRISM}" in c.url for c in router.calls)


async def test_gstore_failure_falls_back_to_index(srv: RgisServer, router: FixtureRouter) -> None:
    router.inject(Reply(503, b"busy", "text/plain"), times=2)
    out = await call_ok(
        srv,
        "rgis_search_datasets",
        {"query": "address points", "data_type": "vector", "view": "standard"},
    )
    assert out["strategy"] == "index" and out["results"]
    assert any("GSToRE search failed" in n for n in out["notes"])
    for hit in out["results"]:
        text = " ".join([hit["title"], hit["name"], *hit["categories"]]).lower()
        assert "address" in text and "point" in text


async def test_imagery_failure_is_an_error(srv: RgisServer, router: FixtureRouter) -> None:
    router.inject(Reply(503, b"busy", "text/plain"), times=2)
    error = await call_err(
        srv, "rgis_search_datasets", {"data_type": "imagery"}, "upstream_unavailable"
    )
    # An outage hint names only what still works without GSToRE (no imagery search).
    assert "vector or file searches" in error["hint"] and "rgis_render_map" not in error["hint"]


# ====================================================================== search: index


async def test_place_search_uses_overlap_and_fit(srv: RgisServer, router: FixtureRouter) -> None:
    out = await call_ok(srv, "rgis_search_datasets", {"place": "Bernalillo County"})
    assert out["strategy"] == "index" and out["index"]["source"] == "snapshot"
    assert out["resolvedPlace"]["label"] == "Bernalillo County"
    assert out["total"] > 1000  # statewide layers overlap too (E6 would return none)
    fits = [r["fit"] for r in out["results"]]
    assert fits == sorted(fits, reverse=True) and fits[0] > 0.9
    assert any("imagery tiles lie entirely inside" in h for h in out["hints"])
    assert "overlaps, local" in out["appliedFilters"]["bbox"]
    [call] = router.calls  # only the imagery count
    assert "taxonomy=geoimage" in call.url and "limit=1" in call.url
    assert out["source"]["derived"] == ["fit"]


async def test_inside_match_and_paging(srv: RgisServer) -> None:
    args = {"bbox": BERNALILLO, "bbox_match": "inside", "data_type": "vector", "limit": 5}
    first = await call_ok(srv, "rgis_search_datasets", args)
    assert first["total"] < 200 and first["nextCursor"]
    second = await call_ok(srv, "rgis_search_datasets", {"cursor": first["nextCursor"]})
    seen = {r["uuid"] for r in first["results"]}
    assert not seen & {r["uuid"] for r in second["results"]}
    assert second["total"] == first["total"]
    index = srv.index.current().by_uuid
    for hit in first["results"] + second["results"]:
        box = index[hit["uuid"]].bbox
        assert box is not None and inside(box, tuple(BERNALILLO))  # type: ignore[arg-type]


async def test_cursor_rejects_extra_filters_and_junk(srv: RgisServer) -> None:
    cursor = encode_cursor(decode_cursor(encode_cursor(_q(), 5))[0], 5)
    error = await call_err(
        srv, "rgis_search_datasets", {"cursor": cursor, "query": "x"}, "invalid_argument"
    )
    assert error["details"]["extra"] == ["query"]
    await call_err(srv, "rgis_search_datasets", {"cursor": "not-a-cursor"}, "invalid_argument")
    await call_err(srv, "rgis_search_datasets", {"cursor": "e30"}, "invalid_argument")


def _q():  # type: ignore[no-untyped-def]
    from rgis_mcp.catalog.search import SearchQuery

    return SearchQuery(taxonomy="vector", bbox=(-107.0, 35.0, -106.5, 35.2))


async def test_dataset_names_and_latest_only(srv: RgisServer, router: FixtureRouter) -> None:
    exact = await call_ok(srv, "rgis_search_datasets", {"query": "NM911_Address_202611"})
    assert exact["strategy"] == "index" and [r["name"] for r in exact["results"]] == [
        "NM911_Address_202611"
    ]
    assert any("matched dataset names" in n for n in exact["notes"])
    series = await call_ok(srv, "rgis_search_datasets", {"query": "NM911_Address"})
    assert series["total"] >= 4
    latest = await call_ok(
        srv, "rgis_search_datasets", {"query": "NM911_Address", "latest_only": True}
    )
    assert [r["name"] for r in latest["results"]] == ["NM911_Address_202611"]
    assert "older versions" in latest["appliedFilters"]["latest_only"]
    assert router.calls == []


async def test_text_plus_place_filters_gstore_matches(
    srv: RgisServer, router: FixtureRouter
) -> None:
    out = await call_ok(srv, "rgis_search_datasets", {"query": "lidar", "place": "Bernalillo"})
    assert out["strategy"] == "gstore+filter" and out["complete"] is True
    assert len(router.calls) == 3  # vector page, file page, imagery count
    assert all("box=" not in c.url for c in router.calls[:2])
    for hit in out["results"]:
        rec = hit["uuid"]
        assert rec  # every result overlapped the county (checked below via a second view)
    standard = await call_ok(
        srv, "rgis_search_datasets", {"query": "lidar", "place": "Bernalillo", "view": "standard"}
    )
    for hit in standard["results"]:
        assert overlaps(tuple(hit["bbox"]), tuple(BERNALILLO))  # type: ignore[arg-type]
    assert len(router.calls) == 3, "the second call is served from the cache"


async def test_dates_and_validation(srv: RgisServer) -> None:
    out = await call_ok(
        srv,
        "rgis_search_datasets",
        {
            "bbox": BERNALILLO,
            "added_after": "2026-01",
            "added_before": "2026",
            "data_type": "vector",
        },
    )
    assert out["results"] and all(r["added"] >= "2026-01-01" for r in out["results"])
    await call_err(
        srv,
        "rgis_search_datasets",
        {"place": "Taos", "bbox": BERNALILLO},
        "invalid_argument",
    )
    await call_err(
        srv,
        "rgis_search_datasets",
        {"added_after": "2026-05-01", "added_before": "2026-01-01"},
        "invalid_argument",
    )
    await call_err(srv, "rgis_search_datasets", {"added_after": "May 2026"}, "invalid_argument")
    await call_err(srv, "rgis_search_datasets", {"bbox": [-106, 36, -107, 35]}, "invalid_argument")


async def test_outside_new_mexico_and_title_sort(srv: RgisServer, router: FixtureRouter) -> None:
    out = await call_ok(
        srv,
        "rgis_search_datasets",
        {"bbox": [-80.0, 40.0, -79.0, 41.0], "data_type": "file", "sort": "title"},
    )
    assert any("outside New Mexico" in h for h in out["hints"])
    titled = await call_ok(
        srv, "rgis_search_datasets", {"latest_only": True, "data_type": "file", "sort": "title"}
    )
    titles = [r["title"].casefold() for r in titled["results"]]
    assert titles == sorted(titles)


async def test_results_are_trimmed_to_the_budget(
    make_server: Callable[..., RgisServer], router: FixtureRouter, tmp_path: Path
) -> None:
    cfg = Config.model_validate(
        {
            "cache": {"disk_dir": str(tmp_path / "c")},
            "limits": {"max_result_bytes": 6000},
            "catalog": {"index_refresh": False},
        }
    )
    server = make_server(config=cfg, handler=router.handle)
    args = {"bbox": BERNALILLO, "data_type": "vector", "limit": 50, "view": "standard"}
    out = await call_ok(server, "rgis_search_datasets", args)
    assert 0 < out["returned"] < 50
    _q2, offset = decode_cursor(out["nextCursor"])
    assert offset == out["returned"]
    assert any("Trimmed to" in n for n in out["notes"])


@pytest.mark.parametrize("data_type", ["imagery"])
async def test_imagery_ignores_latest_only(
    srv: RgisServer, router: FixtureRouter, data_type: str
) -> None:
    router.inject(Reply.json({"total": 0, "results": []}))
    out = await call_ok(
        srv, "rgis_search_datasets", {"data_type": data_type, "latest_only": True, "sort": "title"}
    )
    reasons = {u["filter"] for u in out["unsupportedFilters"]}
    assert reasons == {"latest_only", "sort=title"} and out["strategy"] == "gstore"


async def test_projected_bbox_is_converted(srv: RgisServer) -> None:
    """D16: a UTM 13N (NAD83) box searches the same as its lon/lat equivalent."""
    from rgis_mcp.places.tm import forward

    w, s, e, n = BERNALILLO
    x0, y0 = forward(26913, w, s)
    x1, y1 = forward(26913, e, n)
    base = {"bbox_match": "inside", "data_type": "vector", "limit": 50}
    utm = await call_ok(
        srv, "rgis_search_datasets", {**base, "bbox": [x0, y0, x1, y1], "bbox_crs": 26913}
    )
    lonlat = await call_ok(srv, "rgis_search_datasets", {**base, "bbox": list(BERNALILLO)})
    assert any("EPSG:26913" in n for n in utm["notes"])
    # The converted box encloses the lon/lat box and overshoots it only slightly.
    applied = utm["appliedFilters"]["bbox"]
    cw, cs, ce, cn = (
        float(v) for v in applied[applied.index("[") + 1 : applied.index("]")].split(",")
    )
    assert cw <= w and cs <= s and ce >= e and cn >= n
    assert max(w - cw, s - cs, ce - e, cn - n) < 0.01
    # Both searches return every match on one page, so the sets can be compared: with
    # "inside" matching on an enclosing box, every lon/lat result is also a UTM result.
    assert utm["complete"] and lonlat["complete"] and lonlat["total"] > 0
    utm_ids = {r["uuid"] for r in utm["results"]}
    lonlat_ids = {r["uuid"] for r in lonlat["results"]}
    assert lonlat_ids <= utm_ids


async def test_bbox_crs_validation(srv: RgisServer) -> None:
    await call_err(srv, "rgis_search_datasets", {"bbox_crs": 26913}, "invalid_argument")
    await call_err(
        srv,
        "rgis_search_datasets",
        {"bbox": [300000, 3800000, 400000, 3900000]},
        "invalid_argument",
    )
    await call_err(
        srv,
        "rgis_search_datasets",
        {"bbox": [300000, 3800000, 400000, 3900000], "bbox_crs": 26713},
        "invalid_argument",
    )
    await call_err(
        srv, "rgis_search_datasets", {"bbox": [1, 2, 3, 4], "bbox_crs": 9999}, "invalid_argument"
    )
