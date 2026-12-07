"""``rgis_preview_features``: a small GeoJSON preview of a vector layer from its WFS.

DESIGN.md section 4, D5-D7. WFS 1.0.0 GetFeature with BBOX (lon/lat), MAXFEATURES and
PROPERTYNAME only; FILTER and FEATUREID are broken upstream and never sent (D5, enforced
by the client's parameter rules). ``where`` is applied to the returned page, so it is
partial by construction. The typename comes from GetCapabilities (D7); field names are
checked against DescribeFeatureType before use, because an unknown PROPERTYNAME makes
MapServer fail with a 520 (E25).

PROPERTYNAME is sent only with ``upstream.wfs_propertyname`` on: the relocated host answers
every GetFeature carrying it with HTTP 520 (RESEARCH.md E30). Off (the default), full
features are fetched (same MAXFEATURES and byte caps) and the same fields are selected
locally; ``include_geometry=false`` drops the geometry while parsing. On, a 520 on a request
with PROPERTYNAME is retried once without it, before any stream fallback.

v0.2:

* ``with_count`` adds one WFS 1.1.0 ``RESULTTYPE=hits`` request (the features in the
  area); a failure or a spent call budget is a note, never an error.
* WFS paging is not offered: MapServer 6.0.3's STARTINDEX is inconsistent (D6). A full
  page lists ``nextBoxes``, the four quadrants of the box, to query instead.
* When a *known vector* dataset's WFS fails in a dataset-local way (5xx, 520, an OGC
  exception), the first features of its ``dataset.geojson`` stream (E18) are returned,
  flagged ``areaApplied=false``: the stream has no area filter. Further stream pages use
  ``nextCursor``. If the stream fails too, the WFS error stands, with download hints.
"""

from __future__ import annotations

import base64
import binascii
import difflib
import json
import math
import re
from collections.abc import Iterator
from dataclasses import dataclass, field
from typing import Any, Literal

from pydantic import Field, field_validator, model_validator

from rgis_mcp.access.geojson import parse_feature_page
from rgis_mcp.access.gml import GmlError, parse_feature_collection
from rgis_mcp.access.ogc import FeatureSchema, OgcError
from rgis_mcp.access.services import (
    Area,
    LoadedRecord,
    OgcServiceError,
    check_uuid,
    choose_layer,
    dataset_identity,
    downloads_of,
    feature_schema,
    feature_stream,
    fmt_bbox,
    load_record,
    resolve_area,
    upstream_cause,
    wfs_capabilities,
    wfs_hits,
)
from rgis_mcp.catalog.records import Bbox, overlaps
from rgis_mcp.context import ToolContext
from rgis_mcp.errors import RgisApiError, ToolError, map_api_error
from rgis_mcp.gstore.endpoints import STREAM_MAX_LIMIT, WFS
from rgis_mcp.models.common import RgisInput, RgisOutput, Source, ToolResultBase
from rgis_mcp.registry import json_size, register_tool
from rgis_mcp.textutil import fold

FEATURES_MAX_BYTES = 8_000_000
#: With no area, preview this box (degrees) around the centre of the layer's extent.
DEFAULT_SPAN_DEG = 0.05
#: Longest automatic PROPERTYNAME (all attribute fields) sent for include_geometry=false.
AUTO_PROPERTYNAME_MAX_CHARS = 4000
#: Field names safe to echo back to MapServer in PROPERTYNAME (an unknown one is a 520, E25).
_PLAIN_NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_.\-]*$")
#: With ``upstream.wfs_propertyname`` off (the default, E30) the fields PROPERTYNAME would
#: select are picked locally from full features.
PROPERTYNAME_OFF_NOTE = (
    "Upstream PROPERTYNAME disabled; attributes selected locally (full features fetched)."
)
#: With it on, a 520 on a GetFeature with PROPERTYNAME is retried once without it.
PROPERTYNAME_RETRY_NOTE = (
    "The WFS refused PROPERTYNAME (HTTP 520); fetched full features without it and selected "
    "the attributes locally."
)
#: Deepest ``dataset.geojson`` offset a cursor may reach (the route allows more).
STREAM_OFFSET_CAP = 1000
#: Largest cursor accepted (an issued one is about 100 characters).
CURSOR_MAX_CHARS = 256
#: Boxes narrower than this (degrees) are not split into ``nextBoxes``.
MIN_SPLIT_DEG = 1e-4
_CURSOR_RE = re.compile(r"^[A-Za-z0-9_-]+$")
_BAD_CURSOR = "The cursor is not one this server issued; start again without it."
CountStatus = Literal["ok", "skipped", "failed", "notRequested"]
ATTRIBUTION = (
    "Features: New Mexico Resource Geographic Information System (RGIS), Earth Data Analysis "
    "Center (EDAC), University of New Mexico. Licence unverified; see rgis_get_dataset."
)


class PreviewFeaturesIn(RgisInput):
    uuid: str = Field(max_length=64, description="Vector dataset uuid.")
    bbox: list[float] | None = Field(
        None,
        min_length=4,
        max_length=4,
        description="[west, south, east, north]; WGS84 unless bbox_crs; at most 1 degree wide.",
    )
    bbox_crs: int | None = Field(
        None,
        description="EPSG code of bbox: 4326 (default), UTM (26912-26914, 32612-32614) or NM "
        "State Plane (32112-32114 m, 2257-2259 US ft). NAD27 is refused.",
    )
    place: str | None = Field(None, max_length=120, description="A place name instead of bbox.")
    limit: int = Field(10, ge=1, le=500, description="Features to return (at most 50 by default).")
    properties: list[str] | None = Field(
        None, max_length=30, description="Only these attribute fields (names from the layer)."
    )
    include_geometry: bool = Field(True, description="False: attributes only (a smaller result).")
    coord_precision: int = Field(6, ge=1, le=8, description="Decimal places of coordinates.")
    where: dict[str, str] | None = Field(
        None,
        max_length=5,
        description="field -> value equality (case-insensitive), applied to the fetched page "
        "only (WFS filters are broken upstream); results are partial.",
    )
    layer: str | None = Field(None, max_length=120, description="A WFS typename, if several.")
    with_count: bool = Field(
        False,
        description="Also count the features in the area (one more WFS request; slow on "
        "very large layers). Ignores where.",
    )
    cursor: str | None = Field(
        None,
        max_length=CURSOR_MAX_CHARS,
        description="nextCursor of a stream-fallback result: continues that dataset.geojson "
        "stream (not area-filtered).",
    )

    @field_validator("bbox")
    @classmethod
    def _bbox(cls, value: list[float] | None) -> list[float] | None:
        if value is not None and not (value[0] < value[2] and value[1] < value[3]):
            raise ValueError(
                "bbox must be [west, south, east, north] with west < east, south < north"
            )
        return value

    @field_validator("properties")
    @classmethod
    def _props(cls, value: list[str] | None) -> list[str] | None:
        if value is None:
            return None
        cleaned = list(dict.fromkeys(v.strip() for v in value if v.strip()))
        if any(len(v) > 80 for v in cleaned):
            raise ValueError("property names are at most 80 characters")
        return cleaned or None

    @model_validator(mode="after")
    def _one_area(self) -> PreviewFeaturesIn:
        if self.place and self.bbox:
            raise ValueError("pass place or bbox, not both")
        if self.bbox_crs is not None and self.bbox is None:
            raise ValueError("bbox_crs applies to bbox only")
        return self


class Feature(RgisOutput):
    type: Literal["Feature"] = "Feature"
    id: str | None = None
    geometry: dict[str, Any] | None = None
    properties: dict[str, str | None] = Field(default_factory=dict)
    bbox: list[float] | None = Field(
        None, description="Set when the geometry was too large to include."
    )


class FieldDef(RgisOutput):
    name: str
    type: str


class PreviewFeaturesOut(ToolResultBase):
    type: Literal["FeatureCollection"] = "FeatureCollection"
    features: list[Feature]
    uuid: str
    typename: str | None = Field(
        None, description="The WFS typename; absent when the WFS failed before naming it."
    )
    bbox: list[float] | None = Field(
        None,
        description="Area queried [west, south, east, north], WGS84; in stream mode the area "
        "asked for (not applied), absent when none is known.",
    )
    via: Literal["wfs", "stream"] = Field(
        "wfs",
        description="wfs: the layer's WFS. stream: its dataset.geojson stream, used because "
        "the WFS failed; see areaApplied.",
    )
    area_applied: bool = Field(
        True,
        description="False in stream mode: the features are NOT filtered to the area.",
    )
    returned: int
    truncated: bool = Field(
        description="True when more features may exist than were returned: the page was full "
        "(limit reached) or features were left out to fit the size cap."
    )
    partial: bool = Field(False, description="True when where was applied to one page only.")
    resolved_place: str | None = None
    geometry_type: str | None = None
    fields: list[FieldDef] | None = Field(
        None,
        description="The layer's fields (when properties, where or include_geometry=false "
        "needed them).",
    )
    count: int | None = Field(
        None,
        description="with_count: features in the area (WFS 1.1.0 hits), before where.",
    )
    count_status: CountStatus = Field(
        "notRequested",
        description="ok, skipped (call budget spent, or no WFS), failed (see notes) or "
        "notRequested.",
    )
    next_boxes: list[list[float]] | None = Field(
        None,
        description="When the page is full: the 4 quadrants of bbox (WGS84, rounded outward) "
        "to query one at a time, since WFS paging is unavailable upstream.",
    )
    next_cursor: str | None = Field(
        None,
        description="Stream mode only: pass as cursor for the next features of the stream.",
    )
    warnings: list[str] = Field(default_factory=list)
    attribution: str = ATTRIBUTION

    budget_list = "features"
    budget_next_step = "use a smaller limit, include_geometry=false, or a smaller bbox."


def _check_names(names: list[str], schema: FeatureSchema, field: str) -> list[str]:
    """Map requested names to the layer's own spelling; ``invalid_argument`` on unknowns."""
    known = {fold(f.name): f.name for f in schema.fields}
    out: list[str] = []
    for name in names:
        real = known.get(fold(name))
        if real is None:
            raise ToolError(
                "invalid_argument",
                f"The layer has no field {name!r}.",
                details={
                    "field": field,
                    "didYouMean": difflib.get_close_matches(name, list(known.values()), n=3),
                    "available": [f.name for f in schema.fields][:40],
                },
            )
        out.append(real)
    return out


def _default_box(extent: Bbox | None) -> Bbox | None:
    """A ``DEFAULT_SPAN_DEG`` box centred on ``extent``.

    It is not clamped to the extent: MapServer prints the capabilities extent with ``%g``
    (6 significant digits), often rounded inward by up to ~0.0005 degrees, so clamping would
    cut off the edges of a layer narrower than the box. A box larger than the layer is
    harmless, and a zero-width extent still gets a valid box.
    """
    if extent is None:
        return None
    cx, cy = (extent[0] + extent[2]) / 2, (extent[1] + extent[3]) / 2
    half = DEFAULT_SPAN_DEG / 2
    return (cx - half, cy - half, cx + half, cy + half)


def _auto_propertyname(schema: FeatureSchema) -> str | None:
    """Every attribute field, for an attributes-only request; None when unsafe or too long."""
    names = [f.name for f in schema.fields if f.name != schema.geometry_field]
    if not names or not all(_PLAIN_NAME.match(n) for n in names):
        return None
    joined = ",".join(names)
    return joined if len(joined) <= AUTO_PROPERTYNAME_MAX_CHARS else None


def _select_locally(rows: list[dict[str, Any]], names: list[str]) -> None:
    """Keep only ``names`` (case-insensitive) in each row: PROPERTYNAME applied locally."""
    wanted = {fold(n): n for n in names}
    for r in rows:
        picked: dict[str, Any] = {}
        for key, value in (r.get("properties") or {}).items():
            real = wanted.get(fold(key))
            if real is not None and real not in picked:
                picked[real] = value
        r["properties"] = picked


async def _get_features(ctx: ToolContext, uuid: str, params: dict[str, str | int | None]) -> str:
    return await ctx.gstore.get_text(
        WFS, stats=ctx.stats, parts={"uuid": uuid}, params=params, max_bytes=FEATURES_MAX_BYTES
    )


def _propertyname_refused(
    ctx: ToolContext, exc: RgisApiError, params: dict[str, str | int | None]
) -> bool:
    """A 520 on a GetFeature that carried PROPERTYNAME, with a request left to retry."""
    return (
        "PROPERTYNAME" in params
        and exc.kind == "http"
        and exc.status == 520
        and _remaining(ctx) >= 1
    )


def _feature_size(feature: Feature) -> int:
    """Bytes ``feature`` takes in the result, plus its separating comma."""
    return json_size(feature.model_dump(by_alias=True, exclude_none=True, mode="json")) + 1


def _positions(node: Any) -> Iterator[tuple[float, float]]:
    if isinstance(node, list):
        if len(node) >= 2 and all(
            isinstance(v, int | float) and not isinstance(v, bool) for v in node
        ):
            yield float(node[0]), float(node[1])
        else:
            for child in node:
                yield from _positions(child)


def _geometry_bbox(geometry: dict[str, Any], precision: int) -> list[float] | None:
    """[west, south, east, north] of a GeoJSON geometry (collections included)."""
    stack: list[Any] = [geometry]
    xs: list[float] = []
    ys: list[float] = []
    while stack:
        geom = stack.pop()
        if not isinstance(geom, dict):
            continue
        for x, y in _positions(geom.get("coordinates")):
            xs.append(x)
            ys.append(y)
        geometries = geom.get("geometries")
        if isinstance(geometries, list):
            stack.extend(geometries)
    if not xs:
        return None
    return [round(v, precision) for v in (min(xs), min(ys), max(xs), max(ys))]


def _fit(features: list[Feature], cap: int, precision: int) -> tuple[list[Feature], int, bool]:
    """Fit the features into ``cap`` bytes: drop from the end; the last one keeps a bbox.

    When a single feature is still over ``cap``, its geometry is replaced by its bbox (as
    gml.py does past ``max_vertices``); if it is still over, it is dropped too. Returns the
    kept features, how many were dropped, and whether the kept feature lost its geometry.
    """
    features = list(features)
    sizes = [_feature_size(f) for f in features]
    total = sum(sizes)
    dropped = 0
    degraded = False
    # A feature bigger than the whole cap would push out every smaller one: give it a bbox
    # first, so the others are only dropped if they still do not fit.
    if total > cap and len(features) > 1:
        for i, feature in enumerate(features):
            if sizes[i] > cap and feature.geometry is not None:
                box = _geometry_bbox(feature.geometry, precision) or feature.bbox
                features[i] = feature.model_copy(update={"geometry": None, "bbox": box})
                total -= sizes[i]
                sizes[i] = _feature_size(features[i])
                total += sizes[i]
                degraded = True
    while features and total > cap:
        only = features[0]
        if len(features) == 1 and only.geometry is not None:
            box = _geometry_bbox(only.geometry, precision) or only.bbox
            features[0] = only.model_copy(update={"geometry": None, "bbox": box})
            degraded = True
            total = sizes[0] = _feature_size(features[0])
            continue
        total -= sizes.pop()
        features.pop()
        dropped += 1
    return features, dropped, degraded and bool(features)


def _remaining(ctx: ToolContext) -> int:
    """Upstream requests this call may still make."""
    cap = ctx.stats.max_requests
    return 1_000 if cap is None else max(cap - ctx.stats.requests, 0)


def _check_span(box: Bbox, max_degrees: float) -> None:
    span = max(box[2] - box[0], box[3] - box[1])
    if span > max_degrees:
        raise ToolError(
            "invalid_argument",
            f"The area spans {span:.2f} degrees; previews take at most {max_degrees:g}.",
            details={"field": "bbox", "spanDegrees": round(span, 3)},
            hint="Use a smaller bbox, a quad code or a town; rgis_render_map shows whole layers.",
        )


def _floor6(value: float) -> float:
    return round(math.floor(round(value * 1e6, 3)) / 1e6, 6)


def _ceil6(value: float) -> float:
    return round(math.ceil(round(value * 1e6, 3)) / 1e6, 6)


def next_boxes(box: Bbox) -> list[list[float]] | None:
    """The four quadrants of ``box`` (NW, NE, SW, SE), rounded outward to 6 decimals.

    Offered instead of paging when a page is full: MapServer 6.0.3's STARTINDEX neither
    offsets 0-based nor 1-based consistently (D6), so a smaller box is the reliable way
    to see more. ``None`` for a box too small to split.
    """
    w, s, e, n = box
    if min(e - w, n - s) < MIN_SPLIT_DEG:
        return None
    mx, my = (w + e) / 2, (s + n) / 2
    quads = ((w, my, mx, n), (mx, my, e, n), (w, s, mx, my), (mx, s, e, my))
    return [[_floor6(a), _floor6(b), _ceil6(c), _ceil6(d)] for a, b, c, d in quads]


def encode_cursor(uuid: str, offset: int) -> str:
    """An opaque, unsigned cursor for the next ``dataset.geojson`` page (0-based offset)."""
    raw = json.dumps({"v": 1, "k": "pf", "u": uuid, "m": "st", "o": offset}, separators=(",", ":"))
    return base64.urlsafe_b64encode(raw.encode("ascii")).decode("ascii").rstrip("=")


def decode_cursor(cursor: str, uuid: str) -> int:
    """The stream offset in ``cursor``; ``invalid_argument`` unless it is one we issued.

    The cursor is unsigned, so every field is re-validated as fresh input: the uuid must
    be the call's own, and the offset at most :data:`STREAM_OFFSET_CAP`.
    """
    bad = ToolError("invalid_argument", _BAD_CURSOR, details={"field": "cursor"})
    text = cursor.strip()
    if not text or len(text) > CURSOR_MAX_CHARS or not _CURSOR_RE.fullmatch(text):
        raise bad
    try:
        data = json.loads(base64.urlsafe_b64decode(text + "=" * (-len(text) % 4)))
    except (binascii.Error, ValueError, UnicodeDecodeError, RecursionError):
        raise bad from None
    if (
        not isinstance(data, dict)
        or set(data) != {"v", "k", "u", "m", "o"}
        or type(data["v"]) is not int
        or data["v"] != 1
        or data["k"] != "pf"
        or data["m"] != "st"
        or not isinstance(data["u"], str)
    ):
        raise bad
    if data["u"] != uuid:
        raise ToolError(
            "invalid_argument",
            "The cursor belongs to another dataset; pass its own uuid or start again without it.",
            details={"field": "cursor"},
        )
    offset = data["o"]
    if type(offset) is not int or not 1 <= offset <= STREAM_OFFSET_CAP:
        raise bad
    return offset


@dataclass
class _Plan:
    """The call as resolved so far: shared by the WFS and the stream paths."""

    uuid: str
    area: Area | None
    box: Bbox | None
    notes: list[str]
    typename: str | None = None
    schema: FeatureSchema | None = None
    properties: list[str] | None = None
    where: dict[str, str] = field(default_factory=dict)
    loaded: list[LoadedRecord] = field(default_factory=list)


def _row_bbox(row: dict[str, Any]) -> list[float] | None:
    geometry = row.get("geometry")
    if isinstance(geometry, dict):
        return _geometry_bbox(geometry, 6)
    box = row.get("bbox")
    return box if isinstance(box, list) and len(box) == 4 else None


def _assemble(
    ctx: ToolContext,
    args: PreviewFeaturesIn,
    plan: _Plan,
    *,
    rows: list[dict[str, Any]],
    warnings: list[str],
    truncated: bool,
    partial: bool,
    via: Literal["wfs", "stream"],
    count: int | None = None,
    count_status: CountStatus = "notRequested",
    stream_offset: int = 0,
    raw_indices: list[int] | None = None,
    raw_seen: int = 0,
    cut: bool = False,
) -> PreviewFeaturesOut:
    """The result, fitted under the byte caps; issues nextBoxes (WFS) or nextCursor (stream)."""
    limits = ctx.config.limits
    uuid = plan.uuid
    features = [
        Feature(
            id=r.get("id"),
            geometry=r.get("geometry"),
            properties=r.get("properties") or {},
            bbox=r.get("bbox"),
        )
        for r in rows
    ]
    schema = plan.schema
    fields = [FieldDef(name=f.name, type=f.type) for f in schema.fields] if schema else None
    max_bytes = limits.max_result_bytes
    feature_cap = min(limits.max_feature_bytes, int(max_bytes * 0.9))

    def build(kept: list[Feature], dropped: int, degraded: bool) -> PreviewFeaturesOut:
        more = truncated or dropped > 0
        out_notes = list(plan.notes)
        if dropped:
            out_notes.append(
                f"{dropped} feature(s) left out to stay under the size cap ({feature_cap} bytes "
                f"of features, {max_bytes} per result); use include_geometry=false, "
                "properties, or a smaller limit."
            )
        out_warnings = list(warnings)
        if degraded:
            out_warnings.append(
                "1 feature geometry was too large for the size cap and was replaced by its "
                "bbox; narrow the area or use rgis_render_map."
            )
        steps: list[str] = []
        boxes: list[list[float]] | None = None
        cursor: str | None = None
        if via == "wfs" and more:
            boxes = next_boxes(plan.box) if plan.box is not None else None
            if boxes:
                steps.append(
                    "More features may exist; WFS paging is unavailable upstream, so query "
                    f"the quadrants in nextBoxes one at a time: rgis_preview_features(uuid="
                    f"'{uuid}', bbox={boxes[0]}), and so on; or raise limit (at most "
                    f"{limits.max_features})"
                )
            else:
                steps.append(
                    "More features may exist: narrow the bbox or raise limit (at most "
                    f"{limits.max_features})"
                )
        elif via == "stream" and more and raw_indices is not None:
            # Resume after the last kept row when rows were cut; else after the whole page.
            trimmed = (dropped or cut) and kept
            consumed = raw_indices[len(kept) - 1] + 1 if trimmed else raw_seen
            following = stream_offset + consumed
            if consumed and following <= STREAM_OFFSET_CAP:
                cursor = encode_cursor(uuid, following)
                steps.append(
                    f"More stream features: rgis_preview_features(uuid='{uuid}', "
                    f"cursor='{cursor}') (also not area-filtered)"
                )
            elif consumed:
                out_notes.append(
                    f"Stream pages past {STREAM_OFFSET_CAP} features are not served; "
                    "rgis_get_dataset lists the full downloads."
                )
        steps.append(
            f"rgis_get_dataset(uuid='{uuid}') for downloads of the full layer and the citation"
        )
        return PreviewFeaturesOut(
            features=kept,
            uuid=uuid,
            typename=plan.typename,
            bbox=[round(v, 6) for v in plan.box] if plan.box is not None else None,
            via=via,
            area_applied=via == "wfs",
            returned=len(kept),
            truncated=more,
            partial=partial,
            resolved_place=plan.area.label if plan.area else None,
            geometry_type=schema.geometry_type if schema else None,
            fields=fields,
            count=count,
            count_status=count_status,
            next_boxes=boxes,
            next_cursor=cursor,
            warnings=out_warnings,
            notes=out_notes,
            next_steps=steps,
            source=Source(
                endpoints=list(ctx.stats.endpoints),
                backend=ctx.stats.backend or "ogc",
                cached=ctx.stats.requests == 0,
            ),
        )

    # Measure the assembled result (fields, notes, warnings included) and re-fit until it is
    # under max_result_bytes, so the registry never has to trim features behind `returned`.
    budget = feature_cap
    dropped = 0
    degraded = False
    while True:
        features, gone, lost = _fit(features, budget, args.coord_precision)
        dropped += gone
        degraded = (degraded or lost) and bool(features)
        out = build(features, dropped, degraded)
        size = json_size(out.model_dump(by_alias=True, exclude_none=True, mode="json"))
        if size <= max_bytes or not features:
            return out
        used = sum(_feature_size(f) for f in features)
        budget = min(budget, used) - (size - max_bytes)


# ---------------------------------------------------------------- count (with_count)


async def _count(
    ctx: ToolContext, uuid: str, typename: str, box: Bbox, seen: int
) -> tuple[int | None, CountStatus, str | None]:
    """WFS 1.1.0 hits in ``box``; a failure or a spent budget is a note, never an error."""
    if _remaining(ctx) < 1:
        return (
            None,
            "skipped",
            "with_count was skipped: this call has no upstream request left "
            f"(at most {ctx.stats.max_requests} per call).",
        )
    try:
        number = await wfs_hits(ctx, uuid, typename, box)
    except RgisApiError as exc:
        reason = upstream_cause(exc) or (
            "a network error or timeout"
            if exc.kind == "transport"
            else f"HTTP {exc.status}"
            if exc.kind == "http"
            else "an unreadable answer"
        )
        return None, "failed", f"The count failed ({reason}); the features are unaffected."
    except OgcError as exc:
        return None, "failed", f"The count failed ({exc.message}); the features are unaffected."
    except ToolError as exc:
        if exc.code == "call_budget_exceeded":
            return None, "skipped", "with_count was skipped: this call reached its request budget."
        return None, "failed", f"The count failed ({exc.code}); the features are unaffected."
    if number < seen:
        return (
            None,
            "failed",
            "The count was smaller than the features returned, so it was dropped.",
        )
    return number, "ok", None


# ---------------------------------------------------------------- stream fallback (E18)


def _known_vector(taxonomy: str | None, loaded: list[LoadedRecord]) -> bool:
    """Vector per the D13 index, or per a record already loaded in this call."""
    return taxonomy == "vector" or any(r.record.taxonomy == "vector" for r in loaded)


def _failure_label(exc: Exception) -> str | int:
    if isinstance(exc, RgisApiError):
        if exc.kind == "http":
            return exc.status
        return {
            "transport": "network error or timeout",
            "ows": "OGC exception",
            "drift": "not a feature collection",
        }.get(exc.kind, "unreadable answer")
    if isinstance(exc, ToolError):
        return exc.code
    return "not a feature collection"


_FORMAT_TOKEN = re.compile(r"^[a-z0-9]{1,12}$")


def _no_fallback(ctx: ToolContext, plan: _Plan, err: ToolError, status: str | int) -> None:
    """Annotate the WFS error once the stream failed too: status, formats, download links.

    Costs no request: links come from a record already loaded in this call, formats from
    the local index; no download is fetched or HEADed (D4).
    """
    uuid = plan.uuid
    err.details["fallback"] = {"route": "dataset.geojson", "status": status}
    hit = next((r.hit for r in plan.loaded if r.hit), None)
    if hit:
        links, _notes = downloads_of(ctx, hit, uuid)
        if links:
            err.details["downloads"] = [d.url for d in links[:5]]
    record = ctx.index.current().by_uuid.get(uuid)
    if record is not None:
        formats = [f for f in record.formats if _FORMAT_TOKEN.fullmatch(f)]
        if formats:
            err.details["formats"] = formats[:10]
    err.hint = f"rgis_get_dataset(uuid='{uuid}') lists the download links, sizes and citation."


async def _fallback(
    ctx: ToolContext,
    args: PreviewFeaturesIn,
    plan: _Plan,
    err: ToolError,
    cause: str | None,
    taxonomy: str | None,
) -> PreviewFeaturesOut:
    """The stream instead of a failed WFS, or ``err`` raised (annotated if it was tried).

    Only for a dataset-local failure (``cause``) of a known vector dataset, never for a
    ``not_found``, an unknown uuid, a network error, a 429 or a spent call budget.
    """
    if (
        cause is None
        or err.code == "not_found"
        or not ctx.config.limits.features_stream_fallback
        or not _known_vector(taxonomy, plan.loaded)
    ):
        raise err
    if _remaining(ctx) < 1:
        _no_fallback(ctx, plan, err, "skipped: no upstream request left in this call")
        raise err
    try:
        return await _stream_page(ctx, args, plan, offset=0, cause=cause)
    except (RgisApiError, ToolError, GmlError) as exc:
        _no_fallback(ctx, plan, err, _failure_label(exc))
        raise err from None


async def _stream_page(
    ctx: ToolContext, args: PreviewFeaturesIn, plan: _Plan, *, offset: int, cause: str | None
) -> PreviewFeaturesOut:
    """Features ``offset`` onwards of ``dataset.geojson``, with a look-ahead row; NOT area-filtered."""
    limits = ctx.config.limits
    where_src = plan.where or {k: str(v) for k, v in (args.where or {}).items()}
    want = limits.max_features if where_src else args.limit
    fetch = min(want, STREAM_MAX_LIMIT - 1)
    payload = await feature_stream(
        ctx,
        plan.uuid,
        limit=fetch + 1,
        offset=offset,
        max_bytes=limits.features_stream_max_bytes,
    )
    parsed = parse_feature_page(
        payload,
        max_features=fetch + 1,
        include_geometry=args.include_geometry,
        coord_precision=args.coord_precision,
    )
    raw = parsed.features[:fetch]
    stream_more = parsed.feature_count > fetch
    notes = plan.notes
    if args.limit > fetch:
        notes.append(f"The stream gives at most {fetch} features per call.")
    lookup = {fold(k): k for r in raw for k in (r.get("properties") or {})}
    indexed = list(enumerate(raw))
    partial = False
    if where_src:
        partial = True
        wanted: dict[str, str] = {}
        missing = []
        for name, value in where_src.items():
            real = lookup.get(fold(name))
            if real is None:
                missing.append(name)
            else:
                wanted[real] = fold(value)
        if missing:
            indexed = []
            notes.append(
                f"where names {', '.join(sorted(missing))} are not fields of the stream page; "
                "nothing matched."
            )
        else:
            indexed = [
                (i, r)
                for i, r in indexed
                if all(
                    fold(str((r.get("properties") or {}).get(k) or "")) == v
                    for k, v in wanted.items()
                )
            ]
        notes.append(
            f"where was applied to {len(raw)} stream features only; more matches may exist."
        )
    names = plan.properties or args.properties
    if names:
        keep = {lookup[fold(w)] for w in where_src if fold(w) in lookup}
        unknown = []
        for name in names:
            real = lookup.get(fold(name))
            if real is None:
                unknown.append(name)
            else:
                keep.add(real)
        if unknown and raw:
            notes.append(f"Not fields of the stream page: {', '.join(unknown)}.")
        for _i, r in indexed:
            r["properties"] = {k: v for k, v in (r.get("properties") or {}).items() if k in keep}
    cut = len(indexed) > args.limit
    indexed = indexed[: args.limit]
    lead = "Continuing from the cursor: "
    if cause is not None:
        lead = f"The WFS for this dataset failed ({cause}), so "
    if raw:
        span = f"features {offset + 1}-{offset + len(raw)}"
        message = (
            f"{lead}these are {span} of its dataset.geojson stream, which has no area "
            "filter: they are NOT limited to the area."
        )
    else:
        message = f"{lead}the dataset.geojson stream returned no features at this offset."
    if plan.box is not None and args.include_geometry and indexed:
        inside = 0
        for _i, r in indexed:
            box = _row_bbox(r)
            if box is not None and overlaps((box[0], box[1], box[2], box[3]), plan.box):
                inside += 1
        message += f" {inside} of the {len(indexed)} features read fall inside the area."
    notes.insert(len(plan.area.notes) if plan.area else 0, message)
    status: CountStatus = "notRequested"
    if args.with_count:
        status = "skipped"
        notes.append("with_count was skipped: counting needs the WFS.")
    return _assemble(
        ctx,
        args,
        plan,
        rows=[r for _i, r in indexed],
        warnings=parsed.warnings,
        truncated=stream_more or cut,
        partial=partial,
        via="stream",
        count_status=status,
        stream_offset=offset,
        raw_indices=[i for i, _r in indexed],
        raw_seen=len(raw),
        cut=cut,
    )


# ---------------------------------------------------------------- the tool


@register_tool(
    "rgis_preview_features",
    title="Preview RGIS vector features",
    description=(
        "Up to 50 features of an RGIS vector layer in a small area (at most 1 degree), from "
        "its WFS, as GeoJSON. Give bbox (WGS84, or UTM / NM State Plane with bbox_crs) or "
        "place; default is a 0.05-degree box at the layer centre. properties picks fields; "
        "include_geometry=false gives attributes only; where filters the fetched page "
        "(partial); with_count adds the total in the area. A full page lists nextBoxes "
        "(quadrants) to query, as WFS paging is unavailable. If the WFS fails, returns "
        "unfiltered stream features (areaApplied=false). Next: rgis_get_dataset for downloads."
    ),
    input_model=PreviewFeaturesIn,
    output_model=PreviewFeaturesOut,
    surface="features",
    endpoints=[
        "GET gstore.edacnm.org/apps/rgis/datasets/{uuid}/services/ogc/wfs",
        "GET gstore.edacnm.org/apps/rgis/search/{nm_gnis,nm_quads}.json",
        # choose_layer -> load_record, when the WFS lists several feature types and the
        # dataset is not in the local index.
        "GET gstore.edacnm.org/apps/rgis/datasets/{uuid}/services.json",
        "GET gstore.edacnm.org/apps/rgis/search/datasets.json",
        # The fallback when a known vector dataset's WFS fails (E18): limit <= 51 only.
        "GET gstore.edacnm.org/apps/rgis/datasets/{uuid}/dataset.geojson",
    ],
)
async def rgis_preview_features(args: PreviewFeaturesIn, ctx: ToolContext) -> PreviewFeaturesOut:
    uuid = check_uuid(args.uuid)
    limits = ctx.config.limits
    if args.limit > limits.max_features:
        raise ToolError(
            "invalid_argument",
            f"limit is at most {limits.max_features}.",
            details={"field": "limit", "max": limits.max_features},
        )
    offset = decode_cursor(args.cursor, uuid) if args.cursor else None
    if offset is not None and not limits.features_stream_fallback:
        raise ToolError(
            "invalid_argument",
            "The dataset.geojson fallback is turned off on this server "
            "(limits.features_stream_fallback); start again without cursor.",
            details={"field": "cursor"},
        )
    _name, taxonomy = await dataset_identity(ctx, uuid)
    if taxonomy in ("file", "geoimage"):
        kind = "a file collection" if taxonomy == "file" else "imagery"
        raise ToolError(
            "invalid_argument",
            f"This dataset is {kind}; only vector layers have features.",
            details={"uuid": uuid},
            hint="rgis_render_map draws imagery; rgis_get_dataset lists downloads.",
        )
    area = await resolve_area(ctx, bbox=args.bbox, place=args.place, crs=args.bbox_crs)
    if area is not None:
        _check_span(area.bbox, limits.max_bbox_degrees)
    plan = _Plan(uuid, area, area.bbox if area else None, list(area.notes) if area else [])
    if offset is not None:
        if taxonomy is None:
            record = await load_record(ctx, uuid)
            plan.loaded.append(record)
        if not _known_vector(taxonomy, plan.loaded):
            raise ToolError(
                "invalid_argument",
                "A cursor continues a vector dataset's stream; this dataset is not one.",
                details={"field": "cursor"},
            )
        return await _stream_page(ctx, args, plan, offset=offset, cause=None)
    try:
        caps = await wfs_capabilities(ctx, uuid)
    except OgcServiceError as exc:
        return await _fallback(ctx, args, plan, exc, exc.cause, taxonomy)
    names = [ft.name for ft in caps.feature_types]
    if not names:
        if taxonomy == "vector":
            # A known vector layer whose WFS lists nothing is a broken WFS, not imagery.
            broken = ToolError(
                "upstream_error",
                "This vector dataset's WFS lists no feature types.",
                details={"uuid": uuid},
            )
            return await _fallback(ctx, args, plan, broken, "no feature types listed", taxonomy)
        # Imagery is not in the local index, so the check above cannot see it; a WFS with
        # no feature types is the same answer.
        raise ToolError(
            "invalid_argument",
            "This dataset's WFS lists no feature types; only vector layers have features.",
            details={"uuid": uuid},
            hint="rgis_render_map draws imagery; rgis_get_dataset lists downloads.",
        )
    typename = await choose_layer(ctx, uuid, names, args.layer, "WFS", loaded=plan.loaded)
    plan.typename = typename
    extent = next((ft.bbox for ft in caps.feature_types if ft.name == typename), None)
    notes = plan.notes
    if area is not None:
        box = area.bbox
    else:
        default = _default_box(extent)
        if default is None:
            raise ToolError(
                "invalid_argument",
                "The layer reports no extent; pass bbox or place.",
                details={"field": "bbox"},
            )
        box = default
        _check_span(box, limits.max_bbox_degrees)
        notes.append(
            f"No area given: previewing a {DEFAULT_SPAN_DEG}-degree box at the centre of the "
            "layer's extent."
        )
    plan.box = box
    if extent is not None and not overlaps(extent, box):
        notes.append("The area does not overlap the layer's extent.")
    schema: FeatureSchema | None = None
    properties: list[str] | None = None
    where: dict[str, str] = {}
    attributes_only = not args.include_geometry and not args.properties
    if args.properties or args.where:
        schema = await feature_schema(ctx, uuid, typename)
    elif attributes_only:
        # Only an optimisation (no geometry download, or with PROPERTYNAME off the same
        # fields picked locally): a schema failure falls back to the plain GetFeature.
        try:
            schema = await feature_schema(ctx, uuid, typename)
        except ToolError as exc:
            if exc.code == "call_budget_exceeded":
                raise
            notes.append("The layer's schema could not be read; geometries were downloaded.")
    if schema is not None:
        if args.properties:
            properties = _check_names(args.properties, schema, "properties")
        if args.where:
            real = _check_names(list(args.where), schema, "where")
            where = {r: str(v) for r, v in zip(real, args.where.values(), strict=True)}
            if properties is not None:
                properties += [w for w in where if w not in properties]
    plan.schema, plan.properties, plan.where = schema, properties, where
    fetch = limits.max_features if where else args.limit
    params: dict[str, str | int | None] = {
        "SERVICE": "WFS",
        "VERSION": "1.0.0",
        "REQUEST": "GetFeature",
        "TYPENAME": typename,
        "BBOX": fmt_bbox(box),
        "MAXFEATURES": fetch,
    }
    propertyname: str | None = None
    if properties is not None and schema is not None:
        geometry = (
            [schema.geometry_field] if args.include_geometry and schema.geometry_field else []
        )
        propertyname = ",".join(properties + geometry)
    elif attributes_only and schema is not None:
        # E16: a PROPERTYNAME of attributes only makes MapServer leave the geometry out, so
        # an attributes-only preview of large polygons does not download every vertex.
        propertyname = _auto_propertyname(schema)
    # The attribute fields PROPERTYNAME would select: applied locally to full features when
    # it is not sent (upstream.wfs_propertyname off, RESEARCH.md E30) or was refused.
    select: list[str] | None = None
    if propertyname is not None:
        select = [n for n in propertyname.split(",") if not schema or n != schema.geometry_field]
        if ctx.config.upstream.wfs_propertyname:
            params["PROPERTYNAME"] = propertyname
    # The off note is added only once full WFS features were fetched and parsed: a stream
    # fallback does not select attributes this way, so the note would not describe it.
    propertyname_off = select is not None and "PROPERTYNAME" not in params
    try:
        text = await _get_features(ctx, uuid, params)
    except RgisApiError as exc:
        if not _propertyname_refused(ctx, exc, params):
            err = map_api_error(exc, entity="dataset", identifier=uuid)
            return await _fallback(ctx, args, plan, err, upstream_cause(exc), taxonomy)
        # E30: the relocated host answers PROPERTYNAME with a 520. Ask once without it,
        # within the call budget, before any stream fallback.
        del params["PROPERTYNAME"]
        try:
            text = await _get_features(ctx, uuid, params)
        except RgisApiError as retry_exc:
            err = map_api_error(retry_exc, entity="dataset", identifier=uuid)
            return await _fallback(ctx, args, plan, err, upstream_cause(retry_exc), taxonomy)
        notes.append(PROPERTYNAME_RETRY_NOTE)
    try:
        parsed = parse_feature_collection(
            text,
            max_features=fetch,
            include_geometry=args.include_geometry,
            coord_precision=args.coord_precision,
            # Count truncated values only for the kept fields (the rest are dropped below).
            select=select,
        )
    except GmlError as exc:
        unreadable = ToolError(
            "upstream_error",
            f"The WFS answer could not be read: {exc}",
            details={"uuid": uuid, "typename": typename},
        )
        cause = "an OGC exception" if str(exc).startswith("OGC exception") else None
        return await _fallback(ctx, args, plan, unreadable, cause, taxonomy)
    rows = parsed.features
    # MAXFEATURES=fetch, so a full page cannot tell "exactly fetch" from "more": report it
    # as "more may exist" (the recorded fixtures key on MAXFEATURES=limit; not fetch+1).
    page_full = parsed.feature_count >= fetch
    truncated = page_full
    partial = False
    if where:
        partial = True
        wanted = {k: fold(v) for k, v in where.items()}
        rows = [
            r
            for r in rows
            if all(
                fold(str((r.get("properties") or {}).get(k) or "")) == v for k, v in wanted.items()
            )
        ]
        notes.append(
            f"where was applied to the first {fetch} features in the area only; more matches "
            "may exist (WFS filters are broken upstream, DESIGN.md D5)."
        )
    if select is not None and "PROPERTYNAME" not in params:
        _select_locally(rows, select)
        if propertyname_off:
            notes.append(PROPERTYNAME_OFF_NOTE)
    if properties is not None:
        keep = set(properties)
        for r in rows:
            r["properties"] = {k: v for k, v in (r.get("properties") or {}).items() if k in keep}
    if len(rows) > args.limit:
        rows, truncated = rows[: args.limit], True
    if page_full and not where:
        notes.append(f"The page is full ({fetch} features): more features may exist in the area.")
    count: int | None = None
    count_status: CountStatus = "notRequested"
    if args.with_count:
        count, count_status, count_note = await _count(
            ctx, uuid, typename, box, parsed.feature_count
        )
        if count_note:
            notes.append(count_note)
    return _assemble(
        ctx,
        args,
        plan,
        rows=rows,
        warnings=parsed.warnings,
        truncated=truncated,
        partial=partial,
        via="wfs",
        count=count,
        count_status=count_status,
    )


__all__ = [
    "PreviewFeaturesIn",
    "PreviewFeaturesOut",
    "decode_cursor",
    "encode_cursor",
    "next_boxes",
    "rgis_preview_features",
]
