"""``rgis_get_dataset``: one dataset's record, services, downloads, metadata and citation.

DESIGN.md section 4 and D10. One ``services.json`` request (fallback ``search?uuid=``),
then only what ``include`` asks for: the FGDC (or ISO) metadata summary, the field list
(``attributes.json``, vector only), and download sizes by HEAD (at most
``limits.max_head_requests``; bodies are never fetched, D4).

``as_stac`` (M5) maps the raw record to a STAC 1.1 Item with the pure crosswalk
(:mod:`rgis_mcp.crosswalk`, D8), enriched with the metadata summary, the citation and the
WMS layer names from GetCapabilities (D7; cached 24 h, 1 request when not cached).
"""

from __future__ import annotations

import dataclasses
import datetime as dt
import re
from typing import Any, Literal

from pydantic import Field, field_validator

from rgis_mcp.access.metadata import MetadataError, MetadataSummary, summarize
from rgis_mcp.access.ogc import pick_layer
from rgis_mcp.access.services import (
    Download,
    LoadedRecord,
    check_uuid,
    downloads_of,
    load_record,
    service_url,
    services_of,
    services_or_derived,
    wms_capabilities,
)
from rgis_mcp.catalog.records import TAXONOMY_TO_TYPE
from rgis_mcp.context import ToolContext
from rgis_mcp.crosswalk import CrosswalkError, Enrichment, build_citation, to_item
from rgis_mcp.errors import RgisApiError, ToolError, map_api_error
from rgis_mcp.gstore.endpoints import (
    ATTRIBUTES,
    DOWNLOAD,
    METADATA,
    METADATA_STANDARDS,
    rebase_url,
)
from rgis_mcp.models.common import RgisInput, RgisOutput, Source, ToolResultBase
from rgis_mcp.registry import register_tool
from rgis_mcp.sanitize import sanitize

#: Metadata standards in the order they are read: FGDC carries the D10 citation and
#: licence fields and is a fraction of the ISO document's size and latency (E13).
METADATA_ORDER = ("FGDC-STD-001-1998", "ISO-19115:2003")
METADATA_MAX_BYTES = 3_000_000
#: Downloads sized first when not every one can be (originals, then common formats).
SIZE_PRIORITY = ("zip", "tif", "sid", "shp", "geojson", "gml", "kml", "csv", "json", "xls")
LICENCE_NOTE = (
    "RGIS publishes no terms of use (RESEARCH.md E23); constraints vary by originator. "
    "Status stays 'unverified' until EDAC confirms the terms."
)
#: Words that mark a dataset about tribal lands or peoples, matched as whole words on text
#: whose punctuation and underscores are spaces ("tl_2020_35_aiannh20" -> "aiannh").
#: "nation" alone is not one: it is in "National", "International", "Donation",
#: "Designation", "Coordination" and federal originators; it counts only after a word
#: that makes it a tribal nation ("Navajo Nation", "Indian Nations", "Tribal Nations").
_TRIBAL_RE = re.compile(
    r"(?<![a-z])(?:tribal|tribes?|pueblos?|reservations?|apache|navajo|aiannh"
    r"|(?:indian|native|sovereign|hopi|zuni|ute|comanche|kiowa|jicarilla|mescalero)"
    r" nations?)(?![a-z])"
)
_NON_WORD = re.compile(r"[^a-z0-9]+")
TRIBAL_NOTE = (
    "This dataset concerns tribal lands or peoples. Tribal nations hold data sovereignty "
    "over data about them (CARE principles); read rgis://guide/data-policy before reuse."
)
Include = Literal["metadata", "fields", "sizes"]
#: Metadata standard -> the crosswalk's ``rgis:temporal_metadata`` value.
TEMPORAL_SOURCES: dict[str, Literal["fgdc", "iso"]] = {
    "FGDC-STD-001-1998": "fgdc",
    "ISO-19115:2003": "iso",
}
#: WMS layer names put in the STAC ``wms`` link when the dataset's own layer is not found.
MAX_STAC_LAYERS = 20


def _default_include() -> list[Include]:
    return ["metadata"]


class GetDatasetIn(RgisInput):
    uuid: str = Field(max_length=64, description="Dataset uuid from rgis_search_datasets.")
    include: list[Include] = Field(
        default_factory=_default_include,
        max_length=3,
        description="metadata: FGDC/ISO summary, citation and licence fields (1 request); "
        "fields: attribute names and types (vector, 1 request); sizes: download sizes by HEAD "
        "(up to 4 requests).",
    )
    as_stac: bool = Field(
        False,
        description="Also return the record as a STAC 1.1 Item (stac). With WMS it reads the "
        "layer names from GetCapabilities (1 request unless cached).",
    )

    @field_validator("include")
    @classmethod
    def _unique(cls, value: list[Include]) -> list[Include]:
        return list(dict.fromkeys(value))


class ServiceOut(RgisOutput):
    type: Literal["wms", "wfs", "wcs"]
    capabilities_url: str
    derived: bool = Field(
        False, description="True when the record lists no services and the type implies it."
    )


class DownloadOut(RgisOutput):
    format: str
    kind: Literal["original", "derived"]
    url: str
    size_bytes: int | None = None
    size_status: Literal["ok", "unknown", "not_checked"] = "not_checked"


class TimePeriodOut(RgisOutput):
    start: str | None = None
    end: str | None = None
    ongoing: bool = False
    reference: str | None = None


class MetadataOut(RgisOutput):
    standard: str
    title: str | None = None
    abstract: str | None = None
    purpose: str | None = None
    originators: list[str] = Field(default_factory=list)
    publisher: str | None = None
    publication_date: str | None = None
    edition: str | None = None
    time_period: TimePeriodOut | None = None
    progress: str | None = None
    update_frequency: str | None = None
    theme_keywords: list[str] = Field(default_factory=list)
    place_keywords: list[str] = Field(default_factory=list)
    contact_organization: str | None = None
    bbox: list[float] | None = None
    online_links: list[str] = Field(default_factory=list)


class FieldOut(RgisOutput):
    name: str
    type: str | None = None
    description: str | None = None


class LicenceOut(RgisOutput):
    status: Literal["unverified"] = "unverified"
    use_constraints: str | None = None
    access_constraints: str | None = None
    credit: str | None = None
    disclaimer: str | None = None
    originators: list[str] = Field(default_factory=list)
    note: str = LICENCE_NOTE


class GetDatasetOut(ToolResultBase):
    uuid: str
    name: str
    title: str
    type: Literal["vector", "imagery", "file"]
    added: str | None = Field(None, description="Date added to RGIS (YYYY-MM-DD; E26).")
    modified: str | None = Field(None, description="Metadata last modified (ISO 8601).")
    bbox: list[float] | None = Field(None, description="[west, south, east, north], WGS84.")
    epsg: int | None = Field(None, description="Serving CRS as GSToRE reports it (E24).")
    author: str | None = None
    categories: list[str] = Field(default_factory=list, description="'Theme > Subtheme > Group'.")
    services: list[ServiceOut] = Field(default_factory=list)
    downloads: list[DownloadOut] = Field(default_factory=list)
    metadata_standards: list[str] = Field(default_factory=list)
    metadata: MetadataOut | None = None
    fields: list[FieldOut] | None = None
    citation: str
    licence: LicenceOut
    record_source: Literal["services", "search", "index"] = Field(
        "services", description="services.json, a search hit (fallback) or the local index."
    )
    stac: dict[str, Any] | None = Field(
        None,
        description="With as_stac: the record as a STAC 1.1 Item (a GeoJSON Feature that keeps "
        "STAC's own field names; mapping in rgis://reference/stac-profile).",
    )

    budget_list = "downloads"
    budget_next_step = "pass include without sizes, or read the metadata resource."


def _iso_date(yyyymmdd: str | None) -> str | None:
    if not yyyymmdd or len(yyyymmdd) != 8:
        return None
    return f"{yyyymmdd[:4]}-{yyyymmdd[4:6]}-{yyyymmdd[6:]}"


def _standards(loaded: LoadedRecord) -> list[str]:
    """The record's metadata standards, limited to those GSToRE serves (METADATA_STANDARDS).

    The keys are upstream text: an unknown key never reaches the output or a URL (D11).
    """
    out: list[str] = []
    for item in loaded.hit.get("metadata") or []:
        if isinstance(item, dict):
            out += [k for k in item if isinstance(k, str) and k in METADATA_STANDARDS]
    if not out:
        out = [k for k in loaded.record.metadata if k in METADATA_STANDARDS]
    return list(dict.fromkeys(out))


def _budget_left(ctx: ToolContext) -> int:
    cap = ctx.stats.max_requests
    return 1_000 if cap is None else max(cap - ctx.stats.requests, 0)


async def _metadata(
    ctx: ToolContext, uuid: str, standards: list[str], notes: list[str]
) -> MetadataSummary | None:
    for standard in [s for s in METADATA_ORDER if s in standards]:
        if _budget_left(ctx) < 1:
            notes.append("The metadata was skipped: this call's request budget is spent.")
            return None
        try:
            text = await ctx.gstore.get_text(
                METADATA,
                stats=ctx.stats,
                parts={"uuid": uuid, "standard": standard, "fmt": "xml"},
                accept="application/xml",
                max_bytes=METADATA_MAX_BYTES,
            )
            return summarize(standard, text)
        except MetadataError as exc:
            notes.append(f"The {standard} metadata could not be read ({sanitize(str(exc))[:120]}).")
        except RgisApiError as exc:
            code = map_api_error(exc).code
            notes.append(f"The {standard} metadata could not be fetched ({code}).")
        except ToolError as exc:
            notes.append(f"The {standard} metadata could not be fetched ({exc.code}).")
    if not standards:
        notes.append("The record lists no metadata document.")
    return None


async def _fields(ctx: ToolContext, uuid: str, notes: list[str]) -> list[FieldOut] | None:
    try:
        body = await ctx.gstore.get_json(
            ATTRIBUTES, stats=ctx.stats, parts={"uuid": uuid}, required=("results",)
        )
    except (RgisApiError, ToolError) as exc:
        code = exc.code if isinstance(exc, ToolError) else map_api_error(exc).code
        notes.append(f"The field list could not be fetched ({code}).")
        return None
    out: list[FieldOut] = []
    for row in body.get("results") or []:
        if not isinstance(row, dict) or not isinstance(row.get("name"), str):
            continue
        out.append(
            FieldOut(
                name=sanitize(row["name"])[:120],
                type=sanitize(str(row.get("datatype") or ""))[:40] or None,
                description=sanitize(str(row.get("description") or ""))[:300] or None,
            )
        )
    return out


def _size_order(downloads: list[Download]) -> list[Download]:
    def rank(d: Download) -> tuple[int, int]:
        fmt = d.ext.lower()
        return (
            0 if d.kind == "original" else 1,
            SIZE_PRIORITY.index(fmt) if fmt in SIZE_PRIORITY else 99,
        )

    return sorted(downloads, key=rank)


async def _sizes(
    ctx: ToolContext, uuid: str, downloads: list[DownloadOut], raw: list[Download], notes: list[str]
) -> None:
    allowed = min(ctx.config.limits.max_head_requests, _budget_left(ctx))
    by_url = {d.url: d for d in downloads}
    order = _size_order(raw)
    for item in order[:allowed]:
        out = by_url[item.url]
        try:
            head = await ctx.gstore.head(
                DOWNLOAD,
                stats=ctx.stats,
                parts={"uuid": uuid, "name": item.name, "kind": item.kind, "ext": item.ext},
            )
        except (RgisApiError, ToolError):
            out.size_status = "unknown"
            continue
        length = head.get("contentLength")
        if length and length.isdigit():
            out.size_bytes = int(length)
            out.size_status = "ok"
        else:
            out.size_status = "unknown"
    if len(order) > allowed:
        notes.append(
            f"Sizes were checked for {allowed} of {len(order)} downloads (one HEAD each, at "
            "most 4 per call); every download is a zip archive (E18)."
        )


def _citation(loaded: LoadedRecord, meta: MetadataSummary | None, url: str, today: dt.date) -> str:
    rec = loaded.record
    originators = list(meta.originators) if meta and meta.originators else [rec.author or ""]
    year = None
    if meta and meta.publication_date:
        year = meta.publication_date[:4]
    elif rec.added:
        year = rec.added[:4]
    title = (meta.title if meta and meta.title else None) or rec.title or rec.name
    return build_citation(originators=originators, year=year, title=title, url=url, accessed=today)


async def _wms_layers(ctx: ToolContext, uuid: str, name: str, notes: list[str]) -> tuple[str, ...]:
    """WMS layer names for the STAC ``wms`` link, from GetCapabilities (D7); ``()`` on failure.

    The dataset's own layer when :func:`pick_layer` finds it, else every layer (at most
    :data:`MAX_STAC_LAYERS`). A failure is a note: the Item then links GetCapabilities.
    """
    if _budget_left(ctx) < 1:
        notes.append(
            "The STAC Item names no WMS layer: this call's request budget is spent, so its "
            "rgis:wms link points to GetCapabilities instead."
        )
        return ()
    try:
        caps = await wms_capabilities(ctx, uuid)
    except (RgisApiError, ToolError) as exc:
        code = exc.code if isinstance(exc, ToolError) else map_api_error(exc).code
        notes.append(
            f"The WMS capabilities could not be read ({code}); the STAC Item's rgis:wms link "
            "points to GetCapabilities instead of naming a layer."
        )
        return ()
    names = [layer.name for layer in caps.layers if layer.name]
    chosen = pick_layer(names, name)
    return (chosen,) if chosen else tuple(names[:MAX_STAC_LAYERS])


def _is_publication_date(reference: str | None) -> bool:
    """Whether the time period's reference (FGDC ``current``) is the publication date.

    The crosswalk's own rule (case and blanks ignored), so the note matches the Item.
    """
    return reference is not None and "".join(reference.split()).lower() == "publicationdate"


def _enrichment(
    meta: MetadataSummary | None, citation: str, layers: tuple[str, ...], notes: list[str]
) -> Enrichment:
    start = end = reference = None
    source = None
    tp = meta.time_period if meta else None
    if meta and tp and (tp.start or tp.end):
        if tp.ongoing and not tp.end:
            notes.append(
                "The metadata time period is ongoing (no end date); the STAC datetime comes "
                "from the title, the name or the record date instead."
            )
        else:
            start, end = tp.start, tp.end
            source = TEMPORAL_SOURCES.get(meta.standard)
            reference = tp.reference
            if _is_publication_date(reference):
                notes.append(
                    "The metadata time period is marked 'publication date', not the time "
                    "the data describe; the STAC datetime takes a date in the title or name "
                    "first and uses the metadata date only when there is none."
                )
    return Enrichment(
        abstract=meta.abstract if meta else None,
        start=start,
        end=end,
        temporal_source=source,
        temporal_reference=reference,
        originators=tuple(meta.originators) if meta else (),
        citation=citation,
        wms_layers=layers,
    )


def _stac_item(
    ctx: ToolContext, hit: dict[str, Any], enrichment: Enrichment, notes: list[str]
) -> dict[str, Any] | None:
    """The STAC Item, or ``None`` with a note (a :class:`CrosswalkError` is never raised)."""
    base = ctx.gstore.base_url
    try:
        return to_item(hit, clean=sanitize, enrichment=enrichment, base=base)
    except CrosswalkError as exc:
        error = exc
    if enrichment.start or enrichment.end:
        # Metadata dates the crosswalk refuses (e.g. a year before 1800): drop them.
        undated = dataclasses.replace(
            enrichment, start=None, end=None, temporal_source=None, temporal_reference=None
        )
        try:
            item = to_item(hit, clean=sanitize, enrichment=undated, base=base)
        except CrosswalkError as exc:
            error = exc
        else:
            notes.append(
                "The metadata time period could not be used for the STAC datetime "
                f"({sanitize(str(error))[:160]}); it comes from the record instead."
            )
            return item
    notes.append(f"The STAC Item could not be built: {sanitize(str(error))[:160]}.")
    return None


def _tribal(loaded: LoadedRecord, meta: MetadataSummary | None) -> bool:
    rec = loaded.record
    words = [rec.title, rec.name, *(" ".join(c) for c in rec.categories)]
    if meta:
        words += [*meta.originators, *meta.theme_keywords, *meta.place_keywords]
    text = _NON_WORD.sub(" ", " ".join(words).lower())
    return _TRIBAL_RE.search(text) is not None


def _metadata_out(meta: MetadataSummary, base: str) -> MetadataOut:
    """The metadata block; links on any GSToRE base are moved onto ``base`` (E29)."""
    tp = meta.time_period
    return MetadataOut(
        standard=meta.standard,
        title=meta.title,
        abstract=meta.abstract,
        purpose=meta.purpose,
        originators=list(meta.originators),
        publisher=meta.publisher,
        publication_date=meta.publication_date,
        edition=meta.edition,
        time_period=(
            TimePeriodOut(start=tp.start, end=tp.end, ongoing=tp.ongoing, reference=tp.reference)
            if tp
            else None
        ),
        progress=meta.progress,
        update_frequency=meta.update_frequency,
        theme_keywords=list(meta.theme_keywords),
        place_keywords=list(meta.place_keywords),
        contact_organization=meta.contact_organization,
        bbox=list(meta.bbox) if meta.bbox else None,
        online_links=list(dict.fromkeys(rebase_url(u, base) for u in meta.online_links)),
    )


@register_tool(
    "rgis_get_dataset",
    title="Get an RGIS dataset",
    description=(
        "One RGIS dataset by uuid: title, type, dates, box, categories, its OGC services "
        "(WMS, WFS, WCS) and download links (zip archives; never fetched). include adds the "
        "FGDC/ISO metadata summary (abstract, time period, originators, constraints), the "
        "field list of a vector layer, and download sizes. Always returns a citation and a "
        "licence block (status unverified); its use constraints and disclaimer come from the "
        "metadata, so only when include has 'metadata' (the default). as_stac adds a STAC 1.1 "
        "Item. Next: rgis_render_map for a picture, rgis_preview_features for sample features."
    ),
    input_model=GetDatasetIn,
    output_model=GetDatasetOut,
    surface="metadata",
    endpoints=[
        "GET gstore.edacnm.org/apps/rgis/datasets/{uuid}/services.json",
        "GET gstore.edacnm.org/apps/rgis/datasets/{uuid}/metadata/{standard}.xml",
        "GET gstore.edacnm.org/apps/rgis/datasets/{uuid}/attributes.json",
        "HEAD gstore.edacnm.org/apps/rgis/datasets/{uuid}/{name}.{kind}.{ext}",
        "GET gstore.edacnm.org/apps/rgis/search/datasets.json",
        # as_stac: WMS GetCapabilities for the layer names (D7; metadata cache, 24 h).
        "GET gstore.edacnm.org/apps/rgis/datasets/{uuid}/services/ogc/wms",
    ],
)
async def rgis_get_dataset(args: GetDatasetIn, ctx: ToolContext) -> GetDatasetOut:
    uuid = check_uuid(args.uuid)
    loaded = await load_record(ctx, uuid)
    rec = loaded.record
    notes = list(loaded.notes)
    if loaded.origin == "index":
        # The index keeps only service key names; filter them like services.json, and
        # derive them from the type when none is listed (E12).
        services, derived = services_or_derived(rec.services, rec.taxonomy)
    elif loaded.hit:
        services, derived = services_of(loaded.hit, rec.taxonomy)
    else:
        services, derived = [], False
    raw_downloads, dl_notes = downloads_of(ctx, loaded.hit, uuid)
    notes += dl_notes
    downloads = [
        DownloadOut(format=d.format, kind=d.kind, url=d.url)  # type: ignore[arg-type]
        for d in raw_downloads
    ]
    standards = _standards(loaded)
    meta = None
    if "metadata" in args.include:
        meta = await _metadata(ctx, uuid, standards, notes)
    fields = None
    if "fields" in args.include:
        if rec.taxonomy == "vector":
            fields = await _fields(ctx, uuid, notes)
        else:
            notes.append("Only vector layers have a field list.")
    layers: tuple[str, ...] = ()
    stac_ready = args.as_stac and loaded.origin != "index" and bool(loaded.hit)
    if args.as_stac and not stac_ready:
        notes.append(
            "as_stac needs the full GSToRE record, which could not be fetched (the record "
            "comes from the local index); stac is omitted. Retry later."
        )
    if stac_ready and "wms" in services:
        # Before the size HEADs: the layer names matter more to the Item than sizes do.
        layers = await _wms_layers(ctx, uuid, rec.name, notes)
    if "sizes" in args.include and raw_downloads:
        await _sizes(ctx, uuid, downloads, raw_downloads, notes)
    if derived and services:
        notes.append(
            "The record lists no services; WMS/WFS/WCS are inferred from the data type "
            "(they usually work, RESEARCH.md E12)."
        )
    meta_url = (
        ctx.gstore.url(METADATA, uuid=uuid, standard=standards[0], fmt="html")
        if standards
        else service_url(ctx, services[0], uuid)
        if services
        else ctx.gstore.url(METADATA, uuid=uuid, standard="GSTORE", fmt="html")
    )
    licence = LicenceOut(
        use_constraints=meta.use_constraints if meta else None,
        access_constraints=meta.access_constraints if meta else None,
        credit=meta.credit if meta else None,
        disclaimer=meta.disclaimer if meta else None,
        originators=list(meta.originators) if meta else [],
    )
    if _tribal(loaded, meta):
        notes.append(TRIBAL_NOTE)
    steps: list[str] = []
    if "wms" in services:
        steps.append(f"rgis_render_map(uuid='{uuid}') for a map image")
    if rec.taxonomy == "vector":
        steps.append(f"rgis_preview_features(uuid='{uuid}', place=...) for sample features")
    if meta is None and "metadata" not in args.include:
        steps.append("include=['metadata'] for the abstract, time period and use constraints")
    elif meta is None:
        notes.append(
            "The licence block has no use constraints or disclaimer: they come from the "
            "metadata, which could not be read."
        )
    if not downloads and loaded.origin == "services":
        notes.append("The record lists no downloads.")
    citation = _citation(loaded, meta, meta_url, dt.date.fromtimestamp(ctx_now(ctx)))
    stac = (
        _stac_item(ctx, loaded.hit, _enrichment(meta, citation, layers, notes), notes)
        if stac_ready
        else None
    )
    return GetDatasetOut(
        uuid=uuid,
        name=sanitize(rec.name),
        title=rec.title,
        type=TAXONOMY_TO_TYPE[rec.taxonomy],  # type: ignore[arg-type]
        added=_iso_date(rec.added),
        modified=rec.modified,
        bbox=list(rec.bbox) if rec.bbox else None,
        epsg=rec.epsg,
        author=rec.author,
        categories=[" > ".join(p for p in c if p) for c in rec.categories],
        services=[
            ServiceOut(type=s, capabilities_url=service_url(ctx, s, uuid), derived=derived)  # type: ignore[arg-type]
            for s in services
        ],
        downloads=downloads,
        metadata_standards=standards,
        metadata=_metadata_out(meta, ctx.gstore.base_url) if meta else None,
        fields=fields,
        citation=citation,
        licence=licence,
        record_source=loaded.origin,  # type: ignore[arg-type]
        stac=stac,
        notes=notes,
        next_steps=steps,
        source=Source(
            endpoints=list(ctx.stats.endpoints),
            backend=(ctx.stats.backend or "gstore") if ctx.stats.endpoints else "local",
            cached=bool(ctx.stats.endpoints) and ctx.stats.requests == 0,
        ),
    )


def ctx_now(ctx: ToolContext) -> float:
    """Wall-clock seconds for the citation's access date (the server's clock in tests)."""
    server = ctx.server
    clock = getattr(server, "wall_clock", None) if server is not None else None
    if callable(clock):
        value = clock()
        if isinstance(value, (int, float)):
            return float(value)
    import time

    return time.time()


__all__ = ["GetDatasetIn", "GetDatasetOut", "rgis_get_dataset"]
