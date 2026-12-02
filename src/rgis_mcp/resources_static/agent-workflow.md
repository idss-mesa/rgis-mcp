# rgis-mcp agent workflow

> **Skeleton (M1).** Only `rgis_ping` exists in this build. The data tools named below arrive
> in M3–M5 (DESIGN.md section 8); this guide fills in as they land.

RGIS is New Mexico's Resource Geographic Information System clearinghouse, run by the Earth
Data Analysis Center (EDAC) at UNM. rgis-mcp reads it through EDAC GSToRE v3. No account or
key is needed.

## The usual path

1. **Check the server.** `rgis_ping(check_api=true)` confirms GSToRE answers and shows
   circuit-breaker, cache and rate-limit state.
2. **Resolve the place** *(M3)*. `rgis_resolve_place(name=...)` turns a county, quad, GNIS
   place name or tribal area into a bounding box. Accented names (Española, Doña Ana) work.
3. **Find datasets** *(M3)*. `rgis_browse_themes` walks the theme tree;
   `rgis_search_datasets` searches with `place` or `bbox`, `data_type`, dates and text.
   About 98% of records are imagery tiles, so set `data_type=vector` for map layers.
4. **Inspect one dataset** *(M4)*. `rgis_get_dataset(uuid=...)` returns services, metadata
   summary, fields, download sizes and a citation.
5. **Look at the data** *(M4)*. `rgis_render_map` returns a small PNG from WMS;
   `rgis_preview_features` returns up to 50 GeoJSON features from WFS.

## Things to know

- **Search by area.** GSToRE's own `box=` filter only matches datasets that lie *entirely
  inside* the box, so statewide layers never match a county. rgis-mcp works around this with
  a small local index of the non-imagery records (DESIGN.md D13).
- **Names.** No GSToRE search parameter matches a dataset's file or layer name; the local
  index does.
- **Versions and duplicates.** Many layers have monthly or yearly versions, and results can
  repeat; `latest_only` collapses a series.
- **Politeness.** EDAC runs GSToRE on shared university infrastructure. rgis-mcp sends at
  most 1 request per second across all tools and at most 8 per tool call
  (`call_budget_exceeded` past that). Prefer narrow searches and small limits.
- **Errors.** `upstream_unavailable` with a `retryAfterSeconds` detail means a family's
  circuit breaker is open; read `rgis://reference/endpoint-status` and retry later.
  `upstream_error` after an HTTP 520 usually means one dataset's service is broken upstream;
  try another dataset.
- **Licence.** RGIS terms of use are unverified. Cite EDAC/RGIS and each dataset's
  originator.
