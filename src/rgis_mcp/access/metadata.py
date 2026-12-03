"""Compact, sanitized summaries of RGIS metadata documents (pure, no I/O).

``rgis_get_dataset`` carries a citation and licence block per dataset (DESIGN.md D10):
the FGDC CSDGM document has ``origin``, ``useconst``, ``datacred`` and the ``distliab``
disclaimer (RESEARCH.md E13); the ISO 19115/19139 document carries the same facts in
other places. This module reduces either document to a :class:`MetadataSummary`.

The documents are untrusted: they are parsed with :mod:`defusedxml` (no entities, no
external references), HTML bodies are refused, and every string that reaches the summary
passes through :func:`rgis_mcp.sanitize.sanitize`, is whitespace-collapsed and capped
(D11). Contact emails, phones and addresses are never kept.
"""

from __future__ import annotations

import datetime as dt
import math
import re
from collections.abc import Iterable, Iterator
from dataclasses import dataclass, field, fields
from typing import Any, Literal
from xml.etree.ElementTree import Element, ParseError

import defusedxml.ElementTree as SafeET
from defusedxml.common import DefusedXmlException

from rgis_mcp.catalog.records import Bbox
from rgis_mcp.sanitize import LEAK_MARKERS, sanitize

Standard = Literal["FGDC-STD-001-1998", "ISO-19115:2003"]
FGDC: Standard = "FGDC-STD-001-1998"
ISO: Standard = "ISO-19115:2003"

#: Documents larger than this are refused (the NM911 ISO document is about 76 KB).
MAX_DOCUMENT_CHARS = 5_000_000

ELLIPSIS = "…"
TITLE_CHARS = 300
ABSTRACT_CHARS = 1500
PURPOSE_CHARS = 800
NAME_CHARS = 200
SHORT_CHARS = 100
REFERENCE_CHARS = 200
CONSTRAINT_CHARS = 600
DISCLAIMER_CHARS = 800
KEYWORD_CHARS = 100
LINK_CHARS = 500
MAX_ORIGINATORS = 10
MAX_KEYWORDS = 25
MAX_LINKS = 5

_WS = re.compile(r"\s+")
_COMPACT_DATE = re.compile(r"^(\d{4})(\d{2})?(\d{2})?$")
_ISO_DATE = re.compile(
    r"^(\d{4})-(\d{2})(?:-(\d{2}))?"
    r"(?:[T ]\d{2}(?::\d{2}(?::\d{2}(?:\.\d+)?)?)?)?(?:Z|[+-]\d{2}:?\d{2})?$"
)
_HTML_HEAD = re.compile(r"<!doctype\s+html|<html[\s>]|<body[\s>]|<head[\s>]", re.I)
# No whitespace, quotes, angle brackets or C0/C1 controls; no userinfo ("user:pw@host").
_LINK = re.compile(
    r"^https?://[^\s<>\"'@/\x00-\x1f\x7f-\x9f]+(?:/[^\s<>\"'\x00-\x1f\x7f-\x9f]*)?$", re.I
)
#: sanitize() runs on at most ``limit * _CLIP_FACTOR + _CLIP_SLACK`` raw characters: its
#: regexes are superlinear on hostile input, and the output is capped far below this anyway.
_CLIP_FACTOR = 8
_CLIP_SLACK = 1024
_EPSG = re.compile(r"^epsg:\s*\d+$", re.I)
_ONGOING = {"present", "now", "ongoing", "current"}


class MetadataError(ValueError):
    """The text is not a usable metadata document of the requested standard."""


@dataclass
class TimePeriod:
    """Time period of the content: dates as ``YYYY``, ``YYYY-MM`` or ``YYYY-MM-DD``."""

    start: str | None
    end: str | None
    ongoing: bool = False
    #: FGDC ``current`` ("publication date", "ground condition", ...).
    reference: str | None = None

    def to_dict(self) -> dict[str, Any]:
        """camelCase JSON form without empty values."""
        out: dict[str, Any] = {}
        if self.start:
            out["start"] = self.start
        if self.end:
            out["end"] = self.end
        if self.ongoing:
            out["ongoing"] = True
        if self.reference:
            out["reference"] = self.reference
        return out


@dataclass
class MetadataSummary:
    """The citation, description, extent and licence facts of one metadata document."""

    standard: Standard
    title: str | None = None
    abstract: str | None = None
    purpose: str | None = None
    originators: list[str] = field(default_factory=list)
    publisher: str | None = None
    publication_date: str | None = None
    edition: str | None = None
    time_period: TimePeriod | None = None
    progress: str | None = None
    update_frequency: str | None = None
    theme_keywords: list[str] = field(default_factory=list)
    place_keywords: list[str] = field(default_factory=list)
    access_constraints: str | None = None
    use_constraints: str | None = None
    credit: str | None = None
    disclaimer: str | None = None
    contact_organization: str | None = None
    bbox: Bbox | None = None
    online_links: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        """camelCase JSON form; ``None``, empty strings and empty lists are omitted."""
        out: dict[str, Any] = {}
        for f in fields(self):
            value = getattr(self, f.name)
            if isinstance(value, TimePeriod):
                value = value.to_dict()
            elif isinstance(value, (tuple, list)):
                value = list(value)
            if value is None or value == "" or value == [] or value == {}:
                continue
            out[_camel(f.name)] = value
        return out


# --------------------------------------------------------------------------- text helpers


def _camel(name: str) -> str:
    head, *rest = name.split("_")
    return head + "".join(part[:1].upper() + part[1:] for part in rest)


def _cap(text: str, limit: int) -> str:
    if len(text) <= limit:
        return text
    return text[: max(limit - 1, 0)].rstrip() + ELLIPSIS


def _scrub_markers(text: str) -> str:
    """Drop any :data:`LEAK_MARKERS` that :func:`sanitize` leaves (":9300", "releaseDate")."""
    while True:
        out = text
        for marker in LEAK_MARKERS:
            out = out.replace(marker, " ")
        if out == text:
            return text
        text = out


def _clean(raw: str | None, limit: int) -> str | None:
    """Sanitize, collapse whitespace and cap; ``None`` when nothing is left."""
    if not raw:
        return None
    bound = limit * _CLIP_FACTOR + _CLIP_SLACK
    clipped = len(raw) > bound
    if clipped:
        # Cut on a word boundary so no half token (a partial address) escapes sanitize().
        head = _WS.sub(" ", raw[:bound])
        cut = head.rfind(" ")
        raw = head[:cut] if cut > 0 else head
        lt = raw.rfind("<")
        if lt > raw.rfind(">"):  # nor half an HTML tag that sanitize() would not see
            raw = raw[:lt]
    # Collapse first: sanitize() matches multi-word markers ("No mapping found") verbatim.
    text = _WS.sub(" ", _scrub_markers(sanitize(_WS.sub(" ", raw)))).strip()
    if not text:
        return None
    text = _cap(text, limit)
    if clipped and not text.endswith(ELLIPSIS):
        text = text[: limit - 1].rstrip() + ELLIPSIS
    return text


def _dedupe(values: Iterable[str | None], limit: int) -> list[str]:
    seen: set[str] = set()
    out: list[str] = []
    for value in values:
        if not value:
            continue
        key = value.casefold()
        if key in seen:
            continue
        seen.add(key)
        out.append(value)
        if len(out) >= limit:
            break
    return out


def _link(raw: str | None) -> str | None:
    """Keep plain ``http(s)`` links that sanitizing leaves untouched."""
    if not raw:
        return None
    text = raw.strip()
    if not text or len(text) > LINK_CHARS or not _LINK.match(text):
        return None
    if any(marker in text for marker in LEAK_MARKERS):
        return None
    return text if sanitize(text) == text else None


def normalize_date(text: str | None) -> str | None:
    """``YYYY``, ``YYYYMM``, ``YYYYMMDD``, ``YYYY-MM-DD[Thh:mm:ss]`` -> ``YYYY[-MM[-DD]]``.

    Unknown or invalid values ("Unknown", "unpublished material", "99999999") give ``None``.
    """
    if not text:
        return None
    value = text.strip()
    match = _COMPACT_DATE.match(value) or _ISO_DATE.match(value)
    if match is None:
        return None
    year_s, month_s, day_s = match.groups()
    year = int(year_s)
    if not 1000 <= year <= 2999:
        return None
    if month_s is None:
        return f"{year:04d}"
    month = int(month_s)
    if not 1 <= month <= 12:
        return None
    if day_s is None:
        return f"{year:04d}-{month:02d}"
    try:
        day = dt.date(year, month, int(day_s))
    except ValueError:
        return None
    return day.isoformat()


def _is_ongoing(text: str | None) -> bool:
    return bool(text) and str(text).strip().casefold() in _ONGOING


def _valid_bbox(west: float, south: float, east: float, north: float) -> Bbox | None:
    values = (west, south, east, north)
    if not all(math.isfinite(v) for v in values):
        return None
    if not (-180 <= west <= east <= 180 and -90 <= south <= north <= 90):
        return None
    return (round(west, 6), round(south, 6), round(east, 6), round(north, 6))


def _float(text: str | None) -> float | None:
    if text is None:
        return None
    try:
        return float(text.strip())
    except ValueError:
        return None


# --------------------------------------------------------------------------- XML helpers


def _local(tag: Any) -> str:
    if not isinstance(tag, str):
        return ""
    return tag.rsplit("}", 1)[-1] if tag.startswith("{") else tag.rsplit(":", 1)[-1]


def _kids(el: Element, name: str) -> list[Element]:
    return [c for c in el if _local(c.tag) == name]


def _all(el: Element | None, path: str) -> list[Element]:
    """Elements below ``el`` along a ``/``-separated path of local names (direct children)."""
    if el is None:
        return []
    nodes = [el]
    for part in path.split("/"):
        nodes = [kid for node in nodes for kid in _kids(node, part)]
        if not nodes:
            break
    return nodes


def _first(el: Element | None, path: str) -> Element | None:
    found = _all(el, path)
    return found[0] if found else None


def _descendants(el: Element | None, name: str) -> Iterator[Element]:
    if el is None:
        return
    for node in el.iter():
        if node is not el and _local(node.tag) == name:
            yield node


def _raw(el: Element | None) -> str | None:
    if el is None:
        return None
    text = "".join(el.itertext())
    return text if text.strip() else None


def _text(el: Element | None, path: str | None = None) -> str | None:
    """Raw text of ``el`` (or of the first element at ``path`` below it)."""
    return _raw(_first(el, path) if path else el)


def _parse(text: str, roots: tuple[str, ...], label: str) -> Element:
    if not isinstance(text, str) or not text.strip():
        raise MetadataError(f"{label} metadata document is empty")
    if len(text) > MAX_DOCUMENT_CHARS:
        raise MetadataError(f"{label} metadata document is too large")
    head = text.lstrip()[:2048]
    if _HTML_HEAD.search(head):
        raise MetadataError(f"{label} metadata document is HTML, not XML")
    try:
        # An XML declaration must open the entity: drop a BOM and leading whitespace.
        root = SafeET.fromstring(text.lstrip(" \t\r\n﻿"))
    except DefusedXmlException as exc:
        raise MetadataError(f"{label} metadata document uses forbidden DTD or entities") from exc
    except (ParseError, ValueError) as exc:
        raise MetadataError(f"{label} metadata document is not well-formed XML") from exc
    if not isinstance(root, Element):
        raise MetadataError(f"{label} metadata document could not be parsed")
    if _local(root.tag) not in roots:
        raise MetadataError(f"{label} metadata document has an unexpected root element")
    return root


# --------------------------------------------------------------------------- FGDC CSDGM


def summarize_fgdc(text: str) -> MetadataSummary:
    """Summarize an FGDC CSDGM (FGDC-STD-001-1998) XML document."""
    root = _parse(text, ("metadata",), "FGDC")
    out = MetadataSummary(standard=FGDC)
    idinfo = _first(root, "idinfo")
    cite = _first(idinfo, "citation/citeinfo")

    out.title = _clean(_text(cite, "title"), TITLE_CHARS)
    out.originators = _dedupe(
        (_clean(_raw(o), NAME_CHARS) for o in _all(cite, "origin")), MAX_ORIGINATORS
    )
    out.publication_date = normalize_date(_text(cite, "pubdate"))
    out.edition = _clean(_text(cite, "edition"), SHORT_CHARS)
    out.publisher = _clean(_text(cite, "pubinfo/publish"), NAME_CHARS)
    out.online_links = _dedupe((_link(_raw(o)) for o in _all(cite, "onlink")), MAX_LINKS)

    out.abstract = _clean(_text(idinfo, "descript/abstract"), ABSTRACT_CHARS)
    out.purpose = _clean(_text(idinfo, "descript/purpose"), PURPOSE_CHARS)
    out.time_period = _fgdc_time(_first(idinfo, "timeperd"))
    out.progress = _clean(_text(idinfo, "status/progress"), SHORT_CHARS)
    out.update_frequency = _clean(_text(idinfo, "status/update"), SHORT_CHARS)

    out.theme_keywords = _dedupe(
        (_clean(_raw(k), KEYWORD_CHARS) for k in _all(idinfo, "keywords/theme/themekey")),
        MAX_KEYWORDS,
    )
    out.place_keywords = _dedupe(
        (
            kw
            for kw in (
                _clean(_raw(k), KEYWORD_CHARS) for k in _all(idinfo, "keywords/place/placekey")
            )
            if kw and not _EPSG.match(kw)
        ),
        MAX_KEYWORDS,
    )

    out.access_constraints = _clean(_text(idinfo, "accconst"), CONSTRAINT_CHARS)
    out.use_constraints = _clean(_text(idinfo, "useconst"), CONSTRAINT_CHARS)
    out.credit = _clean(_text(idinfo, "datacred"), CONSTRAINT_CHARS)
    out.disclaimer = next(
        (
            d
            for d in (_clean(_raw(e), DISCLAIMER_CHARS) for e in _all(root, "distinfo/distliab"))
            if d
        ),
        None,
    )

    cntinfo = _first(idinfo, "ptcontac/cntinfo")
    out.contact_organization = _clean(
        _text(cntinfo, "cntorgp/cntorg") or _text(cntinfo, "cntperp/cntorg"), NAME_CHARS
    )

    bounding = _first(idinfo, "spdom/bounding")
    if bounding is not None:
        coords = [_float(_text(bounding, n)) for n in ("westbc", "southbc", "eastbc", "northbc")]
        west, south, east, north = coords
        if west is None or south is None or east is None or north is None:
            out.bbox = None
        else:
            out.bbox = _valid_bbox(west, south, east, north)
        if out.bbox is None:
            out.warnings.append("bounding coordinates missing or invalid; bbox omitted")
    _common_warnings(out)
    return out


def _fgdc_time(timeperd: Element | None) -> TimePeriod | None:
    if timeperd is None:
        return None
    info = _first(timeperd, "timeinfo")
    raw_dates: list[str | None] = []
    start: str | None = None
    end: str | None = None
    ongoing = False
    rng = _first(info, "rngdates")
    if rng is not None:
        begin_raw, end_raw = _text(rng, "begdate"), _text(rng, "enddate")
        start, end = normalize_date(begin_raw), normalize_date(end_raw)
        ongoing = _is_ongoing(end_raw)
    else:
        raw_dates = [_raw(c) for c in _all(info, "sngdate/caldate")]
        raw_dates += [_raw(c) for c in _all(info, "mdattim/sngdate/caldate")]
        ongoing = any(_is_ongoing(r) for r in raw_dates)
        dates = sorted({d for d in (normalize_date(r) for r in raw_dates) if d})
        if dates:
            start, end = dates[0], dates[-1]
    reference = _clean(_text(timeperd, "current"), REFERENCE_CHARS)
    if start is None and end is None and not ongoing and reference is None:
        return None
    return TimePeriod(start=start, end=end, ongoing=ongoing, reference=reference)


# --------------------------------------------------------------------------- ISO 19115/19139


def _iso_text(el: Element | None) -> str | None:
    """Text of an ISO property: its ``gco:CharacterString`` (or ``gmx:Anchor``) child."""
    if el is None:
        return None
    for name in ("CharacterString", "Anchor", "Decimal", "Date", "DateTime", "URL", "Real"):
        kid = _first(el, name)
        if kid is not None:
            return _raw(kid)
    return _raw(el)


def _iso(el: Element | None, path: str) -> str | None:
    return _iso_text(_first(el, path))


def _code(el: Element | None) -> str | None:
    """``codeListValue`` of the first code element at or below ``el`` (else its text)."""
    if el is None:
        return None
    for node in el.iter():
        value = node.get("codeListValue")
        if value and value.strip():
            return value
    return _raw(el)


def summarize_iso(text: str) -> MetadataSummary:
    """Summarize an ISO 19115:2003 document in its ISO 19139 XML encoding."""
    root = _parse(text, ("MD_Metadata", "MI_Metadata"), "ISO")
    out = MetadataSummary(standard=ISO)
    ident: Element | None = None
    for info in _kids(root, "identificationInfo"):
        ident = next((k for k in info if _local(k.tag).endswith("Identification")), None)
        if ident is not None:
            break
    cite = _first(ident, "citation/CI_Citation")

    out.title = _clean(_iso(cite, "title"), TITLE_CHARS)
    out.edition = _clean(_iso(cite, "edition"), SHORT_CHARS)
    out.publication_date = _iso_publication_date(cite)

    originators: list[str | None] = []
    publishers: list[str | None] = []
    for party in _all(cite, "citedResponsibleParty/CI_ResponsibleParty"):
        role = (_code(_first(party, "role")) or "").strip().casefold()
        name = _iso(party, "organisationName") or _iso(party, "individualName")
        if role in {"originator", "author"}:
            originators.append(_clean(name, NAME_CHARS))
        elif role == "publisher":
            publishers.append(_clean(name, NAME_CHARS))
    out.originators = _dedupe(originators, MAX_ORIGINATORS)
    out.publisher = next((p for p in publishers if p), None)

    out.abstract = _clean(_iso(ident, "abstract"), ABSTRACT_CHARS)
    out.purpose = _clean(_iso(ident, "purpose"), PURPOSE_CHARS)
    out.credit = _clean(
        "; ".join(t for t in (_iso_text(c) for c in _all(ident, "credit")) if t),
        CONSTRAINT_CHARS,
    )
    out.progress = _clean(_code(_first(ident, "status")), SHORT_CHARS)
    out.update_frequency = _clean(
        _code(
            _first(
                ident,
                "resourceMaintenance/MD_MaintenanceInformation/maintenanceAndUpdateFrequency",
            )
        ),
        SHORT_CHARS,
    )

    themes: list[str | None] = []
    places: list[str | None] = []
    for block in _all(ident, "descriptiveKeywords/MD_Keywords"):
        kind = (_code(_first(block, "type")) or "theme").strip().casefold()
        words = [_clean(_iso_text(k), KEYWORD_CHARS) for k in _kids(block, "keyword")]
        if kind == "place":
            places.extend(w for w in words if w and not _EPSG.match(w))
        else:
            themes.extend(words)
    themes.extend(_clean(_raw(t), KEYWORD_CHARS) for t in _all(ident, "topicCategory"))
    out.theme_keywords = _dedupe(themes, MAX_KEYWORDS)
    out.place_keywords = _dedupe(places, MAX_KEYWORDS)

    access, use = _iso_constraints(ident)
    out.access_constraints = _clean("; ".join(access), CONSTRAINT_CHARS)
    out.use_constraints = _clean("; ".join(use), CONSTRAINT_CHARS)

    contact = _first(ident, "pointOfContact/CI_ResponsibleParty")
    org = _iso(contact, "organisationName")
    if not org:
        org = _iso(_first(root, "contact/CI_ResponsibleParty"), "organisationName")
    out.contact_organization = _clean(org, NAME_CHARS)

    extents = _all(ident, "extent/EX_Extent")
    out.time_period = _iso_time(extents)
    had_box, out.bbox = _iso_bbox(extents)
    if had_box and out.bbox is None:
        out.warnings.append("bounding coordinates missing or invalid; bbox omitted")

    links = [_iso_text(u) for u in _descendants(root, "linkage")]
    out.online_links = _dedupe((_link(u) for u in links), MAX_LINKS)
    _common_warnings(out)
    return out


def _iso_publication_date(cite: Element | None) -> str | None:
    for cidate in _all(cite, "date/CI_Date"):
        if (_code(_first(cidate, "dateType")) or "").strip().casefold() == "publication":
            return normalize_date(_iso(cidate, "date"))
    return None


def _iso_constraints(ident: Element | None) -> tuple[list[str], list[str]]:
    access: list[str] = []
    use: list[str] = []
    for holder in _all(ident, "resourceConstraints"):
        for block in holder:
            kind = _local(block.tag)
            if kind not in {"MD_Constraints", "MD_LegalConstraints"}:
                continue
            use.extend(t for t in (_iso_text(e) for e in _kids(block, "useLimitation")) if t)
            access_codes = [c for c in (_code(e) for e in _kids(block, "accessConstraints")) if c]
            use_codes = [c for c in (_code(e) for e in _kids(block, "useConstraints")) if c]
            others = [t for t in (_iso_text(e) for e in _kids(block, "otherConstraints")) if t]
            access.extend(c for c in access_codes if c.strip() != "otherRestrictions")
            use.extend(c for c in use_codes if c.strip() != "otherRestrictions")
            if access_codes and not use_codes:
                access.extend(others)
            else:
                use.extend(others)
    return _dedupe_raw(access), _dedupe_raw(use)


def _dedupe_raw(values: list[str]) -> list[str]:
    seen: set[str] = set()
    out: list[str] = []
    for value in values:
        key = _WS.sub(" ", value).strip().casefold()
        if key and key not in seen:
            seen.add(key)
            out.append(value)
    return out


def _iso_time(extents: list[Element]) -> TimePeriod | None:
    for extent in extents:
        for temporal in _all(extent, "temporalElement/EX_TemporalExtent/extent"):
            period = _first(temporal, "TimePeriod")
            if period is not None:
                begin = _first(period, "beginPosition")
                end = _first(period, "endPosition")
                begin_raw, end_raw = _raw(begin), _raw(end)
                if begin is None:  # GML 3.2 begin/TimeInstant/timePosition
                    begin = _first(period, "begin/TimeInstant/timePosition")
                    begin_raw = _raw(begin)
                if end is None:
                    end = _first(period, "end/TimeInstant/timePosition")
                    end_raw = _raw(end)
                ongoing = _is_ongoing(end_raw) or (
                    end is not None and (end.get("indeterminatePosition") or "").casefold() == "now"
                )
                start, stop = normalize_date(begin_raw), normalize_date(end_raw)
                if start or stop or ongoing:
                    return TimePeriod(start=start, end=stop, ongoing=ongoing)
            instant = _first(temporal, "TimeInstant/timePosition")
            if instant is not None:
                when = normalize_date(_raw(instant))
                if when:
                    return TimePeriod(start=when, end=when)
    return None


def _iso_bbox(extents: list[Element]) -> tuple[bool, Bbox | None]:
    """Union of the valid geographic bounding boxes; the flag says whether any was present."""
    boxes: list[Bbox] = []
    present = False
    for extent in extents:
        for box in _all(extent, "geographicElement/EX_GeographicBoundingBox"):
            present = True
            names = ("westBoundLongitude", "southBoundLatitude", "eastBoundLongitude")
            values = [_float(_iso(box, n)) for n in (*names, "northBoundLatitude")]
            west, south, east, north = values
            if west is None or south is None or east is None or north is None:
                continue
            valid = _valid_bbox(west, south, east, north)
            if valid is not None:
                boxes.append(valid)
    if not boxes:
        return present, None
    return present, (
        min(b[0] for b in boxes),
        min(b[1] for b in boxes),
        max(b[2] for b in boxes),
        max(b[3] for b in boxes),
    )


# --------------------------------------------------------------------------- dispatch


def _common_warnings(out: MetadataSummary) -> None:
    if out.title is None:
        out.warnings.append("no title found in the metadata")
    if out.use_constraints is None and out.access_constraints is None:
        out.warnings.append("no access or use constraints stated in the metadata")


def summarize(standard: str, text: str) -> MetadataSummary:
    """Summarize ``text`` as the named standard (``FGDC-STD-001-1998`` or ``ISO-19115:2003``)."""
    key = (standard or "").strip().upper().replace("_", "-")
    if key in {"FGDC", "CSDGM"} or key.startswith("FGDC-STD-001"):
        return summarize_fgdc(text)
    if key in {"ISO", "ISO-19139"} or key.startswith("ISO-19115"):
        return summarize_iso(text)
    raise MetadataError("unsupported metadata standard; use FGDC-STD-001-1998 or ISO-19115:2003")


__all__ = [
    "MAX_DOCUMENT_CHARS",
    "MetadataError",
    "MetadataSummary",
    "TimePeriod",
    "normalize_date",
    "summarize",
    "summarize_fgdc",
    "summarize_iso",
]
