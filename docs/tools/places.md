---
title: "Places"
description: "rgis_resolve_place: counties, tribal areas, USGS quads and GNIS names to WGS84 boxes; accents, name variants and projected boxes (bbox_crs)."
type: Guide
tags:
  - tools
  - places
  - gazetteer
  - coordinates
generated:
  by: "claude/opus-5.5"
  at: "2026-12-03T00:00:00Z"
sources:
  - id: design
    resource: "https://github.com/idss-mesa/rgis-mcp/blob/main/DESIGN.md"
    title: "rgis-mcp DESIGN.md (D16 coordinates, D17 places)"
    author: "team:idss-mesa"
  - id: research
    resource: "https://github.com/idss-mesa/rgis-mcp/blob/main/RESEARCH.md"
    title: "rgis-mcp RESEARCH.md (E11, E19, E24, E25)"
    author: "team:idss-mesa"
status: draft
stale_after: "2027-06-03T00:00:00Z"
---

# Places

`rgis_resolve_place` turns a New Mexico place name into WGS84 bounding boxes
(`[west, south, east, north]` in degrees). The search, map and feature tools accept the
same names directly as `place`, so an agent calls this tool when it wants to see or choose
between the candidates.

## Kinds and sources

| Kind | Source | Upstream requests |
|---|---|---|
| `state` | "New Mexico", from the bundled county snapshot | 0 |
| `county` | The 33 counties (bundled `nm_counties` snapshot) | 0 |
| `tribal` | The 38 tribal areas of the 2020 Census AIANNH layer on RGIS (bundled snapshot) | 0 |
| `quad` | USGS 7.5-minute quad codes (`35106-A5`) from a deterministic grid; quad names from GSToRE's `nm_quads` gazetteer | 0 for a code, 1 for a name |
| `gnis` | GSToRE's `nm_gnis` gazetteer: towns, peaks, schools and other named features | 1 |

`kind="auto"` (the default) tries the local sources first and then the GNIS gazetteer.
Gazetteer answers are cached for 7 days and always requested with `limit=10`. A
`kind:` prefix in the name picks the kind, which matters when a name is ambiguous:
`tribal:San Juan` is Ohkay Owingeh, `county:San Juan` is the county.

Each candidate carries `label`, `kind`, `bbox`, `confidence` (1.0 for an exact match,
lower for prefix, fuzzy or partial matches), `source` (`snapshot`, `gazetteer` or
`grid`, plus `wfs` for PLSS), `isPoint`, and where they apply `quadCode`, `gnisId` and
`featureClass`; PLSS candidates add `plssId`, `firstDivisionId`, `approximate` and
`notes`.

## Accents and spelling

Names are accent-folded before any gazetteer call, because GSToRE's gazetteers find
nothing for accented queries (RESEARCH E11). `Española`, `Doña Ana` and `Peñasco` all
work, as do their unaccented spellings. Some names are stored upstream with lost
characters (`?` in place of a letter); such candidates are flagged `textGarbled: true`.

## Tribal areas

The 38 areas are 24 reservations and pueblos, 12 off-reservation trust lands and 2
joint-use areas. The resolver accepts the usual name variants, for example
**Ohkay Owingeh** and San Juan, **Kewa** and Santo Domingo, **Diné** and Navajo; the full
list is in `rgis://reference/tribal-areas`. A reservation that also has off-reservation
trust land gets an extra "all lands in New Mexico" candidate covering both. The boxes are
bounding boxes of statistical boundaries, not legal boundaries, and every tribal result
carries a data-sovereignty note; see [Tribal data](../guides/tribal-data.md).

## Points and padding

GNIS features are points (`isPoint: true`). `pad_km` (0 to 100) grows every box by that
many kilometres. `rgis_search_datasets` searches a point place as a box 2 km around it
unless you pass `pad_km`. Few datasets match a bare point, so pad generously for
"near X" questions.

## Projected boxes: `bbox_crs`

Agents normally give WGS84 longitude and latitude. `rgis_search_datasets`,
`rgis_render_map` and `rgis_preview_features` also accept a box in a projected
coordinate system with `bbox_crs` (DESIGN D16):

| `bbox_crs` | Meaning | Handling |
|---|---|---|
| `4326`, `4269` | WGS84, NAD83 geographic | Passed through |
| `26912`, `26913`, `26914` | NAD83 / UTM zones 12N to 14N (m) | Converted |
| `32612`, `32613`, `32614` | WGS84 / UTM zones 12N to 14N (m) | Converted |
| `32112`, `32113`, `32114` | NAD83 / New Mexico State Plane East, Central, West (m) | Converted |
| `2257`, `2258`, `2259` | NAD83 / New Mexico State Plane East, Central, West (US survey ft) | Converted |
| NAD27 (`4267`, `26701` to `26722`, `32012` to `32014`) | NAD27 geographic, UTM and State Plane | Refused with `invalid_argument` |

Conversion uses a pure-Python Transverse Mercator (Karney 2011 series) with densified
edges, so the WGS84 box always encloses the projected one. Only EPSG:4326 boxes are ever
sent to GSToRE: its search returns HTTP 520 for a projected `epsg=` and its WMS refuses
State Plane (RESEARCH E19). **NAD27 is refused** because moving NAD27 coordinates to NAD83
needs the NADCON datum-shift grids; in New Mexico the shift is tens of metres and varies
across the state, and a formula without the grids would place boxes wrongly without
saying so. Convert NAD27 data in GIS software first.

## PLSS (planned for v0.2)

Planned for v0.2 (needs the township snapshot): `kind="plss"` for Public Land Survey
System descriptions such as `T10N R4E` or `T10N R4E S15` on the New Mexico Principal
Meridian. Townships will come from a bundled snapshot of the BLM CadNSDI township layer
on RGIS (no request); a section will need a small, cached WFS lookup. The resolver is in
the tree, but this build bundles no township snapshot yet, so a PLSS description gets a
note asking for a `bbox` instead. A PLSS `place` in the search, map and feature tools then
fails with `not_found`, and that note is its `details.reason` and part of its hint.
`rgis://reference/plss` lists the accepted forms and says whether the snapshot is present.

## Next steps

Pass a candidate's `bbox`, or the name itself as `place`, to `rgis_search_datasets`
([Discovery](discovery.md)), `rgis_render_map` ([Maps](maps.md)) or
`rgis_preview_features` ([Features](features.md)).
