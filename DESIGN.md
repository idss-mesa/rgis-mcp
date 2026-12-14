# rgis-mcp — design

rgis-mcp is a server for MCP **2026-07-28** (the stateless core). It gives LLM agents access to New Mexico's RGIS clearinghouse, which EDAC serves through GSToRE v3.

This file records the architecture and every decision, numbered D1, D2 and so on. The verified facts it relies on are in RESEARCH.md and are cited as `[E#]`.

**Template:** `idss-mesa/ameriflux-mcp` at v0.1.0 (2026-10-24), which descends from edi-mcp and neon-mcp. Where this file is silent, that repository's DESIGN.md applies.

## 1. Goals and non-goals

**Goals**
- An agent can answer "what GIS data does New Mexico have for X in place Y?" and get a few well-chosen datasets with citations.
- It can show a map of any dataset for a place.
- It can preview a vector layer's features and attributes.
- It can explain where to get the full data.
- The server works today against the live GSToRE, with no account or key.
- Later it can switch its catalog to **rgis-stac** without changing its tool names or schemas.
- It is a good neighbour to EDAC's shared, legacy infrastructure.

**Non-goals for v0.1**
- Downloading whole files.
- Harvesting the full corpus. That is rgis-stac's job, and EDAC must approve it.
- Writing anything upstream.
- Covering `rgisarchive`, `epscor`, `elseweb` or EDAC's ArcGIS Online services.
- GDAL, pyproj or shapely dependencies.

## 2. Architecture

```
 MCP client ──stdio / Streamable HTTP (/mcp, stateless)──► server.py (only SDK-coupled module)
                                                              │
                                     registry.py (validate, invoke, budget)   resources.py  prompts.py
                                                              │
                     tools/{core,places,themes,search,datasets,maps,features,raster}.py
                         │                    │                                    │
              backends/ (CatalogBackend D14)  index/ (non-imagery index D13)   access/ (OGC: WMS, WFS, WCS)
                 gstore.py │ stac_api.py           │                               │
                         └────────────────────────┴───────────────┬───────────────┘
                                                 gstore/ client.py  (allow-list per hop, GET/HEAD,
                                                   endpoints.py      shared 1 rps bucket, ≤8 req/call,
                                                   cache.py          TTL + single-flight + stale-if-error,
                                                   health.py         per-family circuit breakers,
                                                   sanitize.py       leak scrubbing)
                                                              │
                                     https://gstore.edacnm.org/apps/rgis/   (or the rgis.unm.edu/gstoredev/ proxy;
                                     old gstore.unm.edu/apps/rgis/ and rgis.unm.edu/gstore/ as fallbacks)
       crosswalk/ (pure: GSToRE record → DatasetRecord → STAC 1.1 Item; shared with rgis-stac, D8)
```

**Package layout.** Modules marked ✅ exist; the rest are planned. M4 put access in `access/` as `services.py` (record loading with fallbacks, service and download resolution, GetCapabilities and DescribeFeatureType through the metadata cache, layer choice, areas), `ogc.py` (capabilities, DescribeFeatureType and exception parsing), `gml.py` and `metadata.py` (FGDC and ISO summaries), with the tools in `tools/{dataset,maps,features}.py`. M3 put discovery in `catalog/` (records, the D13 index, search planning), `places/`, `themes.py` and `tools/{places,discovery}.py` instead of the `index/`, `backends/` and per-tool files first sketched here. `catalog/search.py` is the GSToRE implementation behind `rgis_search_datasets`; the D14 `CatalogBackend` Protocol is extracted from it when the `stac` backend arrives (v0.4), not before.

```
src/rgis_mcp/
  __init__.py ✅ __main__.py ✅ server.py ✅ registry.py ✅ config.py ✅ context.py ✅
  errors.py ✅ sanitize.py ✅ logging.py ✅ instructions.py ✅ resources.py ✅ prompts.py ✅
  models/        common.py ✅  inputs.py  outputs.py
  gstore/        endpoints.py ✅  client.py ✅  cache.py ✅  ratelimit.py ✅  health.py ✅
                 search.py  folders.py  gazetteer.py  records.py  metadata.py  downloads.py
  catalog/       records.py ✅  index.py ✅ (D13)  search.py ✅      textutil.py ✅  snapshots.py ✅  themes.py ✅
  places/        resolve.py ✅  quads.py ✅  tm.py ✅ (pure Transverse Mercator, D16)
  access/        services.py ✅  ogc.py ✅  gml.py ✅  metadata.py ✅  wcs.py (v0.3)
  backends/      base.py  stac_api.py (v0.4; the CatalogBackend Protocol, D14)
  crosswalk/     stac.py ✅  citation.py ✅               # stdlib only (D8); record.py not needed
  resources_static/  agent-workflow.md ✅  search-parameters.md ✅  data-policy.md ✅  ogc-cookbook.md ✅
                     folders.snapshot.json ✅  categories.snapshot.json ✅  counties.snapshot.json ✅
                     tribal.snapshot.json ✅  index.snapshot.json.gz ✅ (D13 fallback)
  tools/         core.py ✅  places.py ✅  discovery.py ✅  dataset.py ✅  maps.py ✅  features.py ✅  raster.py
  transport/     stdio.py ✅  streamable_http.py ✅  healthz.py ✅
```

## 3. Decisions

| # | Decision | Why |
|---|---|---|
| D1 | **Keyless and read-only.** Only GET and HEAD, over https, to the allow-list of GSToRE bases. The allow-list is checked on every redirect hop. `scripts/probe_api.py` and the tests enforce this. **Amended 2026-12-06 (owner decision):** GSToRE moved [E29], so the allow-list holds the relocated host `gstore.edacnm.org/apps/rgis/` (the default `upstream.base_url`) and EDAC's new proxy `rgis.unm.edu/gstoredev/`, with the old `gstore.unm.edu/apps/rgis/` and `rgis.unm.edu/gstore/` kept as fallbacks (one setting, `upstream.base_url`, switches back). `base_url` must be exactly one of the four. A redirect may cross between allowed bases only within the same route family, never into a download route. Links found in records on any allowed base are rebuilt on the configured base. | [E1, E28, E29] No account is needed, and a write could never be justified. |
| D2 | **Tools take a uuid, a place name or an enum, never a URL.** Route templates live only in `gstore/endpoints.py`. | This prevents SSRF and keeps the upstream surface auditable. |
| D3 | **Always send `version=3`** on search. | [E5] v2 truncates its JSON. |
| D4 | **Never fetch download bodies.** At most 4 HEAD requests per call, for sizes. A timeout reports the size as "unknown". v0.2: `datasets/{uuid}/dataset.geojson?limit=` is a bounded feature stream, not a download: the client requires `limit` 1–51, allows only `limit` and `offset`, and refuses every redirect of the stream family. | [E18] Downloads are zips of up to 23.7 GB. |
| D5 | **Never use WFS `FILTER` or `FEATUREID`.** Use only bbox, MAXFEATURES and PROPERTYNAME, plus (v0.2) `RESULTTYPE=hits` on 1.1.0 for opt-in counts. Enforced in code as a per-route parameter allow-list checked on every hop, redirects included: SERVICE, VERSION, REQUEST, TYPENAME, BBOX, MAXFEATURES (1–1000, required on GetFeature), PROPERTYNAME, RESULTTYPE=hits; FILTER, FEATUREID, RESOURCEID and STARTINDEX are refused. Attribute equality (`where`) is applied client-side to the returned page and flagged as partial. **Amended 2026-12-06 (PROPERTYNAME workaround):** the relocated host answers every GetFeature carrying PROPERTYNAME with HTTP 520 [E30], so PROPERTYNAME is sent only when `upstream.wfs_propertyname` is on (default **false**). Off, full features are fetched (same MAXFEATURES and byte caps), the requested fields are selected locally and `include_geometry=false` drops the geometry while parsing; the result carries a note. On, a 520 on a GetFeature with PROPERTYNAME is retried once without it (budget permitting) before any stream fallback. The client guards the switch: while it is off, a WFS request or redirect hop carrying PROPERTYNAME is refused. `RESULTTYPE=hits` never carries it. | [E16, E30] |
| D6 | **WFS 1.0.0 with lon/lat by default.** As built (v0.2): **no STARTINDEX paging**. The recorded guard fixtures show GSToRE's MapServer 6.0.3 honours STARTINDEX neither 0- nor 1-based consistently, and 1.0.0 and 1.1.0 can order features differently [E27]. A full page offers `nextBoxes` (the 4 quadrants) instead; only the `dataset.geojson` fallback pages, by 0-based `offset`. | [E16, E27] 1.1.0 returns lat/lon. |
| D7 | **Layer, typename and coverage ids come from GetCapabilities**, cached for 24 h, never from the raw `name`. | [E14] Names that start with a digit get a `g_` prefix. |
| D8 | **The crosswalk is pure and extractable.** `crosswalk/` imports only stdlib and pydantic, and an import-boundary test enforces this. It moves to an `rgis-crosswalk` package in rgis-stac in v0.4. | It is a shared contract with rgis-stac (§6). |
| D9 | **Politeness budgets.** See the list below this table. | [E5, E12, E13] GSToRE is legacy and slow, and it is shared university infrastructure. |
| D10 | **Licence status is "unverified"** until EDAC confirms it. Search results carry a generic EDAC/RGIS citation. `rgis_get_dataset` carries the per-dataset FGDC block (`origin`, `useconst`, `datacred`), always with the `distliab` disclaimer. As built (M4): the block's constraint fields come from the metadata, so they are filled when `include` has `metadata` (the default); with `include=[]` the licence carries the status, the note and the record's originator. | [E13, E23] |
| D11 | **Upstream HTML is never echoed.** `sanitize()` runs on every upstream-derived string in messages, logs and fixtures. Tests assert the leak markers are gone, and CI greps the tree. | [E20] |
| D12 | **WCS raster subsetting (`rgis_get_raster_subset`) is v0.3, off by default and stdio-only.** It writes into a confined directory. | [E17] WCS is partly broken, and it writes files. |
| D13 | **A local index of the non-imagery records**, refreshed every 24 h, with a bundled snapshot as fallback. See the details below this table. | [E6, E7, E8] |
| D14 | **`CatalogBackend` seam.** See the details below this table. | It future-proofs the server for rgis-stac without changing tool names or schemas. |
| D15 | **Scope:** v0.1 uses the `rgis` app only. `rgisarchive` might become search-only later (Q4). `epscor`, `elseweb`, edacarc20 ArcGIS and ArcGIS Online are out of scope and recorded as candidates for later adapters. | [E21] |
| D16 | **Coordinates.** See the details below this table. | [E19, E24] |
| D17 | **Places.** See the details below this table. | [E11, E25] |
| D18 | **SDK and template.** `mcp>=2.3,<3` with the low-level `mcp.server.Server`. Neither FastMCP nor the 1.x decorators are used. The stateless core: no sessions, no SSE stream, no sampling, roots or logging capability. Conventions, all from ameriflux-mcp: tool prefix `rgis_`, snake_case inputs (camelCase accepted), camelCase outputs, `extra=forbid`, descriptions of at most 600 characters ending in a "Next:" sentence, `outputSchema` on every tool, and the result envelope `{resolved, notes, nextSteps, source}`. | The house template and the MCP 2026-07-28 conformance suite. |
| D19 | **Packaging and release (v0.2).** See the details below this table. | Nothing may publish from a private repo or before the owner flips the switches. |
| D20 | **PLSS (v0.2).** See the details below this table. | [E25, E27, E30] |

**D9 budgets**
- One shared token bucket for every allowed base (one provider, EDAC): 1 request/s, burst 3, at most 2 requests in flight.
- At most 8 upstream requests per tool call (`call_budget_exceeded`). The D13 background index refresh is exempt from this cap, but it does draw from the shared bucket.
- Retry once, with jitter, on idempotent metadata GETs only. Never retry a 520 or GetMap. Honour `Retry-After`.
- Per-family timeouts (§5).
- User-Agent `rgis-mcp/<v> (+https://github.com/idss-mesa/rgis-mcp)`.

**D19 packaging and release (as built, v0.2)**
- `release.yml`: a `verify` job (tag format, tag on main, `check_release --tag`, tests, build, `check_dist`, `twine check`) always runs. The publish jobs (PyPI by trusted publishing in the `pypi` environment, GitHub Release) run only when `github.event.repository.visibility == 'public'` **and** `vars.PUBLISH_ENABLED == 'true'` and the trigger is a `v*` tag on main or a dispatch with `confirm` equal to `publish <tag>`. A tag pushed while private runs `verify` only. The MCP registry entry (`server.json`, `io.github.idss-mesa/rgis-mcp`, schema 2025-12-11) is published by hand with `mcp-publisher`. No image is pushed anywhere.
- `docs.yml` builds on every PR and push; its deploy job additionally needs `vars.RGIS_DOCS_DEPLOY == 'true'`, main, and not a PR. A test forbids publish actions in every other workflow.
- Docker: two-stage, base pinned by digest, uid 10001, HTTP on 0.0.0.0:8080 with `RGIS_MCP_SERVER__ALLOWED_HOSTS=localhost:8080,127.0.0.1:8080` and DNS-rebinding protection on by default (fails closed), the disk cache at `/var/cache/rgis-mcp` on a volume capped by `cache.disk_max_mb`, read-only capable. CI builds it and smoke-tests it with `--network none`.
- Scripts: `bump_version.py`, `check_release.py`, `check_dist.py` (wheel and sdist contents plus a leak scan), `check_history.py` (offline leak scan of the whole git history, reusing the ci.yml regex), `docker_smoke.py`, `install.sh`. The sdist ships no tests until Q1 is settled. `RELEASING.md` is the single go-public checklist.

**D20 PLSS (as built, v0.2)**
- `rgis_resolve_place` (and every `place=`) accepts PLSS legal descriptions: `T10N R4E`, `T10N R4E S15`, written-out forms, meridian names or codes (New Mexico Principal Meridian by default), and aliquot parts (`NE1/4 SW1/4`, `N2`).
- Townships come from a bundled snapshot (`plss_townships.snapshot.json.gz`: PLSSID, label, meridian code, box), built once at build time by `snapshot_static.py refresh plss`. A township costs no request. Without the snapshot, PLSS places give a clear note, never a crash.
  - **Source, as built: BLM's national CadNSDI service, not RGIS** (owner decision 2026-12-06). On the relocated host every WFS GetFeature carrying PROPERTYNAME answers HTTP 520 with a UTF-8 decode error (E30), and the GSToRE harvest sends PROPERTYNAME, so it cannot run there. The default `--plss-source blm` queries `gis.blm.gov/arcgis/rest/services/Cadastral/BLM_Natl_PLSS_CadNSDI/MapServer/1` (layer "PLSS Township"): one layer metadata GET confirming the name, the fields `PLSSID`, `TWNSHPLAB`, `PRINMERCD`, `STATEABBR` and `maxRecordCount`; one `returnCountOnly` count for `STATEABBR='NM'`; then pages of 500 ordered by `PLSSID` (`resultOffset` paging, `outSR=4326`, `maxAllowableOffset=0.0001`, `geometryPrecision=6`). Boxes are the extents of the generalized rings (about 10 m), multipart townships merged. About 9 GETs at 1 request/s. **Built 2026-12-06:** 9 GETs, 3,299 features, 3,295 townships (4 multipart townships merged), all on meridian 23 (New Mexico Principal Meridian); RGIS's 2021 copy counts 3,302 [E27, E30].
  - The BLM host is on a **separate build-time allow-list** in the script (`BLM_BUILD_ALLOW`: `gis.blm.gov`, path prefix `/arcgis/rest/services/Cadastral/BLM_Natl_PLSS_CadNSDI/MapServer/`), enforced by a request hook on the script's own GET-only, no-redirect client. The runtime allow-list (`gstore/endpoints.py`) stays GSToRE-only: the server never contacts BLM (D1, D2 unchanged).
  - The build writes nothing on: an ArcGIS error object (HTTP 200 with `error`), any non-200, `exceededTransferLimit` without progress, a feature returned twice, a count that differs from the rows returned, more than 20 requests, more than 8 MiB a response or 40 MB in all, a leak-marker hit, or a failed shape check. Labels pass through `sanitize()`. The envelope and rows are the same as the GSToRE build's, plus `provider` and a `note` on the generalization; `source` names the BLM query.
  - `--plss-source gstore` keeps the RGIS harvest (GetCapabilities, a hits count, 16 streamed tiles, the same ceilings) for when EDAC fixes the PROPERTYNAME bug.
  - The reader (`places/plss.py`) does not care about the source; `rgis://reference/plss` reports the snapshot's own `source`, `dataset`, `provider` and `note`.
- Sections (still live from GSToRE, with the approximate fallback): one WFS GetFeature on the CadNSDI First Division layer in the central third of the computed 1/36 cell, matching `FRSTDIVID` exactly; on a miss one 3×3-cell window; otherwise the computed cell flagged approximate. At most 3 requests (GetCapabilities shared and cached with the access tools). **No PROPERTYNAME** by default (D5, E30): full features come back and `FRSTDIVID` is read from their attributes, the box from the geometry; `PROPERTYNAME=FRSTDIVID,msGeometry` only with `upstream.wfs_propertyname` on, where a 520 gives the computed cell (no retry). The probe and window without PROPERTYNAME were recorded on the relocated host on 2026-12-06 (both 200); the two 520 answers with it are kept as E30 evidence fixtures. Aliquot boxes are computed and flagged approximate. NM OCD unit letters are not supported. PLSS stays out of the nightly live check.
- `rgis://reference/plss` reports the snapshot's source, date, counts and meridians.

**D13 local index of the non-imagery records**
- It covers about 1,974 records (`vector` plus `file`). Refreshing it takes about 20 pages at `limit=100`, paced at 1 request/s.
- The index fixes three problems:
  - the inside-only `box` semantics, because overlap can be tested locally;
  - name and filename lookup;
  - de-duplication and `latest_only`.
- Imagery (about 89.6k tiles) keeps using upstream `box=`, where "inside" is the right semantics for small tiles.
- The refresh runs outside any tool call: once at startup, then as a background task every `cache.ttl_s.index` seconds (24 h).
  - It keeps one request in flight and takes tokens from the shared bucket, so tool calls still get tokens.
  - It is not charged to `max_requests_per_call`.
  - A tool call never waits for it. When the index is missing or stale, the call uses the last good index or the bundled snapshot and says so in a note.
- This amends the template's "no harvesting" rule. It is the smallest crawl that makes place search correct, and it is disclosed to EDAC (Q3).
- As built (M3, `catalog/index.py`): pages of `catalog.index_page_size` (100) sorted `lastupdate desc`; a crawl is discarded when it sees fewer than 95% of a taxonomy's total, when a page has no usable total (a `total: 0` from a briefly failing GSToRE included), or when a taxonomy shrinks below half the current index. Each taxonomy fetches at most `ceil(total / page_size) + 3` pages (40 at most); `index_page_size` is 50 to 100. After a failure the retry waits 1 h, then 2 h, 4 h and so on, up to the TTL. The index is kept on disk under stdio (cache family `index`). The background task starts in `serve()`, never in tests or `--check`, and is switched off with `catalog.index_refresh=false`. The bundled snapshot (`index.snapshot.json.gz`, about 100 KB, rebuilt by `snapshot_static.py refresh index`) holds 1,968 records from 2026-12-02.

**D14 `CatalogBackend` seam**
- The interface is a Protocol: `search(q) -> SearchPage`, `get_record(uuid) -> DatasetRecord` and `health()`, plus `capabilities: frozenset[Capability]`.
- A filter the active backend cannot honour is returned in `unsupportedFilters`, never silently dropped.
- Backends: `gstore` now; `stac` (an rgis-stac STAC API) in v0.4.
- Item-level access (WMS, WFS, WCS, metadata XML, HEAD) **always** goes to GSToRE.

**D16 coordinates**
- Agents give WGS84 lon/lat.
- UTM 13N (EPSG 26913) and NM State Plane NAD83 (32112, 32113 and 32114 in metres; 2257, 2258 and 2259 in US survey feet) are converted by a small pure-Python Transverse Mercator routine.
- NAD27 input (4267, 267xx) is rejected with an explanation.
- Only 4326 is ever sent to search `box`.
- As built (M4, `places/tm.py`): Karney (2011) series to n^6 on GRS80 (WGS84 for 326xx). `bbox_crs` is accepted by `rgis_search_datasets`, `rgis_render_map` and `rgis_preview_features`; 4326 and 4269 pass through, the 12 projected codes are converted with densified edges (8 segments per side, plus the central meridian when it crosses the box) so the WGS84 box encloses the projected one. NAD27 codes (4267, 26701–26722 UTM, 32012–32014 NM State Plane) and unknown codes give `invalid_argument`. Results outside lon/lat range are refused rather than wrapped.

**D17 places**
- Accent folding (ñ→n and so on) before any gazetteer call.
- `kind=county|quad|gnis|tribal`. Tribal areas come from a bundled snapshot of extents with name variants (Ohkay Owingeh / San Juan; Kewa / Santo Domingo; Diné / Navajo; and others), because no gazetteer has them. As built (M3), the extents are the 38 features of the 2020 Census AIANNH layer on RGIS; a reservation with trust lands also gets an "all lands in New Mexico" candidate.
- A deterministic USGS quad-grid fallback.
- `rgis://guide/data-policy` carries a tribal data-sovereignty note (CARE principles; IAD and pueblo originators).
- PLSS (`kind=plss`, "T10N R3E S12"): built in v0.2 (D20; townships from the bundled BLM CadNSDI snapshot, sections live from GSToRE).

## 4. Tool, resource and prompt surface

Tools of v0.1 (M3–M5), in the order an agent uses them:

| Tool | Surface | Backing | Key inputs → output |
|---|---|---|---|
| `rgis_ping` ✅ | core | none; with `check_api`, one search | → version, protocol, transport, listed and planned tools, the GSToRE base, an optional upstream check, and breaker, cache (with oldest entry age) and rate-limit state. |
| `rgis_resolve_place` ✅ | places | local first (state, county and tribal snapshots, the quad grid; no request), then the `nm_gnis` and `nm_quads` gazetteers (always `limit=10`); v0.2 PLSS: the bundled township snapshot (no request), up to 3 WFS reads for a section (D20) | `name` (a `kind:` prefix allowed), `kind`, `limit≤10`, `pad_km` → candidates `{label, kind, bbox, confidence, source, isPoint, quadCode?, gnisId?, featureClass?, textGarbled?}` |
| `rgis_browse_themes` ✅ | discovery | `folders.json` (24 h, snapshot fallback); `scheme=categories` (`categories.json?node=`) | `path` or `folder_id`, `depth 1–2`, `with_counts` (≤6 searches, `limit=1`) → node and children `{id, name, path, hasChildren, datasetCount?, children?}` |
| `rgis_search_datasets` ✅ | discovery | GSToRE search, the D13 index, or both (strategy per call) | see the list below this table |
| `rgis_get_dataset` ✅ | metadata | `services.json` (fallback `search?uuid=`) | see the list below this table |
| `rgis_render_map` ✅ | maps | WMS 1.1.1 GetMap in EPSG:4326; GetFeatureInfo for vector | `uuid`, `bbox` or `place` (and `bbox_crs`), `width/height 64–limits.max_map_pixels` (1024 by default, 2048 at most), `transparent`, `point?` → a PNG `ImageContent` plus `{layer, bbox, identify?[≤5]}` |
| `rgis_preview_features` ✅ | features | WFS 1.0.0 GetFeature (BBOX, MAXFEATURES; PROPERTYNAME only with `upstream.wfs_propertyname` on, otherwise fields selected locally, D5), GML2 converted to GeoJSON | `uuid`, `bbox` or `place` (span ≤1°), `limit 1–50`, `properties?`, `include_geometry`, `coord_precision`, `where?` (client-side, D5) → FeatureCollection plus `{returned, truncated, warnings}`; 64 KB cap |
| `rgis_get_raster_subset` (v0.3) | raster | WCS 1.0.0 GetCoverage; FORMAT from DescribeCoverage | `uuid`, `bbox` or `place`, `max_pixels`, `bands?` → `{path, size, crs, bytes}`. Stdio only, off by default (D12). |

`rgis_search_datasets` details:
- Inputs:
  - text: `query`, `title`, `keywords`, `author`
  - catalog: `folder`, `theme`, `subtheme`, `groupname`
  - type and format: `data_type=vector|imagery|file`, `format`, `service`
  - place: `bbox` or `place`
  - dates: `added_after`, `added_before`
  - ordering: `sort=newest|oldest|title`
  - paging: `latest_only`, `limit 1–50`, `cursor`
  - output: `view=compact|standard`
  - area matching: `bbox_match=overlaps|inside` (M3 addition)
  - sort also takes `relevance` (the default with words or an area; an area ranks by box fit)
- Output: `{total, returned, nextCursor?, complete, results[], strategy, appliedFilters, unsupportedFilters, resolvedPlace?, index?, hints[], attribution}`.
- Strategies (M3): `gstore` (pass-through, paged upstream), `index` (areas, `latest_only` and dataset names over the D13 index, 0 requests besides one imagery count), and `gstore+filter` (text or folder filters with an area, `latest_only` or title sort: up to 4 pages of 100 GSToRE matches, filtered locally, `complete=false` past that). GSToRE search failures fall back to the index with word matching. `rgis://reference/search-parameters` documents each filter.
- As built after the M3 review:
  - A `query` replaces full-text search only when it is an exact dataset name, or a name prefix of at least 6 characters containing `_`. Tokens such as `co2` or `30m` stay full text, and names containing them are listed as a hint.
  - `latest_only` and `sort='title'` without `data_type` cover vector and file data only, and report `data_type` in `unsupportedFilters`.
  - Point places (GNIS features) are searched as a box 2 km around the point (`pad_km` overrides).
  - Cursor state is re-validated like fresh input; a forged cursor gets `invalid_argument`.
  - `gstore+filter` keeps `newest`/`oldest` upstream so the pages fetched are the right slice. It stays within the call budget and returns what it has, with `complete=false`, if the budget runs out.
  - `total` is absent when `complete=false`.
  - Category paths use ` > ` because labels contain `/`; folder paths with `/` in a name resolve by longest match.
- A cursor carries the normalized filters and the resolved area, so later pages make no place lookup.
- A compact result is about 60–90 tokens.
- A bbox outside New Mexico produces a hint, not an error, because PRISM has CONUS boxes.

`rgis_get_dataset` details:
- `include ⊆ {metadata, fields, sizes}`:
  - `metadata` is an ISO, then FGDC, then GSTORE summary;
  - `fields` comes from `attributes.json`;
  - `sizes` uses at most 4 HEAD requests.
- `as_stac=true` returns a STAC 1.1 Item (✅ M5). With `as_stac`, a WMS GetCapabilities request (cached 24 h) supplies the layer names for the `wms` link when the budget allows; otherwise the item carries an `rgis:wms` GetCapabilities link. On the index fallback (no raw record) `stac` is null with a note.
- The output includes `citation` and `licence {status: "unverified", useConstraints, disclaimer, originators}`.
- As built (M4):
  - Metadata reads **FGDC first, then ISO** (not ISO first): FGDC carries the D10 fields (`origin`, `useconst`, `datacred`, `distliab`) and is much smaller and faster than the regenerated 76 KB ISO document [E13]. GSTORE metadata is not read. A metadata failure is a note, not an error.
  - `include` defaults to `["metadata"]`; `include=[]` makes one request.
  - The record comes from `services.json`; on an upstream failure (not a 404) from `search?uuid=&limit=1`, then from the D13 index. `recordSource` says which.
  - `sizes` HEADs originals first, then by format (zip, tif, sid, shp, geojson, gml, kml, csv, json, xls), within `limits.max_head_requests` (4) and the call budget. A HEAD failure or a missing `Content-Length` gives `sizeStatus: "unknown"`.
  - A tribal-lands dataset (title, name or category words) gets a note pointing to `rgis://guide/data-policy`.
- Service endpoints are derived from the taxonomy when `services[]` lists no wms, wfs or wcs (empty, missing or other keys only): vector gives WMS and WFS, geoimage gives WMS and WCS [E12]. The tool and the crosswalk share this rule.

**Resources**
- `rgis://guide/agent-workflow`, `rgis://guide/data-policy` and `rgis://guide/ogc-cookbook`.
- `rgis://reference/themes` ✅, `/counties` ✅, `/tribal-areas` ✅ (M3 addition), `/search-parameters` ✅, `/endpoint-status` ✅ (known-broken routes plus live breaker, cache, rate-limit and index state), `/categories` and `/stac-profile`.
- Templates: `rgis://dataset/{uuid}`, `/metadata`, `/fields` and `/stac`.
- As built (M4): `rgis_render_map` refuses images over `limits.max_image_bytes` (3 MB by default), because the PNG goes into the result as base64 and must stay within the hard result-size cap. `resources/read` keeps -32602 for caller errors (an unknown resource, a bad argument; -32602 is the 2026-07-28 code for an unknown resource, -32002 being retired) and returns -32603 for upstream or internal failures.
- As built (M4): the guides, `/categories` (legacy theme > subtheme > groupname labels with counts, from the D13 index) and the `rgis://dataset/{uuid}`, `/metadata` and `/fields` templates, which run `rgis_get_dataset` with `include=[]`, `["metadata"]` and `["fields"]` and are cached for 1 h. `/stac` and `/stac-profile` arrive with the crosswalk (M5).
- As built (M5): `rgis://dataset/{uuid}/stac` (only the Item, `application/geo+json`; it runs `rgis_get_dataset` with `include=['metadata']` and `as_stac`) and `rgis://reference/stac-profile` (`crosswalk.stac.profile()`: the mapping, its rules and `profileVersion`). A crosswalk failure on a record is `invalid_argument`, not a retryable upstream error.

**Prompts**
- `rgis_find_data_for_place(place, topic)` in v0.1 (✅ M4: one user message walking resolve → search → get_dataset → render_map/preview_features, with the licence and tribal-data reminders).
- ✅ v0.2: `rgis_sample_vector_data(dataset, place?, fields?)`, `rgis_imagery_for_area(place, year?, product?)` and `rgis_cite_datasets(uuids, style=text|bibtex)` (at most 10 uuids). Every prompt rejects unknown argument names and control characters; values appear as JSON literals in the example calls.

## 5. Network policy, caching, resilience

| Family | Timeout | Cache TTL | Fallback |
|---|---|---|---|
| search | 30 s | 10 min | D13 index for vector and file |
| folders, categories | 20 s | 24 h | bundled snapshot (flagged stale) |
| gazetteer | 20 s | 7 d | county and tribal snapshots, quad grid |
| records (services, attributes) | 45 s | 6 h | `search?uuid=` |
| metadata XML | 45 s | 24 h | omit, with a note |
| WMS | 25 s | 10 min (PNG LRU) | none |
| WFS | 25 s | 15 min | v0.2: `dataset.geojson?limit` (no bbox), then download links |
| WCS (v0.3) | 25 s | none | return the GetCoverage URL and the original size |
| downloads HEAD | 10 s | 6 h | size "unknown" |

**Resilience**
- Single-flight on concurrent identical requests.
- Stale-if-error for up to 7 days.
- One circuit breaker per family: it opens after 3 consecutive failures, cools down for 120 s, and is reported by `rgis_ping` and `rgis://reference/endpoint-status`. After the cool-down one trial request goes through.
  - Failures are network errors, 429 and 5xx. A **520 counts only for search, folders and gazetteer**: from a per-dataset family (records, metadata, WMS, WFS, WCS, downloads) it usually means one broken dataset (E17), which must not pause the service for every other dataset. A 4xx resets the count.
  - Stale-if-error also covers an open breaker: an expired cached copy is served while the family is paused.
- Retries (D9): one, and only for the metadata families (search, folders, gazetteer, records, metadata). They cover network errors (including a body that stalls after its headers), 429 (after `Retry-After`) and 502–504. WMS, WFS, WCS and download HEADs are never retried, and neither is a 500 or a 520. Every attempt and every redirect hop counts against the call budget.
- Concurrency: a request holds one of the `max_concurrency` slots from send until its body has been read. `max_wait_s` bounds the whole wait for a slot, a token and any `Retry-After` block.
- Redirects are followed by hand, at most 2 hops, each checked against the allow-list. A refused hop is reported without its `Location`.

The config's `ogc` timeout covers WMS, WFS and WCS.

**Disk cache (as built, v0.2)**
- Layout `<dir>/<family>/<sha256[:32]>.json`; each record is `{format, schema, key, storedAt, expiresAt, value}`; files 0600, directories 0700; the modification time means "last used" (LRU order).
- A sweep runs 30 s after start and then every `cache.disk_prune_interval_s`: it removes temporary files older than 1 h, entries past their TTL plus `stale_if_error_s`, then evicts to 90% of `cache.disk_max_mb` (256 by default). Values over `cache.disk_max_entry_kb` (4096) stay in memory only. The D13 index copy is exempt from the cap.
- Clearing (`--clear-cache`) deletes only files rgis-mcp wrote (name and format checked). A corrupt, foreign or mis-shaped record is a miss. Default directory: `~/.cache/rgis-mcp`, or `$XDG_CACHE_HOME/rgis-mcp` for new installs; on stdio by default, over http only when `cache.disk_dir` is set (the Docker image sets it). `cache.enabled: false` still keeps the index copy, so restarts do not re-crawl.
- New families: `wfs-hits` (opt-in counts, OGC timeout, no retry) and `stream` (the `dataset.geojson` fallback, OGC timeout, no redirects).

**Config:** `RGIS_MCP_<SECTION>__<FIELD>` with sections `upstream`, `cache`, `limits`, `raster`, `catalog` and `server`. Precedence is flag > env > YAML > defaults. `.env` is not auto-loaded. The only reserved secret is `catalog.stac_token`.

## 6. Relationship to rgis-stac

**Shared contract**
- `crosswalk/stac.py` maps a GSToRE record to a STAC 1.1 Item. It is pure (D8), golden-tested against fixtures, schema-validated (core plus `proj`), and published as `rgis://reference/stac-profile`.
- Golden fixtures: NM911 vector, a NAIP geoimage, PRISM normals with a CONUS bbox, a quarter-quad, a `file` record, and a record with `services: []`.

**Mapping**
- `id` is the uuid.
- `bbox` and `geometry` come from `spatial.bbox` (WGS84).
- **`datetime`** comes from the ISO temporal extent or a year or range parsed from the title, giving `start_datetime`/`end_datetime`. `lastupdate` is used only as a last resort, flagged by `rgis:datetime_source` [E26].
- `updated` is the metadata-modified date.
- **`proj:code` is never taken from `spatial.epsg` for vectors.** The server emits `rgis:serving_epsg` instead and sets `proj:code` from the ISO or FGDC CRS during rgis-stac enrichment [E24].
- Assets:
  - `original`
  - `derived-{fmt}`, typed `application/zip` with `rgis:inner_format`
  - `metadata-iso`, `metadata-fgdc`, `metadata-gstore`
  - `attributes` (vector only)
- Links:
  - `wms` (the web-map-links extension)
  - `rgis:wfs` and `rgis:wcs`, which use namespaced rels
  - `describedby`

**As built (M5, `crosswalk/stac.py`, `PROFILE_VERSION` 1.2.0)**
- `to_item(hit, *, clean, enrichment=None, base=GSTORE_BASE)`: `clean` is required (the server passes `sanitize`), so the module stays importable by rgis-stac without rgis-mcp. It imports only the stdlib; an AST test enforces D8. `parse_title_dates`, `Enrichment` and `profile()` are public, and `build_citation` moved to `crosswalk/citation.py`.
- Dates [E26]: metadata time period, then the title, then the name, then `lastupdate`, recorded in `rgis:datetime_source`. An FGDC period whose reference is "publication date" is not content time and comes after the title and name. Title parsing reads year ranges, month ranges ("July 2025 June 2026"), months, days (ISO, compact `20140609`, written out) and single years; a lenient second pass reads years glued to letters (`TY2021`, `soils1914`). It refuses open periods ("before 1844", "1900-present"), decades ("1970s"), measures ("2000m"), quad codes, uuids and EPSG codes, and any text naming more than one year. It scans at most 500 characters with bounded patterns.
- Every bad input raises `CrosswalkError`. Download, metadata and service URLs are rebuilt from `base`, never copied; a download whose uuid, base or format key does not match is dropped. Profile 1.2.0 (2026-12-06): `base` defaults to the relocated host `gstore.edacnm.org/apps/rgis/` and the server passes its configured base; a download found on any of the four `KNOWN_BASES` is accepted and rebuilt on `base`; `profile(base=...)` adds `acceptedBases`. Only href hosts changed.
- Items validate against the vendored STAC 1.1.0, projection v2.0.0, web-map-links v1.2.0 and scientific v1.0.0 schemas (`tests/schemas/`, `scripts/vendor_stac_schemas.py`), with strict RFC 3339 and IRI format checks. Golden items: the six cases above plus an enriched NM911 item.
- `rgis:*` fields are not declared in `stac_extensions`: their schema belongs to rgis-stac and is not published yet.

**Collections**
- Build them from **folder membership**, not category triples, because the categories are noisy [E10].
- Imagery series come from title patterns (inferred).

**Ownership**
- rgis-stac owns the full harvest (about 920 pages, incremental by `start_time`, ≤1 request/s, **after EDAC agrees**), enrichment, Collections, the `rgis` extension schema and hosting.
- rgis-mcp owns the agent surface, live OGC access, places, guards and caching.

**Switch (v0.4)**
- Set `RGIS_MCP_CATALOG__BACKEND=stac` and `RGIS_MCP_CATALOG__STAC_URL`.
- Only `search` and `get_record` swap.
- A parity suite asserts that both backends agree on id, bbox, asset keys and link rels for the same uuid.

## 7. Featuring (both routes; prepare at v0.1, submit when the repo goes public)

**A. idss-mesa.github.io** (the neon-mcp precedent)
1. Make the repo public and deploy the docs site at `https://idss-mesa.github.io/rgis-mcp/`. It is an OKF v0.2 site with `docs/llms.txt`, `docs/llms-full.txt` and `about/ai-agents.md`, started from ameriflux-mcp's `docs/` and configured since 2026-12-14 in the envirodata-mcp `mkdocs.yml` format and built with Zensical. ✅ Public and deployed 2026-12-14.
2. Open a PR to `idss-mesa/idss-mesa.github.io` that adds:
   - `okf/concepts/rgis-mcp.md` (type "Software Repository", modelled on `okf/concepts/neon-mcp.md`)
   - a bullet in `okf/index.md`
   - an entry in `SUBSITES` in `scripts/gen_agent_surface.py`
   - `Sitemap: https://idss-mesa.github.io/rgis-mcp/sitemap.xml` in `robots.txt`
   - a dated `okf/log.md` entry

   Then run `python3 scripts/gen_agent_surface.py`. Never hand-edit the generated files, and never add `verified:`.

**B. MESA docs** (`idss-mesa/docs`; this is the site whose `llms.txt` the owner pointed to)
1. Add `docs/servers/rgis-mcp.md` (type "MCP Server") alongside the installer-bundled servers.
2. Decide whether to add an `install.sh` flag and pre-install it in the MESA images (CLI, JupyterLab, RStudio Geospatial).
3. Regenerate the docs `llms.txt`.

**C. Optional:** `server.json` as `io.github.idss-mesa/rgis-mcp`, published with `mcp-publisher` after PyPI.

The same checklist applies to rgis-stac when it ships.

## 8. Milestones

| M | Scope | Exit check |
|---|---|---|
| **M0** ✅ | Research dossier and evidence, RESEARCH.md, this file, questions for EDAC, a package skeleton ported from ameriflux-mcp (`rgis_ping`), the GET-only probe (live run 10/10 on 2026-12-02, `research/2026-12-02-probe.json`), the CI workflow, and the private repo `idss-mesa/rgis-mcp`. | first green CI run (2026-12-02) |
| M1 ✅ | Core hardening: the `call_budget_exceeded` plumbing, the endpoint-status resource, `rgis_ping` breaker and cache state, the agent-workflow guide skeleton. | conformance plus coverage ≥85% |
| M2 ✅ | GSToRE client: allow-list on every hop, the shared bucket, TTL cache with single-flight, breakers, the sanitizer in every path, `record_fixtures.py` with about 30 scrubbed fixtures (including the 520, 404 and truncated-v2 bodies), `snapshot_static.py`. | the fixture check plus the leak grep |
| M3 ✅ | Discovery: `rgis_resolve_place` (accents, tribal, quad grid), `rgis_browse_themes`, `rgis_search_datasets` (cursor, compact view, place, sort, added range, `latest_only`), the D13 index, the themes, counties and search-parameters resources. | golden search tests |
| M4 ✅ | Access: capability resolution, `gml.py`, `rgis_render_map`, `rgis_preview_features`, `rgis_get_dataset` (metadata, fields, sizes, citation, licence), D16 Transverse Mercator, the data-policy and ogc-cookbook guides, `rgis_find_data_for_place`. | an end-to-end agent flow on fixtures |
| M5 ✅ (tag pending) | Crosswalk and STAC: `crosswalk/stac.py`, golden and schema tests, `as_stac`, the stac-profile resource, a nightly `live.yml` (≤12 requests). Tag **v0.1.0** after 3 green nightly runs. | v0.1.0 private tag |
| v0.2 (in progress) | Docs site ✅, Dockerfile ✅, `server.json` ✅, release workflow ✅, install script ✅, disk cache ✅, opt-in hits counts ✅, the `dataset.geojson` fallback ✅, PLSS ✅ (the resolver, the township snapshot built from BLM CadNSDI at build time on 2026-12-06: 3,295 townships; sections live from GSToRE without PROPERTYNAME, with the approximate fallback [E30, D20]), the PROPERTYNAME workaround ✅ (`upstream.wfs_propertyname`, default false [E30, D5]), the remaining prompts ✅, the move to the relocated host `gstore.edacnm.org` ✅ (D1 amended, E29). WFS 1.1.0 paging dropped (D6, E27). **Public since 2026-12-14** per `RELEASING.md`: EDAC already knows about the project (owner 2026-12-06, so no Q9 wait); **Q1 decision (owner, 2026-12-14): go public before Q1 is answered**, with the licence block kept `"status": "unverified"` (D10) and no tests or fixtures in the sdist until Q1 is settled; the history scan was clean (9 commits). PyPI, the MCP registry and the release switches remain. Then open the featuring PRs (§7; drafts in `featuring/`). | public, featured |
| v0.3 | `rgis_get_raster_subset` (D12); a search-only `rgisarchive` if Q4 says yes. | |
| v0.4 | Move the crosswalk to `rgis-crosswalk`; add `StacApiCatalog`, the parity suite and the backend switch. | rgis-stac API live |

## 9. Risks

- **Legacy, possibly unmaintained upstream.** It runs Apache 2.2, MapServer 6.0.3 and Elasticsearch 1.x, and the deployed code is ahead of the public `edac/GSToRE` repo (last push 2021). Mitigation: routes live in one module, nightly drift tests, snapshots.
- **Latency.** Records can take 29 s and metadata 17 s; unfiltered search takes 12–19 s. Mitigation: caching, the D13 index, compact views, opt-in includes.
- **Partial corpus health** [E12, E17, E18]. Errors degrade per dataset, never per call.
- **Noisy metadata** [E10, E24, E26].
- **Undefined licence** [E23] and **tribal data sovereignty** [E25]. Mitigation: unverified-licence labelling, originator citation and the data-policy guide.
- **The relocated host is unannounced and may move again** [E29]. EDAC moved GSToRE to `gstore.edacnm.org/apps/rgis/` without notice (first certificate 2026-12-02, 90-day Let's Encrypt), and the viewer's proxy path is named `gstoredev`, so either may be temporary. EDAC has not confirmed that programmatic traffic (the nightly check, the D13 refresh of about 20 GETs a day, live PLSS section lookups) is welcome there. Search, WMS GetCapabilities and WFS GetFeature (without PROPERTYNAME, E30) were verified on the new host. Mitigation: the base is one setting (`upstream.base_url`) with the old bases kept as fallbacks; record links are rebuilt on the configured base; 502–504 map to `upstream_unavailable` and the index and snapshots keep discovery working; ask EDAC to confirm the host and the traffic (not yet a question in `research/questions.md`).
- **EDAC may re-plan RGIS.** An "RGIS Survey October 2025" exists [E21]. Mitigation: talk to EDAC early (`research/questions.md`).
