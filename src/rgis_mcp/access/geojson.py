"""Parse a page of GSToRE's feature stream (``datasets/{uuid}/dataset.geojson``) (pure).

The stream (RESEARCH.md E18) is the fallback of ``rgis_preview_features`` when a
dataset's WFS fails. Its GeoJSON is upstream data like any other (DESIGN.md D11): every
key and string value passes through :func:`~rgis_mcp.sanitize.sanitize` and is capped,
non-string values become strings (as the WFS gives them), and geometries are checked
(type, nesting, finite numbers) before they are rounded. The result is a
:class:`~rgis_mcp.access.gml.GmlResult`, so the WFS and stream paths share their output
code.
"""

from __future__ import annotations

import json
import math
from typing import Any

from rgis_mcp.access.gml import GmlError, GmlResult, _clean, _clean_value

#: Property keys kept per feature; more are ignored (bounded work on hostile input).
MAX_PROPERTIES = 200
_NAME_CHARS = 120
_ID_CHARS = 200
#: Members of one GeometryCollection, and how deeply collections may nest.
_MAX_MEMBERS = 1000
_MAX_COLLECTION_DEPTH = 2
#: Coordinate nesting (lists around a position) per geometry type.
_DEPTH = {
    "Point": 0,
    "MultiPoint": 1,
    "LineString": 1,
    "MultiLineString": 2,
    "Polygon": 2,
    "MultiPolygon": 3,
}


class _Malformed(ValueError):
    """A geometry that is not valid GeoJSON (its feature keeps a null geometry)."""


def _number(value: Any) -> float:
    if isinstance(value, bool) or not isinstance(value, int | float):
        raise _Malformed("coordinate is not a number")
    try:
        out = float(value)
    except OverflowError:  # an integer of 309+ digits parses as a Python int
        raise _Malformed("coordinate out of range") from None
    if not math.isfinite(out):
        raise _Malformed("non-finite coordinate")
    return out


def _coords(node: Any, depth: int, precision: int, count: list[int]) -> Any:
    """Validate and round ``node`` (``depth`` lists around each position), 2D only."""
    if not isinstance(node, list):
        raise _Malformed("coordinates are not an array")
    if depth == 0:
        if len(node) < 2:
            raise _Malformed("a position needs two numbers")
        count[0] += 1
        return [round(_number(node[0]), precision), round(_number(node[1]), precision)]
    if not node:
        raise _Malformed("empty coordinate array")
    return [_coords(child, depth - 1, precision, count) for child in node]


def _geometry(geom: Any, precision: int, count: list[int], level: int = 0) -> dict[str, Any]:
    if not isinstance(geom, dict):
        raise _Malformed("geometry is not an object")
    kind = geom.get("type")
    if kind == "GeometryCollection":
        if level >= _MAX_COLLECTION_DEPTH:
            raise _Malformed("geometry collections nest too deeply")
        members = geom.get("geometries")
        if not isinstance(members, list) or len(members) > _MAX_MEMBERS:
            raise _Malformed("bad geometry collection")
        return {
            "type": "GeometryCollection",
            "geometries": [_geometry(m, precision, count, level + 1) for m in members],
        }
    if not isinstance(kind, str) or kind not in _DEPTH:
        raise _Malformed("unknown geometry type")
    return {
        "type": kind,
        "coordinates": _coords(geom.get("coordinates"), _DEPTH[kind], precision, count),
    }


def _positions(node: Any) -> list[tuple[float, float]]:
    out: list[tuple[float, float]] = []
    stack = [node]
    while stack:
        item = stack.pop()
        if isinstance(item, dict):
            stack.extend(item.get("geometries") or [])
            stack.append(item.get("coordinates"))
        elif isinstance(item, list):
            if item and not isinstance(item[0], list):
                out.append((float(item[0]), float(item[1])))
            else:
                stack.extend(item)
    return out


def _value(raw: Any) -> str:
    """A property value as the WFS would give it: a string."""
    if isinstance(raw, bool):
        return "true" if raw else "false"
    if isinstance(raw, int):
        # Never through math.isfinite: an int of 309+ digits overflows a float. JSON caps
        # integers at 4300 digits, and the value is cut to max_value_chars afterwards.
        return str(raw)
    if isinstance(raw, float):
        return str(raw) if math.isfinite(raw) else ""
    if isinstance(raw, str):
        return raw
    try:
        return json.dumps(raw, separators=(",", ":"), ensure_ascii=False, allow_nan=False)
    except (ValueError, TypeError, RecursionError):
        return ""


def _feature_id(raw: Any) -> str | None:
    if isinstance(raw, bool) or not isinstance(raw, str | int):
        return None
    text = str(raw).strip()
    if not text or len(text) > _ID_CHARS:
        return None
    return text if _clean(text, _ID_CHARS) == text else None


def _feature(
    item: Any,
    result: GmlResult,
    counts: list[int],
    include_geometry: bool,
    precision: int,
    max_vertices: int,
    max_value_chars: int,
) -> dict[str, Any]:
    """One stream item as a preview feature; ``counts`` gathers [malformed, truncated]."""
    feature: dict[str, Any] = {"type": "Feature", "id": None, "geometry": None, "properties": {}}
    if not isinstance(item, dict):
        counts[0] += 1
        return feature
    feature["id"] = _feature_id(item.get("id"))
    props: dict[str, str | None] = {}
    raw_props = item.get("properties")
    if isinstance(raw_props, dict):
        for key, raw in list(raw_props.items())[:MAX_PROPERTIES]:
            base = _clean(str(key), _NAME_CHARS) or "property"
            name, k = base, 1
            while name in props:  # distinct keys that sanitize alike: keep both
                k += 1
                name = f"{base}_{k}"
            if raw is None:
                props[name] = None
                continue
            value, cut = _clean_value(_value(raw), max_value_chars)
            counts[1] += cut
            props[name] = value or None
    feature["properties"] = props
    geom = item.get("geometry")
    if not include_geometry or geom is None:
        return feature
    count = [0]
    try:
        converted = _geometry(geom, precision, count)
    except (_Malformed, RecursionError):
        counts[0] += 1
        return feature
    if count[0] > max_vertices:
        pts = _positions(converted)
        xs, ys = [p[0] for p in pts], [p[1] for p in pts]
        feature["bbox"] = [min(xs), min(ys), max(xs), max(ys)]
        result.geometries_omitted += 1
    else:
        feature["geometry"] = converted
    return feature


def parse_feature_page(
    payload: Any,
    *,
    max_features: int = 50,
    include_geometry: bool = True,
    coord_precision: int = 6,
    max_vertices: int = 5000,
    max_value_chars: int = 500,
) -> GmlResult:
    """Convert one stream page into the features ``rgis_preview_features`` returns.

    Raises :class:`~rgis_mcp.access.gml.GmlError` when ``payload`` is not a GeoJSON
    FeatureCollection. Every item of ``features`` counts in ``feature_count`` and keeps
    its position (an item that is not an object becomes an empty feature), so offsets stay
    aligned with upstream; at most ``max_features`` are converted.
    """
    if not isinstance(payload, dict) or not isinstance(payload.get("features"), list):
        raise GmlError("not a GeoJSON FeatureCollection")
    precision = max(0, min(int(coord_precision), 15))
    max_value_chars = max(1, int(max_value_chars))
    result = GmlResult()
    counts = [0, 0]  # malformed, truncated
    try:
        for item in payload["features"]:
            result.feature_count += 1
            if len(result.features) >= max(0, int(max_features)):
                continue
            result.features.append(
                _feature(
                    item, result, counts, include_geometry, precision, max_vertices, max_value_chars
                )
            )
    except (OverflowError, ValueError, TypeError, RecursionError):
        # A backstop: hostile numbers or shapes the checks above missed fail the page as
        # unparseable (GmlError), so callers keep their annotated WFS error and fallback.
        raise GmlError("the feature page could not be parsed") from None
    malformed, truncated = counts
    if result.geometries_omitted:
        n = result.geometries_omitted
        result.warnings.append(
            f"{n} feature geometr{'y' if n == 1 else 'ies'} exceeded {max_vertices} vertices "
            f"and {'was' if n == 1 else 'were'} replaced by a bbox; "
            "narrow the area or use a WMS map."
        )
    if malformed:
        result.warnings.append(
            f"{malformed} feature(s) had a malformed geometry or record; their geometry is null."
        )
    if truncated:
        result.warnings.append(
            f"{truncated} property value(s) were truncated to {max_value_chars} characters."
        )
    return result


__all__ = ["MAX_PROPERTIES", "parse_feature_page"]
