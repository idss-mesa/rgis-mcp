---
title: "Roadmap"
description: "What v0.2 adds (built in the private repository), the raster tool in v0.3 and the rgis-stac backend in v0.4."
type: Reference
tags:
  - tools
  - roadmap
generated:
  by: "claude/opus-5.5"
  at: "2026-12-05T00:00:00Z"
sources:
  - id: design
    resource: "https://github.com/idss-mesa/rgis-mcp/blob/main/DESIGN.md"
    title: "rgis-mcp DESIGN.md (section 8, milestones)"
    author: "team:idss-mesa"
status: draft
stale_after: "2027-06-03T00:00:00Z"
---

# Roadmap

v0.1 (milestones M0 to M5) delivered the seven tools, the guides and reference resources,
the `rgis_find_data_for_place` prompt and the STAC crosswalk. v0.1.0 is tagged after three
green nightly live checks.

## v0.2

v0.2 is built in the private repository; it is released when the repository goes public.

| Item | Status |
|---|---|
| This documentation site (OKF v0.2, `llms.txt`) | built; published when the repository is public |
| Docker image (HTTP on 8080, host allow-list by default, cache volume; see [Install](../getting-started/install.md#docker)) | built (not pushed to any registry) |
| `server.json` for the MCP registry (`io.github.idss-mesa/rgis-mcp`) | built; published by hand at go-public |
| Release workflow (PyPI; publishes only from a public repository, behind owner gates) | built |
| Install script (`scripts/install.sh`) | built |
| Disk cache: size cap (`cache.disk_max_mb`), periodic sweep, `--clear-cache` | built |
| Opt-in feature counts (`with_count`, WFS 1.1.0 `RESULTTYPE=hits`) | built (see [Features](features.md#feature-counts)) |
| Bounded `dataset.geojson` fallback for a broken WFS (`via`, `areaApplied`, `nextCursor`) | built (see [Features](features.md#fallback-for-a-broken-wfs)) |
| `nextBoxes` (the four quadrants of a full page's box) instead of paging | built |
| WFS 1.1.0 `STARTINDEX` paging | dropped for v0.2: inconsistent on GSToRE's MapServer (see [Features](features.md#paging)) |
| PLSS places (`kind=plss`: townships and sections) | built: townships from a bundled BLM CadNSDI snapshot, sections live from RGIS (see [Places](places.md#plss)) |
| Prompts `rgis_sample_vector_data`, `rgis_imagery_for_area`, `rgis_cite_datasets` | built (see [Resources and prompts](resources-and-prompts.md)) |
| The move to the relocated host `gstore.edacnm.org`, with a workaround for its `PROPERTYNAME` bug (fields selected locally) | built (see [Features](features.md)) |

The repository goes public only after EDAC has been told about the project and its
request pattern, and the owner has confirmed it.

## v0.3

- **`rgis_get_raster_subset`**: WCS 1.0.0 GetCoverage subsets of imagery, with `FORMAT`
  from DescribeCoverage and pixel caps. It writes files into a confined directory, so it
  is **off by default** (`raster.enabled`) and offered **over stdio only** (DESIGN D12).
  WCS fails on the LiDAR rasters tested (RESEARCH E17).
- A search-only adapter for the `rgisarchive` app, if EDAC agrees.

## v0.4

- The STAC crosswalk moves to an `rgis-crosswalk` package in the sibling project
  rgis-stac.
- A `stac` catalog backend: `RGIS_MCP_CATALOG__BACKEND=stac` with
  `RGIS_MCP_CATALOG__STAC_URL` swaps search and record lookup to an rgis-stac STAC API,
  with a parity suite against the GSToRE backend. Item-level access (WMS, WFS, metadata,
  sizes) stays with GSToRE. See [STAC crosswalk](../guides/stac-crosswalk.md).
