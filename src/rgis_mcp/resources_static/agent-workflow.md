# rgis-mcp agent workflow

> **Early build (M3).** Discovery works: `rgis_ping`, `rgis_resolve_place`,
> `rgis_browse_themes` and `rgis_search_datasets`. The dataset, map and feature tools
> arrive in M4 (DESIGN.md section 8).

RGIS is New Mexico's Resource Geographic Information System clearinghouse, run by the Earth
Data Analysis Center (EDAC) at UNM. rgis-mcp reads it through EDAC GSToRE v3. No account or
key is needed.

## The usual path

1. **Check the server.** `rgis_ping(check_api=true)` confirms GSToRE answers and shows
   circuit-breaker, cache and rate-limit state.
2. **Resolve the place.** `rgis_resolve_place(name=...)` turns the state, a county, a tribal
   area, a USGS quad code or name, or a GNIS feature into bounding boxes. Counties, tribal
   areas and quad codes resolve locally with no request. Accented names (Española, Doña Ana)
   work. Prefix a kind when a name is ambiguous: `tribal:San Juan` (Ohkay Owingeh) versus
   `county:San Juan`.
3. **Find datasets.**
   - `rgis_browse_themes` walks the 22 themes and 366 folders (`path='Climate/PRISM'`,
     `with_counts=true`).
   - `rgis_search_datasets` takes words, a `folder`, legacy `theme`/`subtheme`/`groupname`
     labels, `data_type`, `format`, `service`, a `place` or `bbox`, `added_after` and
     `added_before`, and `latest_only`. Results are compact; `view='standard'` adds boxes,
     services, formats and categories. Page with `next_cursor`.
   - About 98% of records are imagery tiles. With an area and no `data_type`, search lists
     vector and file datasets and reports how many imagery tiles lie inside the area.
   - Read `rgis://reference/search-parameters` for how each filter is applied.
4. **Inspect one dataset** *(M4)*. `rgis_get_dataset(uuid=...)` returns services, metadata
   summary, fields, download sizes and a citation.
5. **Look at the data** *(M4)*. `rgis_render_map` returns a small PNG from WMS;
   `rgis_preview_features` returns up to 50 GeoJSON features from WFS.

## Things to know

- **Search by area.** GSToRE's own `box=` filter only matches datasets that lie *entirely
  inside* the box, so statewide layers never match a county. rgis-mcp tests overlap against a
  local index of the vector and file records (DESIGN.md D13) and ranks results by how well
  each box fits the area, so county-sized layers come before statewide ones. Use
  `bbox_match='inside'` for local layers only. Imagery keeps GSToRE's "inside" test, which
  suits small tiles.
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
