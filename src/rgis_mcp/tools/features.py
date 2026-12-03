"""``rgis_preview_features``: a small GeoJSON preview of a vector layer from its WFS.

DESIGN.md section 4, D5-D7. WFS 1.0.0 GetFeature with BBOX (lon/lat), MAXFEATURES and
PROPERTYNAME only; FILTER and FEATUREID are broken upstream and never sent (D5). ``where``
is applied to the returned page, so it is partial by construction. The typename comes from
GetCapabilities (D7); field names are checked against DescribeFeatureType before use,
because an unknown PROPERTYNAME makes MapServer fail with a 520 (E25).
"""

from __future__ import annotations

import difflib
import re
from collections.abc import Iterator
from typing import Any, Literal

from pydantic import Field, field_validator, model_validator

from rgis_mcp.access.gml import GmlError, parse_feature_collection
from rgis_mcp.access.ogc import FeatureSchema
from rgis_mcp.access.services import (
    check_uuid,
    choose_layer,
    dataset_identity,
    feature_schema,
    fmt_bbox,
    resolve_area,
    wfs_capabilities,
)
from rgis_mcp.catalog.records import Bbox, overlaps
from rgis_mcp.context import ToolContext
from rgis_mcp.errors import RgisApiError, ToolError, map_api_error
from rgis_mcp.gstore.endpoints import WFS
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
    include_geometry: bool = Field(
        True, description="False: attributes only; geometry is not downloaded (smaller)."
    )
    coord_precision: int = Field(6, ge=1, le=8, description="Decimal places of coordinates.")
    where: dict[str, str] | None = Field(
        None,
        max_length=5,
        description="field -> value equality (case-insensitive), applied to the fetched page "
        "only (WFS filters are broken upstream); results are partial.",
    )
    layer: str | None = Field(None, max_length=120, description="A WFS typename, if several.")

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
    typename: str
    bbox: list[float] = Field(description="Area queried [west, south, east, north], WGS84.")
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


@register_tool(
    "rgis_preview_features",
    title="Preview RGIS vector features",
    description=(
        "Up to 50 features of an RGIS vector layer inside a small area (at most 1 degree), "
        "from its WFS, as GeoJSON with attributes. Give bbox (WGS84, or UTM / NM State Plane "
        "with bbox_crs) or place; default is a 0.05-degree box at the layer's centre. "
        "properties picks fields; include_geometry=false returns attributes only; where "
        "filters the fetched page (partial). A preview, not a download. Next: "
        "rgis_get_dataset for the full download links and citation."
    ),
    input_model=PreviewFeaturesIn,
    output_model=PreviewFeaturesOut,
    surface="features",
    endpoints=[
        "GET gstore.unm.edu/apps/rgis/datasets/{uuid}/services/ogc/wfs",
        "GET gstore.unm.edu/apps/rgis/search/{nm_gnis,nm_quads}.json",
        # choose_layer -> load_record, when the WFS lists several feature types and the
        # dataset is not in the local index.
        "GET gstore.unm.edu/apps/rgis/datasets/{uuid}/services.json",
        "GET gstore.unm.edu/apps/rgis/search/datasets.json",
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
    notes = list(area.notes) if area else []
    caps = await wfs_capabilities(ctx, uuid)
    names = [ft.name for ft in caps.feature_types]
    if not names:
        # Imagery is not in the local index, so the check above cannot see it; a WFS with
        # no feature types is the same answer.
        raise ToolError(
            "invalid_argument",
            "This dataset's WFS lists no feature types; only vector layers have features.",
            details={"uuid": uuid},
            hint="rgis_render_map draws imagery; rgis_get_dataset lists downloads.",
        )
    typename = await choose_layer(ctx, uuid, names, args.layer, "WFS")
    extent = next((ft.bbox for ft in caps.feature_types if ft.name == typename), None)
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
        notes.append(
            f"No area given: previewing a {DEFAULT_SPAN_DEG}-degree box at the centre of the "
            "layer's extent."
        )
    span = max(box[2] - box[0], box[3] - box[1])
    if span > limits.max_bbox_degrees:
        raise ToolError(
            "invalid_argument",
            f"The area spans {span:.2f} degrees; previews take at most "
            f"{limits.max_bbox_degrees:g}.",
            details={"field": "bbox", "spanDegrees": round(span, 3)},
            hint="Use a smaller bbox, a quad code or a town; rgis_render_map shows whole layers.",
        )
    if extent is not None and not overlaps(extent, box):
        notes.append("The area does not overlap the layer's extent.")
    schema: FeatureSchema | None = None
    properties: list[str] | None = None
    where: dict[str, str] = {}
    attributes_only = not args.include_geometry and not args.properties
    if args.properties or args.where:
        schema = await feature_schema(ctx, uuid, typename)
    elif attributes_only:
        # Only an optimisation (no geometry download): a schema failure falls back to the
        # plain GetFeature, which would have worked before.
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
    fetch = limits.max_features if where else args.limit
    params: dict[str, str | int | None] = {
        "SERVICE": "WFS",
        "VERSION": "1.0.0",
        "REQUEST": "GetFeature",
        "TYPENAME": typename,
        "BBOX": fmt_bbox(box),
        "MAXFEATURES": fetch,
    }
    if properties is not None and schema is not None:
        geometry = (
            [schema.geometry_field] if args.include_geometry and schema.geometry_field else []
        )
        params["PROPERTYNAME"] = ",".join(properties + geometry)
    elif attributes_only and schema is not None:
        # E16: a PROPERTYNAME of attributes only makes MapServer leave the geometry out, so
        # an attributes-only preview of large polygons does not download every vertex.
        auto = _auto_propertyname(schema)
        if auto is not None:
            params["PROPERTYNAME"] = auto
    try:
        text = await ctx.gstore.get_text(
            WFS, stats=ctx.stats, parts={"uuid": uuid}, params=params, max_bytes=FEATURES_MAX_BYTES
        )
    except RgisApiError as exc:
        raise map_api_error(exc, entity="dataset", identifier=uuid) from None
    try:
        parsed = parse_feature_collection(
            text,
            max_features=fetch,
            include_geometry=args.include_geometry,
            coord_precision=args.coord_precision,
        )
    except GmlError as exc:
        raise ToolError(
            "upstream_error",
            f"The WFS answer could not be read: {exc}",
            details={"uuid": uuid, "typename": typename},
        ) from None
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
    if properties is not None:
        keep = set(properties)
        for r in rows:
            r["properties"] = {k: v for k, v in (r.get("properties") or {}).items() if k in keep}
    if len(rows) > args.limit:
        rows, truncated = rows[: args.limit], True
    features = [
        Feature(
            id=r.get("id"),
            geometry=r.get("geometry"),
            properties=r.get("properties") or {},
            bbox=r.get("bbox"),
        )
        for r in rows
    ]
    if page_full and not where:
        notes.append(f"The page is full ({fetch} features): more features may exist in the area.")
    fields = [FieldDef(name=f.name, type=f.type) for f in schema.fields] if schema else None
    max_bytes = limits.max_result_bytes
    feature_cap = min(limits.max_feature_bytes, int(max_bytes * 0.9))

    def build(kept: list[Feature], dropped: int, degraded: bool) -> PreviewFeaturesOut:
        more = truncated or dropped > 0
        out_notes = list(notes)
        if dropped:
            out_notes.append(
                f"{dropped} feature(s) left out to stay under the size cap ({feature_cap} bytes "
                f"of features, {max_bytes} per result); use include_geometry=false, "
                "properties, or a smaller limit."
            )
        warnings = list(parsed.warnings)
        if degraded:
            warnings.append(
                "1 feature geometry was too large for the size cap and was replaced by its "
                "bbox; narrow the area or use rgis_render_map."
            )
        steps = [
            f"rgis_get_dataset(uuid='{uuid}') for downloads of the full layer and the citation"
        ]
        if more:
            steps.insert(
                0,
                "More features may exist: narrow the bbox or raise limit (at most "
                f"{limits.max_features})",
            )
        return PreviewFeaturesOut(
            features=kept,
            uuid=uuid,
            typename=typename,
            bbox=[round(v, 6) for v in box],
            returned=len(kept),
            truncated=more,
            partial=partial,
            resolved_place=area.label if area else None,
            geometry_type=schema.geometry_type if schema else None,
            fields=fields,
            warnings=warnings,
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


__all__ = ["PreviewFeaturesIn", "PreviewFeaturesOut", "rgis_preview_features"]
