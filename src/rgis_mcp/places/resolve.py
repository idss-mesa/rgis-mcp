"""Place names to WGS84 boxes (DESIGN.md D17).

Sources, cheapest first:

* **local, no request:** the state, the 33 counties (bundled ``nm_counties`` snapshot),
  the 38 tribal areas of the 2020 Census AIANNH layer (bundled snapshot with common name
  variants), and USGS quad codes (the 7.5' grid);
* **GSToRE gazetteers:** ``nm_gnis`` (named features, point boxes) and ``nm_quads`` (quad
  names). Input is accent-folded first, because accented names find nothing (E11).
* **PLSS** (:mod:`rgis_mcp.places.plss`): a legal description ("T10N R4E S15") is
  answered by PLSS alone: townships from the bundled snapshot (no request), sections from
  the live First Division WFS (at most 3 requests), aliquot parts computed.

Gazetteer text is ``"<name> - <class> - <GNIS id>"`` or ``"<quad name> - <code>"``. Stored
text is garbled in places (``Ca?ito``); such candidates are flagged ``text_garbled``.
"""

from __future__ import annotations

import difflib
import math
import re
from dataclasses import dataclass, replace
from functools import cache
from typing import TYPE_CHECKING, Any, Literal

from rgis_mcp.errors import RgisApiError, ToolError
from rgis_mcp.gstore.endpoints import GAZETTEER
from rgis_mcp.places import plss
from rgis_mcp.places.plss_wfs import SectionResult, find_section
from rgis_mcp.places.quads import parse_quad_code
from rgis_mcp.sanitize import sanitize
from rgis_mcp.snapshots import snapshot
from rgis_mcp.textutil import fold, strip_accents, words

if TYPE_CHECKING:
    from collections.abc import Sequence

    from rgis_mcp.context import ToolContext

PlaceKind = Literal["auto", "state", "county", "tribal", "quad", "gnis", "plss"]
Bbox = tuple[float, float, float, float]
KM_PER_DEGREE = 111.32
MAX_QUERY_CHARS = 100
#: Rows asked of a gazetteer: one fixed size, so repeated lookups share a cache entry.
GAZETTEER_LIMIT = 10

#: Name variants -> the AIANNH ``NAME20`` they mean (folded keys). Older or English
#: names and the Tewa/Keres/Towa/Zuni names in common use.
TRIBAL_ALIASES: dict[str, str] = {
    "san juan": "Ohkay Owingeh",
    "san juan pueblo": "Ohkay Owingeh",
    "kewa": "Santo Domingo",
    "kewa pueblo": "Santo Domingo",
    "dine": "Navajo Nation",
    "dine bikeyah": "Navajo Nation",
    "navajo": "Navajo Nation",
    "walatowa": "Jemez",
    "tamaya": "Santa Ana",
    "katishtya": "San Felipe",
    "haak'u": "Acoma",
    "haaku": "Acoma",
    "sky city": "Acoma",
    "kha'p'o owingeh": "Santa Clara",
    "khapo owingeh": "Santa Clara",
    "p'ohwhoge owingeh": "San Ildefonso",
    "pohwhoge owingeh": "San Ildefonso",
    "a:shiwi": "Zuni",
    "ashiwi": "Zuni",
    "zuni pueblo": "Zuni",
    "jicarilla": "Jicarilla Apache Nation",
    "jicarilla apache": "Jicarilla Apache Nation",
    "mescalero apache": "Mescalero",
    "ute mountain ute": "Ute Mountain",
}
#: Words that do not distinguish one tribal area from another.
_TRIBAL_FILLER = frozenset(
    {"pueblo", "pueblos", "of", "de", "the", "reservation", "indian", "nation", "tribe"}
    | {"tribal", "lands", "land", "trust", "off", "area", "areas"}
)
_COUNTY_FILLER = frozenset({"county", "co", "condado", "de"})
_STATE_NAMES = frozenset({"new mexico", "nm", "state of new mexico", "statewide"})
_GNIS_TEXT = re.compile(r"^(?P<name>.+?) - (?P<cls>[^-]+?) - (?P<id>\d{1,10})$")
_QUAD_TEXT = re.compile(r"^(?P<name>.+?) - (?P<code>\d{5}-[A-H][1-8])$")


@dataclass(frozen=True)
class PlaceCandidate:
    label: str
    kind: str
    bbox: Bbox
    confidence: float
    source: Literal["snapshot", "gazetteer", "grid", "wfs"]
    quad_code: str | None = None
    gnis_id: str | None = None
    feature_class: str | None = None
    #: The gazetteer stored this name with lost characters (``Ca?ito``).
    text_garbled: bool = False
    #: The box is a single point (GNIS features).
    is_point: bool = False
    #: AIANNH GEOID or county name, for traceability.
    ref: str | None = None
    #: PLSS: the township PLSSID, the section FRSTDIVID when the WFS found it.
    plss_id: str | None = None
    first_division_id: str | None = None
    #: The box is computed (a PLSS section cell or aliquot part), not a served polygon's.
    approximate: bool = False
    notes: tuple[str, ...] = ()


# ------------------------------------------------------------------ local sources


def _box(values: Any) -> Bbox | None:
    if not isinstance(values, (list, tuple)) or len(values) != 4:
        return None
    try:
        west, south, east, north = (round(float(v), 6) for v in values)
    except (TypeError, ValueError):
        return None
    if not all(math.isfinite(v) for v in (west, south, east, north)):
        return None
    if not (-180 <= west <= east <= 180 and -90 <= south <= north <= 90):
        return None
    return (west, south, east, north)


def union(boxes: list[Bbox]) -> Bbox:
    return (
        min(b[0] for b in boxes),
        min(b[1] for b in boxes),
        max(b[2] for b in boxes),
        max(b[3] for b in boxes),
    )


@cache
def counties() -> dict[str, tuple[str, Bbox]]:
    """Folded county name -> (name, box), from the bundled snapshot."""
    out: dict[str, tuple[str, Bbox]] = {}
    for row in snapshot("counties").data.get("results", []):
        box = _box(row.get("box"))
        name = row.get("text")
        if box and isinstance(name, str):
            out[fold(name)] = (sanitize(name), box)
    return out


@cache
def state_bbox() -> Bbox:
    """New Mexico: the union of its 33 county boxes."""
    return union([box for _name, box in counties().values()])


@dataclass(frozen=True)
class TribalArea:
    name: str
    short: str
    lsad: str
    geoid: str
    gnis_id: str | None
    bbox: Bbox

    @property
    def is_main(self) -> bool:
        """The reservation or pueblo itself (not off-reservation trust land or joint use)."""
        return self.lsad not in ("OT", "83")


@cache
def tribal_areas() -> tuple[TribalArea, ...]:
    out: list[TribalArea] = []
    for row in snapshot("tribal").data:
        box = _box(row.get("bbox"))
        if box is None or not row.get("name"):
            continue
        out.append(
            TribalArea(
                name=sanitize(row["name"]),
                short=sanitize(row.get("short") or row["name"]),
                lsad=str(row.get("lsad") or ""),
                geoid=str(row.get("geoid") or ""),
                gnis_id=row.get("gnisId"),
                bbox=box,
            )
        )
    return tuple(out)


def _core(text: str, filler: frozenset[str]) -> str:
    plain = re.sub(r"['\u2019\u02bc:]", "", text)
    return " ".join(w for w in words(plain) if w not in filler)


def _county_matches(text: str) -> list[PlaceCandidate]:
    core = _core(text, _COUNTY_FILLER)
    if not core:
        return []
    table = {_core(k, _COUNTY_FILLER): v for k, v in counties().items()}
    out: list[PlaceCandidate] = []
    if core in table:
        name, box = table[core]
        out.append(PlaceCandidate(f"{name} County", "county", box, 1.0, "snapshot", ref=name))
    else:
        for key in sorted(table):
            if key.startswith(core):
                name, box = table[key]
                out.append(
                    PlaceCandidate(f"{name} County", "county", box, 0.7, "snapshot", ref=name)
                )
        if not out:
            for key in difflib.get_close_matches(core, list(table), n=3, cutoff=0.75):
                name, box = table[key]
                out.append(
                    PlaceCandidate(f"{name} County", "county", box, 0.6, "snapshot", ref=name)
                )
    return out


@cache
def _alias_table() -> dict[str, str]:
    return {_core(k, frozenset()): v for k, v in TRIBAL_ALIASES.items()}


def _tribal_matches(text: str) -> list[PlaceCandidate]:
    aliases = _alias_table()
    target = aliases.get(_core(text, frozenset())) or aliases.get(_core(text, _TRIBAL_FILLER))
    core = _core(target or text, _TRIBAL_FILLER)
    if not core:
        return []
    areas = tribal_areas()
    named = [a for a in areas if fold(a.name) == fold(text)]
    if named:  # the full Census name, e.g. "Acoma Off-Reservation Trust Land"
        return [_tribal(a, 1.0) for a in named]
    exact = [a for a in areas if _core(a.short, _TRIBAL_FILLER) == core]
    partial = [
        a
        for a in areas
        if a not in exact
        and (
            core in _core(a.name, _TRIBAL_FILLER) or _core(a.short, _TRIBAL_FILLER).startswith(core)
        )
    ]
    out: list[PlaceCandidate] = []
    mains = [a for a in exact if a.is_main]
    for area in mains:
        out.append(_tribal(area, 1.0))
    others = [a for a in exact if not a.is_main]
    if mains and others:
        whole = union([a.bbox for a in exact])
        label = f"{mains[0].short} (all lands in New Mexico)"
        out.append(PlaceCandidate(label, "tribal", whole, 0.9, "snapshot", ref=mains[0].geoid))
    out += [_tribal(a, 0.8) for a in others]
    out += [_tribal(a, 0.5) for a in partial]
    return out


def _tribal(area: TribalArea, confidence: float) -> PlaceCandidate:
    return PlaceCandidate(
        area.name, "tribal", area.bbox, confidence, "snapshot", gnis_id=area.gnis_id, ref=area.geoid
    )


def local_candidates(text: str, kind: PlaceKind) -> list[PlaceCandidate]:
    """Candidates that need no upstream request."""
    out: list[PlaceCandidate] = []
    if kind in ("auto", "quad"):
        quad = parse_quad_code(text)
        if quad:
            code, box = quad
            out.append(
                PlaceCandidate(f"USGS quad {code}", "quad", box, 1.0, "grid", quad_code=code)
            )
    if kind in ("auto", "state") and fold(text) in _STATE_NAMES:
        out.append(PlaceCandidate("New Mexico", "state", state_bbox(), 1.0, "snapshot"))
    if kind in ("auto", "county"):
        out += _county_matches(text)
    if kind in ("auto", "tribal"):
        out += _tribal_matches(text)
    return out


# ------------------------------------------------------------------ gazetteers


def parse_gazetteer(name: str, rows: Any) -> list[PlaceCandidate]:
    out: list[PlaceCandidate] = []
    for row in rows if isinstance(rows, list) else ():
        if not isinstance(row, dict):
            continue
        box = _box(row.get("box"))
        text = sanitize(row.get("text") or "")
        if box is None or not text:
            continue
        garbled = "?" in text or "�" in text
        point = abs(box[2] - box[0]) < 1e-4 and abs(box[3] - box[1]) < 1e-4
        if point:  # GNIS stores points as ~1 m slivers; make them true points
            x, y = round((box[0] + box[2]) / 2, 7), round((box[1] + box[3]) / 2, 7)
            box = (x, y, x, y)
        if name == "nm_gnis":
            m = _GNIS_TEXT.match(text)
            out.append(
                PlaceCandidate(
                    m["name"] if m else text,
                    "gnis",
                    box,
                    0.6,
                    "gazetteer",
                    gnis_id=m["id"] if m else None,
                    feature_class=m["cls"].strip() if m else None,
                    text_garbled=garbled,
                    is_point=point,
                )
            )
        elif name == "nm_quads":
            m = _QUAD_TEXT.match(text)
            out.append(
                PlaceCandidate(
                    m["name"] if m else text,
                    "quad",
                    box,
                    0.6,
                    "gazetteer",
                    quad_code=m["code"] if m else None,
                    text_garbled=garbled,
                )
            )
        else:  # nm_counties
            out.append(PlaceCandidate(f"{text} County", "county", box, 0.6, "gazetteer", ref=text))
    return out


def _rank_gazetteer(text: str, cands: list[PlaceCandidate]) -> list[PlaceCandidate]:
    core = fold(text)
    out = []
    for cand in cands:
        label = fold(cand.label)
        bare = re.sub(r"^(city|town|village|pueblo) of ", "", label)
        if label == core or bare == core:
            conf = 0.9 if cand.feature_class in (None, "Civil", "Populated Place") else 0.8
        elif label.startswith(core) or bare.startswith(core):
            conf = 0.7
        else:
            conf = 0.5
        out.append(replace(cand, confidence=conf))
    return out


async def gazetteer(ctx: ToolContext, name: str, text: str, limit: int) -> list[PlaceCandidate]:
    query = strip_accents(text).strip()[:MAX_QUERY_CHARS]
    body = await ctx.gstore.get_json(
        GAZETTEER,
        stats=ctx.stats,
        parts={"name": name},
        params={"query": query, "limit": limit},
        required=("results",),
    )
    return _rank_gazetteer(text, parse_gazetteer(name, body.get("results")))


# ------------------------------------------------------------------ resolve


def pad(box: Bbox, km: float) -> Bbox:
    if km <= 0:
        return box
    mid_lat = (box[1] + box[3]) / 2
    dlat = km / KM_PER_DEGREE
    dlon = km / (KM_PER_DEGREE * max(math.cos(math.radians(mid_lat)), 0.01))
    return (
        round(max(box[0] - dlon, -180.0), 6),
        round(max(box[1] - dlat, -90.0), 6),
        round(min(box[2] + dlon, 180.0), 6),
        round(min(box[3] + dlat, 90.0), 6),
    )


_PREFIX = re.compile(r"^\s*(state|county|tribal|quad|gnis|plss)\s*:\s*(.+)$", re.I)


def split_kind(text: str, kind: PlaceKind) -> tuple[str, PlaceKind]:
    """``"tribal:Zuni"`` -> ``("Zuni", "tribal")``; a prefix must agree with an explicit kind."""
    m = _PREFIX.match(text)
    if not m:
        return text.strip(), kind
    prefix: PlaceKind = m.group(1).lower()  # type: ignore[assignment]
    if kind not in ("auto", prefix):
        raise ToolError(
            "invalid_argument",
            f"The name's prefix {prefix!r} conflicts with kind={kind!r}.",
            details={"field": "kind"},
            hint="Use the prefix or kind, not both.",
        )
    return m.group(2).strip(), prefix


# ------------------------------------------------------------------ PLSS

PLSS_EXAMPLES = "e.g. 'T10N R4E', 'T10N R4E S15', 'NE1/4 SW1/4 Sec 15 T10N R4E NMPM', '10N 4E'"
PLSS_UNAVAILABLE = (
    "PLSS lookups need the bundled BLM CadNSDI township snapshot, which this build does not "
    "include; pass a bbox instead (rgis://reference/plss says how the snapshot is built)."
)
ALIQUOT_NOTE = (
    "Quarter and half boxes are computed by halving the section's box; sections along a "
    "township's north and west edges (1-7, 18, 19, 30, 31) often have lots and differ."
)


async def resolve_plss(
    ctx: ToolContext, ref: plss.PlssRef
) -> tuple[list[PlaceCandidate], list[str]]:
    """Candidates for a parsed PLSS description: townships from the snapshot (0 requests);
    a section of the best township from the WFS (at most 3 requests), the others computed."""
    table = plss.townships()
    if table is None:
        return [], [PLSS_UNAVAILABLE]
    matches, notes = plss.match_townships(table, ref)
    if ref.ignored:
        notes.append(f"Ignored in the PLSS description: {ref.ignored!r}.")
    out: list[PlaceCandidate] = []
    for i, match in enumerate(matches):
        twp, conf = match.township, match.confidence
        base = PlaceCandidate(
            plss.place_label(twp),
            "plss",
            twp.bbox,
            conf,
            "snapshot",
            plss_id=twp.plssid,
            ref=twp.plssid,
        )
        if ref.section is None:
            out.append(base)
            continue
        if i == 0:
            found = await find_section(ctx, twp, ref.section, ref.section_dup)
        else:  # other meridians or duplicate surveys: computed, no request
            found = SectionResult(plss.section_cell(twp.bbox, ref.section), "grid")
        live = found.method == "wfs"
        box = found.bbox
        cand_notes = [found.note] if found.note else []
        if ref.aliquot:
            box = plss.aliquot_box(box, ref.aliquot)
            cand_notes.append(ALIQUOT_NOTE)
        approximate = bool(ref.aliquot) or not live
        if live:
            # A duplicate survey stood in for the regular section unless it was asked for.
            substituted = bool(found.dup) and ref.section_dup is None
            conf = min(conf, 0.9) if (substituted or ref.aliquot) else conf
        else:
            conf = min(conf, 0.5 if ref.aliquot else 0.6) - (0.1 if i else 0.0)
        label = plss.place_label(twp, ref.section, ref.aliquot)
        out.append(
            replace(
                base,
                label=label + (" (approximate)" if approximate else ""),
                bbox=box,
                confidence=round(conf, 2),
                source="wfs" if live else "grid",
                first_division_id=found.first_division_id,
                approximate=approximate,
                notes=tuple(cand_notes),
            )
        )
    return out, notes


def _parse_plss(name: str, kind: PlaceKind) -> plss.PlssRef | None:
    try:
        ref = plss.parse_plss(name, strict=kind == "plss")
    except plss.PlssError as exc:
        raise ToolError(
            "invalid_argument", str(exc), details={"field": "name"}, hint=PLSS_EXAMPLES
        ) from None
    if ref is None and kind == "plss":
        raise ToolError(
            "invalid_argument",
            "The name is not a PLSS description (township and range are required).",
            details={"field": "name"},
            hint=PLSS_EXAMPLES,
        )
    return ref


def no_place_error(place: str, notes: Sequence[str]) -> ToolError:
    """The ``not_found`` of a ``place`` argument that matched nothing; the resolver's first
    note (e.g. :data:`PLSS_UNAVAILABLE`, an unknown township) says why."""
    details: dict[str, Any] = {"place": place}
    hint = "rgis_resolve_place shows candidates; or pass bbox."
    if notes:
        details["reason"] = notes[0]
        hint = f"{notes[0]} {hint}"
    return ToolError("not_found", f"No place matched {place!r}.", details=details, hint=hint)


@dataclass
class Resolution:
    candidates: list[PlaceCandidate]
    notes: list[str]
    #: Gazetteers consulted (upstream), in order.
    gazetteers: list[str]


async def resolve(
    ctx: ToolContext,
    text: str,
    *,
    kind: PlaceKind = "auto",
    limit: int = 5,
    pad_km: float = 0.0,
) -> Resolution:
    name, kind = split_kind(text, kind)
    if not re.search(r"\w", strip_accents(name)):
        raise ToolError("invalid_argument", "A place name is required.", details={"field": "name"})
    if kind in ("auto", "plss"):
        ref = _parse_plss(name, kind)
        if ref is not None:  # a legal description: PLSS only, no gazetteer
            found, plss_notes = await resolve_plss(ctx, ref)
            if pad_km > 0:
                found = [replace(c, bbox=pad(c.bbox, pad_km)) for c in found]
            return Resolution(found[:limit], plss_notes, [])
    notes: list[str] = []
    cands = local_candidates(name, kind)
    consulted: list[str] = []
    strong_local = any(c.confidence >= 1.0 for c in cands)
    wanted: list[str] = []
    if kind == "gnis" or (kind == "auto" and not strong_local and parse_quad_code(name) is None):
        wanted.append("nm_gnis")
    if kind == "quad" and parse_quad_code(name) is None:
        wanted.append("nm_quads")
    quad_word = re.compile(r"\b(?:usgs\s+)?quad(?:rangle)?\b", re.I)
    if kind == "auto" and not strong_local and quad_word.search(fold(name)):
        wanted.insert(0, "nm_quads")
    name_for_quads = quad_word.sub("", name).strip(" -,") or name
    for gaz in wanted:
        try:
            query = name_for_quads if gaz == "nm_quads" else name
            found = await gazetteer(ctx, gaz, query, GAZETTEER_LIMIT)
        except (RgisApiError, ToolError) as exc:
            if cands:
                code = getattr(exc, "code", None) or "upstream_error"
                notes.append(
                    f"The GSToRE gazetteer {gaz} failed ({code}); only local matches are shown."
                )
                continue
            raise
        consulted.append(gaz)
        cands += found
        if gaz == "nm_quads" and found:
            break
    if kind == "auto" and not cands and "nm_quads" not in consulted and wanted:
        try:
            cands += await gazetteer(ctx, "nm_quads", name_for_quads, GAZETTEER_LIMIT)
            consulted.append("nm_quads")
        except (RgisApiError, ToolError):
            pass
    top = [c for c in cands if c.confidence >= 1.0]
    if len({c.kind for c in top}) > 1:
        kinds = ", ".join(sorted({c.kind for c in top}))
        notes.append(
            f"{name!r} names more than one kind of place ({kinds}); prefix the name "
            "with a kind (e.g. 'tribal:San Juan') or pass kind to choose."
        )
    elif strong_local and kind == "auto":
        notes.append(
            "Matched locally; pass kind='gnis' to look up named features (towns, "
            "peaks, schools) with the same name instead."
        )
    if strip_accents(name) != name and consulted:
        notes.append(f"Accents were removed before the gazetteer lookup ({strip_accents(name)!r}).")
    if any(c.text_garbled for c in cands):
        notes.append("Some gazetteer names lost characters upstream (shown with '?').")
    unique: dict[tuple[str, Bbox], PlaceCandidate] = {}
    for cand in cands:
        key = (fold(cand.label), cand.bbox)
        if key not in unique or unique[key].confidence < cand.confidence:
            unique[key] = cand
    ranked = sorted(unique.values(), key=lambda c: -c.confidence)
    if pad_km > 0:
        ranked = [replace(c, bbox=pad(c.bbox, pad_km), is_point=False) for c in ranked]
    return Resolution(ranked[:limit], notes, consulted)


__all__ = [
    "PLSS_UNAVAILABLE",
    "TRIBAL_ALIASES",
    "PlaceCandidate",
    "PlaceKind",
    "Resolution",
    "counties",
    "local_candidates",
    "no_place_error",
    "pad",
    "parse_gazetteer",
    "resolve",
    "resolve_plss",
    "split_kind",
    "state_bbox",
    "tribal_areas",
    "union",
]
