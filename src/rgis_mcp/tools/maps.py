"""``rgis_render_map``: a WMS 1.1.1 GetMap PNG of one dataset, plus an optional identify.

DESIGN.md section 4, D7 and D9. The layer name comes from GetCapabilities (cached 24 h);
the map is always requested in EPSG:4326 (State Plane is refused by the WMS, E14). A
GetMap is never retried (D9). The PNG is returned as MCP ``ImageContent`` beside the JSON.

The image is never stretched: when the area's ground proportions do not fit the image
size (a clamped default height, or an explicit width and height), the shorter side of
the box is widened and the box actually drawn is reported. The PNG is capped at
``limits.max_image_bytes`` (sent as base64, a third larger); a bigger map fails with
``result_too_large`` and a hint to lower width.
"""

from __future__ import annotations

import math
import re
from typing import Any

from defusedxml import ElementTree
from pydantic import Field, field_validator, model_validator

from rgis_mcp.access.ogc import WmsCapabilities
from rgis_mcp.access.services import (
    check_uuid,
    choose_layer,
    dataset_identity,
    fmt_bbox,
    resolve_area,
    wms_capabilities,
)
from rgis_mcp.catalog.records import Bbox, overlaps
from rgis_mcp.context import Attachment, ToolContext
from rgis_mcp.errors import RgisApiError, ToolError, map_api_error
from rgis_mcp.gstore.endpoints import WMS
from rgis_mcp.models.common import RgisInput, RgisOutput, Source, ToolResultBase
from rgis_mcp.places.resolve import pad
from rgis_mcp.registry import register_tool
from rgis_mcp.sanitize import sanitize

PNG_MAGIC = b"\x89PNG\r\n\x1a\n"
#: Largest relative mismatch between image and ground proportions drawn without padding.
ASPECT_TOLERANCE = 0.02
#: Layer extents narrower than this get EXTENT_ROUNDING_DEG of padding on each side.
SMALL_EXTENT_DEG = 0.5
EXTENT_ROUNDING_DEG = 0.001
INFO_MAX_BYTES = 512_000
IDENTIFY_MAX = 5
#: GetFeatureInfo formats, best first (MapServer 6).
INFO_FORMATS = ("application/vnd.ogc.gml", "text/plain")
ATTRIBUTION = (
    "Map: New Mexico Resource Geographic Information System (RGIS), Earth Data Analysis "
    "Center (EDAC), University of New Mexico. Licence unverified; see rgis_get_dataset."
)


class RenderMapIn(RgisInput):
    uuid: str = Field(max_length=64, description="Dataset uuid.")
    bbox: list[float] | None = Field(
        None,
        min_length=4,
        max_length=4,
        description="[west, south, east, north]; WGS84 unless bbox_crs. Default: the layer's "
        "box, or 1 km on each side of point when only point is given.",
    )
    bbox_crs: int | None = Field(
        None,
        description="EPSG code of bbox: 4326 (default), NAD83 UTM 26912-26914, WGS84 UTM "
        "32612-32614, NM State Plane 32112-32114 (m) or 2257-2259 (US ft). NAD27 is refused.",
    )
    place: str | None = Field(None, max_length=120, description="A place name instead of bbox.")
    width: int = Field(
        512,
        ge=64,
        le=2048,
        description="Image width in pixels; at most the server's limits.max_map_pixels "
        "(1024 by default).",
    )
    height: int | None = Field(
        None,
        ge=64,
        le=2048,
        description="Image height (at most limits.max_map_pixels, 1024 by default); default "
        "keeps the area's proportions. The box is widened (and reported) rather than the "
        "image stretched.",
    )
    transparent: bool = Field(False, description="Transparent background (for overlays).")
    point: list[float] | None = Field(
        None,
        min_length=2,
        max_length=2,
        description="[lon, lat] to identify features there (vector layers; 1 more request).",
    )
    layer: str | None = Field(
        None, max_length=120, description="A WMS layer name, when the service has several."
    )

    @field_validator("bbox")
    @classmethod
    def _bbox(cls, value: list[float] | None) -> list[float] | None:
        if value is not None and not (value[0] < value[2] and value[1] < value[3]):
            raise ValueError(
                "bbox must be [west, south, east, north] with west < east, south < north"
            )
        return value

    @field_validator("point")
    @classmethod
    def _point(cls, value: list[float] | None) -> list[float] | None:
        if value is not None and not (-180 <= value[0] <= 180 and -90 <= value[1] <= 90):
            raise ValueError("point must be [lon, lat] in degrees")
        return value

    @model_validator(mode="after")
    def _one_area(self) -> RenderMapIn:
        if self.place and self.bbox:
            raise ValueError("pass place or bbox, not both")
        if self.bbox_crs is not None and self.bbox is None:
            raise ValueError("bbox_crs applies to bbox only")
        return self


class IdentifiedFeature(RgisOutput):
    layer: str | None = None
    properties: dict[str, str | None]


class RenderMapOut(ToolResultBase):
    uuid: str
    layer: str
    bbox: list[float] = Field(
        description="Extent actually drawn [west, south, east, north], EPSG:4326; it may be "
        "wider than the area asked for, so the image keeps true proportions."
    )
    width: int
    height: int
    srs: str = "EPSG:4326"
    mime_type: str = "image/png"
    image_bytes: int
    resolved_place: str | None = None
    identify: list[IdentifiedFeature] | None = Field(
        None, description="Features at point (at most 5); null when no point was given."
    )
    attribution: str = ATTRIBUTION


def pad_degrees(box: Bbox, deg: float) -> Bbox:
    """``box`` grown by ``deg`` on every side, within lon/lat range."""
    return (
        max(box[0] - deg, -180.0),
        max(box[1] - deg, -90.0),
        min(box[2] + deg, 180.0),
        min(box[3] + deg, 90.0),
    )


def _ground_ratio(box: Bbox) -> float:
    """Height over width of ``box`` on the ground (degrees of longitude shrink with cos lat)."""
    coslat = max(math.cos(math.radians((box[1] + box[3]) / 2)), 0.01)
    return (box[3] - box[1]) / max((box[2] - box[0]) * coslat, 1e-9)


def _pad_to_ratio(box: Bbox, target: float) -> Bbox:
    """Widen the shorter side of ``box`` (about its centre) to ground proportions ``target``."""
    coslat = max(math.cos(math.radians((box[1] + box[3]) / 2)), 0.01)
    west, south, east, north = box
    if target > _ground_ratio(box):
        extra = (target * (east - west) * coslat - (north - south)) / 2
        south, north = max(south - extra, -90.0), min(north + extra, 90.0)
    else:
        extra = ((north - south) / (target * coslat) - (east - west)) / 2
        west, east = max(west - extra, -180.0), min(east + extra, 180.0)
    return (round(west, 6), round(south, 6), round(east, 6), round(north, 6))


def _fit_image(box: Bbox, width: int, height: int | None, cap: int) -> tuple[Bbox, int, bool]:
    """The box to draw, the image height and whether the box was widened.

    The default height follows the area's ground proportions within ``[64, cap]``. When
    that height is clamped, or an explicit height does not match, the box is padded on
    its shorter side so the WMS never stretches the image (MapServer draws BBOX into
    WIDTH x HEIGHT as given).
    """
    if box[2] <= box[0] or box[3] <= box[1]:  # a point or line extent
        box = pad(box, 1.0)
    ratio = _ground_ratio(box)
    if height is None:
        height = max(64, min(cap, round(width * ratio)))
    target = height / width
    if abs(target / ratio - 1) <= ASPECT_TOLERANCE:
        return box, height, False
    return _pad_to_ratio(box, target), height, True


_MIME = re.compile(r"^[A-Za-z0-9.+-]{1,40}/[A-Za-z0-9.+-]{1,80}$")


def _safe_mime(value: str | None) -> str | None:
    """An upstream Content-Type fit to echo: a bare ``type/subtype`` token, else ``None``."""
    text = sanitize(value or "").strip()
    return text if _MIME.match(text) else None


def _parse_info_gml(text: str) -> list[IdentifiedFeature]:
    """MapServer ``msGMLOutput``: ``<{layer}_layer><{layer}_feature><FIELD>value</FIELD>``."""
    try:
        root = ElementTree.fromstring(text)
    except Exception:
        return []
    out: list[IdentifiedFeature] = []
    for layer in root:
        lname = _local(layer.tag)
        layer_name = lname[: -len("_layer")] if lname.endswith("_layer") else None
        for feature in layer:
            if not _local(feature.tag).endswith("_feature"):
                continue
            props: dict[str, str | None] = {}
            for child in feature:
                name = _local(child.tag)
                if name in ("boundedBy", "msGeometry") or len(child):
                    continue
                value = sanitize((child.text or "").strip())[:300]
                props[sanitize(name)[:80]] = value or None
            out.append(
                IdentifiedFeature(layer=sanitize(layer_name or "")[:120] or None, properties=props)
            )
            if len(out) >= IDENTIFY_MAX:
                return out
    return out


_PLAIN_FEATURE = re.compile(r"^\s*Feature\s+\S+:\s*$")
_PLAIN_VALUE = re.compile(r"^\s*([A-Za-z0-9_.:-]{1,80})\s*=\s*'(.*)'\s*$")
_PLAIN_LAYER = re.compile(r"^\s*Layer\s+'([^']{1,120})'")


def _parse_info_text(text: str) -> list[IdentifiedFeature]:
    """MapServer ``text/plain``: ``Layer 'x'`` / ``Feature 1:`` / ``  NAME = 'value'``."""
    # Collect plain dicts first: the model copies its input, so mutating a dict after
    # building an IdentifiedFeature would not reach it.
    found: list[tuple[str | None, dict[str, str | None]]] = []
    layer: str | None = None
    for line in text.splitlines():
        if m := _PLAIN_LAYER.match(line):
            layer = sanitize(m.group(1))[:120]
        elif _PLAIN_FEATURE.match(line):
            if len(found) == IDENTIFY_MAX:
                break
            found.append((layer, {}))
        elif found and (m2 := _PLAIN_VALUE.match(line)):
            found[-1][1][sanitize(m2.group(1))[:80]] = sanitize(m2.group(2))[:300] or None
    return [IdentifiedFeature(layer=name, properties=props) for name, props in found]


def _local(tag: Any) -> str:
    text = str(tag)
    return text.rsplit("}", 1)[-1].split(":")[-1]


async def _identify(
    ctx: ToolContext,
    uuid: str,
    caps: WmsCapabilities,
    layer: str,
    box: Bbox,
    width: int,
    height: int,
    point: tuple[float, float],
    notes: list[str],
) -> list[IdentifiedFeature] | None:
    info = next((layer_ for layer_ in caps.layers if layer_.name == layer), None)
    if info is not None and not info.queryable:
        notes.append("This layer cannot be identified (it is not queryable, e.g. imagery).")
        return None
    fmt = next((f for f in INFO_FORMATS if f in caps.info_formats), None)
    if fmt is None:
        notes.append("The WMS offers no feature-info format rgis-mcp reads.")
        return None
    lon, lat = point
    if not (box[0] <= lon <= box[2] and box[1] <= lat <= box[3]):
        notes.append("point lies outside the map extent; nothing identified.")
        return []
    x = min(width - 1, max(0, int((lon - box[0]) / (box[2] - box[0]) * width)))
    y = min(height - 1, max(0, int((box[3] - lat) / (box[3] - box[1]) * height)))
    try:
        text = await ctx.gstore.get_text(
            WMS,
            stats=ctx.stats,
            parts={"uuid": uuid},
            params={
                "SERVICE": "WMS",
                "VERSION": "1.1.1",
                "REQUEST": "GetFeatureInfo",
                "LAYERS": layer,
                "QUERY_LAYERS": layer,
                "STYLES": "",
                "SRS": "EPSG:4326",
                "BBOX": fmt_bbox(box),
                "WIDTH": width,
                "HEIGHT": height,
                "X": x,
                "Y": y,
                "INFO_FORMAT": fmt,
                "FEATURE_COUNT": IDENTIFY_MAX,
            },
            max_bytes=INFO_MAX_BYTES,
        )
    except (RgisApiError, ToolError) as exc:
        code = exc.code if isinstance(exc, ToolError) else map_api_error(exc).code
        notes.append(f"Identify failed ({code}); the map is still returned.")
        return None
    return _parse_info_gml(text) if fmt.endswith("gml") else _parse_info_text(text)


@register_tool(
    "rgis_render_map",
    title="Render an RGIS map",
    description=(
        "A PNG map of one RGIS dataset from its WMS (EPSG:4326), returned as an image plus "
        "the layer, extent and size. Give bbox (WGS84, or UTM / NM State Plane with "
        "bbox_crs) or place; default is the layer's own extent. point=[lon, lat] also "
        "identifies up to 5 vector features there. Maps take 5-10 s upstream; keep width "
        "small (default 512). Next: rgis_preview_features for the features' attributes and "
        "geometry, or rgis_get_dataset for metadata."
    ),
    input_model=RenderMapIn,
    output_model=RenderMapOut,
    surface="maps",
    endpoints=[
        "GET gstore.edacnm.org/apps/rgis/datasets/{uuid}/services/ogc/wms",
        "GET gstore.edacnm.org/apps/rgis/search/{nm_gnis,nm_quads}.json",
        # choose_layer -> load_record, when the WMS lists several layers and the dataset
        # is not in the local index (always the case for imagery).
        "GET gstore.edacnm.org/apps/rgis/datasets/{uuid}/services.json",
        "GET gstore.edacnm.org/apps/rgis/search/datasets.json",
    ],
)
async def rgis_render_map(args: RenderMapIn, ctx: ToolContext) -> RenderMapOut:
    uuid = check_uuid(args.uuid)
    _name, taxonomy = await dataset_identity(ctx, uuid)
    if taxonomy == "file":
        raise ToolError(
            "invalid_argument",
            "This dataset is a file collection without a map service.",
            details={"uuid": uuid, "type": "file"},
            hint="rgis_get_dataset lists its downloads.",
        )
    cap = ctx.config.limits.max_map_pixels
    if args.width > cap or (args.height or 0) > cap:
        raise ToolError(
            "invalid_argument",
            f"width and height are at most {cap} pixels.",
            details={"field": "width", "max": cap},
        )
    area = await resolve_area(ctx, bbox=args.bbox, place=args.place, crs=args.bbox_crs)
    notes = list(area.notes) if area else []
    caps = await wms_capabilities(ctx, uuid)
    layer = await choose_layer(ctx, uuid, [lyr.name for lyr in caps.layers], args.layer, "WMS")
    info = next(lyr for lyr in caps.layers if lyr.name == layer)
    if area is not None:
        box = area.bbox
    elif args.point is not None:
        box = pad((args.point[0], args.point[1], args.point[0], args.point[1]), 1.0)
        notes.append("No area given: the map covers 1 km around point.")
    elif info.bbox is not None:
        box = info.bbox
        if min(box[2] - box[0], box[3] - box[1]) < SMALL_EXTENT_DEG:
            # MapServer prints extents to 6 significant digits (about 0.001 degrees near
            # -106), which can cut a small layer's edges; larger layers lose under a pixel.
            box = pad_degrees(box, EXTENT_ROUNDING_DEG)
    else:
        raise ToolError(
            "invalid_argument",
            "The layer reports no extent; pass bbox or place.",
            details={"field": "bbox"},
        )
    width = args.width
    box, height, widened = _fit_image(box, width, args.height, cap)
    if widened and abs((height / width) / _ground_ratio(box) - 1) <= ASPECT_TOLERANCE:
        notes.append(
            f"The box was widened to {[round(v, 6) for v in box]} so the {width}x{height} "
            "image keeps the area's true proportions."
        )
    elif widened:
        # The widened box hit the poles or the antimeridian: say so rather than claim
        # true proportions.
        notes.append(
            f"The box was widened to {[round(v, 6) for v in box]} but reached the edge of the "
            f"globe, so the {width}x{height} image is stretched; use a height closer to the "
            "area's proportions."
        )
    if info.bbox is not None and not overlaps(info.bbox, box):
        notes.append("The area does not overlap the layer's extent; the map will be blank.")
    too_wide = bool(caps.max_width and width > caps.max_width)
    if too_wide or bool(caps.max_height and height > caps.max_height):
        raise ToolError(
            "invalid_argument",
            f"The WMS draws at most {caps.max_width}x{caps.max_height} pixels.",
            details={"field": "width"},
        )
    params: dict[str, str | int | None] = {
        "SERVICE": "WMS",
        "VERSION": "1.1.1",
        "REQUEST": "GetMap",
        "LAYERS": layer,
        "STYLES": "",
        "SRS": "EPSG:4326",
        "BBOX": fmt_bbox(box),
        "WIDTH": width,
        "HEIGHT": height,
        "FORMAT": "image/png",
        "TRANSPARENT": "TRUE" if args.transparent else None,
    }
    image_cap = ctx.config.limits.max_image_bytes
    try:
        fetched = await ctx.gstore.get_bytes(
            WMS,
            stats=ctx.stats,
            parts={"uuid": uuid},
            params=params,
            accept="image/png",
            max_bytes=image_cap,
        )
    except RgisApiError as exc:
        if exc.kind == "decode" and "larger than" in (exc.detail or ""):
            raise _image_too_large(uuid, image_cap, width, height) from None
        raise map_api_error(exc, entity="dataset", identifier=uuid) from None
    if not fetched.body.startswith(PNG_MAGIC):
        raise ToolError(
            "upstream_error",
            "The WMS did not return a PNG image.",
            details={"uuid": uuid, "contentType": _safe_mime(fetched.content_type)},
            hint="Try a smaller area or another dataset; rgis_get_dataset lists its services.",
        )
    if len(fetched.body) > image_cap:
        raise _image_too_large(uuid, image_cap, width, height)
    ctx.attachments.append(Attachment(fetched.body, "image/png"))
    identify = None
    if args.point is not None:
        identify = await _identify(
            ctx, uuid, caps, layer, box, width, height, (args.point[0], args.point[1]), notes
        )
    steps = [f"rgis_get_dataset(uuid='{uuid}') for metadata and citation"]
    # The local index holds no imagery, so an unknown taxonomy is vector only when the
    # WMS layer is queryable (imagery layers are not).
    if taxonomy == "vector" or (taxonomy is None and info.queryable):
        steps.insert(0, f"rgis_preview_features(uuid='{uuid}', bbox=...) for feature attributes")
    return RenderMapOut(
        uuid=uuid,
        layer=layer,
        bbox=[round(v, 6) for v in box],
        width=width,
        height=height,
        image_bytes=len(fetched.body),
        resolved_place=area.label if area else None,
        identify=identify,
        notes=notes,
        next_steps=steps,
        source=Source(
            endpoints=list(ctx.stats.endpoints),
            backend=ctx.stats.backend or "ogc",
            cached=ctx.stats.requests == 0,
        ),
    )


def _image_too_large(uuid: str, cap: int, width: int, height: int) -> ToolError:
    smaller = max(64, width // 2)
    return ToolError(
        "result_too_large",
        f"The {width}x{height} map is larger than the {cap}-byte image limit.",
        details={"uuid": uuid, "limit": cap, "width": width, "height": height},
        hint=f"Retry with a smaller width (for example width={smaller}).",
    )


__all__ = ["RenderMapIn", "RenderMapOut", "rgis_render_map"]
