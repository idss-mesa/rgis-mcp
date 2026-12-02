"""``rgis_resolve_place``: a place name to WGS84 boxes (DESIGN.md D17)."""

from __future__ import annotations

from typing import Literal

from pydantic import Field

from rgis_mcp.context import ToolContext
from rgis_mcp.models.common import RgisInput, RgisOutput, Source, ToolResultBase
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
        "feature ('Española', 'Sandia Peak'), USGS quad name or code ('35106-A5'), or "
        "'New Mexico'. A 'kind:' prefix ('tribal:San Juan') picks the kind.",
    )
    kind: Literal["auto", "state", "county", "tribal", "quad", "gnis"] = Field(
        "auto",
        description="auto tries local sources (state, county, tribal, quad codes) and then "
        "the GNIS gazetteer; the others restrict to one source.",
    )
    limit: int = Field(5, ge=1, le=10, description="Most candidates returned.")
    pad_km: float = Field(
        0.0, ge=0, le=100, description="Grow each box by this many km (useful for GNIS points)."
    )


class PlaceOut(RgisOutput):
    label: str
    kind: Literal["state", "county", "tribal", "quad", "gnis"]
    bbox: list[float] = Field(description="[west, south, east, north], WGS84 degrees.")
    confidence: float = Field(description="1.0 exact; lower for prefix, fuzzy or partial matches.")
    source: Literal["snapshot", "gazetteer", "grid"]
    is_point: bool = Field(False, description="The box is a single point (GNIS features).")
    quad_code: str | None = None
    gnis_id: str | None = None
    feature_class: str | None = Field(None, description="GNIS class, e.g. Civil, Summit, School.")
    text_garbled: bool = Field(
        False, description="GSToRE stored this name with lost characters ('?')."
    )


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
    )


@register_tool(
    "rgis_resolve_place",
    title="Resolve a New Mexico place",
    description=(
        "Turn a New Mexico place name into WGS84 bounding boxes: the state, the 33 counties, "
        "38 tribal areas (with name variants such as San Juan/Ohkay Owingeh), USGS 7.5' quad "
        "codes, all without a request, then GSToRE's GNIS and quad gazetteers. Accents are "
        "handled. Next: pass a candidate's bbox, or the name itself as place, to "
        "rgis_search_datasets."
    ),
    input_model=ResolvePlaceIn,
    output_model=ResolvePlaceOut,
    surface="places",
    endpoints=["GET gstore.unm.edu/apps/rgis/search/{nm_gnis,nm_quads}.json"],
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
    steps: list[str] = []
    if found.candidates:
        best = found.candidates[0]
        steps.append(
            f"rgis_search_datasets(bbox={list(best.bbox)}) lists datasets overlapping {best.label}."
        )
        if best.is_point:
            steps.append(
                "A GNIS point matches few datasets; pass pad_km (e.g. 5) for an area "
                "(rgis_search_datasets pads point places by 2 km itself)."
            )
    else:
        steps.append(
            "Nothing matched: try another spelling, a kind (county, tribal, quad, gnis), or a "
            "nearby town; or pass a bbox to rgis_search_datasets directly."
        )
    endpoints = list(ctx.stats.endpoints)
    return ResolvePlaceOut(
        candidates=[to_place(c) for c in found.candidates],
        notes=notes,
        next_steps=steps,
        source=Source(
            endpoints=endpoints,
            backend="gstore" if endpoints else "local",
            cached=bool(endpoints) and ctx.stats.requests == 0,
        ),
    )
