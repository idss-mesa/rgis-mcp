"""Compact dataset records: what rgis-mcp keeps from a GSToRE search hit (pure).

A search hit (RESEARCH.md E5) carries about 16 keys, most of them URLs that can be rebuilt
from the uuid. :class:`DatasetRecord` keeps the fields discovery needs: identity, title,
type, dates, WGS84 box, category triples, services, download formats and metadata
standards. It is what the D13 local index stores, what its bundled snapshot holds, and
what ``rgis_search_datasets`` renders.

Every upstream string passes through :func:`rgis_mcp.sanitize.sanitize` (D11).
"""

from __future__ import annotations

import math
import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from rgis_mcp.sanitize import sanitize
from rgis_mcp.textutil import fold

UUID_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")
_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.\-]{0,199}$")
_DATE_RE = re.compile(r"^\d{8}$")
TITLE_CHARS = 300
#: GSToRE ``taxonomy`` values and the ``data_type`` words agents use for them.
TAXONOMY_TO_TYPE: dict[str, str] = {"vector": "vector", "geoimage": "imagery", "file": "file"}
TYPE_TO_TAXONOMY: dict[str, str] = {v: k for k, v in TAXONOMY_TO_TYPE.items()}

Bbox = tuple[float, float, float, float]


@dataclass(frozen=True)
class DatasetRecord:
    uuid: str
    name: str
    title: str
    taxonomy: str
    #: ``lastupdate`` as ``YYYYMMDD``: when the dataset was added or republished (E26).
    added: str | None
    #: ``metadata-modified.all`` (ISO 8601), when present.
    modified: str | None
    bbox: Bbox | None
    epsg: int | None
    #: ``(theme, subtheme, groupname)`` triples (legacy categories; noisy, E10).
    categories: tuple[tuple[str, str, str], ...]
    services: tuple[str, ...]
    formats: tuple[str, ...]
    metadata: tuple[str, ...]
    author: str | None

    @property
    def data_type(self) -> str:
        return TAXONOMY_TO_TYPE.get(self.taxonomy, self.taxonomy)

    def to_compact(self) -> dict[str, Any]:
        """JSON form used by the snapshot and the disk cache."""
        return {
            "uuid": self.uuid,
            "name": self.name,
            "title": self.title,
            "taxonomy": self.taxonomy,
            "added": self.added,
            "modified": self.modified,
            "bbox": list(self.bbox) if self.bbox else None,
            "epsg": self.epsg,
            "categories": [list(c) for c in self.categories],
            "services": list(self.services),
            "formats": list(self.formats),
            "metadata": list(self.metadata),
            "author": self.author,
        }

    @classmethod
    def from_compact(cls, row: Mapping[str, Any]) -> DatasetRecord:
        bbox = row.get("bbox")
        return cls(
            uuid=str(row["uuid"]),
            name=str(row["name"]),
            title=str(row.get("title") or ""),
            taxonomy=str(row["taxonomy"]),
            added=row.get("added"),
            modified=row.get("modified"),
            bbox=_bbox(bbox),
            epsg=row.get("epsg"),
            categories=tuple(
                (str(c[0]), str(c[1]), str(c[2])) for c in row.get("categories") or ()
            ),
            services=tuple(row.get("services") or ()),
            formats=tuple(row.get("formats") or ()),
            metadata=tuple(row.get("metadata") or ()),
            author=row.get("author"),
        )


def _clean(value: Any, limit: int = TITLE_CHARS) -> str:
    return sanitize(value)[:limit] if isinstance(value, str) else ""


def _bbox(value: Any) -> Bbox | None:
    if not isinstance(value, (list, tuple)) or len(value) != 4:
        return None
    try:
        west, south, east, north = (float(v) for v in value)
    except (TypeError, ValueError):
        return None
    if not all(math.isfinite(v) for v in (west, south, east, north)):
        return None
    if not (-180 <= west <= east <= 180 and -90 <= south <= north <= 90):
        return None
    return (round(west, 6), round(south, 6), round(east, 6), round(north, 6))


def _keys(items: Any) -> tuple[str, ...]:
    """``[{"wms": url}, {"wfs": url}]`` or ``[{"shp": url, "zip": url}]`` -> key names."""
    out: list[str] = []
    for item in items if isinstance(items, list) else ():
        if isinstance(item, dict):
            for key in item:
                ok = isinstance(key, str) and re.fullmatch(r"[A-Za-z0-9:._\-]{1,40}", key)
                if ok and key not in out:
                    out.append(key)
    return tuple(out)


def from_hit(hit: Mapping[str, Any]) -> DatasetRecord | None:
    """A search hit or ``services.json`` body as a record; ``None`` when unusable."""
    uuid = hit.get("uuid")
    name = hit.get("name")
    taxonomy = hit.get("taxonomy")
    if not (isinstance(uuid, str) and UUID_RE.match(uuid)):
        return None
    if not (isinstance(name, str) and _NAME_RE.match(name)):
        name = _clean(name, 200) or uuid
    if taxonomy not in TAXONOMY_TO_TYPE:
        return None
    raw_spatial = hit.get("spatial")
    spatial: Mapping[str, Any] = raw_spatial if isinstance(raw_spatial, dict) else {}
    epsg = spatial.get("epsg")
    added = hit.get("lastupdate")
    modified = hit.get("metadata-modified")
    modified_all = modified.get("all") if isinstance(modified, dict) else None
    categories: list[tuple[str, str, str]] = []
    for cat in hit.get("categories") or ():
        if isinstance(cat, dict):
            triple = (
                _clean(cat.get("theme"), 120),
                _clean(cat.get("subtheme"), 120),
                _clean(cat.get("groupname"), 120),
            )
            if any(triple) and triple not in categories:
                categories.append(triple)
    author = _clean(hit.get("author"), 200)
    return DatasetRecord(
        uuid=uuid,
        name=name,
        title=_clean(hit.get("description")),
        taxonomy=str(taxonomy),
        added=added if isinstance(added, str) and _DATE_RE.match(added) else None,
        modified=_clean(modified_all, 40) or None,
        bbox=_bbox(spatial.get("bbox")),
        epsg=epsg if isinstance(epsg, int) and 0 < epsg < 1_000_000 else None,
        categories=tuple(categories),
        services=_keys(hit.get("services")),
        formats=_keys(hit.get("downloads")),
        metadata=_keys(hit.get("metadata")),
        author=None if author in ("", "Unknown") else author,
    )


def records_from_hits(hits: Iterable[Any]) -> list[DatasetRecord]:
    """Usable records, first occurrence of each uuid kept (pages repeat uuids, E8)."""
    seen: set[str] = set()
    out: list[DatasetRecord] = []
    for hit in hits:
        record = from_hit(hit) if isinstance(hit, Mapping) else None
        if record is not None and record.uuid not in seen:
            seen.add(record.uuid)
            out.append(record)
    return out


# ------------------------------------------------------------------ spatial helpers


def overlaps(a: Bbox, b: Bbox) -> bool:
    return a[0] <= b[2] and b[0] <= a[2] and a[1] <= b[3] and b[1] <= a[3]


def inside(inner: Bbox, outer: Bbox) -> bool:
    return (
        outer[0] <= inner[0]
        and inner[2] <= outer[2]
        and outer[1] <= inner[1]
        and inner[3] <= outer[3]
    )


def _area(b: Bbox) -> float:
    return max(b[2] - b[0], 0.0) * max(b[3] - b[1], 0.0)


def fit_score(dataset: Bbox, area: Bbox) -> float:
    """How well a dataset's box fits the search area: intersection over union, 0..1.

    Ranks a county-sized layer above the hundreds of statewide layers that also overlap
    a county. Point-like boxes (zero area) inside the area score 1.
    """
    if not overlaps(dataset, area):
        return 0.0
    inter = (
        max(dataset[0], area[0]),
        max(dataset[1], area[1]),
        min(dataset[2], area[2]),
        min(dataset[3], area[3]),
    )
    union = _area(dataset) + _area(area) - _area(inter)
    if union <= 0:
        return 1.0
    if _area(dataset) == 0:
        return 1.0 if inside(dataset, area) else 0.0
    return round(_area(inter) / union, 4)


# ------------------------------------------------------------------ versions (latest_only)

_MONTHS = (
    "january|february|march|april|may|june|july|august|september|october|november|december|"
    "jan|feb|mar|apr|jun|jul|aug|sep|sept|oct|nov|dec"
)
#: Date-like tokens: 2026, 202611, 20261201, 2026-11, 11/2026 and month names.
_DATE_TOKEN = re.compile(
    rf"(?<![a-z])(?:{_MONTHS})(?![a-z])|(?:19|20)\d\d(?:[-_/]?\d\d){{0,2}}|\d\d?/(?:19|20)\d\d"
)


def series_key(record: DatasetRecord) -> str:
    """Records that differ only by a date in their name or title share a key.

    ``NM911_Address_202611`` and ``NM911_Address_202610`` collapse; ``tl_2020_35_county20``
    and ``tl_2010_35_county10`` do not (their names differ beyond the date). Used by
    ``latest_only``; conservative by design: when unsure, records stay separate.
    """
    base = _DATE_TOKEN.sub(" ", fold(record.name))
    base = re.sub(r"[\s_\-.]+", "_", base).strip("_")
    title = _DATE_TOKEN.sub(" ", fold(record.title))
    title = re.sub(r"[\W_]+", " ", title).strip()
    if len(re.sub(r"[^a-z]", "", base)) < 3:
        return f"uuid:{record.uuid}"
    return f"{record.taxonomy}|{base}|{title}"


def latest_only(records: Sequence[DatasetRecord]) -> tuple[list[DatasetRecord], int]:
    """Keep the newest record of each series, in input order; also return how many dropped."""
    best: dict[str, DatasetRecord] = {}
    for rec in records:
        key = series_key(rec)
        cur = best.get(key)
        if cur is None or (rec.added or "", rec.modified or "") > (
            cur.added or "",
            cur.modified or "",
        ):
            best[key] = rec
    keep = {id(r) for r in best.values()}
    out = [r for r in records if id(r) in keep]
    return out, len(records) - len(out)


__all__ = [
    "TAXONOMY_TO_TYPE",
    "TYPE_TO_TAXONOMY",
    "UUID_RE",
    "Bbox",
    "DatasetRecord",
    "fit_score",
    "from_hit",
    "inside",
    "latest_only",
    "overlaps",
    "records_from_hits",
    "series_key",
]
