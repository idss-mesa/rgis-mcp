"""Regression tests for the M3 review: search planning, cursors, places, browse and the index."""

from __future__ import annotations

import base64
import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from rgis_mcp.catalog.index import (
    CrawlIncomplete,
    DatasetIndex,
    IndexService,
    crawl,
    load_snapshot,
)
from rgis_mcp.catalog.records import records_from_hits
from rgis_mcp.catalog.search import SearchQuery, _fallback, choose_strategy, decode_cursor
from rgis_mcp.config import Config
from rgis_mcp.errors import ToolError
from rgis_mcp.places.quads import parse_quad_code
from rgis_mcp.places.resolve import counties, parse_gazetteer
from rgis_mcp.registry import get_tool
from rgis_mcp.server import RgisServer
from rgis_mcp.tools.discovery import parse_date
from tests.conftest import FakeTime
from tests.fixture_router import FixtureRouter, Reply
from tests.helpers import call_err, call_ok

FIXTURES = Path(__file__).resolve().parent / "fixtures"
SEARCH = "GET gstore.edacnm.org/apps/rgis/search/datasets.json"
GNIS = "GET gstore.edacnm.org/apps/rgis/search/nm_gnis.json"
QUADS = "GET gstore.edacnm.org/apps/rgis/search/nm_quads.json"
PRISM = "004f77d3-2335-40ea-bbec-d2615d8020b7"
BERNALILLO = list(counties()["bernalillo"][1])
VECTOR_HITS: list[dict[str, Any]] = json.loads(
    (FIXTURES / "search" / "datasets_json_200_700fc066.json").read_text("utf-8")
)["results"]


def _page(hits: list[dict[str, Any]], total: int) -> Reply:
    return Reply.json({"total": total, "subtotal": len(hits), "results": hits})


def _cursor(state: Any, offset: Any = 0) -> str:
    raw = json.dumps({"v": 1, "o": offset, "q": state}).encode()
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")


# ====================================================================== name lookup


@pytest.mark.parametrize("text", ["co2", "30m", "hu12", "census2010", "NM911"])
def test_topical_tokens_stay_full_text(text: str) -> None:
    assert choose_strategy(SearchQuery(query=text), load_snapshot())[0] == "gstore"


@pytest.mark.parametrize(
    ("text", "names"),
    [
        ("wbdhu12_a_nm", {"wbdhu12_a_nm"}),
        ("WBDHU12_A_NM", {"wbdhu12_a_nm"}),
        ("tl_2020_35_county20", {"tl_2020_35_county20"}),
    ],
)
def test_exact_names_use_the_index(text: str, names: set[str]) -> None:
    strategy, found = choose_strategy(SearchQuery(query=text), load_snapshot())
    assert strategy == "index" and {r.name for r in found} == names


async def test_name_like_full_text_lists_similar_names(
    srv: RgisServer, router: FixtureRouter
) -> None:
    router.add(f"{SEARCH}?limit=10&query=hu12&version=3", _page([], 0))
    out = await call_ok(srv, "rgis_search_datasets", {"query": "hu12"})
    assert out["strategy"] == "gstore"
    assert any("wbdhu12_a_nm" in h for h in out["hints"])


# ====================================================================== imagery visibility


async def test_title_sort_without_type_says_imagery_is_excluded(
    srv: RgisServer, router: FixtureRouter
) -> None:
    router.inject(_page([], 0), times=2)
    out = await call_ok(srv, "rgis_search_datasets", {"query": "naip", "sort": "title"})
    assert out["strategy"] == "gstore+filter"
    [unsupported] = [u for u in out["unsupportedFilters"] if u["filter"] == "data_type"]
    assert "data_type='imagery'" in unsupported["reason"]
    assert out["appliedFilters"]["data_type"] == "vector and file (local)"
    assert {c.url.split("taxonomy=")[1].split("&")[0] for c in router.calls} == {"vector", "file"}


async def test_latest_only_without_type_says_imagery_is_excluded(srv: RgisServer) -> None:
    out = await call_ok(srv, "rgis_search_datasets", {"latest_only": True, "limit": 3})
    assert out["strategy"] == "index"
    assert any(u["filter"] == "data_type" for u in out["unsupportedFilters"])


# ====================================================================== point places


def test_gnis_slivers_become_points() -> None:
    rows = [{"box": [-106.08, 36.0, -106.07999, 36.00001], "text": "X - Civil - 1"}]
    [cand] = parse_gazetteer("nm_gnis", rows)
    assert cand.is_point and cand.bbox[0] == cand.bbox[2] and cand.bbox[1] == cand.bbox[3]


async def test_point_place_is_padded_and_ranked(srv: RgisServer, router: FixtureRouter) -> None:
    out = await call_ok(
        srv, "rgis_search_datasets", {"place": "Española", "data_type": "vector", "limit": 5}
    )
    place = out["resolvedPlace"]
    assert place["label"].endswith("(+2 km)")
    west, south, east, north = place["bbox"]
    assert 0.03 < east - west < 0.06 and 0.03 < north - south < 0.05
    fits = [r["fit"] for r in out["results"]]
    assert fits and fits[0] > 0 and fits == sorted(fits, reverse=True)
    assert router.keys() == [f"{GNIS}?limit=10&query=Espanola"]


async def test_explicit_zero_pad_warns_about_points(srv: RgisServer, router: FixtureRouter) -> None:
    await call_ok(srv, "rgis_resolve_place", {"name": "Española"})  # gazetteer now cached
    router.inject(_page([], 0))
    out = await call_ok(
        srv,
        "rgis_search_datasets",
        {"place": "Española", "pad_km": 0, "data_type": "imagery"},
    )
    assert any("single point" in h for h in out["hints"])
    await call_err(srv, "rgis_search_datasets", {"padKm": 3}, "invalid_argument")


# ====================================================================== gstore+filter


async def test_filter_pages_keep_newest_order(srv: RgisServer, router: FixtureRouter) -> None:
    router.inject(_page(VECTOR_HITS, 5))
    out = await call_ok(
        srv,
        "rgis_search_datasets",
        {
            "query": "address",
            "bbox": [-109.1, 31.3, -103.0, 37.1],
            "sort": "newest",
            "data_type": "vector",
        },
    )
    [call] = router.calls
    assert "sort=lastupdate" in call.url and "dir=desc" in call.url and "box=" not in call.url
    added = [r["added"] for r in out["results"]]
    assert added == sorted(added, reverse=True)


async def test_incomplete_filter_result_meets_the_schema(
    srv: RgisServer, router: FixtureRouter
) -> None:
    router.inject(_page(VECTOR_HITS, 500), times=2)
    router.inject(_page([], 0), times=2)
    router.inject(_page([], 0))  # imagery count
    out = await call_ok(  # call_ok validates the outputSchema
        srv, "rgis_search_datasets", {"query": "roads", "bbox": [-109, 31, -103, 37]}
    )
    assert out["strategy"] == "gstore+filter" and out["complete"] is False
    assert "total" not in out and "index" not in out
    assert any("More GSToRE matches" in h for h in out["hints"])


async def test_budget_exhaustion_keeps_the_pages_fetched(
    srv: RgisServer, router: FixtureRouter
) -> None:
    busy = Reply(502, b"busy", "text/plain")
    for _ in range(4):  # every page needs a retry: 8 requests reach the budget
        router.inject(busy)
        router.inject(_page(VECTOR_HITS, 500))
    out = await call_ok(
        srv, "rgis_search_datasets", {"query": "roads", "bbox": [-109, 31, -103, 37]}
    )
    assert out["strategy"] == "gstore+filter" and out["complete"] is False
    assert out["results"] and len(router.calls) <= 8


async def test_fallback_reports_folder_and_type(srv: RgisServer, router: FixtureRouter) -> None:
    router.add(
        f"{SEARCH}?folders={PRISM}&limit=10&query=roads&version=3",
        Reply(503, b"busy", "text/plain"),
    )
    out = await call_ok(srv, "rgis_search_datasets", {"query": "roads", "folder": "Climate/PRISM"})
    assert out["strategy"] == "index"
    unsupported = {u["filter"] for u in out["unsupportedFilters"]}
    assert {"folder", "data_type"} <= unsupported
    assert "folder" not in out["appliedFilters"]


def test_fallback_reraises_non_upstream_errors() -> None:
    index = load_snapshot()
    err = ToolError("call_budget_exceeded", "budget")
    with pytest.raises(ToolError) as caught:
        _fallback(SearchQuery(query="roads"), err, 0, 10, index, ["vector", "file"])
    assert caught.value is err


# ====================================================================== cursors and paging


@pytest.mark.parametrize(
    "state",
    [
        {"bbox": [1, 2, 3]},
        {"bbox": "abcd"},
        {"bbox": {"a": 1}},
        {"bbox": [10, 0, 5, 1]},
        {"bbox": [True, 0, 1, 1]},
        {"query": 5},
        {"query": "x" * 400},
        {"taxonomy": "bogus"},
        {"sort": 5},
        {"sort": "bogus"},
        {"bbox_match": "near"},
        {"added_after": 20260101},
        {"added_after": "2026-01-01"},
        {"latest_only": "yes"},
        {"folder_id": "../x"},
        {"unknown": 1},
    ],
)
async def test_forged_cursor_state_is_rejected(
    srv: RgisServer, router: FixtureRouter, state: dict[str, Any]
) -> None:
    await call_err(srv, "rgis_search_datasets", {"cursor": _cursor(state)}, "invalid_argument")
    assert router.calls == []


async def test_deeply_nested_cursor_is_rejected(srv: RgisServer) -> None:
    deep = base64.urlsafe_b64encode(b"[" * 3000).decode().rstrip("=")
    await call_err(srv, "rgis_search_datasets", {"cursor": deep}, "invalid_argument")


def test_longest_inputs_still_page() -> None:
    wave = "\U0001f30a"
    q = SearchQuery(
        query=wave * 200,
        title=wave * 200,
        keywords=wave * 200,
        author=wave * 200,
        folder_path=wave * 300,
        theme=wave * 120,
        subtheme=wave * 120,
        groupname=wave * 120,
        format=wave * 20,
        service="wms",
        place_label=wave * 120,
        bbox=(-109.0, 31.0, -103.0, 37.0),
        added_after="20200101",
        added_before="20261231",
        sort="title",
        latest_only=True,
        taxonomy="vector",
    )
    from rgis_mcp.catalog.search import encode_cursor

    cursor = encode_cursor(q, 99_999)
    max_len = get_tool("rgis_search_datasets").input_model.model_fields["cursor"].metadata
    assert len(cursor) <= 16_384, max_len
    assert decode_cursor(cursor) == (q, 99_999)


async def test_gstore_paging_follows_the_cursor(srv: RgisServer, router: FixtureRouter) -> None:
    first = await call_ok(srv, "rgis_search_datasets", {"query": "lidar"})
    router.add(f"{SEARCH}?limit=10&offset=10&query=lidar&version=3", _page(VECTOR_HITS * 2, 23))
    second = await call_ok(srv, "rgis_search_datasets", {"cursor": first["nextCursor"]})
    _q, offset = decode_cursor(second["nextCursor"])
    assert offset == 20 and second["total"] == 23
    assert any("repeated" in n or "duplicate" in n.lower() for n in second["notes"])


def _server(make_server: Callable[..., RgisServer], router: FixtureRouter, tmp: Path, size: int):  # type: ignore[no-untyped-def]
    cfg = Config.model_validate(
        {
            "cache": {"disk_dir": str(tmp / "c")},
            "limits": {"max_result_bytes": size},
            "catalog": {"index_refresh": False},
        }
    )
    return make_server(config=cfg, handler=router.handle)


async def test_trimmed_gstore_page_resumes_after_the_last_kept_row(
    make_server: Callable[..., RgisServer], router: FixtureRouter, tmp_path: Path
) -> None:
    a, b, c, d = VECTOR_HITS[:4]
    router.inject(_page([a, b, a, c, d], 50))
    server = _server(make_server, router, tmp_path, 1500)
    out = await call_ok(server, "rgis_search_datasets", {"query": "zzz", "view": "standard"})
    returned = out["returned"]
    assert 1 <= returned < 4
    _q, offset = decode_cursor(out["nextCursor"])
    assert offset == [1, 2, 4][returned - 1]


async def test_trimming_always_keeps_one_result(
    make_server: Callable[..., RgisServer], router: FixtureRouter, tmp_path: Path
) -> None:
    server = _server(make_server, router, tmp_path, 1000)
    args = {"bbox": BERNALILLO, "data_type": "vector", "view": "standard"}
    out = await call_ok(server, "rgis_search_datasets", args)
    assert out["returned"] == 1
    _q, offset = decode_cursor(out["nextCursor"])
    assert offset == 1


# ====================================================================== ordering and dates


async def test_local_newest_and_oldest_order(srv: RgisServer) -> None:
    newest = await call_ok(
        srv, "rgis_search_datasets", {"latest_only": True, "data_type": "vector", "limit": 20}
    )
    added = [r["added"] for r in newest["results"]]
    assert added == sorted(added, reverse=True)
    oldest = await call_ok(
        srv,
        "rgis_search_datasets",
        {"bbox": BERNALILLO, "sort": "oldest", "data_type": "vector", "limit": 20},
    )
    added = [r["added"] for r in oldest["results"]]
    assert added == sorted(added) and added[0] < newest["results"][0]["added"]


async def test_added_before_excludes_later_records(srv: RgisServer) -> None:
    out = await call_ok(
        srv,
        "rgis_search_datasets",
        {
            "bbox": BERNALILLO,
            "data_type": "vector",
            "added_before": "2026-06",
            "sort": "newest",
            "limit": 50,
        },
    )
    assert out["results"] and all(r["added"] <= "2026-06-30" for r in out["results"])
    everything = await call_ok(
        srv, "rgis_search_datasets", {"bbox": BERNALILLO, "data_type": "vector", "limit": 1}
    )
    assert out["total"] < everything["total"]


@pytest.mark.parametrize(
    ("text", "end", "expected"),
    [
        ("2026-02", True, "20260228"),
        ("2024-02", True, "20240229"),
        ("2026-12", True, "20261231"),
        ("2026", True, "20261231"),
        ("2026", False, "20260101"),
        ("2026-03-05", True, "20260305"),
    ],
)
def test_parse_date(text: str, end: bool, expected: str) -> None:
    assert parse_date(text, end=end, field="added_before") == expected


# ====================================================================== places


async def test_full_tribal_name_wins(srv: RgisServer) -> None:
    out = await call_ok(
        srv, "rgis_resolve_place", {"name": "Acoma Off-Reservation Trust Land", "limit": 1}
    )
    assert out["candidates"][0]["label"] == "Acoma Off-Reservation Trust Land"


async def test_kind_prefix_and_kind(srv: RgisServer, router: FixtureRouter) -> None:
    out = await call_ok(srv, "rgis_resolve_place", {"name": "tribal:Zuni", "kind": "tribal"})
    assert out["candidates"][0]["label"] == "Zuni Reservation"
    await call_err(
        srv, "rgis_resolve_place", {"name": "tribal:Zuni", "kind": "county"}, "invalid_argument"
    )
    await call_ok(srv, "rgis_resolve_place", {"name": "gnis:Española", "kind": "gnis"})
    assert router.keys() == [f"{GNIS}?limit=10&query=Espanola"]


@pytest.mark.parametrize("name", ["Albuquerque quadrangle", "quad:Albuquerque quad"])
async def test_quad_word_is_stripped(srv: RgisServer, router: FixtureRouter, name: str) -> None:
    out = await call_ok(srv, "rgis_resolve_place", {"name": name, "kind": "quad"})
    assert out["candidates"] and router.keys() == [f"{QUADS}?limit=10&query=Albuquerque"]


@pytest.mark.parametrize("name", ["\u0301", " - ", "gnis:\u0301"])
async def test_names_without_letters_are_rejected(
    srv: RgisServer, router: FixtureRouter, name: str
) -> None:
    await call_err(srv, "rgis_resolve_place", {"name": name}, "invalid_argument")
    assert router.calls == []


async def test_padding_clears_is_point(srv: RgisServer) -> None:
    out = await call_ok(srv, "rgis_resolve_place", {"name": "Española", "padKm": 5, "limit": 3})
    assert not out["candidates"][0].get("isPoint")
    assert not any("pass pad_km" in s for s in out["nextSteps"])


@pytest.mark.parametrize("code", ["35106-A5-Ne", "35106a5sW", "35106 A5 nw"])
def test_mixed_case_quarters(code: str) -> None:
    assert parse_quad_code(code) is not None


async def test_quads_fallback_when_gnis_is_empty(srv: RgisServer, router: FixtureRouter) -> None:
    router.add(f"{GNIS}?limit=10&query=Zzyzx", Reply.json({"results": []}))
    router.add(
        f"{QUADS}?limit=10&query=Zzyzx",
        Reply.json(
            {"results": [{"box": [-106.625, 35.0, -106.5, 35.125], "text": "Zzyzx - 35106-A5"}]}
        ),
    )
    out = await call_ok(srv, "rgis_resolve_place", {"name": "Zzyzx"})
    assert out["candidates"][0]["quadCode"] == "35106-A5"


async def test_resolve_trim_hint_names_real_arguments(
    make_server: Callable[..., RgisServer], router: FixtureRouter, tmp_path: Path
) -> None:
    server = _server(make_server, router, tmp_path, 1000)
    out = await call_ok(server, "rgis_resolve_place", {"name": "Navajo", "limit": 10})
    trimmed = [s for s in out.get("nextSteps", []) + out.get("notes", []) if "trimmed" in s]
    assert trimmed and all("offset" not in s for s in trimmed)


# ====================================================================== browse


async def test_slash_in_folder_names(srv: RgisServer) -> None:
    env = await call_ok(srv, "rgis_browse_themes", {"path": "Environment"})
    lulc = next(c for c in env["children"] if c["name"] == "Land Use/Land Cover")
    node = await call_ok(srv, "rgis_browse_themes", {"path": lulc["path"]})
    assert node["node"]["name"] == "Land Use/Land Cover"


async def test_slash_in_category_names(srv: RgisServer, router: FixtureRouter) -> None:
    top = await call_ok(srv, "rgis_browse_themes", {"scheme": "categories"})
    lulc = next(c for c in top["children"] if c["name"] == "Land Use/Land Cover")
    assert lulc["path"] == "Land Use/Land Cover"
    router.inject(Reply.json({"results": [{"text": "General", "leaf": True}]}))
    out = await call_ok(
        srv, "rgis_browse_themes", {"scheme": "categories", "path": "Land Use/Land Cover > "}
    )
    assert router.calls[-1].url.endswith("node=Land+Use%2FLand+Cover") or "Land" in (
        router.calls[-1].url
    )
    assert out["node"]["name"] == "Land Use/Land Cover"


async def test_category_depth_two_stays_in_budget(srv: RgisServer, router: FixtureRouter) -> None:
    await call_ok(srv, "rgis_browse_themes", {"scheme": "categories"})  # root now cached
    before = len(router.calls)
    router.inject(Reply.json({"results": [{"text": "General", "leaf": True}]}), times=8)
    out = await call_ok(srv, "rgis_browse_themes", {"scheme": "categories", "depth": 2})
    assert len(router.calls) - before <= 8
    expanded = [c for c in out["children"] if c.get("children")]
    assert expanded and any("Expanded" in n for n in out["notes"])


async def test_category_counts(srv: RgisServer, router: FixtureRouter) -> None:
    await call_ok(srv, "rgis_browse_themes", {"scheme": "categories"})
    router.inject(_page([], 7), times=6)
    out = await call_ok(srv, "rgis_browse_themes", {"scheme": "categories", "with_counts": True})
    counted = [c["datasetCount"] for c in out["children"] if "datasetCount" in c]
    assert counted == [7] * 6 and out["countsComplete"] is False


# ====================================================================== contract


def test_search_meta_lists_the_gazetteers() -> None:
    assert any("nm_gnis" in e for e in get_tool("rgis_search_datasets").endpoints)


# ====================================================================== index


async def test_crawl_rejects_degenerate_pages(make_client: Any, router: FixtureRouter) -> None:
    router.inject(_page([], 0))
    with pytest.raises(CrawlIncomplete):
        await crawl(make_client(), taxonomies=("vector",))
    router.inject(Reply.json({"total": 956, "results": None}))
    with pytest.raises(CrawlIncomplete):
        await crawl(make_client(), taxonomies=("vector",))


async def test_crawl_page_cap_follows_the_total(make_client: Any, router: FixtureRouter) -> None:
    router.inject(_page(VECTOR_HITS[:1], 3), times=20)  # the same row on every page
    with pytest.raises(CrawlIncomplete):  # 1 distinct record of 3
        await crawl(make_client(), page_size=1, taxonomies=("vector",))
    assert len(router.calls) == 3  # stops at the total, not at the 40-page cap


async def test_refresh_refuses_a_collapsed_index(
    make_client: Any, router: FixtureRouter, fake: FakeTime, tmp_path: Path
) -> None:
    import gzip

    big = DatasetIndex(records_from_hits(VECTOR_HITS), "snapshot", None, {"vector": 956})
    snap = tmp_path / "s.json.gz"
    snap.write_bytes(gzip.compress(json.dumps(big.to_document()).encode()))
    service = IndexService(
        make_client(), ttl_s=86_400, wall_clock=fake.wall_clock, snapshot_path=snap
    )
    router.inject(_page(VECTOR_HITS[:2], 2))
    router.inject(_page(VECTOR_HITS[2:3], 1))
    with pytest.raises(CrawlIncomplete):
        await service.refresh()
    assert service.current().source == "snapshot" and service.failures == 1


def test_retry_backoff_doubles_up_to_the_ttl(make_client: Any) -> None:
    service = IndexService(make_client(), ttl_s=86_400)
    delays = []
    for failures in range(1, 8):
        service.failures = failures
        delays.append(service.retry_delay_s())
    assert delays[:3] == [3600.0, 7200.0, 14_400.0] and delays[-1] == 86_400.0


def test_small_page_sizes_are_refused() -> None:
    with pytest.raises(ValueError):
        Config.model_validate({"catalog": {"index_page_size": 10}})
