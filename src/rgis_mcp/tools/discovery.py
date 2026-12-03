"""Discovery: ``rgis_browse_themes`` and ``rgis_search_datasets`` (DESIGN.md section 4)."""

from __future__ import annotations

import datetime as dt
import re
from typing import Any, Literal

from pydantic import Field, field_validator, model_validator

from rgis_mcp.access.services import bbox_from_input
from rgis_mcp.catalog.index import DatasetIndex
from rgis_mcp.catalog.records import TAXONOMY_TO_TYPE, TYPE_TO_TAXONOMY, DatasetRecord
from rgis_mcp.catalog.search import (
    SearchOutcome,
    SearchQuery,
    decode_cursor,
    encode_cursor,
    is_point,
    run_search,
)
from rgis_mcp.context import ToolContext
from rgis_mcp.errors import ToolError
from rgis_mcp.gstore.endpoints import SEARCH_DATASETS
from rgis_mcp.models.common import RgisInput, RgisOutput, Source, ToolResultBase
from rgis_mcp.places.resolve import pad, resolve, state_bbox
from rgis_mcp.registry import json_size, register_tool
from rgis_mcp.themes import (
    CATEGORY_PATH_SEP,
    Category,
    Folder,
    category_children,
    folder_tree,
    split_path,
)

ATTRIBUTION = (
    "Data: New Mexico Resource Geographic Information System (RGIS), Earth Data Analysis "
    "Center (EDAC), University of New Mexico, https://rgis.unm.edu. Licence: unverified; "
    "each dataset's use constraints and originators are in its metadata (rgis_get_dataset)."
)
MAX_COUNTS = 6
#: A point place (a GNIS feature) is searched as a box this many km around it.
POINT_PAD_KM = 2.0
SEARCH_ENDPOINT = "GET gstore.unm.edu/apps/rgis/search/datasets.json"


def _source(ctx: ToolContext, *, derived: list[str] | None = None) -> Source:
    endpoints = list(ctx.stats.endpoints)
    return Source(
        endpoints=endpoints,
        backend=(ctx.stats.backend or "gstore") if endpoints else "local",
        cached=bool(endpoints) and ctx.stats.requests == 0,
        derived=derived or [],
    )


# ====================================================================== browse


class BrowseThemesIn(RgisInput):
    scheme: Literal["folders", "categories"] = Field(
        "folders",
        description="folders: the RGIS viewer's theme tree (366 folders; search folder= "
        "filter). categories: legacy theme/subtheme/groupname labels (search theme=, "
        "subtheme=, groupname= filters; noisy).",
    )
    path: str | None = Field(
        None,
        max_length=300,
        description="Node path as returned in path: 'Climate/PRISM' for folders, "
        "'Climate > PRISM' for categories; omit for the top level.",
    )
    folder_id: str | None = Field(None, max_length=40, description="A folder id (folders only).")
    depth: int = Field(
        1,
        ge=1,
        le=2,
        description="1: children; 2: grandchildren too (categories: one request per child, "
        "within the call budget).",
    )
    with_counts: bool = Field(
        False,
        description=f"Count datasets in the node's first {MAX_COUNTS} children (one search "
        "request each).",
    )

    @model_validator(mode="after")
    def _one_ref(self) -> BrowseThemesIn:
        if self.path and self.folder_id:
            raise ValueError("pass path or folder_id, not both")
        if self.folder_id and self.scheme != "folders":
            raise ValueError("folder_id applies to scheme='folders' only")
        return self


class ThemeNode(RgisOutput):
    id: str = Field(description="Folder id, or the category node id ('Climate__|__PRISM').")
    name: str
    path: str = Field(
        description="Pass back as path (or, for folders, as folder to search). Folder paths use "
        "'/', category paths ' > '."
    )
    has_children: bool
    dataset_count: int | None = Field(None, description="Datasets in this node and below.")
    children: list[ThemeNode] | None = None


class BrowseThemesOut(ToolResultBase):
    scheme: Literal["folders", "categories"]
    node: ThemeNode
    children: list[ThemeNode]
    counts_complete: bool | None = Field(
        None, description="False when only some children were counted."
    )
    tree_source: Literal["live", "snapshot"] = "live"
    tree_retrieved: str | None = Field(None, description="Snapshot date when tree_source=snapshot.")

    budget_list = "children"
    budget_next_step = "browse a child path, or use depth=1."


def _folder_node(folder: Folder, depth: int) -> ThemeNode:
    return ThemeNode(
        id=folder.id,
        name=folder.name,
        path=folder.path_text,
        has_children=bool(folder.children),
        children=[_folder_node(c, depth - 1) for c in folder.children] if depth > 1 else None,
    )


def _category_node(cat: Category) -> ThemeNode:
    return ThemeNode(
        id=cat.id, name=cat.name, path=CATEGORY_PATH_SEP.join(cat.path), has_children=not cat.leaf
    )


def _remaining(ctx: ToolContext) -> int:
    cap = ctx.stats.max_requests
    return 1_000 if cap is None else max(cap - ctx.stats.requests, 0)


async def _count(ctx: ToolContext, params: dict[str, str | int | None]) -> int | None:
    body = await ctx.gstore.get_json(
        SEARCH_DATASETS,
        stats=ctx.stats,
        params={**params, "limit": 1},  # limit=0 reports total 0 (RESEARCH.md E5)
        required=("total",),
    )
    total = body.get("total")
    return total if isinstance(total, int) else None


@register_tool(
    "rgis_browse_themes",
    title="Browse RGIS themes",
    description=(
        "Walk RGIS's theme tree: the 22 top-level themes and 366 folders of the RGIS viewer "
        "(or, with scheme='categories', the legacy theme/subtheme/groupname labels). Give a "
        "path such as 'Climate/PRISM'; with_counts adds dataset counts. Next: pass a node's "
        "path as folder (or its labels as theme/subtheme/groupname) to rgis_search_datasets."
    ),
    input_model=BrowseThemesIn,
    output_model=BrowseThemesOut,
    surface="discovery",
    endpoints=[
        "GET gstore.unm.edu/apps/rgis/folders.json",
        "GET gstore.unm.edu/apps/rgis/search/categories.json",
        SEARCH_ENDPOINT,
    ],
)
async def rgis_browse_themes(args: BrowseThemesIn, ctx: ToolContext) -> BrowseThemesOut:
    if args.scheme == "categories":
        return await _browse_categories(args, ctx)
    tree, notes = await folder_tree(ctx)
    folder = tree.find(args.folder_id or args.path or "")
    node = _folder_node(folder, 1)
    node.children = None
    children = [_folder_node(c, args.depth) for c in folder.children]
    counts_complete: bool | None = None
    if args.with_counts:
        targets = children[:MAX_COUNTS] if children else [node]
        for target in targets:
            target.dataset_count = await _count(ctx, {"folders": target.id})
        counts_complete = len(children) <= MAX_COUNTS
        if not counts_complete:
            notes.append(
                f"Counted the first {MAX_COUNTS} of {len(children)} children; browse a child "
                "path for the rest."
            )
    steps = []
    if children:
        steps.append(f"rgis_browse_themes(path='{children[0].path}') goes one level down.")
    if folder.path:
        steps.append(f"rgis_search_datasets(folder='{folder.path_text}') lists its datasets.")
    return BrowseThemesOut(
        scheme="folders",
        node=node,
        children=children,
        counts_complete=counts_complete,
        tree_source=tree.source,
        tree_retrieved=tree.retrieved if tree.source == "snapshot" else None,
        notes=notes,
        next_steps=steps,
        source=_source(ctx),
    )


async def _browse_categories(args: BrowseThemesIn, ctx: ToolContext) -> BrowseThemesOut:
    path = split_path(args.path)
    cats, notes = await category_children(ctx, path)
    node = ThemeNode(
        id="__|__".join(path) or "categories",
        name=path[-1] if path else "Categories",
        path=CATEGORY_PATH_SEP.join(path),
        has_children=bool(cats),
    )
    children = [_category_node(c) for c in cats]
    if args.depth > 1 and len(path) < 2:
        # One request per expanded child: stay inside the call budget (counts included).
        reserve = min(len(children), MAX_COUNTS) if args.with_counts else 0
        room = max(_remaining(ctx) - reserve, 0)
        expandable = [(c, k) for c, k in zip(children, cats, strict=True) if c.has_children]
        for child, cat in expandable[:room]:
            grand, more = await category_children(ctx, cat.path)
            child.children = [_category_node(g) for g in grand]
            notes += [n for n in more if n not in notes]
        if len(expandable) > room:
            notes.append(
                f"Expanded {room} of {len(expandable)} children (one request each); browse a "
                "child path for the rest."
            )
    if not cats and path:
        raise ToolError(
            "not_found",
            f"No category {CATEGORY_PATH_SEP.join(path)!r} (or it has no children).",
            details={"path": CATEGORY_PATH_SEP.join(path)},
            hint="Call rgis_browse_themes(scheme='categories') to see the 19 themes.",
        )
    counts_complete: bool | None = None
    if args.with_counts:
        for child, cat in zip(children[:MAX_COUNTS], cats, strict=False):
            keys = ("theme", "subtheme", "groupname")
            child.dataset_count = await _count(ctx, dict(zip(keys, cat.path, strict=False)))
        counts_complete = len(children) <= MAX_COUNTS
    steps = [
        "rgis_search_datasets(theme=..., subtheme=..., groupname=...) filters on these labels."
    ]
    return BrowseThemesOut(
        scheme="categories",
        node=node,
        children=children,
        counts_complete=counts_complete,
        notes=notes,
        next_steps=steps,
        source=_source(ctx),
    )


# ====================================================================== search

_DATE = re.compile(r"^(\d{4})(?:-(\d{2})(?:-(\d{2}))?)?$")
_TOKEN = re.compile(r"^[A-Za-z0-9._\-]{1,20}$")


def parse_date(text: str | None, *, end: bool, field: str) -> str | None:
    """``2026`` / ``2026-11`` / ``2026-11-05`` -> ``YYYYMMDD`` (start or end of the period)."""
    if text is None or not text.strip():
        return None
    m = _DATE.match(text.strip())
    try:
        if not m:
            raise ValueError
        year = int(m[1])
        month = int(m[2]) if m[2] else (12 if end else 1)
        if m[3]:
            day = int(m[3])
        elif end:
            day = (dt.date(year + (month == 12), month % 12 + 1, 1) - dt.timedelta(days=1)).day
        else:
            day = 1
        return dt.date(year, month, day).strftime("%Y%m%d")
    except ValueError:
        raise ToolError(
            "invalid_argument",
            f"{field} must be a date: YYYY, YYYY-MM or YYYY-MM-DD.",
            details={"field": field, "input": text},
        ) from None


class SearchDatasetsIn(RgisInput):
    query: str | None = Field(
        None,
        max_length=200,
        description="Full-text words (GSToRE), or a dataset file/layer name such as "
        "'NM911_Address_202611' (matched in the local index).",
    )
    title: str | None = Field(None, max_length=200, description="Words in the dataset title.")
    keywords: str | None = Field(None, max_length=200, description="Metadata keywords.")
    author: str | None = Field(None, max_length=200)
    folder: str | None = Field(
        None,
        max_length=300,
        description="A theme folder path ('Climate/PRISM') or id from rgis_browse_themes; "
        "includes subfolders.",
    )
    theme: str | None = Field(None, max_length=120, description="Legacy category theme label.")
    subtheme: str | None = Field(None, max_length=120)
    groupname: str | None = Field(None, max_length=120)
    data_type: Literal["vector", "imagery", "file"] | None = Field(
        None,
        description="vector (956 layers with WMS/WFS), imagery (89.6k orthophoto and raster "
        "tiles) or file (1,018 downloads). Omitted with an area: vector and file.",
    )
    format: str | None = Field(None, max_length=20, description="Download format, e.g. shp, tif.")
    service: Literal["wms", "wfs", "wcs"] | None = None
    bbox: list[float] | None = Field(
        None,
        min_length=4,
        max_length=4,
        description="[west, south, east, north]; WGS84 degrees unless bbox_crs.",
    )
    bbox_crs: int | None = Field(
        None,
        description="EPSG code of bbox: 4326 (default), UTM (26912-26914, 32612-32614) or NM "
        "State Plane (32112-32114 m, 2257-2259 US ft); converted to WGS84. NAD27 is refused.",
    )
    place: str | None = Field(
        None,
        max_length=120,
        description="A place name resolved like rgis_resolve_place ('Bernalillo County', "
        "'tribal:Zuni', '35106-A5'); its first candidate is used.",
    )
    pad_km: float | None = Field(
        None,
        ge=0,
        le=100,
        description="Grow the place's box by this many km. Default: 2 km for point places "
        "(GNIS features), 0 otherwise.",
    )
    bbox_match: Literal["overlaps", "inside"] = Field(
        "overlaps",
        description="overlaps: datasets touching the area (statewide layers included); "
        "inside: datasets lying within it.",
    )
    added_after: str | None = Field(
        None, max_length=10, description="Added to RGIS on or after (YYYY[-MM[-DD]])."
    )
    added_before: str | None = Field(
        None, max_length=10, description="Added to RGIS on or before (YYYY[-MM[-DD]])."
    )
    sort: Literal["relevance", "newest", "oldest", "title"] | None = Field(
        None,
        description="Default: relevance with query or an area (an area ranks by fit), else newest.",
    )
    latest_only: bool = Field(
        False, description="Keep only the newest of datasets differing by a date (vector, file)."
    )
    limit: int = Field(10, ge=1, le=50)
    cursor: str | None = Field(
        None,
        max_length=16_384,
        description="next_cursor of a previous result; repeats that search's filters.",
    )
    view: Literal["compact", "standard"] = Field(
        "compact", description="compact: id, name, title, type, date; standard adds the rest."
    )

    @field_validator("bbox")
    @classmethod
    def _bbox(cls, value: list[float] | None) -> list[float] | None:
        if value is None:
            return None
        west, south, east, north = value
        if not (west < east and south < north):
            raise ValueError(
                "bbox must be [west, south, east, north] with west < east and south < north"
            )
        return value

    @field_validator("format")
    @classmethod
    def _format(cls, value: str | None) -> str | None:
        if value is not None and not _TOKEN.match(value):
            raise ValueError("format is a short token such as shp, tif or zip")
        return value.lower() if value else value

    @model_validator(mode="after")
    def _place_or_bbox(self) -> SearchDatasetsIn:
        if self.place and self.bbox:
            raise ValueError("pass place or bbox, not both")
        if self.bbox_crs is not None and self.bbox is None:
            raise ValueError("bbox_crs applies to bbox only")
        if self.bbox is not None and self.bbox_crs in (None, 4326, 4269):
            west, south, east, north = self.bbox
            if not (-180 <= west < east <= 180 and -90 <= south < north <= 90):
                raise ValueError(
                    "bbox must be [west, south, east, north] in degrees with west < east and "
                    "south < north (pass bbox_crs for projected coordinates)"
                )
            self.bbox = [round(v, 6) for v in self.bbox]
        if self.pad_km is not None and not self.place:
            raise ValueError("pad_km applies to place only")
        return self


class Unsupported(RgisOutput):
    filter: str
    reason: str


class ResolvedPlace(RgisOutput):
    label: str
    kind: str
    bbox: list[float]
    alternatives: list[str] = Field(default_factory=list, description="Other candidates' labels.")


class IndexInfo(RgisOutput):
    source: Literal["live", "disk", "snapshot", "empty"]
    retrieved: str | None = None
    records: int


class DatasetHit(RgisOutput):
    uuid: str
    name: str = Field(description="File or layer name.")
    title: str
    type: Literal["vector", "imagery", "file"]
    added: str | None = Field(None, description="Date added or republished (YYYY-MM-DD).")
    fit: float | None = Field(None, description="How well the box fits the area, 0-1.")
    bbox: list[float] | None = None
    services: list[str] | None = None
    formats: list[str] | None = None
    categories: list[str] | None = Field(None, description="'theme / subtheme / groupname'.")
    author: str | None = None
    modified: str | None = Field(None, description="Metadata last modified (ISO 8601).")


class SearchDatasetsOut(ToolResultBase):
    total: int | None = Field(
        None, description="Matches in all; absent when not known exactly (complete=false)."
    )
    returned: int
    next_cursor: str | None = None
    complete: bool = Field(
        True, description="False when matches beyond those fetched may exist (see hints)."
    )
    results: list[DatasetHit]
    strategy: Literal["gstore", "index", "gstore+filter"] = Field(
        description="gstore: GSToRE search; index: the local vector/file index; "
        "gstore+filter: GSToRE matches filtered locally."
    )
    applied_filters: dict[str, str] = Field(default_factory=dict)
    unsupported_filters: list[Unsupported] = Field(default_factory=list)
    resolved_place: ResolvedPlace | None = None
    index: IndexInfo | None = None
    hints: list[str] = Field(default_factory=list)
    attribution: str = ATTRIBUTION


def _date_text(value: str | None) -> str | None:
    return f"{value[:4]}-{value[4:6]}-{value[6:]}" if value and len(value) == 8 else None


def _hit(rec: DatasetRecord, view: str, fit: float | None) -> DatasetHit:
    hit = DatasetHit(
        uuid=rec.uuid,
        name=rec.name,
        title=rec.title or rec.name,
        type=TAXONOMY_TO_TYPE.get(rec.taxonomy, "file"),  # type: ignore[arg-type]
        added=_date_text(rec.added),
        fit=fit,
    )
    if view == "standard":
        hit.bbox = list(rec.bbox) if rec.bbox else None
        hit.services = list(rec.services)
        hit.formats = list(rec.formats)
        hit.categories = [" / ".join(p for p in c if p) for c in rec.categories]
        hit.author = rec.author
        hit.modified = rec.modified
    return hit


async def _normalize(
    args: SearchDatasetsIn, ctx: ToolContext
) -> tuple[SearchQuery, int, Any, list[str]]:
    """Filters from the arguments (or the cursor), with the place and folder resolved."""
    explicit = args.model_dump(
        exclude={"cursor", "limit", "view"}, exclude_defaults=True, exclude_none=True
    )
    if args.cursor:
        q, offset = decode_cursor(args.cursor)
        if explicit:
            raise ToolError(
                "invalid_argument",
                "A cursor repeats its search's filters; pass only cursor, limit and view.",
                details={"extra": sorted(explicit)},
            )
        return q, offset, None, []
    place = None
    bbox: tuple[float, ...] | None = None
    label = None
    crs_notes: list[str] = []
    if args.bbox:
        if args.bbox_crs in (None, 4326, 4269):
            bbox = tuple(args.bbox)
        else:
            converted, crs_notes = bbox_from_input(args.bbox, args.bbox_crs)
            bbox = tuple(round(v, 6) for v in converted)
    if args.place:
        place = await resolve(ctx, args.place, limit=3)
        if not place.candidates:
            raise ToolError(
                "not_found",
                f"No place matched {args.place!r}.",
                details={"place": args.place},
                hint="rgis_resolve_place shows candidates; or pass bbox.",
            )
        best = place.candidates[0]
        bbox, label = best.bbox, best.label
        pad_km = args.pad_km if args.pad_km is not None else (POINT_PAD_KM if best.is_point else 0)
        if pad_km:
            bbox = pad(bbox, pad_km)
            label = f"{label} (+{pad_km:g} km)"
    folder_id = folder_path = None
    if args.folder:
        tree, _notes = await folder_tree(ctx)
        folder = tree.find(args.folder)
        folder_id, folder_path = folder.id, folder.path_text or "RGIS"
    q = SearchQuery(
        query=args.query,
        title=args.title,
        keywords=args.keywords,
        author=args.author,
        folder_id=folder_id if folder_path != "RGIS" else None,
        folder_path=folder_path if folder_path != "RGIS" else None,
        theme=args.theme,
        subtheme=args.subtheme,
        groupname=args.groupname,
        taxonomy=TYPE_TO_TAXONOMY[args.data_type] if args.data_type else None,
        format=args.format,
        service=args.service,
        bbox=bbox,  # type: ignore[arg-type]
        bbox_match=args.bbox_match,
        place_label=label,
        added_after=parse_date(args.added_after, end=False, field="added_after"),
        added_before=parse_date(args.added_before, end=True, field="added_before"),
        sort=args.sort,
        latest_only=args.latest_only,
    )
    if q.added_after and q.added_before and q.added_after > q.added_before:
        raise ToolError(
            "invalid_argument",
            "added_after is later than added_before.",
            details={"added_after": args.added_after, "added_before": args.added_before},
        )
    return q, 0, place, crs_notes


def _applied(q: SearchQuery, outcome: SearchOutcome) -> dict[str, str]:
    where = {
        "gstore": "GSToRE",
        "index": "local index",
        "gstore+filter": "GSToRE, then local",
    }[outcome.strategy]
    out: dict[str, str] = {}
    skipped = {u.filter.split("=")[0] for u in outcome.unsupported}
    for key, value in (
        ("query", q.query),
        ("title", q.title),
        ("keywords", q.keywords),
        ("author", q.author),
        ("folder", q.folder_path),
        ("theme", q.theme),
        ("subtheme", q.subtheme),
        ("groupname", q.groupname),
        ("format", q.format),
        ("service", q.service),
        ("added_after", _date_text(q.added_after)),
        ("added_before", _date_text(q.added_before)),
    ):
        if value and key not in skipped:
            out[key] = f"{value} ({where})"
    if q.taxonomy:
        out["data_type"] = f"{TAXONOMY_TO_TYPE[q.taxonomy]} ({where})"
    elif outcome.strategy != "gstore":
        out["data_type"] = "vector and file (local)"
    if q.bbox:
        how = "inside GSToRE box=" if outcome.strategy == "gstore" else f"{q.bbox_match}, local"
        out["bbox"] = f"{list(q.bbox)} ({how})"
    if q.latest_only and "latest_only" not in skipped:
        out["latest_only"] = f"collapsed {outcome.versions_collapsed} older versions (local)"
    out["sort"] = "upstream order" if "sort" in skipped else q.effective_sort
    out.update(outcome.applied)
    return out


def _outside_nm(bbox: tuple[float, ...]) -> bool:
    nm = state_bbox()
    return bbox[2] < nm[0] or bbox[0] > nm[2] or bbox[3] < nm[1] or bbox[1] > nm[3]


@register_tool(
    "rgis_search_datasets",
    title="Search RGIS datasets",
    description=(
        "Search the RGIS catalog (956 vector layers, 1,018 files, 89.6k imagery tiles): "
        "words, file names, theme folders, categories, type, format, OGC service, a place "
        "or bbox (overlap, ranked by fit), dates added, latest_only to collapse monthly "
        "versions. Compact results; page with next_cursor. Next: rgis_get_dataset(uuid) for "
        "metadata, services and downloads."
    ),
    input_model=SearchDatasetsIn,
    output_model=SearchDatasetsOut,
    surface="discovery",
    endpoints=[
        SEARCH_ENDPOINT,
        "GET gstore.unm.edu/apps/rgis/folders.json",
        "GET gstore.unm.edu/apps/rgis/search/{nm_gnis,nm_quads}.json",
    ],
)
async def rgis_search_datasets(args: SearchDatasetsIn, ctx: ToolContext) -> SearchDatasetsOut:
    q, offset, place, crs_notes = await _normalize(args, ctx)
    index: DatasetIndex = ctx.index.current()
    outcome = await run_search(ctx, q, offset=offset, limit=args.limit, index=index)
    hits = [_hit(r, args.view, outcome.scores.get(r.uuid)) for r in outcome.records]
    notes = crs_notes + list(outcome.notes)
    hints = list(outcome.hints)
    resolved_place = None
    if q.bbox and q.place_label:
        alternatives = [c.label for c in place.candidates[1:]] if place else []
        resolved_place = ResolvedPlace(
            label=q.place_label,
            kind=place.candidates[0].kind if place else "place",
            bbox=list(q.bbox),
            alternatives=alternatives,
        )
        if place:
            notes += [n for n in place.notes if n not in notes]
    if q.bbox and _outside_nm(q.bbox):
        hints.append(
            "The area lies outside New Mexico; RGIS covers New Mexico (a few layers, "
            "such as PRISM, extend beyond it)."
        )
    if outcome.duplicates_removed:
        notes.append(f"Removed {outcome.duplicates_removed} duplicate rows GSToRE repeated.")
    if outcome.imagery_inside:
        hints.append(
            f"{outcome.imagery_inside} imagery tiles lie entirely inside this area; add "
            "data_type='imagery' to list them."
        )
    if q.bbox and is_point(q.bbox):
        hints.append(
            "The area is a single point: GSToRE's imagery search (tiles inside the box) and "
            "bbox_match='inside' find nothing for a point; pass a place with pad_km or a bbox."
        )
    index_info = None
    if outcome.index is not None:
        idx = outcome.index
        index_info = IndexInfo(source=idx.source, retrieved=idx.retrieved, records=len(idx))
        if idx.source == "snapshot":
            notes.append(
                f"The local index is the bundled snapshot of {idx.retrieved or 'unknown date'}; "
                "datasets added since are missing until the background refresh lands."
            )
    if not hits and outcome.offset == 0:
        hints.append(
            "No matches: drop a filter, try fewer words, or browse with rgis_browse_themes."
        )
    out = SearchDatasetsOut(
        total=outcome.total,
        returned=len(hits),
        next_cursor=encode_cursor(q, outcome.next_offset) if outcome.next_offset else None,
        complete=outcome.complete,
        results=hits,
        strategy=outcome.strategy,
        applied_filters=_applied(q, outcome),
        unsupported_filters=[
            Unsupported(filter=u.filter, reason=u.reason) for u in outcome.unsupported
        ],
        resolved_place=resolved_place,
        index=index_info,
        hints=hints,
        notes=notes,
        next_steps=["rgis_get_dataset(uuid) gives metadata, services, fields and downloads."]
        + (["Pass next_cursor as cursor for the next page."] if outcome.next_offset else []),
        source=_source(ctx, derived=["fit"] if outcome.scores else []),
    )
    return _fit(out, ctx, q, outcome)


def _fit(
    out: SearchDatasetsOut, ctx: ToolContext, q: SearchQuery, outcome: SearchOutcome
) -> SearchDatasetsOut:
    """Drop trailing results until the payload fits, keeping next_cursor right."""
    budget = int(ctx.config.limits.max_result_bytes * 0.9)
    size = json_size(out.model_dump(by_alias=True, exclude_none=True, mode="json"))
    if size <= budget or len(out.results) <= 1:
        return out
    while len(out.results) > 1 and size > budget:  # always keep one, so paging advances
        size -= json_size(out.results.pop().model_dump(by_alias=True, exclude_none=True)) + 1
    kept = len(out.results)
    out.returned = kept
    if outcome.strategy == "gstore" and len(outcome.positions) >= kept:
        # Upstream pages repeat rows (E8): resume after the last kept row's position.
        resume = outcome.offset + outcome.positions[kept - 1] + 1
    else:
        resume = outcome.offset + kept
    out.next_cursor = encode_cursor(q, resume)
    out.notes.append(
        f"Trimmed to {len(out.results)} results to fit the result-size budget; the cursor "
        "continues after them (or use view='compact')."
    )
    return out
