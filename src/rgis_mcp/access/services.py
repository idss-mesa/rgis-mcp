"""Shared upstream steps for the access tools (M4): records, areas, downloads, capabilities.

Everything here goes through :class:`~rgis_mcp.gstore.client.GstoreClient` and the route
templates in :mod:`rgis_mcp.gstore.endpoints` (DESIGN.md D1, D2). Layer and typename ids
come from GetCapabilities, cached 24 h in the ``metadata`` family, never from the raw
dataset name (D7).
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass, field
from typing import Any

from rgis_mcp.access.ogc import (
    FeatureSchema,
    OgcError,
    WfsCapabilities,
    WmsCapabilities,
    parse_describe_feature_type,
    parse_hits,
    parse_wfs_capabilities,
    parse_wms_capabilities,
    pick_layer,
)
from rgis_mcp.access.ogc_fetch import (
    CAPABILITIES_MAX_BYTES,
    WFS_VERSION,
    fetch_wfs_capabilities,
    fmt_bbox,
)
from rgis_mcp.catalog.records import Bbox, DatasetRecord, from_hit
from rgis_mcp.context import ToolContext
from rgis_mcp.errors import RgisApiError, ToolError, map_api_error
from rgis_mcp.gstore.endpoints import (
    DOWNLOAD,
    SEARCH_DATASETS,
    SERVICES,
    STREAM,
    WFS,
    WFS_HITS,
    WMS,
    EndpointRefused,
)
from rgis_mcp.places.resolve import no_place_error, pad, resolve
from rgis_mcp.places.tm import GEOGRAPHIC, CrsError, bbox_to_wgs84
from rgis_mcp.sanitize import sanitize

UUID_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")
WMS_VERSION = "1.1.1"
#: ``RESULTTYPE=hits`` exists from WFS 1.1.0 on; its bare lon/lat BBOX is honoured (E16).
WFS_HITS_VERSION = "1.1.0"
#: A hits answer is one empty FeatureCollection element.
HITS_MAX_BYTES = 65_536
#: Services a dataset type has when ``services[]`` is empty (RESEARCH.md E12).
DERIVED_SERVICES: dict[str, tuple[str, ...]] = {
    "vector": ("wms", "wfs"),
    "geoimage": ("wms", "wcs"),
    "file": (),
}
OGC_SERVICES = ("wms", "wfs", "wcs")
_DOWNLOAD_PATH = re.compile(
    r"/datasets/(?P<uuid>[0-9a-f-]{36})/(?P<name>[^/?#]+)\.(?P<kind>original|derived)"
    r"\.(?P<ext>[A-Za-z0-9]{1,12})$"
)
#: A download format key as it may appear in output (``zip``, ``shp``, ``geojson``...).
_FORMAT_RE = re.compile(r"^[a-z0-9]{1,12}$")
#: Point places (GNIS features) become a box this many km around them.
POINT_PAD_KM = 2.0


def check_uuid(value: str) -> str:
    """A dataset uuid, lower-cased; ``invalid_argument`` otherwise."""
    text = value.strip().lower()
    if not UUID_RE.match(text):
        raise ToolError(
            "invalid_argument",
            "uuid must be a dataset uuid such as 500d30ed-17c4-4350-aedb-0228f48a9f0d.",
            details={"field": "uuid"},
            hint="rgis_search_datasets returns uuids.",
        )
    return text


# ------------------------------------------------------------------ records


@dataclass
class LoadedRecord:
    """A dataset's full record (``services.json``, or a search hit as fallback)."""

    hit: dict[str, Any]
    record: DatasetRecord
    #: ``services`` (``services.json``), ``search`` (``search?uuid=``) or ``index``.
    origin: str
    notes: list[str] = field(default_factory=list)


def _upstream_failure(exc: RgisApiError | ToolError) -> bool:
    err = exc if isinstance(exc, ToolError) else map_api_error(exc)
    return err.code in ("upstream_unavailable", "upstream_error", "rate_limited")


async def load_record(ctx: ToolContext, uuid: str) -> LoadedRecord:
    """``services.json``; on an upstream failure, ``search?uuid=``, then the local index."""
    try:
        body = await ctx.gstore.get_json(
            SERVICES, stats=ctx.stats, parts={"uuid": uuid}, required=("uuid", "taxonomy")
        )
    except RgisApiError as exc:
        if exc.status in (404, 410):
            raise _not_found(uuid) from None
        if not _upstream_failure(exc):
            raise map_api_error(exc, entity="dataset", identifier=uuid) from None
        return await _record_fallback(ctx, uuid, map_api_error(exc).code)
    except ToolError as exc:
        if not _upstream_failure(exc):
            raise
        return await _record_fallback(ctx, uuid, exc.code)
    rec = from_hit(body)
    if rec is None or rec.uuid != uuid:
        raise ToolError(
            "upstream_error",
            "GSToRE returned a dataset record rgis-mcp does not recognize.",
            details={"uuid": uuid},
        )
    return LoadedRecord(body, rec, "services")


async def _record_fallback(ctx: ToolContext, uuid: str, code: str) -> LoadedRecord:
    note = (
        f"services.json failed ({code}); the record comes from GSToRE search, which carries "
        "the same fields."
    )
    try:
        body = await ctx.gstore.get_json(
            SEARCH_DATASETS,
            stats=ctx.stats,
            params={"uuid": uuid, "limit": 1},
            required=("results",),
        )
        hits = [h for h in body.get("results") or [] if isinstance(h, dict)]
        hit = next((h for h in hits if h.get("uuid") == uuid), None)
        rec = from_hit(hit) if hit else None
        if hit is not None and rec is not None:
            return LoadedRecord(hit, rec, "search", [note])
    except (RgisApiError, ToolError):
        pass
    local = ctx.index.current().by_uuid.get(uuid)
    if local is None:
        raise ToolError(
            "upstream_unavailable",
            f"GSToRE could not return dataset {uuid} ({code}), and the local index does not "
            "have it.",
            details={"uuid": uuid},
            hint="Retry later; rgis://reference/endpoint-status shows paused services.",
        )
    return LoadedRecord(
        {},
        local,
        "index",
        [
            f"GSToRE could not return the record ({code}); basic fields come from the local "
            "index, without downloads or metadata links."
        ],
    )


def _not_found(uuid: str) -> ToolError:
    return ToolError(
        "not_found",
        f"No RGIS dataset {uuid}.",
        details={"entity": "dataset", "identifier": uuid},
        hint="rgis_search_datasets finds datasets and their uuids.",
    )


async def dataset_identity(ctx: ToolContext, uuid: str) -> tuple[str | None, str | None]:
    """``(name, taxonomy)`` from the local index; ``(None, None)`` if it is not indexed.

    Imagery and records added since the index was built are not in it; callers ask
    GetCapabilities first and only need the name when a service lists several layers.
    """
    rec = ctx.index.current().by_uuid.get(uuid)
    return (rec.name, rec.taxonomy) if rec else (None, None)


# ------------------------------------------------------------------ services and downloads


def known_services(keys: Any) -> list[str]:
    """The OGC service names (``wms``, ``wfs``, ``wcs``) among ``keys``, lower-cased, once each."""
    listed = [k.lower() for k in keys if isinstance(k, str) and k.lower() in OGC_SERVICES]
    return list(dict.fromkeys(listed))


def services_or_derived(keys: Any, taxonomy: str) -> tuple[list[str], bool]:
    """The listed OGC services, or those the type implies when none is listed (E12)."""
    listed = known_services(keys)
    if listed:
        return listed, False
    return list(DERIVED_SERVICES.get(taxonomy, ())), True


def services_of(hit: dict[str, Any], taxonomy: str) -> tuple[list[str], bool]:
    """The OGC services a record lists, or those its type implies when it lists none."""
    keys: list[Any] = []
    for item in hit.get("services") or []:
        if isinstance(item, dict):
            keys += list(item)
    return services_or_derived(keys, taxonomy)


@dataclass(frozen=True)
class Download:
    format: str
    kind: str
    name: str
    ext: str
    url: str


def _format_label(key: Any, ext: str) -> str:
    """The format label for a download: the upstream key when it is a plain token, else ``ext``.

    The key is upstream text (D11): only ``[a-z0-9]{1,12}`` that ``sanitize()`` leaves
    unchanged is kept, so no markup, path or host can reach the output through it.
    """
    text = key.strip().lower() if isinstance(key, str) else ""
    if _FORMAT_RE.fullmatch(text) and sanitize(text) == text:
        return text
    return ext.lower()


def downloads_of(
    ctx: ToolContext, hit: dict[str, Any], uuid: str
) -> tuple[list[Download], list[str]]:
    """Download links rebuilt from the route template (a raw upstream URL is never used).

    The file name inside the link is upstream text too: an entry whose name ``sanitize()``
    would change (an address, ``host:9300``, an exception name) is left out (D11).
    """
    out: list[Download] = []
    skipped = 0
    for item in hit.get("downloads") or []:
        if not isinstance(item, dict):
            continue
        for fmt, url in item.items():
            m = _DOWNLOAD_PATH.search(str(url)) if isinstance(url, str) else None
            if not m or m["uuid"] != uuid or sanitize(m["name"]) != m["name"]:
                skipped += 1
                continue
            try:
                rebuilt = ctx.gstore.url(
                    DOWNLOAD, uuid=uuid, name=m["name"], kind=m["kind"], ext=m["ext"]
                )
            except EndpointRefused:
                skipped += 1
                continue
            if sanitize(rebuilt) != rebuilt:
                skipped += 1
                continue
            label = _format_label(fmt, m["ext"])
            out.append(Download(label, m["kind"], m["name"], m["ext"], rebuilt))
    notes = [f"{skipped} download link(s) had an unexpected form and were left out."] * bool(
        skipped
    )
    return out, notes


def service_url(ctx: ToolContext, service: str, uuid: str) -> str:
    """A GetCapabilities URL for one of the dataset's OGC services."""
    route = {"wms": WMS, "wfs": WFS}.get(service)
    if route is None:
        from rgis_mcp.gstore.endpoints import WCS

        return ctx.gstore.url(WCS, uuid=uuid) + "?SERVICE=WCS&REQUEST=GetCapabilities&VERSION=1.0.0"
    version = WMS_VERSION if service == "wms" else WFS_VERSION
    return (
        ctx.gstore.url(route, uuid=uuid)
        + f"?SERVICE={service.upper()}&REQUEST=GetCapabilities&VERSION={version}"
    )


# ------------------------------------------------------------------ capabilities


class OgcServiceError(ToolError):
    """A dataset's own OGC service failed; :attr:`cause` says whether only that dataset did.

    ``cause`` is set (``"HTTP 520"``, ``"an OGC exception"``) for a failure local to the
    dataset: a 5xx or an exception report. It is ``None`` for anything service-wide or
    caused by the caller (network errors, 429, 4xx), where a second route would only add
    load (``rgis_preview_features`` falls back to the feature stream on a cause only).
    """

    def __init__(self, err: ToolError, cause: str | None) -> None:
        super().__init__(err.code, err.message, details=err.details, hint=err.hint)
        self.cause = cause


def upstream_cause(exc: RgisApiError) -> str | None:
    """A short label for a dataset-local upstream failure, or ``None`` (see above)."""
    if exc.kind == "ows":
        return "an OGC exception"
    if exc.kind == "http" and exc.status >= 500:
        return f"HTTP {exc.status}"
    return None


def _ogc_failure(exc: RgisApiError, uuid: str, what: str) -> OgcServiceError:
    err = map_api_error(exc, entity="dataset", identifier=uuid)
    if err.code == "not_found":
        err = ToolError(
            "not_found",
            f"Dataset {uuid} has no {what} (HTTP {exc.status}).",
            details={"uuid": uuid, "service": what},
            hint="rgis_get_dataset lists the services a dataset has.",
        )
    return OgcServiceError(err, upstream_cause(exc))


async def wms_capabilities(ctx: ToolContext, uuid: str) -> WmsCapabilities:
    try:
        text = await ctx.gstore.get_text(
            WMS,
            stats=ctx.stats,
            parts={"uuid": uuid},
            params={"SERVICE": "WMS", "VERSION": WMS_VERSION, "REQUEST": "GetCapabilities"},
            cache_family="metadata",
            max_bytes=CAPABILITIES_MAX_BYTES,
        )
    except RgisApiError as exc:
        raise _ogc_failure(exc, uuid, "WMS") from None
    try:
        return parse_wms_capabilities(text)
    except OgcError as exc:
        raise ToolError(
            "upstream_error",
            f"The dataset's WMS capabilities could not be read: {exc.message}",
            details={"uuid": uuid},
        ) from None


async def wfs_capabilities(ctx: ToolContext, uuid: str) -> WfsCapabilities:
    try:
        # Shared with the PLSS section lookup: the same request and cache entry.
        text = await fetch_wfs_capabilities(ctx, uuid)
    except RgisApiError as exc:
        raise _ogc_failure(exc, uuid, "WFS") from None
    try:
        return parse_wfs_capabilities(text)
    except OgcError as exc:
        err = ToolError(
            "upstream_error",
            f"The dataset's WFS capabilities could not be read: {exc.message}",
            details={"uuid": uuid},
        )
        raise OgcServiceError(err, None if exc.code == "parse" else "an OGC exception") from None


async def feature_schema(ctx: ToolContext, uuid: str, typename: str) -> FeatureSchema:
    try:
        text = await ctx.gstore.get_text(
            WFS,
            stats=ctx.stats,
            parts={"uuid": uuid},
            params={
                "SERVICE": "WFS",
                "VERSION": WFS_VERSION,
                "REQUEST": "DescribeFeatureType",
                "TYPENAME": typename,
            },
            cache_family="metadata",
            max_bytes=CAPABILITIES_MAX_BYTES,
        )
    except RgisApiError as exc:
        raise _ogc_failure(exc, uuid, "WFS") from None
    try:
        return parse_describe_feature_type(text, typename)
    except OgcError as exc:
        raise ToolError(
            "upstream_error",
            f"The dataset's WFS field list could not be read: {exc.message}",
            details={"uuid": uuid},
        ) from None


async def wfs_hits(ctx: ToolContext, uuid: str, typename: str, box: Bbox) -> int:
    """How many features of ``typename`` lie in ``box``: one WFS 1.1.0 ``RESULTTYPE=hits``.

    The request matches the recorded one (E16): the same bare lon/lat ``BBOX`` as the
    1.0.0 GetFeature, no SRSNAME. Cached in the ``features`` family. Raises
    :class:`RgisApiError` or :class:`OgcError`; callers treat any failure as "no count".
    """
    text = await ctx.gstore.get_text(
        WFS_HITS,
        stats=ctx.stats,
        parts={"uuid": uuid},
        params={
            "SERVICE": "WFS",
            "VERSION": WFS_HITS_VERSION,
            "REQUEST": "GetFeature",
            "TYPENAME": typename,
            "BBOX": fmt_bbox(box),
            "RESULTTYPE": "hits",
        },
        max_bytes=HITS_MAX_BYTES,
    )
    return parse_hits(text)


async def feature_stream(
    ctx: ToolContext, uuid: str, *, limit: int, offset: int, max_bytes: int
) -> Any:
    """One page of ``datasets/{uuid}/dataset.geojson`` (E18): ``limit`` features from
    ``offset`` (0-based), with no area filter.

    The client refuses the route without a ``limit`` of 1-51 and never follows its
    redirects (D4). Raises :class:`RgisApiError` (including ``drift`` when the body has
    no ``features``).
    """
    return await ctx.gstore.get_json(
        STREAM,
        stats=ctx.stats,
        parts={"uuid": uuid, "fmt": "geojson"},
        params={"limit": limit, "offset": offset or None},
        required=("features",),
        max_bytes=max_bytes,
        strict_numbers=True,
    )


async def choose_layer(
    ctx: ToolContext,
    uuid: str,
    names: list[str],
    requested: str | None,
    service: str,
    *,
    loaded: list[LoadedRecord] | None = None,
) -> str:
    """The layer (or typename) to use: the requested one, the only one, or the dataset's.

    A record loaded on the way (several layers, not in the local index) is appended to
    ``loaded`` when given.
    """
    if not names:
        raise ToolError(
            "upstream_error",
            f"The dataset's {service} lists no layers.",
            details={"uuid": uuid},
        )
    if requested:
        if requested in names:
            return requested
        raise ToolError(
            "invalid_argument",
            f"{service} has no layer {requested!r}.",
            details={"field": "layer", "available": names[:20]},
        )
    if len(names) == 1:
        return names[0]
    name, _taxonomy = await dataset_identity(ctx, uuid)
    if name is None:
        record = await load_record(ctx, uuid)
        if loaded is not None:
            loaded.append(record)
        name = record.record.name
    chosen = pick_layer(names, name)
    if chosen is None:
        raise ToolError(
            "invalid_argument",
            f"The dataset's {service} has {len(names)} layers; pass layer to choose one.",
            details={"field": "layer", "available": names[:20]},
        )
    return chosen


# ------------------------------------------------------------------ areas


@dataclass
class Area:
    bbox: Bbox
    label: str | None = None
    kind: str | None = None
    notes: list[str] = field(default_factory=list)


def bbox_from_input(
    values: list[float] | tuple[float, ...], crs: int | None
) -> tuple[Bbox, list[str]]:
    """A WGS84 box from ``bbox`` in ``crs`` (EPSG; default 4326), via D16 Transverse Mercator."""
    code = crs or 4326
    raw = (float(values[0]), float(values[1]), float(values[2]), float(values[3]))
    try:
        box = bbox_to_wgs84(code, raw)
    except CrsError as exc:
        raise ToolError(
            "invalid_argument",
            str(exc),
            details={"field": "bbox_crs", "crs": code},
        ) from None
    notes: list[str] = []
    if code not in GEOGRAPHIC:
        notes.append(
            f"bbox converted from EPSG:{code} to WGS84 lon/lat "
            f"[{', '.join(f'{v:.5f}' for v in box)}]."
        )
    return box, notes


async def resolve_area(
    ctx: ToolContext,
    *,
    bbox: list[float] | None,
    place: str | None,
    crs: int | None,
    pad_km: float | None = None,
) -> Area | None:
    """The area a call is about: ``bbox`` (any supported CRS) or a ``place``; else ``None``."""
    if bbox is not None:
        box, notes = bbox_from_input(bbox, crs)
        return Area(box, notes=notes)
    if not place:
        return None
    found = await resolve(ctx, place, limit=3)
    if not found.candidates:
        raise no_place_error(place, found.notes)
    best = found.candidates[0]
    box, label = best.bbox, best.label
    km = pad_km if pad_km is not None else (POINT_PAD_KM if best.is_point else 0.0)
    if km:
        box = pad(box, km)
        label = f"{label} (+{km:g} km)"
    notes = []
    if len(found.candidates) > 1 and found.candidates[1].confidence >= best.confidence:
        notes.append(
            f"{place!r} also matches {found.candidates[1].label!r}; using {best.label!r}. "
            "Prefix a kind (e.g. 'county:') to choose."
        )
    return Area(box, label, best.kind, notes)


def span_km(box: Bbox) -> tuple[float, float]:
    """Width and height of a lon/lat box in km (spherical approximation)."""
    mid = math.radians((box[1] + box[3]) / 2)
    return (box[2] - box[0]) * 111.32 * math.cos(mid), (box[3] - box[1]) * 111.32


__all__ = [
    "CAPABILITIES_MAX_BYTES",
    "DERIVED_SERVICES",
    "WFS_VERSION",
    "Area",
    "Download",
    "LoadedRecord",
    "OgcServiceError",
    "bbox_from_input",
    "check_uuid",
    "choose_layer",
    "dataset_identity",
    "downloads_of",
    "feature_schema",
    "feature_stream",
    "fmt_bbox",
    "known_services",
    "load_record",
    "resolve_area",
    "service_url",
    "services_of",
    "services_or_derived",
    "span_km",
    "upstream_cause",
    "wfs_capabilities",
    "wfs_hits",
    "wms_capabilities",
]
