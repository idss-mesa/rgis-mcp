"""Compact records, the D13 index (crawl, service, snapshot) and search planning units."""

from __future__ import annotations

import asyncio
import copy
import gzip
import json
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
from rgis_mcp.catalog.records import (
    DatasetRecord,
    fit_score,
    from_hit,
    latest_only,
    records_from_hits,
    series_key,
)
from rgis_mcp.catalog.search import (
    SearchQuery,
    choose_strategy,
    decode_cursor,
    encode_cursor,
    local_filter,
)
from rgis_mcp.errors import ToolError
from rgis_mcp.sanitize import LEAK_MARKERS
from tests.conftest import FakeTime
from tests.fixture_router import FixtureRouter, Reply

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures"


def _hits(name: str) -> list[dict[str, Any]]:
    doc = json.loads((FIXTURES / "search" / name).read_text("utf-8"))
    return list(doc["results"])


VECTOR_HITS = _hits("datasets_json_200_700fc066.json")  # 5 vector, newest first
FILE_HITS = _hits("datasets_json_200_5eb06f74.json")  # 2 file


def _record(**kw: Any) -> DatasetRecord:
    base = from_hit(VECTOR_HITS[0])
    assert base is not None
    from dataclasses import replace

    return replace(base, **kw)


# ---------------------------------------------------------------------- records


def test_from_hit_keeps_discovery_fields() -> None:
    rec = from_hit(VECTOR_HITS[0])
    assert rec is not None
    assert rec.name == "NM911_Address_202611" and rec.data_type == "vector"
    assert rec.added == "20261201" and rec.services == ("wms", "wfs")
    assert "geojson" in rec.formats and rec.metadata == ("FGDC-STD-001-1998", "ISO-19115:2003")
    assert rec.categories == (("Structures", "Address Points", "E911 Data"),)
    assert rec.author is None  # "Unknown"
    assert DatasetRecord.from_compact(rec.to_compact()) == rec


def test_from_hit_rejects_and_sanitizes() -> None:
    hit = copy.deepcopy(VECTOR_HITS[0])
    assert from_hit({**hit, "uuid": "x"}) is None
    assert from_hit({**hit, "taxonomy": "map"}) is None
    dirty = from_hit(
        {
            **hit,
            "description": "<b>Roads</b> at /geodata/rgis/x.shp",
            "name": "bad name with spaces",
            "lastupdate": "2026",
            "spatial": {"bbox": [1, 2], "epsg": "4326"},
            "author": "EDAC",
        }
    )
    assert dirty is not None
    assert "<b>" not in dirty.title and "/geodata/" not in dirty.title
    assert dirty.name == "bad name with spaces" and dirty.added is None
    assert dirty.bbox is None and dirty.epsg is None and dirty.author == "EDAC"


def test_duplicates_are_removed() -> None:
    hits = _hits("datasets_json_200_6b7549e0.json")  # title=AIANNH repeats a uuid (E8)
    assert len(records_from_hits(hits)) == len({h["uuid"] for h in hits}) < len(hits)


def test_fit_score() -> None:
    county = (-107.2, 34.87, -106.15, 35.22)
    assert fit_score(county, county) == 1.0
    assert fit_score((-109.05, 31.33, -103.0, 37.0), county) < 0.05
    assert fit_score((-100.0, 40.0, -99.0, 41.0), county) == 0.0
    assert fit_score((-106.5, 35.0, -106.5, 35.0), county) == 1.0


def test_series_keys() -> None:
    nov = _record(name="NM911_Address_202611", title="New Mexico Address Points - November 2026")
    oct_ = _record(
        uuid="4a1a791b-0000-4000-8000-000000000000",
        name="NM911_Address_202610",
        title="New Mexico Address Points - October 2026",
        added="20261030",
    )
    county20 = _record(name="tl_2020_35_county20", title="2020 County Boundaries")
    county10 = _record(name="tl_2010_35_county10", title="2010 County Boundaries")
    assert series_key(nov) == series_key(oct_)
    assert series_key(county20) != series_key(county10)
    assert series_key(_record(name="2020", title="x")).startswith("uuid:")
    kept, dropped = latest_only([oct_, nov, county20])
    assert [r.name for r in kept] == ["NM911_Address_202611", "tl_2020_35_county20"]
    assert dropped == 1


# ---------------------------------------------------------------------- planning


def test_cursor_round_trip_and_tamper() -> None:
    q = SearchQuery(query="roads", bbox=(-107.0, 35.0, -106.0, 36.0), latest_only=True)
    back, offset = decode_cursor(encode_cursor(q, 20))
    assert back == q and offset == 20 and back.fingerprint() == q.fingerprint()
    for bad in ("", "!!!", encode_cursor(q, 20)[:-4] + "AAAA", "x" * 5000):
        with pytest.raises(ToolError):
            decode_cursor(bad)
    raw = json.dumps({"v": 1, "o": -1, "q": {}}).encode()
    import base64

    with pytest.raises(ToolError):
        decode_cursor(base64.urlsafe_b64encode(raw).decode())


def test_strategy_choice() -> None:
    index = DatasetIndex([r for r in records_from_hits(VECTOR_HITS)], "snapshot", None)
    box = (-107.0, 35.0, -106.0, 36.0)
    assert choose_strategy(SearchQuery(query="roads"), index)[0] == "gstore"
    assert choose_strategy(SearchQuery(bbox=box), index)[0] == "index"
    assert choose_strategy(SearchQuery(bbox=box, query="roads"), index)[0] == "gstore+filter"
    assert choose_strategy(SearchQuery(bbox=box, taxonomy="geoimage"), index)[0] == "gstore"
    assert choose_strategy(SearchQuery(latest_only=True), index)[0] == "index"
    strategy, named = choose_strategy(SearchQuery(query="NM911_RCL_202611"), index)
    assert strategy == "index" and [r.name for r in named] == ["NM911_RCL_202611"]
    assert choose_strategy(SearchQuery(query="NM911_RCL_202611", taxonomy="file"), index)[0] == (
        "gstore"
    )


def test_local_filters() -> None:
    recs = records_from_hits(VECTOR_HITS + FILE_HITS)
    assert {r.taxonomy for r in local_filter(recs, SearchQuery(taxonomy="file"), text=False)} == {
        "file"
    }
    roads = local_filter(recs, SearchQuery(subtheme="roads"), text=False)
    assert [r.name for r in roads] == ["NM911_RCL_202611"]
    assert local_filter(recs, SearchQuery(format="GeoJSON"), text=False)
    assert not local_filter(recs, SearchQuery(service="wcs"), text=False)
    dated = local_filter(recs, SearchQuery(added_after="20261201"), text=False)
    assert {r.added for r in dated} == {"20261201"}
    words = local_filter(recs, SearchQuery(query="address nov"), text=True)
    assert [r.name for r in words] == ["NM911_Address_202611"]


# ---------------------------------------------------------------------- crawl


def _page(hits: list[dict[str, Any]], total: int) -> Reply:
    return Reply.json({"total": total, "subtotal": len(hits), "results": hits})


async def test_crawl_pages_each_taxonomy(make_client: Any, router: FixtureRouter) -> None:
    router.inject(_page(VECTOR_HITS[:2], 5))
    router.inject(_page(VECTOR_HITS[2:4], 5))
    router.inject(_page(VECTOR_HITS[4:], 5))
    router.inject(_page(FILE_HITS, 2))
    client = make_client()
    index = await crawl(client, page_size=2, wall_clock=lambda: 1_800_000_000.0)
    assert len(index) == 7 and index.totals == {"vector": 5, "file": 2}
    assert index.source == "live" and index.retrieved == "2027-01-15T08:00:00+00:00"
    urls = [c.url for c in router.calls]
    assert all("sort=lastupdate" in u and "dir=desc" in u and "limit=2" in u for u in urls)
    assert "offset=2" in urls[1] and "offset=4" in urls[2] and "taxonomy=file" in urls[3]


async def test_crawl_refuses_a_partial_index(make_client: Any, router: FixtureRouter) -> None:
    router.inject(_page(VECTOR_HITS[:2], 50))
    router.inject(_page([], 50))
    with pytest.raises(CrawlIncomplete):
        await crawl(make_client(), page_size=2, taxonomies=("vector",))


# ---------------------------------------------------------------------- service


_SMALL = DatasetIndex(
    records_from_hits(VECTOR_HITS[:3]), "snapshot", "2026-11-01T00:00:00+00:00", {"vector": 5}
)


def _service(client: Any, fake: FakeTime, tmp_path: Path, **kw: Any) -> IndexService:
    """A service whose bundled snapshot is a small one (5 vector records upstream)."""
    snap = tmp_path / "small.snapshot.json.gz"
    if not snap.exists():
        snap.write_bytes(gzip.compress(json.dumps(_SMALL.to_document()).encode()))
    return IndexService(
        client,
        ttl_s=86_400,
        page_size=100,
        wall_clock=fake.wall_clock,
        snapshot_path=snap,
        **kw,
    )


async def test_service_snapshot_then_refresh_then_disk(
    make_client: Any, router: FixtureRouter, fake: FakeTime, tmp_path: Path
) -> None:
    client = make_client(disk=tmp_path / "cache")
    service = _service(client, fake, tmp_path)
    assert service.current().source == "snapshot" and service.is_stale()
    router.inject(_page(VECTOR_HITS, 5))
    router.inject(_page(FILE_HITS, 2))
    await service.refresh()
    status = service.status()
    assert status["source"] == "live" and status["records"] == 7 and not status["stale"]
    reborn = _service(make_client(disk=tmp_path / "cache"), fake, tmp_path)
    assert reborn.current().source == "disk" and len(reborn.current()) == 7


async def test_service_failure_keeps_the_index(
    make_client: Any, router: FixtureRouter, fake: FakeTime, tmp_path: Path
) -> None:
    service = _service(make_client(), fake, tmp_path)
    before = service.current()
    router.inject(Reply(503, b"busy", "text/plain"), times=2)
    with pytest.raises(Exception):  # noqa: B017 - an RgisApiError from the client
        await service.refresh()
    assert service.current() is before and service.status()["lastError"] == "RgisApiError"


async def test_background_loop_refreshes_then_waits(
    make_client: Any, router: FixtureRouter, fake: FakeTime, tmp_path: Path
) -> None:
    sleeps: list[float] = []

    async def sleep(seconds: float) -> None:
        sleeps.append(seconds)
        if len(sleeps) >= 3:
            raise asyncio.CancelledError

    service = _service(make_client(), fake, tmp_path, sleep=sleep)
    router.inject(_page(VECTOR_HITS, 5))
    router.inject(_page(FILE_HITS, 2))
    service.start(initial_delay_s=0.0)
    service.start()  # idempotent
    with pytest.raises(asyncio.CancelledError):
        assert service._task is not None
        await service._task
    assert service.refreshes == 1 and sleeps[0] == 0.0 and sleeps[1] == pytest.approx(86_400)
    await service.stop()


async def test_background_loop_backs_off_after_failure(
    make_client: Any, router: FixtureRouter, fake: FakeTime, tmp_path: Path
) -> None:
    sleeps: list[float] = []

    async def sleep(seconds: float) -> None:
        sleeps.append(seconds)
        if len(sleeps) >= 2:
            raise asyncio.CancelledError

    service = _service(make_client(), fake, tmp_path, sleep=sleep)
    router.inject(Reply(503, b"busy", "text/plain"), times=2)
    service.start(initial_delay_s=1.0)
    assert service._task is not None
    with pytest.raises(asyncio.CancelledError):
        await service._task
    assert sleeps == [1.0, 3600.0]
    await service.stop()


def test_bad_snapshots_give_an_empty_index(tmp_path: Path) -> None:
    broken = tmp_path / "broken.json.gz"
    broken.write_bytes(b"not gzip")
    assert load_snapshot(broken).source == "empty"
    wrong = tmp_path / "wrong.json.gz"
    wrong.write_bytes(gzip.compress(json.dumps({"format": 9}).encode()))
    assert load_snapshot(wrong).source == "empty"


async def test_zero_ttl_never_starts(make_client: Any, fake: FakeTime) -> None:
    service = IndexService(make_client(), ttl_s=0, wall_clock=fake.wall_clock)
    service.start()
    assert service._task is None


def test_bundled_snapshot_is_clean() -> None:
    index = load_snapshot()
    assert len(index) >= 1900 and index.totals["vector"] >= 900
    text = json.dumps(index.to_document())
    for marker in LEAK_MARKERS:
        assert marker not in text
    assert len({r.uuid for r in index.records}) == len(index)
