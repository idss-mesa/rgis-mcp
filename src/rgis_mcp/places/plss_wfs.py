"""PLSS sections from the live CadNSDI First Division WFS (at most 3 upstream requests).

Steps for one section of a snapshot township (:mod:`rgis_mcp.places.plss`):

1. the sections layer's typename from its WFS GetCapabilities (D7), through
   :func:`rgis_mcp.access.ogc_fetch.fetch_wfs_capabilities`, the same request and
   cache entry (24 h) as the access tools;
2. a **probe**: one WFS 1.0.0 GetFeature with ``BBOX`` = the central third of the
   section's computed 1/36 cell and ``MAXFEATURES=10``, matched on ``FRSTDIVID`` exactly.
   No ``PROPERTYNAME`` by default: the relocated host answers it with HTTP 520 (RESEARCH.md
   E30), so full features come back and ``FRSTDIVID`` is read from their attributes (the
   box from the geometry); ``PROPERTYNAME=FRSTDIVID,msGeometry`` only with
   ``upstream.wfs_propertyname`` on;
3. on a miss, one **window** GetFeature over the 3 x 3 cells around it (``MAXFEATURES=40``);
4. otherwise the computed cell, flagged approximate, with a note (a window answer that
   filled ``MAXFEATURES`` says it was cut off, not that the section does not exist).

A literal FRSTDIVID names its duplicate digit; only that feature matches it.

Never ``FILTER`` or ``FEATUREID`` (D5). GetFeature answers are cached 7 days in the
``gazetteer`` family (a place lookup). Any upstream failure, including the call's request
budget, degrades to the computed cell; this module never raises an upstream error.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from rgis_mcp.access.gml import GmlError, parse_feature_collection
from rgis_mcp.access.ogc import OgcError, parse_wfs_capabilities, pick_layer
from rgis_mcp.access.ogc_fetch import WFS_VERSION, fetch_wfs_capabilities, fmt_bbox
from rgis_mcp.errors import RgisApiError, ToolError
from rgis_mcp.gstore.endpoints import WFS
from rgis_mcp.places.plss import (
    SECTION_LAYER,
    SECTION_UUID,
    Bbox,
    Township,
    section_cell,
    section_id,
    section_probe_box,
    section_window_box,
)
from rgis_mcp.sanitize import sanitize

if TYPE_CHECKING:
    from rgis_mcp.context import ToolContext

PROBE_MAX_FEATURES = 10
#: A 5 x 5 ring of sections touches the window, plus split and non-section features.
WINDOW_MAX_FEATURES = 40
#: A GetFeature of at most 40 section polygons, all attributes included (about 2 KB each),
#: is well under 1 MB.
SECTION_MAX_BYTES = 1_000_000
SECTION_FIELDS = "FRSTDIVID,msGeometry"


@dataclass(frozen=True)
class SectionResult:
    bbox: Bbox
    #: ``wfs`` (found in the First Division layer) or ``grid`` (the computed cell).
    method: str
    first_division_id: str | None = None
    #: FRSTDIVDUP of the matched section (0 is the regular section).
    dup: int = 0
    note: str | None = None


def section_params(
    typename: str, box: Bbox, max_features: int, *, propertyname: bool = False
) -> dict[str, str]:
    """The GetFeature query of a section lookup (also used by the fixture recorder).

    ``propertyname`` (``upstream.wfs_propertyname``) adds ``PROPERTYNAME=FRSTDIVID,msGeometry``;
    off by default, since the relocated host answers it with HTTP 520 (RESEARCH.md E30).
    """
    params = {
        "SERVICE": "WFS",
        "VERSION": WFS_VERSION,
        "REQUEST": "GetFeature",
        "TYPENAME": typename,
        "BBOX": fmt_bbox(box),
        "MAXFEATURES": str(max_features),
    }
    if propertyname:
        params["PROPERTYNAME"] = SECTION_FIELDS
    return params


def match_section(
    text: str, plssid: str, section: int, dup: int | None = None
) -> tuple[Bbox, str, int] | None:
    """The box, FRSTDIVID and duplicate digit of ``section`` in a GetFeature body.

    With ``dup`` (a literal FRSTDIVID's last digit) only that duplicate matches; otherwise
    the regular section (duplicate digit 0) wins, else the lowest digit. Parts of a section
    split into several features are joined. Raises :class:`GmlError` for a body that is
    not a collection.
    """
    return scan_section(text, plssid, section, dup)[0]


def scan_section(
    text: str, plssid: str, section: int, dup: int | None = None
) -> tuple[tuple[Bbox, str, int] | None, int]:
    """:func:`match_section` plus the number of features in the body (to detect an
    answer cut off at ``MAXFEATURES``)."""
    parsed = parse_feature_collection(
        text, max_features=WINDOW_MAX_FEATURES, include_geometry=True, max_vertices=0
    )
    prefix = section_id(plssid, section)[:-1]
    boxes: dict[int, list[Bbox]] = {}
    for feature in parsed.features:
        value = sanitize(str((feature.get("properties") or {}).get("FRSTDIVID") or ""))
        box = feature.get("bbox")
        if len(value) != len(prefix) + 1 or not value.startswith(prefix):
            continue
        if not value[-1].isdigit() or not isinstance(box, list) or len(box) != 4:
            continue
        boxes.setdefault(int(value[-1]), []).append(
            (float(box[0]), float(box[1]), float(box[2]), float(box[3]))
        )
    if dup is not None:
        boxes = {dup: boxes[dup]} if dup in boxes else {}
    if not boxes:
        return None, parsed.feature_count
    pick = 0 if 0 in boxes else min(boxes)
    parts = boxes[pick]
    joined = (
        min(b[0] for b in parts),
        min(b[1] for b in parts),
        max(b[2] for b in parts),
        max(b[3] for b in parts),
    )
    return (joined, prefix + str(pick), pick), parsed.feature_count


async def _get_feature(ctx: ToolContext, typename: str, box: Bbox, max_features: int) -> str:
    return await ctx.gstore.get_text(
        WFS,
        stats=ctx.stats,
        parts={"uuid": SECTION_UUID},
        params=section_params(
            typename, box, max_features, propertyname=ctx.config.upstream.wfs_propertyname
        ),
        cache_family="gazetteer",
        max_bytes=SECTION_MAX_BYTES,
    )


def _grid(township: Township, section: int, why: str) -> SectionResult:
    return SectionResult(section_cell(township.bbox, section), "grid", note=why)


async def find_section(
    ctx: ToolContext, township: Township, section: int, dup: int | None = None
) -> SectionResult:
    """The box of ``section`` in ``township``: live when possible, else computed.

    ``dup`` is the duplicate digit a literal FRSTDIVID asked for; only that feature counts.
    """
    if dup is None:
        missing = (
            f"Section {section} was not found in the PLSS First Division layer (land grants "
            "and unsurveyed areas have no sections); the box is 1/36 of the township box."
        )
    else:
        missing = (
            f"The requested FRSTDIVID {section_id(township.plssid, section, dup)} was not "
            "found in the PLSS First Division layer; the box is 1/36 of the township box."
        )
    full = False
    try:
        caps = parse_wfs_capabilities(await fetch_wfs_capabilities(ctx, SECTION_UUID))
        typename = pick_layer([ft.name for ft in caps.feature_types], SECTION_LAYER)
        if typename is None:
            return _grid(township, section, _failed("its layer is not listed"))
        windows = (
            (section_probe_box(township.bbox, section), PROBE_MAX_FEATURES),
            (section_window_box(township.bbox, section), WINDOW_MAX_FEATURES),
        )
        for box, cap in windows:
            found, count = scan_section(
                await _get_feature(ctx, typename, box, cap), township.plssid, section, dup
            )
            full = count >= cap
            if found is not None:
                bbox, frstdivid, dup = found
                return SectionResult(bbox, "wfs", first_division_id=frstdivid, dup=dup)
    except ToolError as exc:  # call_budget_exceeded, upstream_unavailable (breaker), ...
        return _grid(township, section, _failed(exc.code))
    except RgisApiError as exc:
        why = "an OGC exception" if exc.kind == "ows" else f"{exc.kind} {exc.status or ''}"
        return _grid(township, section, _failed(why.strip()))
    except (GmlError, OgcError):
        return _grid(township, section, _failed("unreadable answer"))
    if full:  # the window answer was cut off: the section may be past the cap
        return _grid(
            township,
            section,
            f"The PLSS sections WFS answer was cut off at {WINDOW_MAX_FEATURES} features "
            f"before section {section} was found; the box is 1/36 of the township box.",
        )
    return _grid(township, section, missing)


def _failed(why: str) -> str:
    return (
        f"The PLSS sections WFS lookup failed ({sanitize(why)[:60]}); the box is 1/36 of the "
        "township box."
    )


__all__ = [
    "PROBE_MAX_FEATURES",
    "SECTION_FIELDS",
    "WINDOW_MAX_FEATURES",
    "SectionResult",
    "find_section",
    "match_section",
    "scan_section",
    "section_params",
]
