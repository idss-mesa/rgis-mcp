---
title: "Agent workflow"
description: "How an agent goes from a question to an RGIS dataset (a mirror of the rgis://guide/agent-workflow resource)."
type: Guide
tags:
  - guides
  - agents
  - workflow
  - generated
generated:
  by: "process:gen_resource_docs"
  at: "2026-12-03T00:00:00Z"
sources:
  - id: resource
    resource: "https://github.com/idss-mesa/rgis-mcp/blob/main/src/rgis_mcp/resources_static/agent-workflow.md"
    title: "rgis://guide/agent-workflow (bundled resource)"
    author: "team:idss-mesa"
status: draft
stale_after: "2027-06-03T00:00:00Z"
---

# Agent workflow

The server serves this guide as the resource `rgis://guide/agent-workflow`, and its
instructions tell agents to read it first. The text below the line is copied from the
bundled file by `scripts/gen_resource_docs.py`. For the tools in detail, see the
[tool pages](../tools/index.md).

---

<!-- BEGIN GENERATED GUIDE agent-workflow.md (scripts/gen_resource_docs.py; do not edit) -->

## rgis-mcp agent workflow

> **Pre-alpha (version 0.1.0; v0.2 in progress).** Discovery, access, feature counts and
> the feature-stream fallback, PLSS township and section lookup, the STAC crosswalk and four
> prompts work. WCS raster subsets arrive in v0.3 (DESIGN.md section 8).

RGIS is New Mexico's Resource Geographic Information System clearinghouse, run by the Earth
Data Analysis Center (EDAC) at UNM. rgis-mcp reads it through EDAC GSToRE v3. No account or
key is needed.

### The usual path

1. **Check the server.** `rgis_ping(check_api=true)` confirms GSToRE answers and shows
   circuit-breaker, cache and rate-limit state.
2. **Resolve the place.** `rgis_resolve_place(name=...)` turns the state, a county, a tribal
   area, a USGS quad code or name, or a GNIS feature into bounding boxes. Counties, tribal
   areas and quad codes resolve locally with no request. Accented names (Española, Doña Ana)
   work. Prefix a kind when a name is ambiguous: `tribal:San Juan` (Ohkay Owingeh) versus
   `county:San Juan`.
   - PLSS legal descriptions resolve when the township snapshot is bundled;
     `rgis://reference/plss` says whether it is. `T10N R4E` is a township (from the BLM
     CadNSDI township snapshot, no request), `T10N R4E S15` a section (up to 3 WFS reads) and
     `NE1/4 SW1/4 Sec 15 T10N R4E` an aliquot part (computed and flagged approximate). The
     New Mexico Principal Meridian is assumed unless another is named; `kind='plss'` or a
     `plss:` prefix forces PLSS parsing. The same strings work as `place` in search,
     render_map and preview_features.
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
4. **Inspect one dataset.** `rgis_get_dataset(uuid=...)` returns the type, services
   (WMS/WFS/WCS GetCapabilities URLs), downloads, a citation and the licence block. By
   default (`include=['metadata']`) it adds a metadata summary (abstract, originators, time
   period, keywords, use constraints). `include` replaces that default rather than adding
   to it, so keep `'metadata'` in the list: `include=['metadata','fields']` also returns
   vector attribute fields, and `include=['metadata','sizes']` also reads up to 4 download
   sizes with HEAD requests. Without `'metadata'` the summary, use constraints and citation
   originators are left out. The same views are resources: `rgis://dataset/{uuid}`,
   `/metadata` and `/fields`.
   - `as_stac=true` adds `stac`, the record as a STAC 1.1 Item (WMS layer names read from
     GetCapabilities, the metadata time period and the citation); `rgis://dataset/{uuid}/stac`
     returns only the Item, and `rgis://reference/stac-profile` documents the mapping.
5. **Look at the data.**
   - `rgis_render_map(uuid=..., place=... or bbox=...)` returns a PNG (WMS, EPSG:4326). Width
     and height are at most `limits.max_map_pixels`: 1024 px by default, configurable up to
     2048. Pass `point=[lon, lat]` to identify the features under a point. With no area it
     draws the layer's whole extent, or, when only `point` is given, a box reaching 1 km on
     each side of the point.
   - `rgis_preview_features(uuid=..., place=... or bbox=...)` returns up to 50 GeoJSON
     features from WFS (vector only, area at most 1 degree across). `properties` picks
     columns (names from `include=['metadata','fields']`), `include_geometry=false` returns attributes
     only, and `where={'FIELD': 'value'}` filters the fetched page on the client, so the
     result is marked `partial`.
     Fields are picked locally from full features (the host's PROPERTYNAME fails), so
     `include_geometry=false` saves output size, not download time.
     `with_count=true` adds the count in the area, a full page lists `nextBoxes` to query
     instead of paging, and a broken WFS gives stream features with `areaApplied=false`.
   - Boxes in UTM (EPSG:26912-26914, 32612-32614) or NM State Plane (32112-32114 m,
     2257-2259 US ft) are accepted with `bbox_crs`. NAD27 is refused.
6. **Use the data elsewhere.** `rgis://guide/ogc-cookbook` shows the service URLs for QGIS
   and GDAL. rgis-mcp never downloads files; it reports links and sizes.

**Prompts.** Four prompts script common paths: `rgis_find_data_for_place` (place, topic),
`rgis_sample_vector_data` (dataset, place, fields), `rgis_imagery_for_area` (place, year,
product) and `rgis_cite_datasets` (uuids, style).

### Things to know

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
  `upstream_unavailable` with an HTTP 502-504 `status` means GSToRE itself is down; place
  lookups for counties, tribal areas and quads, the theme tree and vector or file searches
  still answer from bundled data. `upstream_error` after an HTTP 520 usually means one dataset's service is broken upstream;
  try another dataset.
- **Licence.** RGIS terms of use are unverified. Cite EDAC/RGIS and each dataset's
  originator, and follow its use constraints. Read `rgis://guide/data-policy`, which also
  covers tribal lands and Indigenous data (CARE principles).
- **Layer names.** Names that start with a digit are served with a `g_` prefix; the tools
  read the real name from GetCapabilities. Pass `layer` only if a dataset has several.

<!-- END GENERATED GUIDE -->
