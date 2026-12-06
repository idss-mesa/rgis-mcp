"""The D13 local index of non-imagery records (vector and file; about 1,974).

Why: GSToRE's ``box=`` matches only datasets lying entirely inside the box (E6), no
search parameter matches a dataset's file or layer name (E7), and pages repeat records
and versions (E8). With every vector and file record held locally, area search can test
overlap, names can be looked up, and ``latest_only`` can see whole series. Imagery
(about 89.6k tiles) is not indexed; upstream ``box=`` is right for small tiles.

Sources, best first: a live crawl, the disk cache (stdio), the bundled snapshot
(``resources_static/index.snapshot.json.gz``). A crawl is about 20 pages of 100
records at one request in flight, outside any tool call: it takes tokens from the shared
bucket but is not charged to ``max_requests_per_call``. A tool call never waits for it.
"""

from __future__ import annotations

import asyncio
import contextlib
import datetime as dt
import gzip
import json
import math
import time
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal

import structlog

from rgis_mcp.catalog.records import DatasetRecord, records_from_hits
from rgis_mcp.context import UpstreamStats
from rgis_mcp.gstore.endpoints import SEARCH_DATASETS
from rgis_mcp.textutil import fold

if TYPE_CHECKING:
    from rgis_mcp.gstore.client import GstoreClient

log = structlog.get_logger("rgis_mcp.index")

SNAPSHOT_PATH = Path(__file__).resolve().parents[1] / "resources_static" / "index.snapshot.json.gz"
SNAPSHOT_FORMAT = 1
INDEXED_TAXONOMIES: tuple[str, ...] = ("vector", "file")
DISK_KEY = "nonimagery-index:v1"
#: A crawl that saw fewer than this share of a taxonomy's records is discarded.
MIN_COVERAGE = 0.95
#: Pages beyond ``ceil(total / page_size)`` a crawl may fetch (pages repeat rows, E8).
EXTRA_PAGES = 3
#: Hard cap per taxonomy, whatever the total says.
MAX_PAGES_PER_TAXONOMY = 40
#: First retry after a failed refresh; doubles each time, up to the TTL.
RETRY_AFTER_FAILURE_S = 3600.0
#: A refresh whose count for a taxonomy falls below this share of the current index's is
#: refused as a likely upstream fault (GSToRE briefly answering ``total: 0``).
MIN_SHRINK = 0.5

IndexSource = Literal["live", "disk", "snapshot", "empty"]


@dataclass
class DatasetIndex:
    records: list[DatasetRecord]
    source: IndexSource
    #: When the records were fetched from GSToRE (UTC, ISO 8601).
    retrieved: str | None
    #: Upstream totals per taxonomy at crawl time.
    totals: dict[str, int] = field(default_factory=dict)
    by_uuid: dict[str, DatasetRecord] = field(init=False)
    _names: dict[str, list[DatasetRecord]] = field(init=False)

    def __post_init__(self) -> None:
        self.by_uuid = {r.uuid: r for r in self.records}
        self._names = {}
        for rec in self.records:
            self._names.setdefault(fold(rec.name), []).append(rec)

    def __len__(self) -> int:
        return len(self.records)

    def by_name(
        self, text: str, mode: Literal["exact", "prefix", "contains"] = "exact"
    ) -> list[DatasetRecord]:
        """Records whose name equals, starts with or contains ``text`` (case and accents ignored)."""
        key = fold(text)
        if not key:
            return []
        if mode == "exact":
            return list(self._names.get(key, ()))
        if mode == "prefix":
            return [r for name, recs in self._names.items() if name.startswith(key) for r in recs]
        return [r for name, recs in self._names.items() if key in name for r in recs]

    def to_document(self) -> dict[str, Any]:
        return {
            "format": SNAPSHOT_FORMAT,
            "retrieved": self.retrieved,
            "totals": self.totals,
            "data": [r.to_compact() for r in self.records],
        }

    @classmethod
    def from_document(cls, doc: Any, source: IndexSource) -> DatasetIndex | None:
        if not isinstance(doc, dict) or doc.get("format") != SNAPSHOT_FORMAT:
            return None
        rows = doc.get("data")
        if not isinstance(rows, list):
            return None
        records: list[DatasetRecord] = []
        for row in rows:
            try:
                records.append(DatasetRecord.from_compact(row))
            except (AttributeError, IndexError, KeyError, TypeError, ValueError):
                continue  # a corrupt row (not an object, short category) is dropped
        raw = doc.get("totals")
        totals = (
            {str(k): v for k, v in raw.items() if isinstance(v, int)}
            if isinstance(raw, dict)
            else {}
        )
        retrieved = doc.get("retrieved")
        return cls(records, source, retrieved if isinstance(retrieved, str) else None, totals)


def load_snapshot(path: Path = SNAPSHOT_PATH) -> DatasetIndex:
    try:
        doc = json.loads(gzip.decompress(path.read_bytes()).decode("utf-8"))
    except (OSError, ValueError, EOFError) as exc:
        log.warning("index.snapshot_unreadable", error=type(exc).__name__)
        return DatasetIndex([], "empty", None)
    return DatasetIndex.from_document(doc, "snapshot") or DatasetIndex([], "empty", None)


class CrawlIncomplete(Exception):
    """A crawl saw too few records to replace the current index."""


async def crawl(
    client: GstoreClient,
    *,
    page_size: int = 100,
    taxonomies: Sequence[str] = INDEXED_TAXONOMIES,
    wall_clock: Callable[[], float] = time.time,
    stats: UpstreamStats | None = None,
) -> DatasetIndex:
    """Page through every vector and file record, one request at a time (D13)."""
    stats = stats or UpstreamStats(max_requests=None)
    hits: list[Any] = []
    totals: dict[str, int] = {}
    for taxonomy in taxonomies:
        offset = 0
        seen: set[str] = set()
        pages = MAX_PAGES_PER_TAXONOMY
        page = 0
        while page < pages:
            page += 1
            body = await client.get_json(
                SEARCH_DATASETS,
                stats=stats,
                params={
                    "taxonomy": taxonomy,
                    "limit": page_size,
                    "offset": offset,
                    "sort": "lastupdate",
                    "dir": "desc",
                },
                required=("total", "results"),
                use_cache=False,
            )
            results = body.get("results")
            total = body.get("total")
            if not isinstance(results, list) or not isinstance(total, int) or total <= 0:
                raise CrawlIncomplete(f"{taxonomy}: unusable page (total={total!r})")
            if page == 1:
                pages = min(math.ceil(total / page_size) + EXTRA_PAGES, MAX_PAGES_PER_TAXONOMY)
            totals[taxonomy] = total
            hits.extend(results)
            seen.update(str(r.get("uuid")) for r in results if isinstance(r, dict))
            offset += len(results)
            if not results or offset >= total:
                break
        expected = totals.get(taxonomy, 0)
        if len(seen) < MIN_COVERAGE * expected:
            raise CrawlIncomplete(f"{taxonomy}: saw {len(seen)} of {expected} records")
    records = [r for r in records_from_hits(hits) if r.taxonomy in taxonomies]
    retrieved = dt.datetime.fromtimestamp(wall_clock(), dt.UTC).isoformat(timespec="seconds")
    return DatasetIndex(records, "live", retrieved, totals)


class IndexService:
    """Holds the current index and refreshes it in the background (never in a tool call)."""

    def __init__(
        self,
        client: GstoreClient,
        *,
        ttl_s: float,
        page_size: int = 100,
        snapshot_path: Path = SNAPSHOT_PATH,
        wall_clock: Callable[[], float] = time.time,
        sleep: Callable[[float], Any] = asyncio.sleep,
    ) -> None:
        self.client = client
        self.ttl_s = ttl_s
        self.page_size = page_size
        self.snapshot_path = snapshot_path
        self._wall = wall_clock
        self._sleep = sleep
        self._index: DatasetIndex | None = None
        self._task: asyncio.Task[None] | None = None
        self._lock = asyncio.Lock()
        self.last_error: str | None = None
        self.last_attempt: float | None = None
        self.refreshes = 0
        self.failures = 0

    def retry_delay_s(self) -> float:
        """Back off after failures: 1 h, 2 h, 4 h ... capped at the TTL (at least 1 h)."""
        delay = RETRY_AFTER_FAILURE_S * float(2 ** max(self.failures - 1, 0))
        return float(min(delay, max(float(self.ttl_s), RETRY_AFTER_FAILURE_S)))

    # ------------------------------------------------------------------ reading

    def current(self) -> DatasetIndex:
        """The best index available now, without any upstream request."""
        if self._index is None:
            self._index = self._from_disk() or load_snapshot(self.snapshot_path)
        return self._index

    def _from_disk(self) -> DatasetIndex | None:
        """The disk copy of the index, or ``None`` to fall back to the bundled snapshot.

        Never raises: a failing read (permissions, I/O) or a corrupt document is logged
        and treated as no copy, so a tool call never fails because of the cache file.
        """
        disk = self.client.cache.disk
        if disk is None:
            return None
        try:
            found = disk.read("index", DISK_KEY)
            if found is None:
                return None
            index = DatasetIndex.from_document(found[0], "disk")
        except Exception as exc:
            log.warning("index.disk_unreadable", error=type(exc).__name__)
            return None
        return index if index is not None and len(index) else None

    def age_s(self) -> float | None:
        """Seconds since the current index was retrieved from GSToRE."""
        retrieved = self.current().retrieved
        if not retrieved:
            return None
        try:
            when = dt.datetime.fromisoformat(retrieved)
            if when.tzinfo is None:
                when = when.replace(tzinfo=dt.UTC)
            stamp = when.timestamp()
        except (ValueError, TypeError, OverflowError, OSError):
            return None
        return max(0.0, self._wall() - stamp)

    def is_stale(self) -> bool:
        age = self.age_s()
        return age is None or age > self.ttl_s

    def status(self) -> dict[str, Any]:
        index = self.current()
        age = self.age_s()
        return {
            "source": index.source,
            "records": len(index),
            "retrieved": index.retrieved,
            "ageHours": round(age / 3600, 1) if age is not None else None,
            "stale": self.is_stale(),
            "refreshing": self._lock.locked(),
            "lastError": self.last_error,
        }

    # ------------------------------------------------------------------ refresh

    async def refresh(self) -> DatasetIndex:
        """Crawl now and swap the index in; on failure keep the current one and raise."""
        async with self._lock:
            self.last_attempt = self._wall()
            try:
                index = await crawl(self.client, page_size=self.page_size, wall_clock=self._wall)
                current = self.current()
                if current.source != "empty":
                    for taxonomy, before in current.totals.items():
                        after = index.totals.get(taxonomy, 0)
                        if before and after < MIN_SHRINK * before:
                            raise CrawlIncomplete(
                                f"{taxonomy}: {after} records against {before} before"
                            )
            except Exception as exc:
                self.last_error = type(exc).__name__
                self.failures += 1
                log.warning("index.refresh_failed", error=type(exc).__name__)
                raise
            self.failures = 0
            self._index = index
            self.last_error = None
            self.refreshes += 1
            disk = self.client.cache.disk
            if disk is not None:
                disk.write("index", DISK_KEY, index.to_document(), self.ttl_s)
            log.info("index.refreshed", records=len(index), totals=index.totals)
            return index

    async def _loop(self, initial_delay_s: float) -> None:
        await self._sleep(initial_delay_s)
        while True:
            age = self.age_s()
            if age is not None and age < self.ttl_s:
                await self._sleep(self.ttl_s - age)
                continue
            try:
                await self.refresh()
            except asyncio.CancelledError:
                raise
            except Exception:
                await self._sleep(self.retry_delay_s())

    def start(self, *, initial_delay_s: float = 5.0) -> None:
        """Start the background refresh (idempotent; needs a running event loop)."""
        if self.ttl_s <= 0 or (self._task is not None and not self._task.done()):
            return
        self.current()
        self._task = asyncio.get_running_loop().create_task(
            self._loop(initial_delay_s), name="rgis-index-refresh"
        )

    async def stop(self) -> None:
        task, self._task = self._task, None
        if task is not None:
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await task


def iter_records(index: DatasetIndex, taxonomies: Iterable[str]) -> list[DatasetRecord]:
    wanted = set(taxonomies)
    return [r for r in index.records if r.taxonomy in wanted]


__all__ = [
    "INDEXED_TAXONOMIES",
    "SNAPSHOT_PATH",
    "CrawlIncomplete",
    "DatasetIndex",
    "IndexService",
    "crawl",
    "iter_records",
    "load_snapshot",
]
