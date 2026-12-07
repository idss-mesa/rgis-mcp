---
title: "Resources and prompts"
description: "The guides, reference resources, dataset templates and prompts rgis-mcp serves (generated table), what each costs upstream, and rgis_ping."
type: Reference
tags:
  - tools
  - resources
  - prompts
  - status
generated:
  by: "claude/opus-5.5"
  at: "2026-12-05T00:00:00Z"
sources:
  - id: resources
    resource: "https://github.com/idss-mesa/rgis-mcp/blob/main/src/rgis_mcp/resources.py"
    title: "rgis-mcp resources.py"
    author: "team:idss-mesa"
  - id: prompts
    resource: "https://github.com/idss-mesa/rgis-mcp/blob/main/src/rgis_mcp/prompts.py"
    title: "rgis-mcp prompts.py"
    author: "team:idss-mesa"
status: draft
stale_after: "2027-06-03T00:00:00Z"
---

# Resources and prompts

Besides its tools, rgis-mcp serves MCP **resources** (documents an agent reads) and
**prompts** (task templates a user picks). The table at the end of this page is generated
from the server's own lists, so it always matches what `resources/list`,
`resources/templates/list` and `prompts/list` return.

## Where to start

- Read **`rgis://guide/agent-workflow`** first. It explains the usual path from a question
  to a dataset, the GSToRE quirks, the politeness limits and the error codes. It is
  mirrored on this site as [Agent workflow](../guides/agent-workflow.md).
- Read **`rgis://guide/data-policy`** before advising on redistribution, citation or
  tribal data ([Data policy](../guides/data-policy.md)).
- Read **`rgis://guide/ogc-cookbook`** when a user wants whole layers in QGIS or GDAL
  ([OGC cookbook](../guides/ogc-cookbook.md)).
- After an `upstream_unavailable` error, read **`rgis://reference/endpoint-status`**: the
  GSToRE routes known to be broken, and the live circuit-breaker, cache, rate-limit and
  index state of this server.

- `rgis://reference/plss` lists the PLSS descriptions `rgis_resolve_place` will accept,
  how sections and aliquot parts are found, and the bundled township snapshot behind them
  (BLM CadNSDI: source, date, counts and meridians; see [Places](places.md#plss)).

The guides and `rgis://reference/*` documents cost **no upstream request**: they come
from bundled files, snapshots or the server's own state.

## What the dataset templates cost

The `rgis://dataset/{uuid}` templates run `rgis_get_dataset`, so they do make upstream
requests (and are cached for an hour):

| Template | Upstream requests |
|---|---|
| `rgis://dataset/{uuid}` | 1 |
| `rgis://dataset/{uuid}/metadata` | 2 to 3 |
| `rgis://dataset/{uuid}/fields` | 2 |
| `rgis://dataset/{uuid}/stac` | 2 to 4 |

A resource read that fails because of the caller (an unknown URI, a malformed uuid) is a
JSON-RPC `-32602` error; an upstream or internal failure is `-32603`.

## Prompts

`rgis_find_data_for_place(place, topic?)` walks an agent through resolving a place,
searching, inspecting the two or three best datasets and previewing them, with the
politeness, licence and tribal-data reminders. In Claude Code it is the slash command
`/mcp__rgis__rgis_find_data_for_place`.

Three more prompts script other common paths:

- `rgis_sample_vector_data(dataset, place?, fields?)`: find a vector dataset (by uuid, file
  or layer name, or title words), check its fields and preview a few features with their
  attributes from its WFS. `place` must be small enough for a preview (at most 1 degree
  across; default the layer's centre); `fields` is a comma-separated list of up to 10
  attribute names.
- `rgis_imagery_for_area(place, year?, product?)`: find aerial imagery and other raster
  tiles (NAIP, DOQQ, DEM, US Topo) covering a place, with acquisition dates, sizes and a map
  preview. `year` is `YYYY` or `YYYY-YYYY`; `product` holds imagery words such as `NAIP`.
- `rgis_cite_datasets(uuids, style?)`: citations, credit lines and use constraints for up
  to 10 datasets a work used, with EDAC/RGIS as distributor. `style` is `text` (default) or
  `bibtex`.

Each is also a slash command in Claude Code (`/mcp__rgis__<prompt name>`). All four are in
the generated table below.

## rgis_ping

`rgis_ping` is the `core` tool. Without arguments it makes **no** upstream request and
reports the server version, protocol, transport, the listed and planned tools, whether
raster is enabled, the GSToRE base URL, and the health of each endpoint family: its
circuit-breaker state, the cache (entries, hits, the oldest entry's age, and for the disk
layer its hits, files, bytes, size cap and last sweep) and the rate limiter. `check_api=true` adds one small GSToRE search to confirm that RGIS answers.
`rgis-mcp --check` runs the same report offline from the command line.

## Every resource, template and prompt

<!-- BEGIN GENERATED RESOURCES (scripts/gen_resource_docs.py; do not edit) -->

**Resources** (no upstream request)

| URI | Title | MIME type | Description |
| --- | --- | --- | --- |
| `rgis://guide/agent-workflow` | Agent workflow | `text/markdown` | How to go from a question to an RGIS dataset: check the server, resolve the place, search, inspect, preview; GSToRE quirks, politeness limits and error codes. |
| `rgis://guide/data-policy` | Data policy | `text/markdown` | Licence status (unverified), how to cite a dataset and its originators, tribal lands and Indigenous data (CARE principles), personal data, downloads and politeness. Read it before advising on redistribution or tribal data. |
| `rgis://guide/ogc-cookbook` | OGC cookbook | `text/markdown` | Using RGIS WMS, WFS, WCS and downloads directly (QGIS, GDAL): URL patterns, layer names from GetCapabilities, axis order, the broken FILTER and FEATUREID, size limits. |
| `rgis://reference/categories` | Categories | `application/json` | The legacy theme > subtheme > groupname labels used by vector and file datasets, with dataset counts, for rgis_search_datasets(theme=, subtheme=, groupname=). From the local index. |
| `rgis://reference/counties` | New Mexico counties | `application/json` | The 33 counties with WGS84 bounding boxes (bundled nm_counties snapshot). |
| `rgis://reference/endpoint-status` | Endpoint status | `application/json` | GSToRE routes and behaviours known to be broken, plus live circuit-breaker, cache and rate-limit state of this server. Read it after an upstream_unavailable error. |
| `rgis://reference/plss` | PLSS townships | `application/json` | The PLSS (township, range, section) descriptions rgis_resolve_place accepts, and the BLM CadNSDI township snapshot behind them when it is bundled ('available' says whether it is): source, date, counts and meridians; how sections and aliquot parts are found. |
| `rgis://reference/search-parameters` | Search parameters | `text/markdown` | How rgis_search_datasets applies each filter: the gstore, index and gstore+filter strategies, area overlap versus GSToRE's inside-only box, latest_only, sorting, cursors and the GSToRE quirks handled. |
| `rgis://reference/stac-profile` | STAC profile | `application/json` | How a GSToRE record maps to a STAC 1.1 Item (rgis_get_dataset as_stac, rgis://dataset/{uuid}/stac): extensions, datetime rules, assets, links and the rgis: properties. Shared contract with rgis-stac. |
| `rgis://reference/themes` | Theme folders | `application/json` | Every folder of the RGIS theme tree (22 themes, 366 folders) with its path and id, for rgis_search_datasets(folder=...). From the bundled snapshot. |
| `rgis://reference/tribal-areas` | Tribal areas | `application/json` | The 38 tribal areas of the 2020 Census AIANNH layer with bounding boxes and the name variants rgis_resolve_place accepts; includes a data-sovereignty note. |

**Resource templates** (each runs `rgis_get_dataset`, so it makes upstream requests)

| URI template | Title | MIME type | Description |
| --- | --- | --- | --- |
| `rgis://dataset/{uuid}` | Dataset | `application/json` | One dataset: type, services, downloads, citation and licence (rgis_get_dataset with include=[]). Makes 1 upstream request. |
| `rgis://dataset/{uuid}/metadata` | Dataset metadata | `application/json` | The dataset plus its FGDC or ISO metadata summary: abstract, originators, time period, keywords and use constraints. Makes 2-3 upstream requests. |
| `rgis://dataset/{uuid}/fields` | Dataset fields | `application/json` | The dataset plus its attribute fields (vector only). Makes 2 upstream requests. |
| `rgis://dataset/{uuid}/stac` | Dataset STAC Item | `application/geo+json` | Only the dataset as a STAC 1.1 Item (GeoJSON Feature with STAC field names), enriched with its metadata and WMS layer names; mapping in rgis://reference/stac-profile. Makes 2-4 upstream requests. |

**Prompts**

| Prompt | Title | Arguments | Description |
| --- | --- | --- | --- |
| `rgis_find_data_for_place` | Find RGIS data for a place | `place` (required): A New Mexico place: 'Bernalillo County', 'Zuni', 'Santa Fe', 'quad:Albuquerque West' or 'New Mexico'.<br>`topic`: What the data is about: 'roads', 'soils', 'flood zones', '2024 aerial imagery'. Optional. | Walk through finding, inspecting and previewing New Mexico RGIS datasets for a place (county, tribal area, quad, town or feature) and an optional topic. |
| `rgis_sample_vector_data` | Sample an RGIS vector layer | `dataset` (required): A vector dataset: its uuid, its file or layer name ('NM911_Address_202611', 'tl_2020_35_aiannh20') or title words ('road centerlines').<br>`place`: Where to sample, small enough for a preview (at most 1 degree across): 'Santa Fe', 'Zuni', '35106-A6'. Default: the layer's centre.<br>`fields`: Comma-separated attribute names to show (up to 10). | Find a vector dataset, check its fields and preview a few features with their attributes from its WFS, for an optional place. |
| `rgis_imagery_for_area` | Find RGIS imagery for an area | `place` (required): A county, tribal area, USGS quad ('35106-A6', 'quad:Albuquerque West') or town or feature.<br>`year`: Acquisition year or range: '2014' or '2011-2020'.<br>`product`: Imagery words: 'NAIP', 'DOQQ', 'US Topo', 'DEM'. | Find aerial imagery and other raster tiles (NAIP, DOQQ, DEM, US Topo) covering a New Mexico place, with acquisition dates, sizes and a map preview. |
| `rgis_cite_datasets` | Cite RGIS datasets | `uuids` (required): RGIS dataset uuids (from rgis_search_datasets), separated by commas, spaces or new lines; up to 10.<br>`style`: text (default) or bibtex. | Citations, credit lines and use constraints for RGIS datasets a work used, with EDAC/RGIS as distributor. |

<!-- END GENERATED RESOURCES -->
