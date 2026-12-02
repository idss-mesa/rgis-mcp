"""Search planning over GSToRE and the D13 local index (DESIGN.md D13, D14).

Three strategies, chosen per call:

``gstore``
    Pass-through to ``search/datasets.json`` (``version=3``), paged upstream. Used when
    nothing needs local evaluation: text, catalog, type, format, service and date
    filters, and imagery areas (``box=`` "inside" semantics suit small tiles, E6).
``index``
    The local index of every vector and file record. Used for areas (overlap is tested
    locally), ``latest_only``, dataset-name lookups (no upstream parameter matches a
    name, E7), and as the fallback when GSToRE search fails.
``gstore+filter``
    Text or folder filters need GSToRE, but the area, ``latest_only`` or title sort need
    local evaluation: up to a few pages of 100 upstream matches are fetched without
    ``box`` and filtered locally. When the matches exceed what was fetched, the result
    says so (``complete: false``).

Pages repeat records (E8); every strategy removes duplicate uuids.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import json
import re
from collections.abc import Sequence
from dataclasses import asdict, dataclass, field, replace
from typing import TYPE_CHECKING, Any, Literal

from rgis_mcp.catalog.index import INDEXED_TAXONOMIES, DatasetIndex, iter_records
from rgis_mcp.catalog.records import (
    TAXONOMY_TO_TYPE,
    Bbox,
    DatasetRecord,
    fit_score,
    inside,
    latest_only,
    overlaps,
    records_from_hits,
)
from rgis_mcp.errors import RgisApiError, ToolError, map_api_error
from rgis_mcp.gstore.endpoints import SEARCH_DATASETS
from rgis_mcp.textutil import fold, matches_all_words

if TYPE_CHECKING:
    from rgis_mcp.context import ToolContext

Strategy = Literal["gstore", "index", "gstore+filter"]
Sort = Literal["relevance", "newest", "oldest", "title"]
BboxMatch = Literal["overlaps", "inside"]
CURSOR_VERSION = 1
UPSTREAM_PAGE = 100
#: Upstream pages ``gstore+filter`` may fetch per call (also bounded by the call budget).
MAX_FILTER_PAGES = 4
NAME_LIKE = re.compile(r"^(?=.*(?:_|\d[A-Za-z]|[A-Za-z]\d))[A-Za-z0-9][A-Za-z0-9_.\-]{2,120}$")
#: A name prefix must be this long and contain ``_`` to replace full-text search.
MIN_NAME_PREFIX = 6
CURSOR_MAX_CHARS = 16_384
_TEXT_FIELDS = (
    "query",
    "title",
    "keywords",
    "author",
    "folder_path",
    "theme",
    "subtheme",
    "groupname",
    "format",
    "service",
    "place_label",
)
_FOLDER_ID = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")
_YMD = re.compile(r"^\d{8}$")


def _checked_state(state: dict[str, Any]) -> dict[str, Any]:
    """Cursor state re-validated like fresh input (a cursor is client-controlled)."""
    out: dict[str, Any] = {}
    for key, value in state.items():
        if key in _TEXT_FIELDS:
            if not isinstance(value, str) or len(value) > 300:
                raise ValueError(key)
        elif key == "folder_id":
            if not (isinstance(value, str) and _FOLDER_ID.match(value)):
                raise ValueError(key)
        elif key == "taxonomy":
            if value not in TAXONOMY_TO_TYPE:
                raise ValueError(key)
        elif key in ("added_after", "added_before"):
            if not (isinstance(value, str) and _YMD.match(value)):
                raise ValueError(key)
        elif key == "sort":
            if value not in ("relevance", "newest", "oldest", "title"):
                raise ValueError(key)
        elif key == "bbox_match":
            if value not in ("overlaps", "inside"):
                raise ValueError(key)
        elif key == "latest_only":
            if not isinstance(value, bool):
                raise ValueError(key)
        elif key == "bbox":
            if not (isinstance(value, list) and len(value) == 4):
                raise ValueError(key)
            if not all(isinstance(v, (int, float)) and not isinstance(v, bool) for v in value):
                raise ValueError(key)
            west, south, east, north = (float(v) for v in value)
            if not (-180 <= west <= east <= 180 and -90 <= south <= north <= 90):
                raise ValueError(key)
            value = (west, south, east, north)
        else:
            raise ValueError(key)
        out[key] = value
    return out


@dataclass(frozen=True)
class SearchQuery:
    """Normalized filters; also what a cursor carries."""

    query: str | None = None
    title: str | None = None
    keywords: str | None = None
    author: str | None = None
    folder_id: str | None = None
    folder_path: str | None = None
    theme: str | None = None
    subtheme: str | None = None
    groupname: str | None = None
    taxonomy: str | None = None
    format: str | None = None
    service: str | None = None
    bbox: Bbox | None = None
    bbox_match: BboxMatch = "overlaps"
    place_label: str | None = None
    added_after: str | None = None
    added_before: str | None = None
    sort: Sort | None = None
    latest_only: bool = False

    @property
    def text_filters(self) -> bool:
        return any((self.query, self.title, self.keywords, self.folder_id))

    @property
    def effective_sort(self) -> Sort:
        if self.sort:
            return self.sort
        return "relevance" if (self.query or self.bbox) else "newest"

    def upstream_params(self, *, with_box: bool) -> dict[str, str | int | None]:
        return {
            "query": self.query,
            "title": self.title,
            "keywords": self.keywords,
            "author": self.author,
            "folders": self.folder_id,
            "theme": self.theme,
            "subtheme": self.subtheme,
            "groupname": self.groupname,
            "taxonomy": self.taxonomy,
            "format": self.format,
            "service": self.service,
            "start_time": self.added_after,
            "end_time": self.added_before,
            "box": ",".join(f"{v:.6f}" for v in self.bbox) if with_box and self.bbox else None,
        }

    def to_state(self) -> dict[str, Any]:
        state = {k: v for k, v in asdict(self).items() if v not in (None, False)}
        if self.bbox_match == "overlaps":
            state.pop("bbox_match", None)
        if self.bbox:
            state["bbox"] = list(self.bbox)
        return state

    @classmethod
    def from_state(cls, state: dict[str, Any]) -> SearchQuery:
        """Rebuild from cursor state; ``ValueError`` on any field this server never writes."""
        return cls(**_checked_state(state))

    def fingerprint(self) -> str:
        raw = json.dumps(self.to_state(), sort_keys=True, separators=(",", ":"))
        return hashlib.sha256(raw.encode()).hexdigest()[:16]


# ------------------------------------------------------------------ cursors


def encode_cursor(query: SearchQuery, offset: int) -> str:
    payload = {"v": CURSOR_VERSION, "o": offset, "q": query.to_state()}
    raw = json.dumps(payload, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def decode_cursor(cursor: str) -> tuple[SearchQuery, int]:
    bad = ToolError(
        "invalid_argument",
        "The cursor is not one this server issued; start the search again without it.",
        details={"field": "cursor"},
    )
    if len(cursor) > CURSOR_MAX_CHARS:
        raise bad
    try:
        raw = base64.urlsafe_b64decode(cursor + "=" * (-len(cursor) % 4))
        payload = json.loads(raw)
    except (ValueError, binascii.Error, UnicodeDecodeError, RecursionError):
        raise bad from None
    if not isinstance(payload, dict) or payload.get("v") != CURSOR_VERSION:
        raise bad
    offset = payload.get("o")
    state = payload.get("q")
    if not isinstance(offset, int) or offset < 0 or offset > 100_000 or not isinstance(state, dict):
        raise bad
    try:
        return SearchQuery.from_state(state), offset
    except (TypeError, ValueError):
        raise bad from None


# ------------------------------------------------------------------ outcome


@dataclass
class Unsupported:
    filter: str
    reason: str


@dataclass
class SearchOutcome:
    records: list[DatasetRecord]
    strategy: Strategy
    total: int | None
    offset: int
    next_offset: int | None
    #: False when the result could miss matches (``gstore+filter`` hit its page cap).
    complete: bool = True
    scores: dict[str, float] = field(default_factory=dict)
    unsupported: list[Unsupported] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    hints: list[str] = field(default_factory=list)
    applied: dict[str, str] = field(default_factory=dict)
    duplicates_removed: int = 0
    versions_collapsed: int = 0
    index: DatasetIndex | None = None
    imagery_inside: int | None = None
    #: For ``gstore``: the position in the upstream page of each returned record, so a
    #: trimmed page's cursor resumes after the last kept row (pages repeat rows, E8).
    positions: list[int] = field(default_factory=list)


def named_records(q: SearchQuery, index: DatasetIndex) -> list[DatasetRecord]:
    """Records a ``query`` names: an exact dataset name, or a long ``_`` name prefix.

    Only then does the name lookup replace GSToRE full-text search (E7); ``co2`` or
    ``30m`` must stay full-text queries even though some file names contain them.
    """
    text = q.query
    if not text or not NAME_LIKE.match(text) or q.title or q.keywords or q.folder_id:
        return []
    found = index.by_name(text, "exact")
    if not found and "_" in text and len(text) >= MIN_NAME_PREFIX:
        found = index.by_name(text, "prefix")
    return [r for r in found if not q.taxonomy or r.taxonomy == q.taxonomy]


def choose_strategy(q: SearchQuery, index: DatasetIndex) -> tuple[Strategy, list[DatasetRecord]]:
    """The strategy, plus the records found by name when a name lookup applies."""
    if q.taxonomy == "geoimage":
        return "gstore", []
    named = named_records(q, index)
    if named:
        return "index", named
    local_need = q.bbox is not None or q.latest_only or q.sort == "title"
    if not local_need:
        return "gstore", []
    return ("gstore+filter" if q.text_filters else "index"), []


# ------------------------------------------------------------------ local filtering


def _date_ok(rec: DatasetRecord, q: SearchQuery) -> bool:
    if not (q.added_after or q.added_before):
        return True
    if rec.added is None:
        return False
    return (not q.added_after or rec.added >= q.added_after) and (
        not q.added_before or rec.added <= q.added_before
    )


def _category_ok(rec: DatasetRecord, q: SearchQuery) -> bool:
    wanted = (q.theme, q.subtheme, q.groupname)
    if not any(wanted):
        return True
    for triple in rec.categories:
        if all(w is None or fold(w) == fold(v) for w, v in zip(wanted, triple, strict=True)):
            return True
    return False


def local_filter(
    records: Sequence[DatasetRecord], q: SearchQuery, *, text: bool
) -> list[DatasetRecord]:
    """Apply every filter that a record's own fields can answer.

    ``text`` also applies query/title/keywords by word matching (the index strategy and
    the fallback); GSToRE's full-text match is broader, so this is approximate.
    """
    out: list[DatasetRecord] = []
    for rec in records:
        if q.taxonomy and rec.taxonomy != q.taxonomy:
            continue
        if q.format and fold(q.format) not in {fold(f) for f in rec.formats}:
            continue
        if q.service and fold(q.service) not in {fold(s) for s in rec.services}:
            continue
        if q.author and not matches_all_words(q.author, rec.author or ""):
            continue
        if not _category_ok(rec, q) or not _date_ok(rec, q):
            continue
        if q.bbox is not None:
            if rec.bbox is None:
                continue
            if q.bbox_match == "inside" and not inside(rec.bbox, q.bbox):
                continue
            if not overlaps(rec.bbox, q.bbox):
                continue
        if text:
            labels = [" ".join(c) for c in rec.categories]
            fields = (rec.title, rec.name, rec.author or "", *labels)
            if any(t and not matches_all_words(t, *fields) for t in (q.query, q.title, q.keywords)):
                continue
        out.append(rec)
    return out


def is_point(box: Bbox) -> bool:
    """A box narrower than about 10 m both ways (GNIS features are stored this way)."""
    return box[2] - box[0] < 1e-4 and box[3] - box[1] < 1e-4


def _point_score(dataset: Bbox) -> float:
    area = max(dataset[2] - dataset[0], 0.0) * max(dataset[3] - dataset[1], 0.0)
    return round(1.0 / (1.0 + area), 4)


def order(
    records: list[DatasetRecord], q: SearchQuery
) -> tuple[list[DatasetRecord], dict[str, float]]:
    """Sort locally; ``relevance`` with an area ranks by how well each box fits it."""
    sort = q.effective_sort
    scores: dict[str, float] = {}
    if sort == "relevance" and q.bbox is not None:
        degenerate = is_point(q.bbox)
        for rec in records:
            if rec.bbox is not None:
                scores[rec.uuid] = (
                    _point_score(rec.bbox) if degenerate else fit_score(rec.bbox, q.bbox)
                )
        rank = {r.uuid: i for i, r in enumerate(records)}
        records = sorted(records, key=lambda r: (-scores.get(r.uuid, 0.0), rank[r.uuid]))
    elif sort in ("newest", "oldest") or (sort == "relevance" and not q.query):
        records = sorted(records, key=lambda r: (r.added or "", r.uuid), reverse=sort != "oldest")
    elif sort == "title":
        records = sorted(records, key=lambda r: (fold(r.title or r.name), r.uuid))
    return records, scores


# ------------------------------------------------------------------ execution


def _remaining(ctx: ToolContext) -> int:
    cap = ctx.stats.max_requests
    return 1_000 if cap is None else max(cap - ctx.stats.requests, 0)


async def _upstream_page(
    ctx: ToolContext, q: SearchQuery, *, offset: int, limit: int, with_box: bool
) -> tuple[list[Any], int]:
    params = q.upstream_params(with_box=with_box)
    sort = q.effective_sort
    if sort in ("newest", "oldest"):
        params["sort"] = "lastupdate"
        params["dir"] = "desc" if sort == "newest" else "asc"
    params["limit"] = limit
    params["offset"] = offset or None
    body = await ctx.gstore.get_json(
        SEARCH_DATASETS, stats=ctx.stats, params=params, required=("total", "results")
    )
    results = body.get("results")
    total = body.get("total")
    return (results if isinstance(results, list) else []), (total if isinstance(total, int) else 0)


async def _gstore(ctx: ToolContext, q: SearchQuery, offset: int, limit: int) -> SearchOutcome:
    hits, total = await _upstream_page(ctx, q, offset=offset, limit=limit, with_box=True)
    records = records_from_hits(hits)
    usable = [h for h in hits if isinstance(h, dict)]
    duplicates = max(len(usable) - len(records), 0)
    next_offset = offset + len(hits) if hits and offset + len(hits) < total else None
    out = SearchOutcome(records, "gstore", total, offset, next_offset)
    out.duplicates_removed = duplicates
    first_seen: dict[str, int] = {}
    for position, hit in enumerate(hits):
        if isinstance(hit, dict) and isinstance(hit.get("uuid"), str):
            first_seen.setdefault(hit["uuid"], position)
    out.positions = [first_seen.get(r.uuid, i) for i, r in enumerate(records)]
    if q.sort == "title":
        out.unsupported.append(
            Unsupported(
                "sort=title", "GSToRE cannot sort by title (HTTP 400); upstream order kept."
            )
        )
    if q.latest_only:
        out.unsupported.append(
            Unsupported("latest_only", "Imagery tiles are not grouped into series; all are listed.")
        )
    return out


def _filter_pages(ctx: ToolContext, q: SearchQuery, taxonomies: Sequence[str]) -> int:
    """Upstream pages ``gstore+filter`` may fetch: within the call budget, one kept back
    for the imagery count when it will be asked."""
    reserve = 1 if q.bbox is not None and q.taxonomy is None else 0
    return min(MAX_FILTER_PAGES, _remaining(ctx) - reserve)


async def _fetch_matches(
    ctx: ToolContext, q: SearchQuery, taxonomies: Sequence[str], pages: int
) -> tuple[list[DatasetRecord], bool]:
    """Up to ``pages`` pages of upstream matches, spread over taxonomies.

    Newest/oldest (and ``latest_only``, which needs the newest versions) keep their
    upstream order, so the pages fetched are the right slice. A call whose budget runs
    out mid-way keeps what it has and reports itself incomplete.
    """
    hits: list[Any] = []
    complete = True
    per_tax = max(pages // len(taxonomies), 1)
    sort = q.sort if q.sort in ("newest", "oldest") else ("newest" if q.latest_only else None)
    for taxonomy in taxonomies:
        sub = replace(q, taxonomy=taxonomy, sort=sort)
        offset = 0
        total = 0
        for _ in range(per_tax):
            try:
                page, total = await _upstream_page(
                    ctx, sub, offset=offset, limit=UPSTREAM_PAGE, with_box=False
                )
            except ToolError as exc:
                if exc.code != "call_budget_exceeded":
                    raise
                complete = False
                return records_from_hits(hits), complete
            hits.extend(page)
            offset += len(page)
            if not page or offset >= total:
                break
        if offset < total:
            complete = False
    return records_from_hits(hits), complete


def _paginate(out: SearchOutcome, records: list[DatasetRecord], offset: int, limit: int) -> None:
    out.total = len(records)
    out.records = records[offset : offset + limit]
    end = offset + len(out.records)
    out.next_offset = end if end < len(records) else None


async def _imagery_inside(ctx: ToolContext, q: SearchQuery) -> int | None:
    if q.bbox is None or q.taxonomy is not None or is_point(q.bbox) or _remaining(ctx) < 1:
        return None
    try:
        _hits, total = await _upstream_page(
            ctx, replace(q, taxonomy="geoimage", sort=None), offset=0, limit=1, with_box=True
        )
    except (RgisApiError, ToolError):
        return None
    return total


async def run_search(
    ctx: ToolContext,
    q: SearchQuery,
    *,
    offset: int,
    limit: int,
    index: DatasetIndex,
) -> SearchOutcome:
    strategy, named = choose_strategy(q, index)
    taxonomies = [q.taxonomy] if q.taxonomy else list(INDEXED_TAXONOMIES)
    if strategy == "gstore":
        try:
            out = await _gstore(ctx, q, offset, limit)
        except (RgisApiError, ToolError) as exc:
            return _fallback(q, exc, offset, limit, index, taxonomies)
        if q.query and offset == 0 and NAME_LIKE.match(q.query):
            similar = index.by_name(q.query, "contains")[:3]
            if similar:
                names = ", ".join(r.name for r in similar)
                out.hints.append(f"Dataset names containing {q.query!r}: {names}.")
        return out
    out = SearchOutcome([], strategy, None, offset, None)
    if named:
        out.index = index
        candidates = local_filter(named, replace(q, query=None), text=False)
        out.notes.append(
            f"{q.query!r} matched dataset names in the local index; GSToRE search has no "
            "name filter (RESEARCH.md E7)."
        )
        out.applied["query"] = f"{q.query} (dataset name, local index)"
    elif strategy == "index":
        out.index = index
        candidates = local_filter(iter_records(index, taxonomies), q, text=False)
    else:
        pages = _filter_pages(ctx, q, taxonomies)
        if pages < len(taxonomies):
            out.strategy, out.index = "index", index
            candidates = local_filter(iter_records(index, taxonomies), q, text=True)
            out.notes.append(
                "Too little of this call's request budget was left to fetch GSToRE matches; "
                "answered from the local index with word matching."
            )
            if q.folder_id:
                out.unsupported.append(
                    Unsupported("folder", "The local index has no folder membership; ignored.")
                )
        else:
            try:
                fetched, out.complete = await _fetch_matches(ctx, q, taxonomies, pages)
            except (RgisApiError, ToolError) as exc:
                return _fallback(q, exc, offset, limit, index, taxonomies)
            candidates = local_filter(fetched, replace(q, author=None), text=False)
    if q.taxonomy is None and q.bbox is None and not named:
        why = "latest_only" if q.latest_only else "sort=title"
        out.unsupported.append(
            Unsupported(
                "data_type",
                f"{why} is applied locally to vector and file data only; imagery is not "
                "included. Add data_type='imagery' to search imagery.",
            )
        )
    if q.latest_only:
        candidates, out.versions_collapsed = latest_only(candidates)
    ordered, out.scores = order(candidates, q)
    _paginate(out, ordered, offset, limit)
    if not out.complete:
        out.total = None
        out.hints.append(
            "More GSToRE matches exist than one call fetches for local filtering; narrow the "
            "text, add data_type, or drop the area to page through GSToRE directly."
        )
    if offset == 0:
        out.imagery_inside = await _imagery_inside(ctx, q)
    return out


def _fallback(
    q: SearchQuery,
    exc: RgisApiError | ToolError,
    offset: int,
    limit: int,
    index: DatasetIndex,
    taxonomies: list[str],
) -> SearchOutcome:
    """GSToRE search failed: answer vector and file questions from the local index."""
    if q.taxonomy == "geoimage" or not len(index):
        raise exc
    err = exc if isinstance(exc, ToolError) else map_api_error(exc)
    if err.code not in ("upstream_unavailable", "upstream_error", "rate_limited"):
        raise exc
    out = SearchOutcome([], "index", None, offset, None, index=index)
    candidates = local_filter(iter_records(index, taxonomies), q, text=True)
    if q.latest_only:
        candidates, out.versions_collapsed = latest_only(candidates)
    ordered, out.scores = order(candidates, q)
    _paginate(out, ordered, offset, limit)
    out.notes.append(
        f"GSToRE search failed ({err.code}); answered from the local index of vector and file "
        "datasets with word matching, which is narrower than GSToRE's full-text search."
    )
    if q.folder_id:
        out.unsupported.append(
            Unsupported("folder", "The local index has no folder membership; ignored.")
        )
    if q.taxonomy is None:
        out.unsupported.append(
            Unsupported("data_type", "Imagery is not in the local index; only vector and file.")
        )
    return out


__all__ = [
    "NAME_LIKE",
    "SearchOutcome",
    "SearchQuery",
    "Unsupported",
    "choose_strategy",
    "decode_cursor",
    "encode_cursor",
    "is_point",
    "local_filter",
    "named_records",
    "order",
    "run_search",
]
