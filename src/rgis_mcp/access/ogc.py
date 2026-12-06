"""Parse OGC documents from GSToRE's per-dataset MapServer 6.0.3 services (pure, no I/O).

Covers WMS GetCapabilities (1.1.1 and 1.3.0), WFS GetCapabilities (1.0.0 and 1.1.0), WFS
DescribeFeatureType (MapServer XSD) and OGC exception reports, which MapServer may return
with HTTP 200 (RESEARCH.md E15).

Rules:
- Layer and typename ids come from GetCapabilities, never from a dataset's raw ``name``
  (DESIGN.md D7): names that start with a digit get a ``g_`` prefix (E14). See
  :func:`pick_layer`.
- XML is parsed with :mod:`defusedxml` only. Entity declarations and external references
  are refused (``OgcError`` code ``"parse"``). A plain DOCTYPE without entities is allowed,
  because MapServer's WMS 1.1.1 capabilities carry one.
- Every upstream string that can reach output passes through
  :func:`rgis_mcp.sanitize.sanitize` (D11) and is length-capped. Ids (layer names,
  typenames, field names) are kept only when sanitizing leaves them unchanged, so a
  mangled id is never sent back upstream.
- Bboxes are WGS84 ``(west, south, east, north)``; anything not finite, inverted or out of
  lon/lat range becomes ``None``.
"""

from __future__ import annotations

import math
import re
from collections.abc import Iterable, Iterator, Sequence
from dataclasses import dataclass
from xml.etree.ElementTree import Element

import defusedxml.ElementTree as SafeET
from defusedxml import DefusedXmlException

from rgis_mcp.catalog.records import Bbox
from rgis_mcp.sanitize import LEAK_MARKERS, sanitize

__all__ = [
    "FeatureSchema",
    "FieldInfo",
    "OgcError",
    "WfsCapabilities",
    "WfsFeatureType",
    "WmsCapabilities",
    "WmsLayer",
    "parse_describe_feature_type",
    "parse_exception",
    "parse_hits",
    "parse_wfs_capabilities",
    "parse_wms_capabilities",
    "pick_layer",
]

MESSAGE_CHARS = 300
TITLE_CHARS = 200
ID_CHARS = 200
#: Documents larger than this are refused rather than parsed.
MAX_DOCUMENT_CHARS = 8_000_000
#: ``parse_exception`` only parses when this many leading characters mention "Exception".
_EXCEPTION_HEAD_CHARS = 4096
_MAX_ITEMS = 1000
#: Upstream text is cut to this many characters before :func:`sanitize` (whose patterns
#: are super-linear on hostile input); output caps are far smaller.
_RAW_CHARS = 16_384
#: Nested WMS layers deeper than this are ignored (no recursion blow-up).
_MAX_LAYER_DEPTH = 64

_CODE_RE = re.compile(r"^[A-Za-z0-9_.:\-]{1,64}$")
_SRS_RE = re.compile(r"^[A-Za-z0-9_.:\-]{1,100}$")
_TYPE_RE = re.compile(r"^[A-Za-z0-9_.\-]{1,64}$")
_LEAK_RE = re.compile("|".join(re.escape(m) for m in LEAK_MARKERS), re.I)
_WMS_ROOTS = {"WMT_MS_Capabilities": "1.1.1", "WMS_Capabilities": "1.3.0"}
_PROPERTY_TYPE = "PropertyType"


class OgcError(ValueError):
    """An OGC exception report, or a document that could not be parsed (code ``"parse"``)."""

    def __init__(self, code: str | None, message: str = "") -> None:
        self.code: str | None = code
        self.message: str = _clean(message, MESSAGE_CHARS) or "upstream OGC service error"
        super().__init__(f"{code}: {self.message}" if code else self.message)


@dataclass(frozen=True)
class WmsLayer:
    """A named WMS layer, with bbox and SRS inherited from its parents."""

    name: str
    title: str
    bbox: Bbox | None
    queryable: bool
    srs: tuple[str, ...]


@dataclass(frozen=True)
class WmsCapabilities:
    """The parts of a WMS GetCapabilities document rgis-mcp uses."""

    version: str
    layers: tuple[WmsLayer, ...]
    max_width: int | None
    max_height: int | None
    map_formats: tuple[str, ...]
    info_formats: tuple[str, ...]


@dataclass(frozen=True)
class WfsFeatureType:
    """A WFS feature type from GetCapabilities."""

    name: str
    title: str
    bbox: Bbox | None
    srs: str | None


@dataclass(frozen=True)
class WfsCapabilities:
    """The parts of a WFS GetCapabilities document rgis-mcp uses."""

    version: str
    feature_types: tuple[WfsFeatureType, ...]
    output_formats: tuple[str, ...]


@dataclass(frozen=True)
class FieldInfo:
    """One attribute of a feature type: its name and XSD (or GML) type local name."""

    name: str
    type: str


@dataclass(frozen=True)
class FeatureSchema:
    """A feature type's geometry field and its non-geometry fields, in document order."""

    typename: str
    geometry_field: str | None
    geometry_type: str | None
    fields: tuple[FieldInfo, ...]


# --------------------------------------------------------------------------- helpers


def _clean(text: str | None, limit: int) -> str:
    """Sanitize upstream text, drop any leftover leak marker and cap its length."""
    if not text:
        return ""
    if len(text) > _RAW_CHARS:
        # Bound sanitize()'s work; drop the token the cut may have split.
        head = text[:_RAW_CHARS].rsplit(None, 1)
        text = head[0] if len(head) == 2 else ""
    out = sanitize(text)
    # Removing a marker (and collapsing whitespace) can join text into a new marker
    # ("/geo:9300data/"), so repeat until nothing changes.
    previous = None
    while out != previous:
        previous = out
        out = " ".join(_LEAK_RE.sub(" ", out).split())
    return out[:limit].rstrip()


def _clean_id(text: str | None) -> str | None:
    """An upstream id, kept only when sanitizing leaves it unchanged."""
    if not text:
        return None
    raw = text.strip()
    if not raw or len(raw) > ID_CHARS or any(c.isspace() for c in raw):
        return None
    return raw if _clean(raw, ID_CHARS) == raw else None


def _local(tag: object) -> str:
    """Local name of an element tag (namespace stripped); "" for comments and PIs."""
    if not isinstance(tag, str):
        return ""
    return tag.rsplit("}", 1)[-1]


def _strip_prefix(qname: str) -> str:
    return qname.rsplit(":", 1)[-1]


def _attr(el: Element, name: str) -> str | None:
    """Attribute by local name, namespace-agnostic and case-insensitive."""
    want = name.lower()
    for key, value in el.attrib.items():
        if _local(key).lower() == want:
            return value
    return None


def _children(el: Element, name: str) -> Iterator[Element]:
    return (child for child in el if _local(child.tag) == name)


def _child(el: Element, name: str) -> Element | None:
    return next(_children(el, name), None)


def _text(el: Element | None) -> str:
    return "".join(el.itertext()).strip() if el is not None else ""


def _parse(text: str) -> Element:
    """Parse untrusted XML with defusedxml; any failure is ``OgcError("parse")``."""
    if len(text) > MAX_DOCUMENT_CHARS:
        raise OgcError("parse", "OGC document too large")
    body = text.lstrip("﻿ \t\r\n")
    try:
        return SafeET.fromstring(body)
    except DefusedXmlException as exc:
        raise OgcError("parse", "OGC document refused: DTD entities are not allowed") from exc
    except (SafeET.ParseError, ValueError, TypeError) as exc:
        raise OgcError("parse", "OGC document is not well-formed XML") from exc


def _float(value: str | None) -> float | None:
    if value is None:
        return None
    try:
        out = float(value.strip())
    except ValueError:
        return None
    return out if math.isfinite(out) else None


def _bbox(w: float | None, s: float | None, e: float | None, n: float | None) -> Bbox | None:
    if w is None or s is None or e is None or n is None:
        return None
    if not (-180.0 <= w <= e <= 180.0 and -90.0 <= s <= n <= 90.0):
        return None
    return (w, s, e, n)


def _bbox_attrs(el: Element | None) -> Bbox | None:
    if el is None:
        return None
    return _bbox(
        _float(_attr(el, "minx")),
        _float(_attr(el, "miny")),
        _float(_attr(el, "maxx")),
        _float(_attr(el, "maxy")),
    )


def _corner(el: Element | None) -> tuple[float | None, float | None]:
    parts = _text(el).split()
    if len(parts) != 2:
        return None, None
    return _float(parts[0]), _float(parts[1])


def _norm_srs(value: str) -> str | None:
    if len(value.strip()) > 100:  # never truncate an id
        return None
    out = _clean(value, 100)
    if not out or not _SRS_RE.match(out):
        return None
    head, sep, tail = out.partition(":")
    if sep and head.upper() in {"EPSG", "CRS"}:
        return f"{head.upper()}:{tail}"
    return out


def _uniq(items: Iterable[str]) -> tuple[str, ...]:
    seen: dict[str, None] = {}
    for item in items:
        if item and item not in seen and len(seen) < _MAX_ITEMS:
            seen[item] = None
    return tuple(seen)


def _formats(parent: Element | None) -> tuple[str, ...]:
    if parent is None:
        return ()
    return _uniq(_clean(_text(f), 100) for f in _children(parent, "Format"))


def _positive_int(el: Element | None) -> int | None:
    value = _text(el)
    # ASCII only ("²".isdigit() is true but int() refuses it) and short (int's digit limit).
    if not (value.isascii() and value.isdigit() and len(value) <= 7):
        return None
    out = int(value)
    return out if 0 < out < 1_000_000 else None


# --------------------------------------------------------------------------- exceptions


def _exception_from_root(root: Element) -> OgcError | None:
    kind = _local(root.tag)
    if kind == "ServiceExceptionReport":
        items = [
            (_attr(ex, "code"), _text(ex))
            for ex in root.iter()
            if _local(ex.tag) == "ServiceException"
        ]
    elif kind == "ExceptionReport":
        items = []
        for ex in root.iter():
            if _local(ex.tag) != "Exception":
                continue
            texts = [_text(t) for t in _children(ex, "ExceptionText")]
            items.append((_attr(ex, "exceptionCode"), " ".join(t for t in texts if t)))
    else:
        return None
    code: str | None = None
    for raw_code, _ in items:
        candidate = _clean(raw_code, 64)
        if candidate and _CODE_RE.match(candidate):
            code = candidate
            break
    message = "; ".join(t for _, t in items if t.strip())
    return OgcError(code, message)


def parse_exception(text: str) -> OgcError | None:
    """Return the OGC exception a document reports, or ``None`` if it is not one.

    Recognizes WMS/WCS ``ServiceExceptionReport`` and OWS ``ExceptionReport``. Never
    raises: garbage, HTML and non-exception XML all give ``None``.
    """
    try:
        if not isinstance(text, str) or "Exception" not in text[:_EXCEPTION_HEAD_CHARS]:
            return None
        return _exception_from_root(_parse(text))
    except Exception:
        return None


def _root(text: str) -> Element:
    root = _parse(text)
    error = _exception_from_root(root)
    if error is not None:
        raise error
    return root


# --------------------------------------------------------------------------- WMS


def _layer_bbox(layer: Element) -> Bbox | None:
    box = _bbox_attrs(_child(layer, "LatLonBoundingBox"))
    if box is not None:
        return box
    geo = _child(layer, "EX_GeographicBoundingBox")
    if geo is not None:
        box = _bbox(
            _float(_text(_child(geo, "westBoundLongitude"))),
            _float(_text(_child(geo, "southBoundLatitude"))),
            _float(_text(_child(geo, "eastBoundLongitude"))),
            _float(_text(_child(geo, "northBoundLatitude"))),
        )
        if box is not None:
            return box
    for bb in _children(layer, "BoundingBox"):
        if (_attr(bb, "CRS") or _attr(bb, "SRS") or "").strip().upper() == "CRS:84":
            box = _bbox_attrs(bb)
            if box is not None:
                return box
    return None


def _layer_srs(layer: Element) -> list[str]:
    out: list[str] = []
    for el in layer:
        if _local(el.tag) in {"SRS", "CRS"}:
            for token in _text(el).split():
                norm = _norm_srs(token)
                if norm:
                    out.append(norm)
    return out


def _walk_layers(
    layer: Element,
    srs: tuple[str, ...],
    bbox: Bbox | None,
    out: dict[str, WmsLayer],
    depth: int = 0,
) -> None:
    if depth > _MAX_LAYER_DEPTH:
        return
    srs = _uniq((*srs, *_layer_srs(layer)))
    bbox = _layer_bbox(layer) or bbox
    name = _clean_id(_text(_child(layer, "Name")))
    if name is not None:
        title = _clean(_text(_child(layer, "Title")), TITLE_CHARS) or name
        queryable = (_attr(layer, "queryable") or "0").strip().lower() in {"1", "true"}
        # A repeated name (MapServer nests a group and a layer of the same name) keeps its
        # first position, but the deeper, more specific entry wins.
        out[name] = WmsLayer(name=name, title=title, bbox=bbox, queryable=queryable, srs=srs)
    for child in _children(layer, "Layer"):
        if len(out) >= _MAX_ITEMS:
            return
        _walk_layers(child, srs, bbox, out, depth + 1)


def parse_wms_capabilities(text: str) -> WmsCapabilities:
    """Parse a WMS 1.1.1 or 1.3.0 GetCapabilities document.

    Raises :class:`OgcError` for exception reports, and code ``"parse"`` for anything that
    is not a WMS capabilities document.
    """
    root = _root(text)
    kind = _local(root.tag)
    if kind not in _WMS_ROOTS:
        raise OgcError("parse", "not a WMS capabilities document")
    version = _clean(_attr(root, "version"), 16) or _WMS_ROOTS[kind]
    service = _child(root, "Service")
    capability = _child(root, "Capability")
    request = _child(capability, "Request") if capability is not None else None
    layers: dict[str, WmsLayer] = {}
    if capability is not None:
        for top in _children(capability, "Layer"):
            _walk_layers(top, (), None, layers)
    return WmsCapabilities(
        version=version,
        layers=tuple(layers.values()),
        max_width=_positive_int(_child(service, "MaxWidth")) if service is not None else None,
        max_height=_positive_int(_child(service, "MaxHeight")) if service is not None else None,
        map_formats=_formats(_child(request, "GetMap")) if request is not None else (),
        info_formats=_formats(_child(request, "GetFeatureInfo")) if request is not None else (),
    )


# --------------------------------------------------------------------------- WFS


def _feature_type(el: Element) -> WfsFeatureType | None:
    name = _clean_id(_text(_child(el, "Name")))
    if name is None:
        return None
    title = _clean(_text(_child(el, "Title")), TITLE_CHARS) or name
    bbox = _bbox_attrs(_child(el, "LatLongBoundingBox"))
    if bbox is None:
        wgs = _child(el, "WGS84BoundingBox")
        if wgs is not None:
            w, s = _corner(_child(wgs, "LowerCorner"))
            e, n = _corner(_child(wgs, "UpperCorner"))
            bbox = _bbox(w, s, e, n)
    srs: str | None = None
    for tag in ("SRS", "DefaultSRS", "DefaultCRS"):
        srs_el = _child(el, tag)
        if srs_el is not None:
            srs = _norm_srs(_text(srs_el))
            break
    return WfsFeatureType(name=name, title=title, bbox=bbox, srs=srs)


def _wfs_output_formats(root: Element) -> tuple[str, ...]:
    found: list[str] = []
    capability = _child(root, "Capability")
    request = _child(capability, "Request") if capability is not None else None
    get_feature = _child(request, "GetFeature") if request is not None else None
    if get_feature is not None:  # WFS 1.0.0: <ResultFormat><GML2/></ResultFormat>
        for result_format in _children(get_feature, "ResultFormat"):
            found.extend(_clean(_local(f.tag), 100) for f in result_format)
    operations = _child(root, "OperationsMetadata")
    if operations is not None:  # WFS 1.1.0: ows:Operation/ows:Parameter[@name=outputFormat]
        for op in _children(operations, "Operation"):
            if (_attr(op, "name") or "") != "GetFeature":
                continue
            for param in _children(op, "Parameter"):
                if (_attr(param, "name") or "").lower() == "outputformat":
                    found.extend(
                        _clean(_text(v), 100) for v in param.iter() if _local(v.tag) == "Value"
                    )
    return _uniq(found)


def parse_wfs_capabilities(text: str) -> WfsCapabilities:
    """Parse a WFS 1.0.0 or 1.1.0 GetCapabilities document.

    Raises :class:`OgcError` for exception reports, and code ``"parse"`` for anything that
    is not a WFS capabilities document.
    """
    root = _root(text)
    if _local(root.tag) != "WFS_Capabilities":
        raise OgcError("parse", "not a WFS capabilities document")
    version = _clean(_attr(root, "version"), 16) or "1.0.0"
    types: list[WfsFeatureType] = []
    seen: set[str] = set()
    type_list = _child(root, "FeatureTypeList")
    if type_list is not None:
        for el in _children(type_list, "FeatureType"):
            ft = _feature_type(el)
            if ft is not None and ft.name not in seen and len(types) < _MAX_ITEMS:
                seen.add(ft.name)
                types.append(ft)
    return WfsCapabilities(
        version=version, feature_types=tuple(types), output_formats=_wfs_output_formats(root)
    )


# --------------------------------------------------------------------------- DescribeFeatureType


def _find_complex_type(root: Element, typename: str) -> tuple[str | None, Element | None]:
    """Return (element name, complexType) for ``typename``, by element then by fallback."""
    want = _strip_prefix(typename.strip())
    elements = [el for el in root if _local(el.tag) == "element" and _attr(el, "name")]
    match = next((el for el in elements if _attr(el, "name") == want), None)
    if match is None:
        match = next(
            (el for el in elements if (_attr(el, "name") or "").lower() == want.lower()), None
        )
    complex_types = [el for el in root.iter() if _local(el.tag) == "complexType"]
    if match is not None:
        inline = _child(match, "complexType")
        if inline is not None:
            return _attr(match, "name"), inline
        type_name = _strip_prefix(_attr(match, "type") or "")
        named = next((ct for ct in complex_types if _attr(ct, "name") == type_name), None)
        if named is not None:
            return _attr(match, "name"), named
    top_level = [ct for ct in root if _local(ct.tag) == "complexType"]
    if len(top_level) == 1:
        return (_attr(match, "name") if match is not None else None), top_level[0]
    return None, None


def _field_type(el: Element) -> str:
    raw = _attr(el, "type")
    if raw is None:
        restriction = next((r for r in el.iter() if _local(r.tag) == "restriction"), None)
        raw = _attr(restriction, "base") if restriction is not None else None
    out = _clean(_strip_prefix(raw or ""), 64)
    return out if out and _TYPE_RE.match(out) else "anyType"


def parse_describe_feature_type(text: str, typename: str) -> FeatureSchema:
    """Parse a MapServer DescribeFeatureType XSD into the schema of ``typename``.

    The geometry field is the first element typed ``gml:*PropertyType``; its geometry type
    is the name without the suffix (``"Point"``, ``"MultiPolygon"``, ``"Geometry"``).
    Raises :class:`OgcError` for exception reports and code ``"parse"`` when the document
    is not an XSD describing ``typename``.
    """
    root = _root(text)
    if _local(root.tag) != "schema":
        raise OgcError("parse", "not a DescribeFeatureType schema")
    element_name, complex_type = _find_complex_type(root, typename)
    if complex_type is None:
        raise OgcError("parse", "the schema does not describe the requested typename")
    geometry_field: str | None = None
    geometry_type: str | None = None
    fields: list[FieldInfo] = []
    seen: set[str] = set()
    for el in complex_type.iter():
        if _local(el.tag) != "element":
            continue
        name = _clean_id(_attr(el, "name"))
        if name is None or name in seen:
            continue
        seen.add(name)
        ftype = _field_type(el)
        if ftype.endswith(_PROPERTY_TYPE) and len(ftype) > len(_PROPERTY_TYPE):
            if geometry_field is None:
                geometry_field = name
                geometry_type = ftype[: -len(_PROPERTY_TYPE)]
            continue
        if len(fields) < _MAX_ITEMS:
            fields.append(FieldInfo(name=name, type=ftype))
    resolved = _clean_id(element_name) or _clean_id(typename) or _clean(typename, ID_CHARS)
    return FeatureSchema(
        typename=resolved,
        geometry_field=geometry_field,
        geometry_type=geometry_type,
        fields=tuple(fields),
    )


# --------------------------------------------------------------------------- layer choice


#: ``numberOfFeatures`` as MapServer writes it: plain decimal digits.
_HITS_RE = re.compile(r"^[0-9]{1,10}$")
#: Larger counts are not believed (the largest RGIS layer has about 1.1 million features).
MAX_HITS = 1_000_000_000


def parse_hits(text: str) -> int:
    """``numberOfFeatures`` of a WFS 1.1.0 ``RESULTTYPE=hits`` answer (RESEARCH.md E16).

    The root must be a ``FeatureCollection`` carrying the attribute as 1-10 digits, at
    most :data:`MAX_HITS`. An exception report raises its :class:`OgcError`; anything
    else raises ``OgcError("parse")``.
    """
    root = _root(text)
    if _local(root.tag) != "FeatureCollection":
        raise OgcError("parse", "the count answer is not a WFS FeatureCollection")
    raw = (_attr(root, "numberOfFeatures") or "").strip()
    if not _HITS_RE.fullmatch(raw) or int(raw) > MAX_HITS:
        raise OgcError("parse", "the count answer has no usable numberOfFeatures")
    return int(raw)


def pick_layer(names: Sequence[str], dataset_name: str | None) -> str | None:
    """Choose the WMS layer or WFS typename for a dataset from capability ``names``.

    Order: exact match; ``"g_" + dataset_name`` (E14: names starting with a digit get the
    prefix); case-insensitive match of either; the only name, if there is exactly one;
    otherwise ``None``.
    """
    unique = list(dict.fromkeys(n for n in names if n))
    if not unique:
        return None
    if dataset_name:
        prefixed = f"g_{dataset_name}"
        for wanted in (dataset_name, prefixed):
            if wanted in unique:
                return wanted
        for wanted in (dataset_name.lower(), prefixed.lower()):
            for name in unique:
                if name.lower() == wanted:
                    return name
    return unique[0] if len(unique) == 1 else None
