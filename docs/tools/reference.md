---
title: "Tool reference"
description: "Every rgis-mcp tool with its inputs, result fields, upstream endpoints, transports and annotations, generated from the tool registry."
type: MCP Tool Reference
tags:
  - tools
  - reference
  - generated
generated:
  by: "process:gen_tools_reference"
  at: "2026-12-07T00:00:00Z"
sources:
  - id: registry
    resource: "https://github.com/idss-mesa/rgis-mcp/tree/main/src/rgis_mcp/tools"
    title: "rgis-mcp tool registry"
    author: "team:idss-mesa"
status: stable
---

# Tool reference

Generated from the tool registry by `scripts/gen_tools_reference.py`; do not edit by hand. 7 tools are listed by default. Inputs are snake_case (camelCase is accepted too) and outputs are camelCase. Every tool has an `outputSchema`. Every result also carries the envelope `resolved`, `notes`, `nextSteps` and `source`, and a failure returns `structuredContent.error` with a stable `code` (see [Troubleshooting](../guides/troubleshooting.md)). Tools still to come are on the [roadmap](roadmap.md).

| Tool | Title | Page | Transports | Default |
| --- | --- | --- | --- | --- |
| [`rgis_browse_themes`](#rgis_browse_themes) | Browse RGIS themes | [discovery](discovery.md) | http, stdio | on |
| [`rgis_get_dataset`](#rgis_get_dataset) | Get an RGIS dataset | [metadata](datasets.md) | http, stdio | on |
| [`rgis_ping`](#rgis_ping) | Check rgis-mcp status | [core](resources-and-prompts.md) | http, stdio | on |
| [`rgis_preview_features`](#rgis_preview_features) | Preview RGIS vector features | [features](features.md) | http, stdio | on |
| [`rgis_render_map`](#rgis_render_map) | Render an RGIS map | [maps](maps.md) | http, stdio | on |
| [`rgis_resolve_place`](#rgis_resolve_place) | Resolve a New Mexico place | [places](places.md) | http, stdio | on |
| [`rgis_search_datasets`](#rgis_search_datasets) | Search RGIS datasets | [discovery](discovery.md) | http, stdio | on |

## rgis_browse_themes

**Browse RGIS themes.** Walk RGIS's theme tree: the 22 top-level themes and 366 folders of the RGIS viewer (or, with scheme='categories', the legacy theme/subtheme/groupname labels). Give a path such as 'Climate/PRISM'; with_counts adds dataset counts. Next: pass a node's path as folder (or its labels as theme/subtheme/groupname) to rgis_search_datasets.

| | |
| --- | --- |
| Surface | `discovery` (see [discovery.md](discovery.md)) |
| Transports | http, stdio |
| Default | on |
| Annotations | readOnly=true, destructive=false, idempotent=true, openWorld=true |
| Upstream endpoints | `GET gstore.edacnm.org/apps/rgis/folders.json`<br>`GET gstore.edacnm.org/apps/rgis/search/categories.json`<br>`GET gstore.edacnm.org/apps/rgis/search/datasets.json` |

**Inputs**

| Name | Type | Required | Default | Description |
| --- | --- | --- | --- | --- |
| `scheme` | `folders` \\| `categories` |  | `"folders"` | folders: the RGIS viewer's theme tree (366 folders; search folder= filter). categories: legacy theme/subtheme/groupname labels (search theme=, subtheme=, groupname= filters; noisy). |
| `path` | string \\| null |  | null | Node path as returned in path: 'Climate/PRISM' for folders, 'Climate > PRISM' for categories; omit for the top level. (max length 300) |
| `folder_id` | string \\| null |  | null | A folder id (folders only). (max length 40) |
| `depth` | integer |  | `1` | 1: children; 2: grandchildren too (categories: one request per child, within the call budget). (>= 1; <= 2) |
| `with_counts` | boolean |  | false | Count datasets in the node's first 6 children (one search request each). |

**Result fields** (besides the common envelope)

| Field | Type | Description |
| --- | --- | --- |
| `scheme` | `folders` \\| `categories` |  |
| `node` | ThemeNode |  |
| `children` | array of ThemeNode |  |
| `countsComplete` | boolean \\| null | False when only some children were counted. |
| `treeSource` | `live` \\| `snapshot` |  |
| `treeRetrieved` | string \\| null | Snapshot date when tree_source=snapshot. |

## rgis_get_dataset

**Get an RGIS dataset.** One RGIS dataset by uuid: title, type, dates, box, categories, its OGC services (WMS, WFS, WCS) and download links (zip archives; never fetched). include adds the FGDC/ISO metadata summary (abstract, time period, originators, constraints), the field list of a vector layer, and download sizes. Always returns a citation and a licence block (status unverified); its use constraints and disclaimer come from the metadata, so only when include has 'metadata' (the default). as_stac adds a STAC 1.1 Item. Next: rgis_render_map for a picture, rgis_preview_features for sample features.

| | |
| --- | --- |
| Surface | `metadata` (see [datasets.md](datasets.md)) |
| Transports | http, stdio |
| Default | on |
| Annotations | readOnly=true, destructive=false, idempotent=true, openWorld=true |
| Upstream endpoints | `GET gstore.edacnm.org/apps/rgis/datasets/{uuid}/services.json`<br>`GET gstore.edacnm.org/apps/rgis/datasets/{uuid}/metadata/{standard}.xml`<br>`GET gstore.edacnm.org/apps/rgis/datasets/{uuid}/attributes.json`<br>`HEAD gstore.edacnm.org/apps/rgis/datasets/{uuid}/{name}.{kind}.{ext}`<br>`GET gstore.edacnm.org/apps/rgis/search/datasets.json`<br>`GET gstore.edacnm.org/apps/rgis/datasets/{uuid}/services/ogc/wms` |

**Inputs**

| Name | Type | Required | Default | Description |
| --- | --- | --- | --- | --- |
| `uuid` | string | yes |  | Dataset uuid from rgis_search_datasets. (max length 64) |
| `include` | array of `metadata` \\| `fields` \\| `sizes` |  |  | metadata: FGDC/ISO summary, citation and licence fields (1 request); fields: attribute names and types (vector, 1 request); sizes: download sizes by HEAD (up to 4 requests). (max items 3) |
| `as_stac` | boolean |  | false | Also return the record as a STAC 1.1 Item (stac). With WMS it reads the layer names from GetCapabilities (1 request unless cached). |

**Result fields** (besides the common envelope)

| Field | Type | Description |
| --- | --- | --- |
| `uuid` | string |  |
| `name` | string |  |
| `title` | string |  |
| `type` | `vector` \\| `imagery` \\| `file` |  |
| `added` | string \\| null | Date added to RGIS (YYYY-MM-DD; E26). |
| `modified` | string \\| null | Metadata last modified (ISO 8601). |
| `bbox` | array of number \\| null | [west, south, east, north], WGS84. |
| `epsg` | integer \\| null | Serving CRS as GSToRE reports it (E24). |
| `author` | string \\| null |  |
| `categories` | array of string | 'Theme > Subtheme > Group'. |
| `services` | array of ServiceOut |  |
| `downloads` | array of DownloadOut |  |
| `metadataStandards` | array of string |  |
| `metadata` | MetadataOut \\| null |  |
| `fields` | array of FieldOut \\| null |  |
| `citation` | string |  |
| `licence` | LicenceOut |  |
| `recordSource` | `services` \\| `search` \\| `index` | services.json, a search hit (fallback) or the local index. |
| `stac` | object \\| null | With as_stac: the record as a STAC 1.1 Item (a GeoJSON Feature that keeps STAC's own field names; mapping in rgis://reference/stac-profile). |

## rgis_ping

**Check rgis-mcp status.** Liveness and capability report: server version, protocol, transport, listed and planned tools (WCS raster subsetting is v0.3), the GSToRE base URL, and circuit-breaker, cache (memory and disk, with its size cap and last sweep) and rate-limit state. Makes no upstream request unless check_api=true, which sends one small GSToRE search to confirm RGIS answers. Next: rgis_ping(check_api=true) to confirm connectivity.

| | |
| --- | --- |
| Surface | `core` (see [resources-and-prompts.md](resources-and-prompts.md)) |
| Transports | http, stdio |
| Default | on |
| Annotations | readOnly=true, destructive=false, idempotent=true, openWorld=true |
| Upstream endpoints | `GET gstore.edacnm.org/apps/rgis/search/datasets.json` |

**Inputs**

| Name | Type | Required | Default | Description |
| --- | --- | --- | --- | --- |
| `check_api` | boolean |  | false | Also make one small GSToRE search request (vector datasets, limit 1) to confirm RGIS answers and report the vector dataset count. |

**Result fields** (besides the common envelope)

| Field | Type | Description |
| --- | --- | --- |
| `pong` | `ok` |  |
| `version` | string |  |
| `protocolVersion` | string |  |
| `transport` | `stdio` \\| `http` |  |
| `tools` | array of string | Tools this deployment lists. |
| `plannedTools` | array of string | Tools designed but not built yet (rgis_get_raster_subset is v0.3, stdio-only and off by default; D12). |
| `rasterEnabled` | boolean |  |
| `endpoints` | Endpoints |  |
| `upstream` | UpstreamCheck \\| null | Present when check_api was set. |
| `health` | Health | Breaker, cache and rate-limit state of this process. |

## rgis_preview_features

**Preview RGIS vector features.** Up to 50 features of an RGIS vector layer in a small area (at most 1 degree), from its WFS, as GeoJSON. Give bbox (WGS84, or UTM / NM State Plane with bbox_crs) or place; default is a 0.05-degree box at the layer centre. properties picks fields; include_geometry=false gives attributes only; where filters the fetched page (partial); with_count adds the total in the area. A full page lists nextBoxes (quadrants) to query, as WFS paging is unavailable. If the WFS fails, returns unfiltered stream features (areaApplied=false). Next: rgis_get_dataset for downloads.

| | |
| --- | --- |
| Surface | `features` (see [features.md](features.md)) |
| Transports | http, stdio |
| Default | on |
| Annotations | readOnly=true, destructive=false, idempotent=true, openWorld=true |
| Upstream endpoints | `GET gstore.edacnm.org/apps/rgis/datasets/{uuid}/services/ogc/wfs`<br>`GET gstore.edacnm.org/apps/rgis/search/{nm_gnis,nm_quads}.json`<br>`GET gstore.edacnm.org/apps/rgis/datasets/{uuid}/services.json`<br>`GET gstore.edacnm.org/apps/rgis/search/datasets.json`<br>`GET gstore.edacnm.org/apps/rgis/datasets/{uuid}/dataset.geojson` |

**Inputs**

| Name | Type | Required | Default | Description |
| --- | --- | --- | --- | --- |
| `uuid` | string | yes |  | Vector dataset uuid. (max length 64) |
| `bbox` | array of number \\| null |  | null | [west, south, east, north]; WGS84 unless bbox_crs; at most 1 degree wide. (min items 4; max items 4) |
| `bbox_crs` | integer \\| null |  | null | EPSG code of bbox: 4326 (default), UTM (26912-26914, 32612-32614) or NM State Plane (32112-32114 m, 2257-2259 US ft). NAD27 is refused. |
| `place` | string \\| null |  | null | A place name instead of bbox. (max length 120) |
| `limit` | integer |  | `10` | Features to return (at most 50 by default). (>= 1; <= 500) |
| `properties` | array of string \\| null |  | null | Only these attribute fields (names from the layer). (max items 30) |
| `include_geometry` | boolean |  | true | False: attributes only (a smaller result). |
| `coord_precision` | integer |  | `6` | Decimal places of coordinates. (>= 1; <= 8) |
| `where` | object of string \\| null |  | null | field -> value equality (case-insensitive), applied to the fetched page only (WFS filters are broken upstream); results are partial. |
| `layer` | string \\| null |  | null | A WFS typename, if several. (max length 120) |
| `with_count` | boolean |  | false | Also count the features in the area (one more WFS request; slow on very large layers). Ignores where. |
| `cursor` | string \\| null |  | null | nextCursor of a stream-fallback result: continues that dataset.geojson stream (not area-filtered). (max length 256) |

**Result fields** (besides the common envelope)

| Field | Type | Description |
| --- | --- | --- |
| `type` | `FeatureCollection` |  |
| `features` | array of Feature |  |
| `uuid` | string |  |
| `typename` | string \\| null | The WFS typename; absent when the WFS failed before naming it. |
| `bbox` | array of number \\| null | Area queried [west, south, east, north], WGS84; in stream mode the area asked for (not applied), absent when none is known. |
| `via` | `wfs` \\| `stream` | wfs: the layer's WFS. stream: its dataset.geojson stream, used because the WFS failed; see areaApplied. |
| `areaApplied` | boolean | False in stream mode: the features are NOT filtered to the area. |
| `returned` | integer |  |
| `truncated` | boolean | True when more features may exist than were returned: the page was full (limit reached) or features were left out to fit the size cap. |
| `partial` | boolean | True when where was applied to one page only. |
| `resolvedPlace` | string \\| null |  |
| `geometryType` | string \\| null |  |
| `fields` | array of FieldDef \\| null | The layer's fields (when properties, where or include_geometry=false needed them). |
| `count` | integer \\| null | with_count: features in the area (WFS 1.1.0 hits), before where. |
| `countStatus` | `ok` \\| `skipped` \\| `failed` \\| `notRequested` | ok, skipped (call budget spent, or no WFS), failed (see notes) or notRequested. |
| `nextBoxes` | array of array of number \\| null | When the page is full: the 4 quadrants of bbox (WGS84, rounded outward) to query one at a time, since WFS paging is unavailable upstream. |
| `nextCursor` | string \\| null | Stream mode only: pass as cursor for the next features of the stream. |
| `warnings` | array of string |  |
| `attribution` | string |  |

## rgis_render_map

**Render an RGIS map.** A PNG map of one RGIS dataset from its WMS (EPSG:4326), returned as an image plus the layer, extent and size. Give bbox (WGS84, or UTM / NM State Plane with bbox_crs) or place; default is the layer's own extent. point=[lon, lat] also identifies up to 5 vector features there. Maps take 5-10 s upstream; keep width small (default 512). Next: rgis_preview_features for the features' attributes and geometry, or rgis_get_dataset for metadata.

| | |
| --- | --- |
| Surface | `maps` (see [maps.md](maps.md)) |
| Transports | http, stdio |
| Default | on |
| Annotations | readOnly=true, destructive=false, idempotent=true, openWorld=true |
| Upstream endpoints | `GET gstore.edacnm.org/apps/rgis/datasets/{uuid}/services/ogc/wms`<br>`GET gstore.edacnm.org/apps/rgis/search/{nm_gnis,nm_quads}.json`<br>`GET gstore.edacnm.org/apps/rgis/datasets/{uuid}/services.json`<br>`GET gstore.edacnm.org/apps/rgis/search/datasets.json` |

**Inputs**

| Name | Type | Required | Default | Description |
| --- | --- | --- | --- | --- |
| `uuid` | string | yes |  | Dataset uuid. (max length 64) |
| `bbox` | array of number \\| null |  | null | [west, south, east, north]; WGS84 unless bbox_crs. Default: the layer's box, or 1 km on each side of point when only point is given. (min items 4; max items 4) |
| `bbox_crs` | integer \\| null |  | null | EPSG code of bbox: 4326 (default), NAD83 UTM 26912-26914, WGS84 UTM 32612-32614, NM State Plane 32112-32114 (m) or 2257-2259 (US ft). NAD27 is refused. |
| `place` | string \\| null |  | null | A place name instead of bbox. (max length 120) |
| `width` | integer |  | `512` | Image width in pixels; at most the server's limits.max_map_pixels (1024 by default). (>= 64; <= 2048) |
| `height` | integer \\| null |  | null | Image height (at most limits.max_map_pixels, 1024 by default); default keeps the area's proportions. The box is widened (and reported) rather than the image stretched. (>= 64; <= 2048) |
| `transparent` | boolean |  | false | Transparent background (for overlays). |
| `point` | array of number \\| null |  | null | [lon, lat] to identify features there (vector layers; 1 more request). (min items 2; max items 2) |
| `layer` | string \\| null |  | null | A WMS layer name, when the service has several. (max length 120) |

**Result fields** (besides the common envelope)

| Field | Type | Description |
| --- | --- | --- |
| `uuid` | string |  |
| `layer` | string |  |
| `bbox` | array of number | Extent actually drawn [west, south, east, north], EPSG:4326; it may be wider than the area asked for, so the image keeps true proportions. |
| `width` | integer |  |
| `height` | integer |  |
| `srs` | string |  |
| `mimeType` | string |  |
| `imageBytes` | integer |  |
| `resolvedPlace` | string \\| null |  |
| `identify` | array of IdentifiedFeature \\| null | Features at point (at most 5); null when no point was given. |
| `attribution` | string |  |

## rgis_resolve_place

**Resolve a New Mexico place.** Turn a New Mexico place name into WGS84 bounding boxes: the state, the 33 counties, 38 tribal areas (with name variants such as San Juan/Ohkay Owingeh) and USGS 7.5' quad codes without a request, then GSToRE's GNIS and quad gazetteers. PLSS townships ('T10N R4E', no request) and sections ('NE1/4 Sec 15 T10N R4E', up to 3 WFS reads) resolve when the township snapshot is bundled; rgis://reference/plss says whether it is. Accents are handled. Next: pass a candidate's bbox, or the name itself as place, to rgis_search_datasets.

| | |
| --- | --- |
| Surface | `places` (see [places.md](places.md)) |
| Transports | http, stdio |
| Default | on |
| Annotations | readOnly=true, destructive=false, idempotent=true, openWorld=true |
| Upstream endpoints | `GET gstore.edacnm.org/apps/rgis/search/{nm_gnis,nm_quads}.json`<br>`GET gstore.edacnm.org/apps/rgis/datasets/{uuid}/services/ogc/wfs` |

**Inputs**

| Name | Type | Required | Default | Description |
| --- | --- | --- | --- | --- |
| `name` | string | yes |  | A county ('Doña Ana'), tribal area ('Zuni', 'Ohkay Owingeh'), named feature ('Española', 'Sandia Peak'), USGS quad name or code ('35106-A5'), 'New Mexico', or a PLSS description ('T10N R4E', 'T10N R4E S15', 'NE1/4 SW1/4 Sec 15 T10N R4E NMPM'; resolved when the township snapshot is bundled, which rgis://reference/plss reports). A 'kind:' prefix ('tribal:San Juan') picks the kind. (min length 1; max length 120) |
| `kind` | `auto` \\| `state` \\| `county` \\| `tribal` \\| `quad` \\| `gnis` \\| `plss` |  | `"auto"` | auto recognises PLSS descriptions, then tries local sources (state, county, tribal, quad codes) and the GNIS gazetteer; the others restrict to one source (plss parses PLSS township, range, section and aliquot parts; the lookup needs the township snapshot, and rgis://reference/plss says whether it is bundled). |
| `limit` | integer |  | `5` | Most candidates returned. (>= 1; <= 10) |
| `pad_km` | number |  | `0.0` | Grow each box by this many km (useful for GNIS points). (>= 0; <= 100) |

**Result fields** (besides the common envelope)

| Field | Type | Description |
| --- | --- | --- |
| `candidates` | array of PlaceOut |  |

## rgis_search_datasets

**Search RGIS datasets.** Search the RGIS catalog (956 vector layers, 1,018 files, 89.6k imagery tiles): words, file names, theme folders, categories, type, format, OGC service, a place or bbox (overlap, ranked by fit), dates added, latest_only to collapse monthly versions. Compact results; page with next_cursor. Next: rgis_get_dataset(uuid) for metadata, services and downloads.

| | |
| --- | --- |
| Surface | `discovery` (see [discovery.md](discovery.md)) |
| Transports | http, stdio |
| Default | on |
| Annotations | readOnly=true, destructive=false, idempotent=true, openWorld=true |
| Upstream endpoints | `GET gstore.edacnm.org/apps/rgis/search/datasets.json`<br>`GET gstore.edacnm.org/apps/rgis/folders.json`<br>`GET gstore.edacnm.org/apps/rgis/search/{nm_gnis,nm_quads}.json` |

**Inputs**

| Name | Type | Required | Default | Description |
| --- | --- | --- | --- | --- |
| `query` | string \\| null |  | null | Full-text words (GSToRE), or a dataset file/layer name such as 'NM911_Address_202611' (matched in the local index). (max length 200) |
| `title` | string \\| null |  | null | Words in the dataset title. (max length 200) |
| `keywords` | string \\| null |  | null | Metadata keywords. (max length 200) |
| `author` | string \\| null |  | null | max length 200 |
| `folder` | string \\| null |  | null | A theme folder path ('Climate/PRISM') or id from rgis_browse_themes; includes subfolders. (max length 300) |
| `theme` | string \\| null |  | null | Legacy category theme label. (max length 120) |
| `subtheme` | string \\| null |  | null | max length 120 |
| `groupname` | string \\| null |  | null | max length 120 |
| `data_type` | `vector` \\| `imagery` \\| `file` \\| null |  | null | vector (956 layers with WMS/WFS), imagery (89.6k orthophoto and raster tiles) or file (1,018 downloads). Omitted with an area: vector and file. |
| `format` | string \\| null |  | null | Download format, e.g. shp, tif. (max length 20) |
| `service` | `wms` \\| `wfs` \\| `wcs` \\| null |  | null |  |
| `bbox` | array of number \\| null |  | null | [west, south, east, north]; WGS84 degrees unless bbox_crs. (min items 4; max items 4) |
| `bbox_crs` | integer \\| null |  | null | EPSG code of bbox: 4326 (default), UTM (26912-26914, 32612-32614) or NM State Plane (32112-32114 m, 2257-2259 US ft); converted to WGS84. NAD27 is refused. |
| `place` | string \\| null |  | null | A place name resolved like rgis_resolve_place ('Bernalillo County', 'tribal:Zuni', '35106-A5'); its first candidate is used. (max length 120) |
| `pad_km` | number \\| null |  | null | Grow the place's box by this many km. Default: 2 km for point places (GNIS features), 0 otherwise. (>= 0; <= 100) |
| `bbox_match` | `overlaps` \\| `inside` |  | `"overlaps"` | overlaps: datasets touching the area (statewide layers included); inside: datasets lying within it. |
| `added_after` | string \\| null |  | null | Added to RGIS on or after (YYYY[-MM[-DD]]). (max length 10) |
| `added_before` | string \\| null |  | null | Added to RGIS on or before (YYYY[-MM[-DD]]). (max length 10) |
| `sort` | `relevance` \\| `newest` \\| `oldest` \\| `title` \\| null |  | null | Default: relevance with query or an area (an area ranks by fit), else newest. |
| `latest_only` | boolean |  | false | Keep only the newest of datasets differing by a date (vector, file). |
| `limit` | integer |  | `10` | >= 1; <= 50 |
| `cursor` | string \\| null |  | null | next_cursor of a previous result; repeats that search's filters. (max length 16384) |
| `view` | `compact` \\| `standard` |  | `"compact"` | compact: id, name, title, type, date; standard adds the rest. |

**Result fields** (besides the common envelope)

| Field | Type | Description |
| --- | --- | --- |
| `total` | integer \\| null | Matches in all; absent when not known exactly (complete=false). |
| `returned` | integer |  |
| `nextCursor` | string \\| null |  |
| `complete` | boolean | False when matches beyond those fetched may exist (see hints). |
| `results` | array of DatasetHit |  |
| `strategy` | `gstore` \\| `index` \\| `gstore+filter` | gstore: GSToRE search; index: the local vector/file index; gstore+filter: GSToRE matches filtered locally. |
| `appliedFilters` | object of string |  |
| `unsupportedFilters` | array of Unsupported |  |
| `resolvedPlace` | ResolvedPlace \\| null |  |
| `index` | IndexInfo \\| null |  |
| `hints` | array of string |  |
| `attribution` | string |  |
