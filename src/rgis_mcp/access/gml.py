"""Convert a MapServer WFS 1.0.0 ``GetFeature`` response (GML 2) into GeoJSON-like dicts.

Pure: no I/O. The body is untrusted, so it is parsed with :mod:`defusedxml` (DTDs and
entities refused) and every upstream string that reaches the output passes through
:func:`rgis_mcp.sanitize.sanitize` and is length-capped (DESIGN.md D11).

Matching is namespace-agnostic (local names only). GML 2 geometries are supported in full
and the common GML 3 forms best effort. MapServer WFS 1.0.0 emits lon,lat order in
EPSG:4326 (RESEARCH.md E16), so axes are never swapped. Every attribute is typed as string
upstream, so property values stay strings.
"""

from __future__ import annotations

import math
import re
from collections.abc import Collection, Iterator
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

import defusedxml.ElementTree as DET
from defusedxml import DefusedXmlException

from rgis_mcp.catalog.records import Bbox
from rgis_mcp.sanitize import sanitize
from rgis_mcp.textutil import fold

if TYPE_CHECKING:
    from xml.etree.ElementTree import Element

__all__ = ["GmlError", "GmlResult", "parse_feature_collection"]

_EXCEPTION_CHARS = 300
_ID_CHARS = 200
_NAME_CHARS = 120
_MAX_DEPTH = 8
_ELLIPSIS = "…"
#: Raw text is cut to max(8 x cap, this) before sanitize(), whose patterns are not linear
#: on hostile input (a 1 MB value took ~20 s).
_RAW_MIN = 4096
_TAIL_TOKEN = re.compile(r"[\s<][^\s<]*\Z")

#: Geometries this module converts.
_SUPPORTED = frozenset(
    {
        "Point",
        "LineString",
        "LinearRing",
        "Curve",
        "Polygon",
        "Box",
        "Envelope",
        "Surface",
        "MultiPoint",
        "MultiLineString",
        "MultiCurve",
        "MultiPolygon",
        "MultiSurface",
        "MultiGeometry",
    }
)
#: GML geometries recognised (so the property holding them is found) but not converted.
_KNOWN_UNSUPPORTED = frozenset(
    {
        "Ring",
        "CompositeCurve",
        "CompositeSurface",
        "CompositeSolid",
        "OrientableCurve",
        "OrientableSurface",
        "PolyhedralSurface",
        "TriangulatedSurface",
        "Tin",
        "Solid",
        "MultiSolid",
        "GeometricComplex",
        "Arc",
        "Circle",
    }
)
_GEOMETRY_TAGS = _SUPPORTED | _KNOWN_UNSUPPORTED
_MULTI_BASE = {
    "MultiPoint": "Point",
    "MultiLineString": "LineString",
    "MultiCurve": "LineString",
    "MultiPolygon": "Polygon",
    "MultiSurface": "Polygon",
}


class GmlError(ValueError):
    """The body is not a parseable WFS FeatureCollection (short, sanitized message)."""


@dataclass
class GmlResult:
    """Features parsed from one GetFeature page.

    ``feature_count`` counts every feature member in the document, including those past
    ``max_features`` that were not converted; ``geometries_omitted`` counts features whose
    geometry exceeded ``max_vertices`` and was replaced by a ``bbox`` key.
    """

    features: list[dict[str, Any]] = field(default_factory=list)
    bbox: Bbox | None = None
    warnings: list[str] = field(default_factory=list)
    geometries_omitted: int = 0
    feature_count: int = 0


class _CoordError(ValueError):
    """Malformed coordinates or geometry structure in one feature."""


class _Unsupported(Exception):
    """A recognised GML geometry this module does not convert."""

    def __init__(self, name: str) -> None:
        super().__init__(name)
        self.name = name


Position = list[float]


# ---------------------------------------------------------------------------- helpers


def _local(tag: object) -> str:
    """The local name of an element tag or attribute key (``{ns}name`` -> ``name``)."""
    if not isinstance(tag, str):
        return ""
    return tag.rsplit("}", 1)[-1].rsplit(":", 1)[-1]


def _children(el: Element) -> list[Element]:
    """Element children only (comments and processing instructions skipped)."""
    return [c for c in el if isinstance(c.tag, str)]


def _child(el: Element, name: str) -> Element | None:
    for c in _children(el):
        if _local(c.tag) == name:
            return c
    return None


def _precap(raw: str, limit: int) -> tuple[str, bool]:
    """Bound ``raw`` before sanitizing; also drop a partial trailing token after a cut.

    Returns the text and whether anything was cut. Dropping the cut token means a cut
    inside an address or path cannot leave a fragment that sanitize() no longer matches.
    """
    bound = max(8 * limit, _RAW_MIN)
    if len(raw) <= bound:
        return raw, False
    head = raw[:bound]
    tail = _TAIL_TOKEN.search(head)
    if tail is not None:
        head = head[: tail.start()]
    return head, True


def _clean_value(raw: str | None, limit: int) -> tuple[str, bool]:
    """Sanitize and cap an upstream string; also report whether it was truncated."""
    pre, cut = _precap((raw or "").strip(), limit)
    value = sanitize(pre)
    if cut or len(value) > limit:
        return value[: max(0, limit - 1)] + _ELLIPSIS, True
    return value, False


def _clean(raw: str | None, limit: int) -> str:
    """Sanitize and cap an upstream string."""
    return _clean_value(raw, limit)[0]


def _text(el: Element) -> str:
    return "".join(el.itertext())


# ------------------------------------------------------------------------ coordinates


def _num(token: str, decimal: str = ".") -> float:
    tok = token.strip()
    if decimal != ".":
        tok = tok.replace(decimal, ".")
    value = float(tok)
    if not math.isfinite(value):
        raise _CoordError("non-finite coordinate")
    return value


def _dim(el: Element, default: int) -> int:
    raw = el.get("srsDimension") or el.get("dimension")
    if raw is None:
        return default
    dim = int(raw.strip())
    if not 2 <= dim <= 4:
        raise _CoordError("bad srsDimension")
    return dim


def _join_around(tokens: list[str], cs: str) -> list[str]:
    """Rejoin blank-split ``tokens`` across the coordinate separator ``cs``."""
    # Groups of tokens joined once at the end: appending to a growing string would copy it
    # on every token, which is quadratic on hostile input such as "1" + " ," * n.
    groups: list[list[str]] = []
    for tok in tokens:
        if groups and (groups[-1][-1].endswith(cs) or tok.startswith(cs)):
            groups[-1].append(tok)
        else:
            groups.append([tok])
    return ["".join(g) for g in groups]


def _parse_coordinates(el: Element) -> list[Position]:
    """``gml:coordinates`` honouring ``cs``, ``ts`` and ``decimal``."""
    text = _text(el)
    cs = el.get("cs") or ","
    ts = el.get("ts") or " "
    dec = el.get("decimal") or "."
    if dec in (cs, ts) or cs == ts:
        raise _CoordError("ambiguous coordinate separators")
    cs_ws = not cs.strip()
    ts_ws = not ts.strip()
    if ts_ws:
        if cs_ws:
            raise _CoordError("ambiguous coordinate separators")
        # Tolerate stray blanks around the coordinate separator ("1, 2 3, 4"): split on
        # blanks, then glue a token to the previous one when either touches ``cs``.
        # Linear; a regex such as ``\s*,\s*`` backtracks quadratically on long blanks.
        tuples = _join_around(text.split(), cs)
    else:
        tuples = [t.strip() for t in text.split(ts)]
    out: list[Position] = []
    for tup in tuples:
        if not tup:
            continue
        parts = tup.split() if cs_ws else tup.split(cs)
        if not 2 <= len(parts) <= 3:
            raise _CoordError("bad coordinate tuple")
        values = [_num(p, dec) for p in parts]
        out.append(values[:2])
    return out


def _parse_coord(el: Element) -> Position:
    """GML 2 ``gml:coord`` with ``X``, ``Y`` (and an ignored ``Z``)."""
    x = _child(el, "X")
    y = _child(el, "Y")
    if x is None or y is None:
        raise _CoordError("gml:coord without X/Y")
    return [_num(_text(x)), _num(_text(y))]


def _parse_pos(el: Element) -> Position:
    """GML 3 ``gml:pos`` (and ``lowerCorner``/``upperCorner``)."""
    values = _text(el).split()
    if len(values) < 2 or len(values) > 4:
        raise _CoordError("bad gml:pos")
    nums = [_num(v) for v in values]
    return nums[:2]


def _parse_pos_list(el: Element, dim: int) -> list[Position]:
    values = [_num(v) for v in _text(el).split()]
    if len(values) % dim:
        raise _CoordError("posList length is not a multiple of srsDimension")
    return [values[i : i + 2] for i in range(0, len(values), dim)]


def _positions(el: Element, dim: int, depth: int = 0) -> list[Position]:
    """All positions held directly by a geometry element.

    ``pointProperty``/``pointRep`` Points are followed at most :data:`_MAX_DEPTH` deep,
    so hostile nesting is a malformed geometry rather than a RecursionError.
    """
    if depth > _MAX_DEPTH:
        raise _CoordError("point properties nested too deeply")
    out: list[Position] = []
    for child in _children(el):
        name = _local(child.tag)
        if name == "coordinates":
            out.extend(_parse_coordinates(child))
        elif name == "coord":
            out.append(_parse_coord(child))
        elif name == "pos":
            out.append(_parse_pos(child))
        elif name == "posList":
            out.extend(_parse_pos_list(child, _dim(child, dim)))
        elif name in ("pointProperty", "pointRep"):
            for p in _children(child):
                if _local(p.tag) == "Point":
                    out.extend(_positions(p, _dim(p, dim), depth + 1))
    return out


def _envelope_positions(el: Element, dim: int) -> list[Position]:
    lower = _child(el, "lowerCorner")
    upper = _child(el, "upperCorner")
    if lower is not None and upper is not None:
        return [_parse_pos(lower), _parse_pos(upper)]
    return _positions(el, dim)


def _extent(points: list[Position]) -> tuple[float, float, float, float]:
    if not points:
        raise _CoordError("empty envelope")
    xs = [p[0] for p in points]
    ys = [p[1] for p in points]
    return min(xs), min(ys), max(xs), max(ys)


# ------------------------------------------------------------------------- geometries


def _close(ring: list[Position]) -> list[Position]:
    if ring and ring[0] != ring[-1]:
        ring = [*ring, list(ring[0])]
    if len(ring) < 4:
        raise _CoordError("ring with fewer than 4 positions")
    return ring


def _join(parts: list[list[Position]]) -> list[Position]:
    """Concatenate curve segments, dropping the repeated join point."""
    out: list[Position] = []
    for part in parts:
        if out and part and out[-1] == part[0]:
            out.extend(part[1:])
        else:
            out.extend(part)
    return out


def _line(el: Element, dim: int) -> list[Position]:
    name = _local(el.tag)
    dim = _dim(el, dim)
    if name in ("LineString", "LinearRing"):
        pts = _positions(el, dim)
    elif name == "Curve":
        segments = _child(el, "segments")
        if segments is None:
            raise _CoordError("Curve without segments")
        parts: list[list[Position]] = []
        for seg in _children(segments):
            if _local(seg.tag) != "LineStringSegment":
                raise _Unsupported(_local(seg.tag))
            parts.append(_positions(seg, _dim(seg, dim)))
        pts = _join(parts)
    else:
        raise _Unsupported(name)
    if len(pts) < 2:
        raise _CoordError("line with fewer than 2 positions")
    return pts


def _ring(el: Element, dim: int) -> list[Position]:
    name = _local(el.tag)
    if name == "LinearRing":
        return _close(_positions(el, _dim(el, dim)))
    if name == "Ring":
        parts: list[list[Position]] = []
        for member in _children(el):
            if _local(member.tag) != "curveMember":
                continue
            parts.extend(_line(g, dim) for g in _children(member))
        return _close(_join(parts))
    raise _Unsupported(name)


def _polygon_rings(el: Element, dim: int) -> list[list[Position]]:
    """Rings of a GML 2 ``Polygon`` or a GML 3 ``Polygon``/``PolygonPatch``."""
    dim = _dim(el, dim)
    outer: list[Position] | None = None
    inner: list[list[Position]] = []
    for child in _children(el):
        name = _local(child.tag)
        if name in ("outerBoundaryIs", "exterior"):
            for ring_el in _children(child):
                if outer is None:
                    outer = _ring(ring_el, dim)
        elif name in ("innerBoundaryIs", "interior"):
            inner.extend(_ring(ring_el, dim) for ring_el in _children(child))
    if outer is None:
        raise _CoordError("polygon without an outer ring")
    return [outer, *inner]


def _box(el: Element, dim: int) -> dict[str, Any]:
    pts = _envelope_positions(el, _dim(el, dim))
    if len(pts) < 2:
        raise _CoordError("box needs two corners")
    w, s, e, n = _extent(pts)
    ring = [[w, s], [e, s], [e, n], [w, n], [w, s]]
    return {"type": "Polygon", "coordinates": [ring]}


def _surface(el: Element, dim: int) -> dict[str, Any]:
    dim = _dim(el, dim)
    patches = _child(el, "patches")
    if patches is None:
        patches = _child(el, "polygonPatches")
    if patches is None:
        raise _CoordError("Surface without patches")
    polys: list[list[list[Position]]] = []
    for patch in _children(patches):
        if _local(patch.tag) not in ("PolygonPatch", "Polygon"):
            raise _Unsupported(_local(patch.tag))
        polys.append(_polygon_rings(patch, dim))
    if not polys:
        raise _CoordError("Surface without patches")
    if len(polys) == 1:
        return {"type": "Polygon", "coordinates": polys[0]}
    return {"type": "MultiPolygon", "coordinates": polys}


def _members(el: Element) -> list[Element]:
    """Geometries under ``*Member`` (one each) and ``*Members`` (several) children."""
    out: list[Element] = []
    for child in _children(el):
        name = _local(child.tag)
        if name.endswith(("Member", "Members")):
            out.extend(_children(child))
    return out


def _geometry(el: Element, dim: int, depth: int = 0) -> dict[str, Any]:
    """Convert one GML geometry element to a GeoJSON geometry (unrounded)."""
    if depth > _MAX_DEPTH:
        raise _CoordError("geometry nested too deeply")
    name = _local(el.tag)
    dim = _dim(el, dim)
    if name == "Point":
        pts = _positions(el, dim)
        if len(pts) != 1:
            raise _CoordError("point needs exactly one position")
        return {"type": "Point", "coordinates": pts[0]}
    if name in ("LineString", "LinearRing", "Curve"):
        return {"type": "LineString", "coordinates": _line(el, dim)}
    if name == "Polygon":
        return {"type": "Polygon", "coordinates": _polygon_rings(el, dim)}
    if name in ("Box", "Envelope"):
        return _box(el, dim)
    if name == "Surface":
        return _surface(el, dim)
    if name == "MultiGeometry":
        geoms = [_geometry(m, dim, depth + 1) for m in _members(el)]
        return {"type": "GeometryCollection", "geometries": geoms}
    base = _MULTI_BASE.get(name)
    if base is None:
        raise _Unsupported(name)
    geoms = [_geometry(m, dim, depth + 1) for m in _members(el)]
    coords: list[Any] = []
    for g in geoms:
        if g["type"] == base:
            coords.append(g["coordinates"])
        elif g["type"] == "Multi" + base:
            coords.extend(g["coordinates"])
        else:  # mixed members: keep them all rather than drop any
            return {"type": "GeometryCollection", "geometries": geoms}
    return {"type": "Multi" + base, "coordinates": coords}


def _iter_positions(geom: dict[str, Any]) -> Iterator[Position]:
    kind = geom["type"]
    if kind == "GeometryCollection":
        for g in geom["geometries"]:
            yield from _iter_positions(g)
        return
    depth = {
        "Point": 0,
        "LineString": 1,
        "MultiPoint": 1,
        "Polygon": 2,
        "MultiLineString": 2,
        "MultiPolygon": 3,
    }[kind]
    stack: list[tuple[Any, int]] = [(geom["coordinates"], depth)]
    while stack:
        node, level = stack.pop()
        if level == 0:
            yield node
        else:
            stack.extend((child, level - 1) for child in node)


def _round_coords(node: Any, precision: int) -> Any:
    if node and isinstance(node[0], float):
        return [round(v, precision) for v in node]
    return [_round_coords(child, precision) for child in node]


def _round_geometry(geom: dict[str, Any], precision: int) -> dict[str, Any]:
    if geom["type"] == "GeometryCollection":
        return {
            "type": "GeometryCollection",
            "geometries": [_round_geometry(g, precision) for g in geom["geometries"]],
        }
    return {"type": geom["type"], "coordinates": _round_coords(geom["coordinates"], precision)}


# --------------------------------------------------------------------------- features


def _is_geometry_property(el: Element) -> bool:
    kids = _children(el)
    return bool(kids) and _local(kids[0].tag) in _GEOMETRY_TAGS


def _feature_id(el: Element) -> str | None:
    attrs = {_local(k): v for k, v in el.attrib.items()}
    raw = attrs.get("fid") or attrs.get("id")
    if not raw:
        return None
    return _clean(raw, _ID_CHARS) or None


def _collection_bbox(root: Element, precision: int) -> Bbox | None:
    bounded = _child(root, "boundedBy")
    if bounded is None:
        return None
    for box in _children(bounded):
        if _local(box.tag) not in ("Box", "Envelope"):
            continue
        try:
            pts = _envelope_positions(box, _dim(box, 2))
            if len(pts) < 2:
                return None
            w, s, e, n = _extent(pts)
        except ValueError:
            return None
        return (
            round(w, precision),
            round(s, precision),
            round(e, precision),
            round(n, precision),
        )
    return None


def _exception_message(root: Element) -> str:
    parts: list[str] = []
    for el in root.iter():
        name = _local(el.tag)
        if name == "Exception" and el.get("exceptionCode"):
            parts.append(f"{el.get('exceptionCode')}:")
        elif name in ("ExceptionText", "ServiceException"):
            if name == "ServiceException" and el.get("code"):
                parts.append(f"{el.get('code')}:")
            parts.append(_text(el))
    raw = " ".join(parts) if parts else _text(root)
    return _clean(raw, _EXCEPTION_CHARS) or "no detail"


@dataclass
class _Tally:
    malformed: int = 0
    unsupported: int = 0
    unsupported_types: set[str] = field(default_factory=set)
    truncated: int = 0


def _feature(
    el: Element,
    *,
    include_geometry: bool,
    precision: int,
    max_vertices: int,
    max_value_chars: int,
    tally: _Tally,
    result: GmlResult,
    select: frozenset[str] | None = None,
) -> dict[str, Any]:
    props: dict[str, str | None] = {}
    seen: set[str] = set()
    suffixes: dict[str, int] = {}
    geom_el: Element | None = None
    for child in _children(el):
        name = _local(child.tag)
        if name == "boundedBy":
            continue
        if _is_geometry_property(child):
            if geom_el is None:
                geom_el = _children(child)[0]
            continue
        if name in seen:  # a repeated element: keep the first value
            continue
        seen.add(name)
        base = _clean(name, _NAME_CHARS) or "property"
        key, k = base, suffixes.get(base, 1)
        while key in props:  # distinct names that sanitize to the same key: keep both
            k += 1
            key = f"{base}_{k}"
        suffixes[base] = k
        value, truncated = _clean_value(_text(child), max_value_chars)
        if truncated and (select is None or fold(key) in select):
            tally.truncated += 1
        props[key] = value or None

    feature: dict[str, Any] = {
        "type": "Feature",
        "id": _feature_id(el),
        "geometry": None,
        "properties": props,
    }
    if not include_geometry or geom_el is None:
        return feature
    try:
        geom = _geometry(geom_el, 2)
    except _Unsupported as exc:
        tally.unsupported += 1
        tally.unsupported_types.add(_clean(exc.name, 40))
        return feature
    except ValueError:  # _CoordError, float()/int() failures
        tally.malformed += 1
        return feature
    pts = list(_iter_positions(geom))
    if pts and len(pts) > max_vertices:
        w, s, e, n = _extent(pts)
        feature["bbox"] = [round(v, precision) for v in (w, s, e, n)]
        result.geometries_omitted += 1
    else:
        feature["geometry"] = _round_geometry(geom, precision)
    return feature


def _parse_root(text: str) -> Element:
    body = text.lstrip("﻿ \t\r\n")
    if not body:
        raise GmlError("empty response body")
    try:
        root: Element = DET.fromstring(body, forbid_dtd=True)
    except DefusedXmlException:
        raise GmlError("refused XML with a DTD or entity declarations") from None
    except DET.ParseError:
        raise GmlError("response is not well-formed XML") from None
    except UnicodeError:  # lone surrogates in a str decoded with surrogateescape
        raise GmlError("response is not well-formed XML") from None
    return root


def parse_feature_collection(
    text: str,
    *,
    max_features: int = 50,
    include_geometry: bool = True,
    coord_precision: int = 6,
    max_vertices: int = 5000,
    max_value_chars: int = 500,
    select: Collection[str] | None = None,
) -> GmlResult:
    """Parse a WFS GetFeature (GML 2, or GML 3 best effort) body into GeoJSON features.

    Raises :class:`GmlError` when the body is not XML, declares a DTD or entities, is an
    OGC exception report, or its root is not a ``FeatureCollection``. Problems inside one
    feature (malformed coordinates, unsupported geometry) null that geometry and add one
    aggregated warning instead.

    ``select`` names the properties the caller keeps (case-insensitive): truncated values
    of other properties are not counted in the truncation warning, since the caller drops
    them (PROPERTYNAME applied locally, RESEARCH.md E30). ``None`` counts every property.
    """
    try:
        return _parse_feature_collection(
            text,
            max_features=max_features,
            include_geometry=include_geometry,
            coord_precision=coord_precision,
            max_vertices=max_vertices,
            max_value_chars=max_value_chars,
            select=None if select is None else frozenset(fold(n) for n in select),
        )
    except RecursionError:  # backstop: every recursion here is depth-bounded
        raise GmlError("response nests elements too deeply") from None


def _parse_feature_collection(
    text: str,
    *,
    max_features: int,
    include_geometry: bool,
    coord_precision: int,
    max_vertices: int,
    max_value_chars: int,
    select: frozenset[str] | None,
) -> GmlResult:
    root = _parse_root(text)
    root_name = _local(root.tag)
    if root_name in ("ServiceExceptionReport", "ExceptionReport"):
        raise GmlError(f"OGC exception: {_exception_message(root)}")
    if root_name != "FeatureCollection":
        raise GmlError(f"not a WFS FeatureCollection (root {_clean(root_name, 60)!r})")

    precision = max(0, min(int(coord_precision), 15))
    max_features = max(0, int(max_features))
    max_value_chars = max(1, int(max_value_chars))
    result = GmlResult(bbox=_collection_bbox(root, precision))
    tally = _Tally()

    for member in _children(root):
        if _local(member.tag) not in ("featureMember", "featureMembers", "member"):
            continue
        for feat_el in _children(member):
            result.feature_count += 1
            if len(result.features) >= max_features:
                continue
            result.features.append(
                _feature(
                    feat_el,
                    include_geometry=include_geometry,
                    precision=precision,
                    max_vertices=max_vertices,
                    max_value_chars=max_value_chars,
                    tally=tally,
                    result=result,
                    select=select,
                )
            )

    if result.geometries_omitted:
        n = result.geometries_omitted
        result.warnings.append(
            f"{n} feature geometr{'y' if n == 1 else 'ies'} exceeded {max_vertices} vertices "
            f"and {'was' if n == 1 else 'were'} replaced by a bbox; "
            "narrow the area or use a WMS map."
        )
    if tally.malformed:
        result.warnings.append(
            f"{tally.malformed} feature(s) had malformed coordinates; their geometry is null."
        )
    if tally.unsupported:
        kinds = ", ".join(sorted(tally.unsupported_types)[:5])
        result.warnings.append(
            f"{tally.unsupported} feature(s) had unsupported GML geometry ({kinds}); "
            "their geometry is null."
        )
    if tally.truncated:
        result.warnings.append(
            f"{tally.truncated} property value(s) were truncated to {max_value_chars} characters."
        )
    return result
