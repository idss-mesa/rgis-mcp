"""GSToRE record -> STAC 1.1.0 Item (pure, DESIGN.md D8 and section 6).

This module is the shared contract with rgis-stac: it imports only the Python stdlib (an
import-boundary test enforces this) so that it can move to an ``rgis-crosswalk`` package.
It makes no request and reads no file.

* ``hit`` is a raw GSToRE record: a search hit or a ``services.json`` body, which share the
  same 16 keys (RESEARCH.md E5, E12).
* ``clean`` is required: every string copied from the hit or the enrichment goes through it
  (the server passes ``rgis_mcp.sanitize.sanitize``, D11). Structural values (uuid,
  taxonomy, bbox, dates, EPSG codes, download URL parts) are validated instead and
  rendered by this module, never copied.
* No URL is copied from the hit. Download URLs are parsed with a strict pattern and
  rebuilt from ``base``; metadata, service and record URLs are built from the uuid.

:func:`profile` describes the mapping in machine-readable form
(``rgis://reference/stac-profile``).
"""

from __future__ import annotations

import calendar
import datetime as dt
import math
import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any, Literal

STAC_VERSION = "1.1.0"
#: Default ``base`` for rebuilt hrefs: GSToRE's host since early December 2026 (RESEARCH.md E29).
GSTORE_BASE = "https://gstore.edacnm.org/apps/rgis/"
PROJ_EXT = "https://stac-extensions.github.io/projection/v2.0.0/schema.json"
WEB_MAP_LINKS_EXT = "https://stac-extensions.github.io/web-map-links/v1.2.0/schema.json"
SCI_EXT = "https://stac-extensions.github.io/scientific/v1.0.0/schema.json"
#: Version of the mapping described by :func:`profile`; bump on any output change.
PROFILE_VERSION = "1.2.0"

#: Download URL prefixes accepted in a hit: the new host and its rgis.unm.edu/gstoredev
#: proxy, and the pre-move gstore.unm.edu and rgis.unm.edu/gstore (RESEARCH.md E2, E28, E29),
#: which serve the same API. Whatever the prefix, the asset href is rebuilt from ``base``.
#: Kept equal to ``rgis_mcp.gstore.endpoints.GSTORE_BASES`` (a test checks; D8 forbids
#: the import).
KNOWN_BASES: tuple[str, ...] = (
    GSTORE_BASE,
    "https://rgis.unm.edu/gstoredev/",
    "https://gstore.unm.edu/apps/rgis/",
    "https://rgis.unm.edu/gstore/",
)
TAXONOMIES: tuple[str, ...] = ("vector", "geoimage", "file")
#: Services a dataset type has when ``services[]`` lists no wms, wfs or wcs (RESEARCH.md E12).
DERIVED_SERVICES: dict[str, tuple[str, ...]] = {
    "vector": ("wms", "wfs"),
    "geoimage": ("wms", "wcs"),
    "file": (),
}
OGC_SERVICES: tuple[str, ...] = ("wms", "wfs", "wcs")
#: GetCapabilities versions used in the rebuilt service links.
OGC_VERSIONS: dict[str, str] = {"wms": "1.1.1", "wfs": "1.0.0", "wcs": "1.0.0"}
OGC_CAPABILITIES_TYPES: dict[str, str] = {
    "wms": "application/vnd.ogc.wms_xml",
    "wfs": "application/xml",
    "wcs": "application/xml",
}
#: Metadata standard (as GSToRE names it) -> asset key suffix, in output order.
METADATA_STANDARDS: dict[str, str] = {
    "FGDC-STD-001-1998": "fgdc",
    "ISO-19115:2003": "iso",
    "GSTORE": "gstore",
}
#: Standards whose ``.html`` page may serve as the ``describedby`` link, in order.
DESCRIBEDBY_STANDARDS: tuple[str, ...] = ("FGDC-STD-001-1998", "ISO-19115:2003")
TITLE_CHARS = 300
PROVIDER_NAME_CHARS = 300
EDAC_PROVIDER: dict[str, Any] = {
    "name": "Earth Data Analysis Center (EDAC), University of New Mexico",
    "description": "Hosts the New Mexico Resource Geographic Information System (RGIS).",
    "roles": ["host", "processor"],
    "url": "https://edac.unm.edu",
}
#: ``author`` values that name nobody.
_NO_AUTHOR = frozenset({"", "unknown", "none", "n/a", "na"})

DatetimeSource = Literal["metadata", "title", "name", "lastupdate"]

#: Structural patterns are ASCII-only (``re.A``) and used with ``fullmatch``: ``$`` would
#: accept a trailing newline, and Unicode digits would reach ``int()``.
_UUID_RE = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}", re.A)
_UUID_ANY = re.compile(
    r"[0-9A-Fa-f]{8}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{12}", re.A
)
_LASTUPDATE_RE = re.compile(r"(\d{4})(\d{2})(\d{2})", re.A)
_PARTIAL_DATE_RE = re.compile(r"(\d{4})(?:-(\d{2})(?:-(\d{2}))?)?", re.A)
_FORMAT_RE = re.compile(r"[a-z0-9]{1,12}", re.A)
_EPSG_TEXT_RE = re.compile(r"\d{1,6}", re.A)
_DOWNLOAD_NAME = r"(?P<name>[A-Za-z0-9][A-Za-z0-9_.\-]{0,199})"
_DOWNLOAD_TAIL = re.compile(
    r"datasets/(?P<uuid>[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})/"
    + _DOWNLOAD_NAME
    + r"\.(?P<kind>original|derived)\.(?P<ext>[a-z0-9]{1,12})",
    re.A,
)


class CrosswalkError(ValueError):
    """The record cannot be mapped: bad uuid, missing or invalid bbox, unknown taxonomy,
    no usable date, or malformed enrichment dates. :func:`to_item` raises nothing else
    for bad input."""


@dataclass(frozen=True)
class Enrichment:
    """What the server (or rgis-stac) learned beyond the record itself.

    ``start``/``end`` are the metadata time period as ``YYYY``, ``YYYY-MM`` or
    ``YYYY-MM-DD`` (a partial start means its first day, a partial end its last day; a
    lone start or end is a single date). ``temporal_reference`` is what that period
    refers to (FGDC ``<current>`` or the ISO equivalent): ``"publication date"`` demotes
    the period below the title and name (see :func:`profile` ``datetimeRules``); it is
    only compared, never copied. ``wms_layers`` are layer names from WMS
    GetCapabilities (D7). Every other string here is passed through ``clean`` by
    :func:`to_item`.
    """

    abstract: str | None = None
    start: str | None = None
    end: str | None = None
    temporal_source: Literal["fgdc", "iso"] | None = None
    originators: tuple[str, ...] = ()
    citation: str | None = None
    wms_layers: tuple[str, ...] = ()
    metadata_modified: str | None = None
    temporal_reference: str | None = None


# ---------------------------------------------------------------------- dates

#: Only this much of a title or name is scanned for dates (titles are about 300
#: characters); with the bounded patterns below, parsing is linear and cheap.
TITLE_SCAN_CHARS = 500
_DATE_FLAGS = re.I | re.A

_MONTHS: dict[str, int] = {}
for _i, _full in enumerate(calendar.month_name):
    if _full:
        _MONTHS[_full.lower()] = _i
        _MONTHS[_full[:3].lower()] = _i
_MONTHS["sept"] = 9
_MONTH = r"(?:" + "|".join(sorted(_MONTHS, key=len, reverse=True)) + r")\.?"
#: A year 1800..2100, not glued to letters, digits, a decimal point or a ratio colon.
#: A decade ("1970s", "1990's") is not a year: it gives no date rather than its first year.
_Y = r"(?<![0-9A-Za-z.:])(1[89]\d\d|20\d\d|2100)(?![0-9A-Za-z]|\.\d|'s(?![A-Za-z]))"
#: Every gap is bounded (``{0,3}``), so no pattern backtracks quadratically.
_YEAR_SEP = r"\s{0,3}(?:-|–|—|_|/|\bto\b|\bthrough\b|\bthru\b)\s{0,3}"
_MONTH_SEP = r"\s{0,3}(?:-|–|—|/|\bto\b|\bthrough\b|\bthru\b)\s{0,3}"
#: Between two month-year dates with no dash or 'to' ("July 2025 June 2026").
_MONTH_GAP = r"[\s_]{1,3}"
#: Between a month and its year: "November 2026", "July, 2025", "July_2025".
_GLUE = r"[\s_]{0,3},?[\s_]{0,3}"
#: Between a day and its year: "June 9, 2014".
_DAY_GLUE = r"\s{0,3},?\s{0,3}"
_M = r"(?<![A-Za-z])(" + _MONTH + r")(?![A-Za-z])"

_YEAR_RANGE = re.compile(_Y + _YEAR_SEP + _Y, _DATE_FLAGS)
_MONTH_YEAR_RANGE = re.compile(_M + _GLUE + _Y + _MONTH_SEP + _M + _GLUE + _Y, _DATE_FLAGS)
_MONTH_YEAR_PAIR = re.compile(_M + _GLUE + _Y + _MONTH_GAP + _M + _GLUE + _Y, _DATE_FLAGS)
_MONTH_RANGE = re.compile(_M + _MONTH_SEP + _M + _GLUE + _Y, _DATE_FLAGS)
_MONTH_DAY_YEAR = re.compile(_M + r"\s{1,3}(\d{1,2})(?:st|nd|rd|th)?" + _DAY_GLUE + _Y, _DATE_FLAGS)
_DAY_MONTH_YEAR = re.compile(r"(?<![0-9A-Za-z])(\d{1,2})\s{1,3}" + _M + _DAY_GLUE + _Y, _DATE_FLAGS)
_ISO_DAY = re.compile(r"(?<![0-9A-Za-z.:])(\d{4})-(\d{2})-(\d{2})(?![0-9A-Za-z])", re.A)
_COMPACT_DAY = re.compile(r"(?<![0-9A-Za-z.:])(\d{4})(\d{2})(\d{2})(?![0-9A-Za-z])", re.A)
_MONTH_YEAR = re.compile(_M + _GLUE + _Y, _DATE_FLAGS)
_BARE_YEAR = re.compile(_Y, re.A)
#: The lenient pass: a day or year glued to letters ("TY2021", "soils1914",
#: "TADDsigns20150723") but never to digits; a year followed by a unit is a measure.
_LOOSE_DAY = re.compile(r"(?<![0-9.:])(\d{4})(\d{2})(\d{2})(?![0-9])", re.A)
_LOOSE_YEAR = re.compile(
    r"(?<![0-9.:])(1[89]\d\d|20\d\d)(?![0-9]|\.\d)(?!(?:m|mm|cm|km|ft|mi|in|yd)(?![A-Za-z]))"
    r"(?!'?s(?![A-Za-z]))",
    _DATE_FLAGS,
)
#: A year that bounds an open period ("before 1844", "since 1990", "1900-present"): the
#: title then names no definite date, and the name is not consulted either.
_YEAR_DIGITS = r"(?<![0-9])(?:1[89]\d\d|20\d\d|2100)(?![0-9])"
_OPEN_ENDED = re.compile(
    r"(?<![A-Za-z])(?:before|after|since|pre|post|prior\s{1,3}to|circa|ca\.)[\s\-_]{0,3}"
    + _YEAR_DIGITS
    + r"|"
    + _YEAR_DIGITS
    + r"\s{0,3}(?:-|–|—|_|\bto\b|\bthrough\b|\bthru\b)\s{0,3}(?:present|current|ongoing)"
    + r"(?![A-Za-z])",
    _DATE_FLAGS,
)
#: Removed before parsing: uuids, CRS and datum codes (EPSG:2100 is not the year 2100).
_NOT_DATES = (
    _UUID_ANY,
    re.compile(
        r"(?<![A-Za-z])(?:EPSG|ESRI|SRID|CRS|NAD|WGS|NAVD|NGVD)[\s:_\-]{0,3}\d+", _DATE_FLAGS
    ),
)
#: :func:`_title_span` result for a title that bounds an open period.
_OPEN: Literal["open"] = "open"


def _year_ok(year: int) -> bool:
    return 1800 <= year <= 2100


def _day(year: int, month: int, day: int) -> dt.date | None:
    if not _year_ok(year):
        return None
    try:
        return dt.date(year, month, day)
    except ValueError:
        return None


def _month_end(year: int, month: int) -> dt.date:
    return dt.date(year, month, calendar.monthrange(year, month)[1])


def _span(start: dt.date, end: dt.date) -> tuple[str, str] | None:
    return (start.isoformat(), end.isoformat()) if start <= end else None


def _month(text: str) -> int:
    # The patterns are ASCII-only, so a matched month name is always a key.
    return _MONTHS[text.lower().rstrip(".")]


def _year_span(year: int) -> tuple[str, str]:
    return dt.date(year, 1, 1).isoformat(), dt.date(year, 12, 31).isoformat()


def _title_span(text: str) -> tuple[str, str] | Literal["open"] | None:
    """:func:`parse_title_dates`, but ``"open"`` for an open-ended or qualified year."""
    text = text[:TITLE_SCAN_CHARS]
    for pattern in _NOT_DATES:
        text = pattern.sub(" ", text)
    if _OPEN_ENDED.search(text):
        return _OPEN

    # A range written backwards ("2010-2000", "December-July 2023") is ambiguous: None.
    reversed_range = False
    for m in _YEAR_RANGE.finditer(text):
        y1, y2 = int(m.group(1)), int(m.group(2))
        if y1 <= y2:
            return dt.date(y1, 1, 1).isoformat(), dt.date(y2, 12, 31).isoformat()
        reversed_range = True

    for m in _MONTH_YEAR_RANGE.finditer(text):
        start = dt.date(int(m.group(2)), _month(m.group(1)), 1)
        span = _span(start, _month_end(int(m.group(4)), _month(m.group(3))))
        if span:
            return span
        reversed_range = True

    for m in _MONTH_RANGE.finditer(text):
        year = int(m.group(3))
        m1, m2 = _month(m.group(1)), _month(m.group(2))
        if m1 <= m2:
            return dt.date(year, m1, 1).isoformat(), _month_end(year, m2).isoformat()
        reversed_range = True
    if reversed_range:
        return None

    # Two month-years side by side ("July 2025 June 2026"): a range only when forward.
    for m in _MONTH_YEAR_PAIR.finditer(text):
        start = dt.date(int(m.group(2)), _month(m.group(1)), 1)
        span = _span(start, _month_end(int(m.group(4)), _month(m.group(3))))
        if span:
            return span

    days: list[tuple[int, dt.date | None]] = []
    for m in _MONTH_DAY_YEAR.finditer(text):
        days.append((m.start(), _day(int(m.group(3)), _month(m.group(1)), int(m.group(2)))))
    for m in _DAY_MONTH_YEAR.finditer(text):
        days.append((m.start(), _day(int(m.group(3)), _month(m.group(2)), int(m.group(1)))))
    for pattern in (_ISO_DAY, _COMPACT_DAY):
        for m in pattern.finditer(text):
            days.append((m.start(), _day(int(m.group(1)), int(m.group(2)), int(m.group(3)))))
    found = sorted((pos, day) for pos, day in days if day is not None)
    if found:
        # The leftmost valid day in the text.
        return found[0][1].isoformat(), found[0][1].isoformat()

    # A month, or a bare year, only when the text names exactly one distinct year.
    years = {int(m.group(1)) for m in _BARE_YEAR.finditer(text)}
    month_year = _MONTH_YEAR.search(text)
    if month_year and len(years) == 1:
        year, month = int(month_year.group(2)), _month(month_year.group(1))
        return dt.date(year, month, 1).isoformat(), _month_end(year, month).isoformat()
    if years:
        return _year_span(years.pop()) if len(years) == 1 else None

    # Lenient pass: a day or year glued to letters, still exactly one distinct year.
    for m in _LOOSE_DAY.finditer(text):
        day = _day(int(m.group(1)), int(m.group(2)), int(m.group(3)))
        if day is not None:
            return day.isoformat(), day.isoformat()
    loose = {int(m.group(1)) for m in _LOOSE_YEAR.finditer(text)}
    return _year_span(loose.pop()) if len(loose) == 1 else None


def parse_title_dates(text: str) -> tuple[str, str] | None:
    """The time span a title or dataset name names, as ISO ``(start, end)`` dates.

    Only the first 500 characters are scanned. Tried in this order; the first kind that
    matches wins (its first match):

    0. a year that bounds an open period (``before 1844``, ``since 1990``, ``circa
       1931``, ``1900-present``, ``(2020 - Current)``) means no definite date: ``None``;
    1. a year range: ``1971-2000``, ``(Annual/1971-2000)``, ``1971_2000``;
    2. a month-year range: ``July 2022 - June 2023``;
    3. a month range in one year: ``July-December 2023``;
    4. two month-years side by side, forward only: ``July 2025 June 2026``;
    5. one day: ``June 9, 2014``, ``9 June 2014``, ``2014-06-09``, ``20140609``
       (``m_3510659_sw_13_1_20140609``);
    6. a month: ``November 2026``, ``December 2021 Version``, ``July_2025``;
    7. a bare year: ``2024 NAIP``, ``2020 Census``;
    8. only when no year was found so far, a day or year glued to letters (but not to
       digits): ``TADDsigns20150723``, ``TY2021``, ``soils1914``, ``naip_nm_2016qq``;
       a year followed by a unit (``2000m``, ``2000ft``) is a measure, not a year.

    Rules 6 to 8 apply only when the text names exactly one distinct year (several are
    ambiguous, so ``None``). A range written backwards (``2010-2000``,
    ``December-July 2023``) gives ``None``.

    Years are 1800..2100 and days valid calendar dates. Uuids, EPSG/datum codes, quad
    codes (``35106-A6``, ``3510659``), numbers glued to digits and ``1:2000``-style
    ratios are never read as dates.
    """
    if not isinstance(text, str) or not text:
        return None
    try:
        span = _title_span(text)
    except (KeyError, ValueError, OverflowError):  # defence in depth: never raise
        return None
    return None if span == _OPEN else span


def _partial_date(value: Any, *, end: bool, label: str) -> dt.date:
    """``YYYY``/``YYYY-MM``/``YYYY-MM-DD`` -> a date (first or last day of a partial)."""
    m = _PARTIAL_DATE_RE.fullmatch(value.strip()) if isinstance(value, str) else None
    if not m:
        raise CrosswalkError(f"enrichment {label} {value!r} is not an ISO date")
    year = int(m.group(1))
    month = int(m.group(2)) if m.group(2) else (12 if end else 1)
    if not _year_ok(year) or not 1 <= month <= 12:
        raise CrosswalkError(f"enrichment {label} {value!r} is out of range")
    if m.group(3):
        day = _day(year, month, int(m.group(3)))
        if day is None:
            raise CrosswalkError(f"enrichment {label} {value!r} is not a calendar date")
        return day
    return _month_end(year, month) if end else dt.date(year, month, 1)


def _lastupdate(value: Any) -> dt.date | None:
    m = _LASTUPDATE_RE.fullmatch(value) if isinstance(value, str) else None
    return _day(int(m.group(1)), int(m.group(2)), int(m.group(3))) if m else None


def _rfc3339(value: Any) -> str | None:
    """An ISO 8601 timestamp or date as RFC 3339 UTC (``...Z``); ``None`` if unusable."""
    if not isinstance(value, str) or not value.strip():
        return None
    text = value.strip()
    try:
        if len(text) == 10:
            stamp = dt.datetime.combine(dt.date.fromisoformat(text), dt.time(), dt.UTC)
        else:
            stamp = dt.datetime.fromisoformat(text)
        if stamp.tzinfo is None:
            stamp = stamp.replace(tzinfo=dt.UTC)
        # Out-of-range offsets ("0001-01-01T00:00:00+01:00") overflow here.
        stamp = stamp.astimezone(dt.UTC)
    except (ValueError, OverflowError):
        return None
    if not _year_ok(stamp.year):
        return None
    return stamp.strftime("%Y-%m-%dT%H:%M:%SZ")


def _start(day: dt.date) -> str:
    return f"{day.isoformat()}T00:00:00Z"


def _end(day: dt.date) -> str:
    return f"{day.isoformat()}T23:59:59Z"


_Times = tuple[dict[str, Any], DatetimeSource]


def _period(first: dt.date, last: dt.date, source: DatetimeSource) -> _Times:
    return {
        "datetime": None,
        "start_datetime": _start(first),
        "end_datetime": _end(last),
    }, source


def _metadata_times(enrichment: Enrichment | None) -> _Times | None:
    """The enrichment's metadata time period, validated; ``None`` if it has none."""
    if enrichment is None or not (enrichment.start or enrichment.end):
        return None
    given_start = enrichment.start or enrichment.end
    given_end = enrichment.end or enrichment.start
    first = _partial_date(given_start, end=False, label="start")
    last = _partial_date(given_end, end=True, label="end")
    if first > last:
        raise CrosswalkError("enrichment start is after its end")
    # One full date stays one instant, not a day-long range.
    full = all(isinstance(v, str) and len(v.strip()) == 10 for v in (given_start, given_end))
    if full and first == last:
        return {"datetime": _start(first)}, "metadata"
    return _period(first, last, "metadata")


def _text_times(hit: Mapping[str, Any]) -> _Times | None:
    """Dates parsed from the description, then the name (an open-ended title stops it)."""
    fields: tuple[tuple[str, DatetimeSource], ...] = (("description", "title"), ("name", "name"))
    for field, label in fields:
        raw = hit.get(field)
        if not isinstance(raw, str) or not raw:
            continue
        parsed = _title_span(raw)
        if parsed == _OPEN:
            return None
        if parsed:
            first, last = dt.date.fromisoformat(parsed[0]), dt.date.fromisoformat(parsed[1])
            if first == last:
                return {"datetime": _start(first)}, label
            return _period(first, last, label)
    return None


def _is_publication_date(reference: Any) -> bool:
    return isinstance(reference, str) and "".join(reference.split()).lower() == "publicationdate"


def _datetimes(
    hit: Mapping[str, Any], enrichment: Enrichment | None
) -> tuple[dict[str, Any], DatetimeSource, bool]:
    """``datetime`` (or the start/end pair), where it came from (E26), and whether it is
    a metadata period that only gives the publication date."""
    from_metadata = _metadata_times(enrichment)
    publication = enrichment is not None and _is_publication_date(enrichment.temporal_reference)
    if from_metadata is not None and not publication:
        return (*from_metadata, False)
    from_text = _text_times(hit)
    if from_text is not None:
        return (*from_text, False)
    if from_metadata is not None:
        return (*from_metadata, True)
    added = _lastupdate(hit.get("lastupdate"))
    if added is None:
        raise CrosswalkError("the record has no usable date (lastupdate is not YYYYMMDD)")
    return {"datetime": _start(added)}, "lastupdate", False


# ---------------------------------------------------------------------- identity, space


def _uuid(hit: Mapping[str, Any]) -> str:
    value = hit.get("uuid")
    if not (isinstance(value, str) and _UUID_RE.fullmatch(value)):
        raise CrosswalkError("the record has no valid uuid")
    return value


def _taxonomy(hit: Mapping[str, Any]) -> str:
    value = hit.get("taxonomy")
    if value not in TAXONOMIES:
        raise CrosswalkError(f"unknown taxonomy (expected one of {', '.join(TAXONOMIES)})")
    return str(value)


def _bbox(hit: Mapping[str, Any]) -> list[float]:
    spatial = hit.get("spatial")
    raw = spatial.get("bbox") if isinstance(spatial, Mapping) else None
    if not isinstance(raw, (list, tuple)) or len(raw) != 4:
        raise CrosswalkError("the record has no spatial.bbox of four numbers")
    if any(isinstance(v, bool) or not isinstance(v, (int, float)) for v in raw):
        raise CrosswalkError("spatial.bbox must hold numbers")
    try:
        west, south, east, north = (float(v) for v in raw)
    except OverflowError as exc:  # an int too large for a float
        raise CrosswalkError("spatial.bbox must be finite") from exc
    if not all(math.isfinite(v) for v in (west, south, east, north)):
        raise CrosswalkError("spatial.bbox must be finite")
    if not (-180.0 <= west < east <= 180.0 and -90.0 <= south < north <= 90.0):
        raise CrosswalkError("spatial.bbox must be WGS84 west,south,east,north with area")
    return [west, south, east, north]


def _polygon(bbox: list[float]) -> dict[str, Any]:
    """The bbox as a GeoJSON Polygon, counter-clockwise exterior ring (RFC 7946)."""
    w, s, e, n = bbox
    return {"type": "Polygon", "coordinates": [[[w, s], [e, s], [e, n], [w, n], [w, s]]]}


def _epsg(hit: Mapping[str, Any]) -> int | None:
    spatial = hit.get("spatial")
    value = spatial.get("epsg") if isinstance(spatial, Mapping) else None
    if isinstance(value, str) and _EPSG_TEXT_RE.fullmatch(value.strip()):
        value = int(value.strip())
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    return value if 1024 <= value <= 32767 else None


# ---------------------------------------------------------------------- text


def _text(clean: Callable[[str], str], value: Any, limit: int | None = None) -> str:
    if not isinstance(value, str) or not value.strip():
        return ""
    out = clean(value).strip()
    return out[:limit].rstrip() if limit is not None else out


def _categories(hit: Mapping[str, Any], clean: Callable[[str], str]) -> list[str]:
    out: list[str] = []
    raw = hit.get("categories")
    for cat in raw if isinstance(raw, list) else ():
        if not isinstance(cat, Mapping):
            continue
        parts = [_text(clean, cat.get(k), 120) for k in ("theme", "subtheme", "groupname")]
        label = " > ".join(p for p in parts if p)
        if label and label not in out:
            out.append(label)
    return out


def _providers(
    hit: Mapping[str, Any], clean: Callable[[str], str], enrichment: Enrichment | None
) -> list[dict[str, Any]]:
    names: list[str] = []
    sources: tuple[Any, ...] = enrichment.originators if enrichment else ()
    if not any(isinstance(s, str) and s.strip() for s in sources):
        author = hit.get("author")
        is_named = isinstance(author, str) and author.strip().lower() not in _NO_AUTHOR
        sources = (author,) if is_named else ()
    for source in sources:
        name = _text(clean, source, PROVIDER_NAME_CHARS)
        if name and name not in names:
            names.append(name)
    providers = [dict(EDAC_PROVIDER, roles=list(EDAC_PROVIDER["roles"]))]
    providers += [{"name": name, "roles": ["producer"]} for name in names]
    return providers


# ---------------------------------------------------------------------- assets, links


def _keyed_urls(value: Any) -> list[tuple[str, Any]]:
    """``[{"zip": url, "shp": url}, {"wms": url}]`` -> ``[(key, url), ...]``."""
    out: list[tuple[str, Any]] = []
    for item in value if isinstance(value, list) else ():
        if isinstance(item, Mapping):
            out.extend((k, v) for k, v in item.items() if isinstance(k, str))
    return out


def _downloads(hit: Mapping[str, Any], uuid: str, base: str) -> dict[str, dict[str, Any]]:
    """Download assets rebuilt from ``base``; a URL that fails the pattern is dropped."""
    found: dict[tuple[str, str], str] = {}
    for key, url in _keyed_urls(hit.get("downloads")):
        if not isinstance(url, str) or not _FORMAT_RE.fullmatch(key):
            continue
        tail = next((url[len(b) :] for b in KNOWN_BASES if url.startswith(b)), None)
        m = _DOWNLOAD_TAIL.fullmatch(tail) if tail is not None else None
        if m is None or m.group("uuid") != uuid or m.group("ext") != key:
            continue
        found.setdefault((m.group("kind"), m.group("ext")), m.group("name"))
    originals = sorted(ext for kind, ext in found if kind == "original")
    derived = sorted(ext for kind, ext in found if kind == "derived")
    assets: dict[str, dict[str, Any]] = {}
    for kind, exts in (("original", originals), ("derived", derived)):
        for ext in exts:
            key = "original" if kind == "original" and len(originals) == 1 else f"{kind}-{ext}"
            name = found[(kind, ext)]
            what = "Original data" if kind == "original" else "Derived copy"
            assets[key] = {
                "href": f"{base}datasets/{uuid}/{name}.{kind}.{ext}",
                "type": "application/zip",
                "title": f"{what} (zip archive)"
                if ext == "zip"
                else f"{what} ({ext.upper()} in a zip archive)",
                "roles": ["data"],
                "rgis:inner_format": ext,
            }
    return assets


def _metadata_standards(hit: Mapping[str, Any]) -> list[str]:
    listed = {key for key, _ in _keyed_urls(hit.get("metadata"))}
    return [s for s in METADATA_STANDARDS if s in listed]


def _metadata_assets(standards: list[str], uuid: str, base: str) -> dict[str, dict[str, Any]]:
    return {
        f"metadata-{METADATA_STANDARDS[s]}": {
            "href": f"{base}datasets/{uuid}/metadata/{s}.xml",
            "type": "application/xml",
            "title": f"{s} metadata",
            "roles": ["metadata"],
        }
        for s in standards
    }


def _services(hit: Mapping[str, Any], taxonomy: str) -> tuple[list[str], bool]:
    """OGC services the hit lists, or those its type implies when it lists no wms, wfs or
    wcs (E12; the same rule as ``rgis_get_dataset``'s ``services``)."""
    keys = {key.lower() for key, _ in _keyed_urls(hit.get("services"))}
    listed = [s for s in OGC_SERVICES if s in keys]
    if listed:
        return listed, False
    return list(DERIVED_SERVICES[taxonomy]), True


def _links(
    uuid: str,
    base: str,
    services: list[str],
    derived: bool,
    layers: list[str],
    standards: list[str],
) -> list[dict[str, Any]]:
    links: list[dict[str, Any]] = []
    for service in services:
        endpoint = f"{base}datasets/{uuid}/services/ogc/{service}"
        if service == "wms" and layers:
            link: dict[str, Any] = {
                "rel": "wms",
                "href": endpoint,
                "type": "image/png",
                "title": "WMS 1.1.1 (EPSG:4326)",
                "wms:layers": list(layers),
            }
        else:
            version = OGC_VERSIONS[service]
            link = {
                "rel": f"rgis:{service}",
                "href": (
                    f"{endpoint}?SERVICE={service.upper()}&REQUEST=GetCapabilities"
                    f"&VERSION={version}"
                ),
                "type": OGC_CAPABILITIES_TYPES[service],
                "title": f"{service.upper()} {version} GetCapabilities",
            }
        if derived:
            link["rgis:derived"] = True
        links.append(link)
    page = next((s for s in DESCRIBEDBY_STANDARDS if s in standards), None)
    if page is not None:
        links.append(
            {
                "rel": "describedby",
                "href": f"{base}datasets/{uuid}/metadata/{page}.html",
                "type": "text/html",
                "title": f"{page} metadata",
            }
        )
    links.append(
        {
            "rel": "via",
            "href": f"{base}datasets/{uuid}/services.json",
            "type": "application/json",
            "title": "GSToRE record",
        }
    )
    return links


# ---------------------------------------------------------------------- item


def to_item(
    hit: Mapping[str, Any],
    *,
    clean: Callable[[str], str],
    enrichment: Enrichment | None = None,
    base: str = GSTORE_BASE,
) -> dict[str, Any]:
    """Map one GSToRE record to a STAC 1.1.0 Item (a JSON-ready dict; see :func:`profile`).

    Raises :class:`CrosswalkError` (and nothing else) for a record that cannot be mapped.
    """
    try:
        return _to_item(hit, clean=clean, enrichment=enrichment, base=base)
    except CrosswalkError:
        raise
    except (KeyError, IndexError, TypeError, ValueError, OverflowError) as exc:
        # Defence in depth: a hostile record must not escape as another exception.
        raise CrosswalkError(f"the record cannot be mapped ({type(exc).__name__})") from exc


def _to_item(
    hit: Mapping[str, Any],
    *,
    clean: Callable[[str], str],
    enrichment: Enrichment | None,
    base: str,
) -> dict[str, Any]:
    if not isinstance(hit, Mapping):
        raise CrosswalkError("the record is not a JSON object")
    if not (isinstance(base, str) and base.startswith("https://") and base.endswith("/")):
        raise CrosswalkError("base must be an https URL ending in '/'")
    uuid = _uuid(hit)
    taxonomy = _taxonomy(hit)
    bbox = _bbox(hit)
    times, time_source, publication_only = _datetimes(hit, enrichment)
    extensions: set[str] = set()

    props: dict[str, Any] = {}
    title = _text(clean, hit.get("description"), TITLE_CHARS) or _text(
        clean, hit.get("name"), TITLE_CHARS
    )
    if title:
        props["title"] = title
    abstract = _text(clean, enrichment.abstract) if enrichment else ""
    if abstract:
        props["description"] = abstract
    props.update(times)
    modified = hit.get("metadata-modified")
    updated = _rfc3339(enrichment.metadata_modified if enrichment else None) or _rfc3339(
        modified.get("all") if isinstance(modified, Mapping) else None
    )
    if updated:
        props["updated"] = updated
    props["license"] = "other"
    props["providers"] = _providers(hit, clean, enrichment)
    epsg = _epsg(hit)
    if taxonomy == "geoimage" and epsg is not None:
        props["proj:code"] = f"EPSG:{epsg}"
        extensions.add(PROJ_EXT)
    citation = _text(clean, enrichment.citation) if enrichment else ""
    if citation:
        props["sci:citation"] = citation
        extensions.add(SCI_EXT)
    props["rgis:datetime_source"] = time_source
    if time_source == "metadata" and enrichment and enrichment.temporal_source in ("fgdc", "iso"):
        props["rgis:temporal_metadata"] = enrichment.temporal_source
    if publication_only:
        props["rgis:temporal_reference"] = "publication date"
    props["rgis:license_status"] = "unverified"
    name = _text(clean, hit.get("name"), 200)
    if name:
        props["rgis:name"] = name
    props["rgis:taxonomy"] = taxonomy
    added = _lastupdate(hit.get("lastupdate"))
    if added is not None:
        props["rgis:added"] = added.isoformat()
    props["rgis:categories"] = _categories(hit, clean)
    if taxonomy == "vector" and epsg is not None:
        props["rgis:serving_epsg"] = epsg

    standards = _metadata_standards(hit)
    assets = _downloads(hit, uuid, base)
    assets.update(_metadata_assets(standards, uuid, base))
    if taxonomy == "vector":
        assets["attributes"] = {
            "href": f"{base}datasets/{uuid}/attributes.json",
            "type": "application/json",
            "title": "Attribute (field) list",
            "roles": ["metadata"],
        }

    services, derived = _services(hit, taxonomy)
    layers: list[str] = []
    for layer in enrichment.wms_layers if enrichment else ():
        text = _text(clean, layer, 200)
        if text and text not in layers:
            layers.append(text)
    if "wms" not in services:
        layers = []
    if layers:
        extensions.add(WEB_MAP_LINKS_EXT)
    links = _links(uuid, base, services, derived, layers, standards)

    return {
        "type": "Feature",
        "stac_version": STAC_VERSION,
        "stac_extensions": sorted(extensions),
        "id": uuid,
        "bbox": bbox,
        "geometry": _polygon(bbox),
        "properties": props,
        "links": links,
        "assets": assets,
    }


def profile(base: str = GSTORE_BASE) -> dict[str, Any]:
    """The mapping :func:`to_item` implements, machine-readable (``stac-profile``).

    ``base`` is the base hrefs are rebuilt from (the server passes its configured one).
    """
    return {
        "profileVersion": PROFILE_VERSION,
        "stacVersion": STAC_VERSION,
        "source": "GSToRE v3 record (search hit or datasets/{uuid}/services.json)",
        "base": base,
        "acceptedBases": list(KNOWN_BASES),
        "extensions": {
            "projection": {
                "url": PROJ_EXT,
                "when": "geoimage records with a plausible spatial.epsg (1024..32767)",
            },
            "web-map-links": {
                "url": WEB_MAP_LINKS_EXT,
                "when": "WMS layer names from GetCapabilities are known (enrichment)",
            },
            "scientific": {"url": SCI_EXT, "when": "a citation is known (enrichment)"},
            "declared": "only extensions actually used, sorted",
        },
        "id": "uuid (lower-case canonical uuid, validated)",
        "bbox": "spatial.bbox (WGS84 west,south,east,north; finite, west<east, south<north)",
        "geometry": "the bbox as a Polygon, counter-clockwise exterior ring (RFC 7946)",
        "properties": {
            "title": f"description, cleaned and cut to {TITLE_CHARS} characters; else name",
            "description": "enrichment abstract (FGDC or ISO metadata), cleaned; else absent",
            "datetime": (
                "single date as T00:00:00Z, or null with start_datetime (T00:00:00Z) and "
                "end_datetime (T23:59:59Z); see datetimeRules"
            ),
            "updated": "enrichment metadata_modified, else metadata-modified.all (RFC 3339 UTC)",
            "license": "other",
            "providers": (
                "EDAC (host, processor), then each enrichment originator as producer; "
                "without originators, the record's author as producer unless empty or "
                "'Unknown'"
            ),
            "proj:code": (
                "geoimage only: EPSG:<spatial.epsg>. Never for vector: spatial.epsg is the "
                "serving CRS there (E24); rgis-stac sets it from the metadata CRS"
            ),
            "sci:citation": "enrichment citation, cleaned",
            "rgis:datetime_source": "metadata | title | name | lastupdate",
            "rgis:temporal_metadata": "fgdc | iso, when rgis:datetime_source is metadata",
            "rgis:temporal_reference": (
                "'publication date', when the datetime is a metadata period that only gives "
                "the publication date (used because the title and name name no date)"
            ),
            "rgis:license_status": "unverified (D10)",
            "rgis:name": "name (the dataset file or layer name), cleaned",
            "rgis:taxonomy": "vector | geoimage | file",
            "rgis:added": "lastupdate as YYYY-MM-DD (date added or republished, E26)",
            "rgis:categories": (
                "'theme > subtheme > groupname' per category, empty parts dropped, "
                "duplicates removed (legacy and noisy, E10)"
            ),
            "rgis:serving_epsg": "vector only: spatial.epsg, the CRS GSToRE serves (E24)",
        },
        "datetimeRules": [
            "1. enrichment start/end (metadata time period; YYYY, YYYY-MM or YYYY-MM-DD; "
            "partial start = first day, partial end = last day): one full date -> datetime, "
            "else start_datetime/end_datetime",
            "2. dates parsed from the description, then from the name (parse_title_dates); "
            "a description that bounds an open period (before 1844, 1900-present) names no "
            "date and the name is not consulted",
            "3. lastupdate (YYYYMMDD) as datetime",
            "a metadata period whose reference (FGDC current, enrichment "
            "temporal_reference) is 'publication date' (case and spaces ignored) is not "
            "content time: it moves after rule 2 (description, name, then that period with "
            "rgis:temporal_reference 'publication date', then lastupdate)",
        ],
        "titleDatePatterns": [
            f"only the first {TITLE_SCAN_CHARS} characters are scanned",
            "open-ended or qualified year (before/after/since/pre/post/prior to/circa/ca. "
            "YEAR, YEAR-present/current/ongoing): no date",
            "year range: 1971-2000, (Annual/1971-2000), 1971_2000",
            "month-year range: July 2022 - June 2023",
            "month range: July-December 2023",
            "month-year pair, forward only: July 2025 June 2026, July_2025_June_2026",
            "day: June 9, 2014 | 9 June 2014 | 2014-06-09 | 20140609",
            "month, only when exactly one distinct year is named: November 2026, July_2025",
            "bare year, only when exactly one distinct year is named: 2024 NAIP",
            "lenient fallback, only when no year was found above: a day (YYYYMMDD) or year "
            "glued to letters but not digits (TADDsigns20150723, TY2021, soils1914), "
            "exactly one distinct year; a year followed by a unit (2000m, 2000ft) is ignored",
            "years 1800..2100; uuids, EPSG/datum codes, quad codes and ratios ignored",
            "a range written backwards is ambiguous: no date",
        ],
        "assets": {
            "original": ("the single original download ('original-<ext>' when there are several)"),
            "derived-<ext>": "each derived download",
            "downloadRules": (
                "type application/zip (every GSToRE download is a zip, E18), roles [data], "
                "rgis:inner_format = the format key; the hit URL must match "
                "<accepted base>datasets/<uuid>/<name>.<original|derived>.<ext> with the "
                "record's uuid "
                "and ext equal to its key, and the href is rebuilt from base; anything else "
                "is dropped"
            ),
            "metadata-fgdc": "datasets/<uuid>/metadata/FGDC-STD-001-1998.xml, if listed",
            "metadata-iso": "datasets/<uuid>/metadata/ISO-19115:2003.xml, if listed",
            "metadata-gstore": "datasets/<uuid>/metadata/GSTORE.xml, if listed",
            "attributes": "datasets/<uuid>/attributes.json, vector only",
            "order": "originals, derived (each by ext), metadata (fgdc, iso, gstore), attributes",
        },
        "links": {
            "wms": (
                "web-map-links: datasets/<uuid>/services/ogc/wms, type image/png, "
                "wms:layers from GetCapabilities (D7); only when layers are known"
            ),
            "rgis:wms": "WMS 1.1.1 GetCapabilities, when layers are not known",
            "rgis:wfs": "WFS 1.0.0 GetCapabilities",
            "rgis:wcs": "WCS 1.0.0 GetCapabilities",
            "serviceRules": (
                "the wms/wfs/wcs services the record lists; when services[] lists none of "
                "them (empty, missing or other keys only), those its type implies (vector: "
                "wms, wfs; geoimage: wms, wcs; file: none), flagged rgis:derived (E12), the "
                "same rule as rgis_get_dataset; WMS layers attach only when wms is among them"
            ),
            "describedby": "FGDC (else ISO) metadata .html page, if listed",
            "via": "datasets/<uuid>/services.json",
            "self": "not emitted (no stable item URL yet)",
            "order": "wms, wfs, wcs, describedby, via",
        },
        "text": (
            "every string copied from the record or the enrichment passes through clean() "
            "(the server's sanitize, D11); URLs are never copied from the record"
        ),
        "errors": (
            "CrosswalkError (and no other exception) for a bad uuid, a missing or invalid "
            "bbox, an unknown taxonomy, no usable date, malformed enrichment dates, or any "
            "other unmappable value"
        ),
    }


__all__ = [
    "GSTORE_BASE",
    "PROFILE_VERSION",
    "PROJ_EXT",
    "SCI_EXT",
    "STAC_VERSION",
    "WEB_MAP_LINKS_EXT",
    "CrosswalkError",
    "Enrichment",
    "parse_title_dates",
    "profile",
    "to_item",
]
