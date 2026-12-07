"""``rgis_resolve_place``: a place name to WGS84 boxes (DESIGN.md D17)."""

from __future__ import annotations

from typing import Literal

from pydantic import Field

from rgis_mcp.context import ToolContext
from rgis_mcp.models.common import RgisInput, RgisOutput, Source, ToolResultBase
from rgis_mcp.places import plss
from rgis_mcp.places.resolve import PlaceCandidate, resolve
from rgis_mcp.registry import register_tool
from rgis_mcp.snapshots import snapshot

TRIBAL_NOTE = (
    "Tribal-area extents are bounding boxes of the 2020 Census AIANNH boundaries, not legal "
    "boundaries. Data about tribal lands and peoples may be subject to tribal data "
    "sovereignty (CARE principles); check each dataset's originators."
)


class ResolvePlaceIn(RgisInput):
    name: str = Field(
        min_length=1,
        max_length=120,
        description="A county ('Doña Ana'), tribal area ('Zuni', 'Ohkay Owingeh'), named "
        "feature ('Española', 'Sandia Peak'), USGS quad name or code ('35106-A5'), "
        "'New Mexico', or a PLSS description ('T10N R4E', 'T10N R4E S15', 'NE1/4 SW1/4 Sec "
        "15 T10N R4E NMPM'; resolved when the township snapshot is bundled, which "
        "rgis://reference/plss reports). A 'kind:' prefix ('tribal:San Juan') picks the kind.",
    )
    kind: Literal["auto", "state", "county", "tribal", "quad", "gnis", "plss"] = Field(
        "auto",
        description="auto recognises PLSS descriptions, then tries local sources (state, "
        "county, tribal, quad codes) and the GNIS gazetteer; the others restrict to one "
        "source (plss parses PLSS township, range, section and aliquot parts; the lookup needs "
        "the township snapshot, and rgis://reference/plss says whether it is bundled).",
    )
    limit: int = Field(5, ge=1, le=10, description="Most candidates returned.")
    pad_km: float = Field(
        0.0, ge=0, le=100, description="Grow each box by this many km (useful for GNIS points)."
    )


class PlaceOut(RgisOutput):
    label: str
    kind: Literal["state", "county", "tribal", "quad", "gnis", "plss"]
    bbox: list[float] = Field(description="[west, south, east, north], WGS84 degrees.")
    confidence: float = Field(description="1.0 exact; lower for prefix, fuzzy or partial matches.")
    source: Literal["snapshot", "gazetteer", "grid", "wfs"]
    is_point: bool = Field(False, description="The box is a single point (GNIS features).")
    quad_code: str | None = None
    gnis_id: str | None = None
    feature_class: str | None = Field(None, description="GNIS class, e.g. Civil, Summit, School.")
    text_garbled: bool = Field(
        False, description="GSToRE stored this name with lost characters ('?')."
    )
    plss_id: str | None = Field(None, description="PLSS: the township PLSSID (BLM CadNSDI).")
    first_division_id: str | None = Field(
        None, description="PLSS: the section FRSTDIVID, when the sections WFS found it."
    )
    approximate: bool | None = Field(
        None, description="PLSS: the box is computed (section grid cell or aliquot part)."
    )
    notes: list[str] | None = Field(None, description="Caveats about this candidate.")


class ResolvePlaceOut(ToolResultBase):
    candidates: list[PlaceOut]

    budget_list = "candidates"
    budget_next_step = "use a smaller limit or a kind: prefix to narrow the match."


def to_place(c: PlaceCandidate) -> PlaceOut:
    return PlaceOut(
        label=c.label,
        kind=c.kind,  # type: ignore[arg-type]
        bbox=list(c.bbox),
        confidence=c.confidence,
        source=c.source,
        is_point=c.is_point,
        quad_code=c.quad_code,
        gnis_id=c.gnis_id,
        feature_class=c.feature_class,
        text_garbled=c.text_garbled,
        plss_id=c.plss_id,
        first_division_id=c.first_division_id,
        approximate=c.approximate if c.kind == "plss" else None,
        notes=list(c.notes) or None,
    )


def plss_note() -> str:
    table = plss.townships()
    retrieved = table.retrieved if table is not None else "not bundled"
    return (
        "PLSS boxes are bounding boxes of BLM CadNSDI polygons, not legal or survey "
        f"boundaries; townships come from the bundled snapshot ({retrieved}), whose source "
        "rgis://reference/plss names, sections from RGIS's live First Division WFS."
    )


def _backend(endpoints: list[str]) -> Literal["local", "gstore", "ogc", "mixed"]:
    ogc = any("/services/ogc/" in e for e in endpoints)
    rest = any("/services/ogc/" not in e for e in endpoints)
    if ogc and rest:
        return "mixed"
    return "ogc" if ogc else ("gstore" if rest else "local")


@register_tool(
    "rgis_resolve_place",
    title="Resolve a New Mexico place",
    description=(
        "Turn a New Mexico place name into WGS84 bounding boxes: the state, the 33 counties, "
        "38 tribal areas (with name variants such as San Juan/Ohkay Owingeh) and USGS 7.5' "
        "quad codes without a request, then GSToRE's GNIS and quad gazetteers. PLSS "
        "townships ('T10N R4E', no request) and sections ('NE1/4 Sec 15 T10N R4E', up to 3 "
        "WFS reads) resolve when the township snapshot is bundled; rgis://reference/plss "
        "says whether it is. Accents are handled. Next: pass a candidate's bbox, or the name "
        "itself as place, to rgis_search_datasets."
    ),
    input_model=ResolvePlaceIn,
    output_model=ResolvePlaceOut,
    surface="places",
    endpoints=[
        "GET gstore.edacnm.org/apps/rgis/search/{nm_gnis,nm_quads}.json",
        "GET gstore.edacnm.org/apps/rgis/datasets/{uuid}/services/ogc/wfs",
    ],
)
async def rgis_resolve_place(args: ResolvePlaceIn, ctx: ToolContext) -> ResolvePlaceOut:
    found = await resolve(ctx, args.name, kind=args.kind, limit=args.limit, pad_km=args.pad_km)
    notes = list(found.notes)
    kinds = {c.kind for c in found.candidates}
    if "tribal" in kinds:
        snap = snapshot("tribal")
        notes.append(TRIBAL_NOTE + f" (Snapshot of {snap.retrieved}.)")
    if "county" in kinds and any(c.source == "snapshot" for c in found.candidates):
        notes.append(
            f"County boxes come from the bundled nm_counties snapshot ({snapshot('counties').retrieved})."
        )
    if "plss" in kinds:
        notes.append(plss_note())
    steps: list[str] = []
    if found.candidates:
        best = found.candidates[0]
        steps.append(
            f"rgis_search_datasets(bbox={list(best.bbox)}) lists datasets overlapping {best.label}."
        )
        if best.kind == "plss":
            steps.append(
                f"rgis_render_map(uuid='{plss.SECTION_UUID}', bbox={list(best.bbox)}) draws "
                "the PLSS section lines there."
            )
        if best.is_point:
            steps.append(
                "A GNIS point matches few datasets; pass pad_km (e.g. 5) for an area "
                "(rgis_search_datasets pads point places by 2 km itself)."
            )
    else:
        steps.append(
            "Nothing matched: try another spelling, a kind (county, tribal, quad, gnis, plss), "
            "or a nearby town; or pass a bbox to rgis_search_datasets directly."
        )
    endpoints = list(ctx.stats.endpoints)
    return ResolvePlaceOut(
        candidates=[to_place(c) for c in found.candidates],
        notes=notes,
        next_steps=steps,
        source=Source(
            endpoints=endpoints,
            backend=_backend(endpoints),
            cached=bool(endpoints) and ctx.stats.requests == 0,
        ),
    )
