# Changelog

All notable changes to this project are recorded here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and versions follow
[SemVer](https://semver.org/).

## [Unreleased]

### Added
- v0.2 packaging (D19): Dockerfile and docker-compose.yml (uid 10001, Host allow-list and DNS-rebinding protection on by default, capped disk cache on a volume), `server.json` for the MCP registry, `release.yml` whose publish jobs run only from a public repo with `PUBLISH_ENABLED=true`, `scripts/install.sh`, `bump_version.py`, `check_release.py`, `check_dist.py`, `check_history.py` (offline full-history leak scan), `docker_smoke.py`, `py.typed`, and `RELEASING.md` (the go-public checklist). CI builds and smoke-tests the image offline. The sdist ships no tests.
- Documentation site (OKF v0.2, Zensical): `docs/`, `llms.txt` and `llms-full.txt`, generators with `--check`, and `docs.yml`, which deploys only from a public repo with `RGIS_DOCS_DEPLOY=true`. Unsubmitted featuring drafts in `featuring/`.
- PLSS places (D20): `T10N R4E`, `T10N R4E S15`, written-out forms, meridians and aliquot parts in `rgis_resolve_place` and every `place=`; townships from a bundled BLM CadNSDI snapshot (`snapshot_static.py refresh plss`), sections by one or two WFS reads; `rgis://reference/plss`.
- `snapshot_static.py refresh plss` builds the township snapshot from BLM's national CadNSDI ArcGIS service by default (owner decision 2026-12-06; DESIGN.md D20, RESEARCH.md E30): about 9 paced GETs (layer metadata, a count, pages of 500 with geometry generalized to 0.0001 degrees), through the script's own GET-only client and a separate build-time allow-list holding only `gis.blm.gov`; the server's runtime allow-list stays GSToRE-only. It writes nothing on an ArcGIS error object, a non-200, a stalled `exceededTransferLimit`, a count mismatch, more than 20 requests or 40 MB, or a leak marker. `--plss-source gstore` keeps the RGIS harvest for when EDAC fixes the new host's PROPERTYNAME bug. `rgis://reference/plss` reports the snapshot's own source, dataset, provider and note.
- The PLSS township snapshot is built and bundled (`plss_townships.snapshot.json.gz`, retrieved 2026-12-06 from BLM CadNSDI in 9 GETs): 3,299 features, 3,295 townships (4 multipart townships merged into one box), all on the New Mexico Principal Meridian; boxes from geometry generalized to 0.0001 degrees. NOTICE credits it.
- `upstream.wfs_propertyname` (`RGIS_MCP_UPSTREAM__WFS_PROPERTYNAME`, default **false**): the relocated host answers every WFS GetFeature carrying `PROPERTYNAME` with HTTP 520 (a UTF-8 decode error, on every layer tested; RESEARCH.md E30), so `PROPERTYNAME` is sent only when it is on (DESIGN.md D5 amended). Off, `rgis_preview_features` fetches full features under the same `MAXFEATURES` and byte caps and selects `properties` (or, with `include_geometry=false`, every attribute field) locally, with a note; on, a 520 on a request with `PROPERTYNAME` is retried once without it, budget permitting, before any stream fallback. The client refuses a WFS request or redirect hop carrying `PROPERTYNAME` while the switch is off; hits counts never carry it.
- Fixtures recorded on `gstore.edacnm.org` on 2026-12-06: the PLSS section probe and window without `PROPERTYNAME` (both 200), alongside the two 520 answers with it, kept as sanitized E30 evidence. The `srv_propertyname` test fixture runs the old-host recordings with the switch on.
- `rgis_preview_features`: `with_count` (WFS 1.1.0 `resultType=hits`, `count`/`countStatus`), `nextBoxes` when a page is full, and a `dataset.geojson` fallback for a broken WFS on known vector datasets (`via`, `areaApplied=false`, `cursor`/`nextCursor`); config keys `limits.features_stream_fallback` and `limits.features_stream_max_bytes`.
- Prompts `rgis_sample_vector_data`, `rgis_imagery_for_area` and `rgis_cite_datasets`.
- Disk cache: `cache.disk_max_mb`, `cache.disk_max_entry_kb`, `cache.disk_prune_interval_s`, a periodic sweep, `--clear-cache`, XDG support for new installs; ping and endpoint-status report disk usage (never the path).
- The relocated GSToRE bases `gstore.edacnm.org/apps/rgis/` and `rgis.unm.edu/gstoredev/` are allow-listed alongside the old `gstore.unm.edu/apps/rgis/` and `rgis.unm.edu/gstore/` (DESIGN.md D1 amended, RESEARCH.md E29). A redirect may cross between allowed bases only within the same route family, never into a download route. `scripts/probe_api.py --base` chooses the base to probe.
- `rgis://reference/endpoint-status` lists the move as its first known issue (status `moved`, E28/E29); the STAC profile adds `acceptedBases` and names the configured base.

### Changed
- The repository is public (2026-12-14). The documentation site is configured in `mkdocs.yml` (the envirodata-mcp layout) instead of `zensical.toml`, still built with Zensical (`requirements-docs.txt`), and deploys to <https://idss-mesa.github.io/rgis-mcp/>.
- **The default upstream is the relocated host `https://gstore.edacnm.org/apps/rgis/`** (owner decision 2026-12-06). GSToRE moved there unannounced in early December 2026 (first certificate for the new host 2026-12-02; RGIS6 viewer re-pointed 2026-12-03), and the old hosts answer 503 since 2026-12-04. Setting `upstream.base_url` to `https://gstore.unm.edu/apps/rgis/` or `https://rgis.unm.edu/gstore/` switches back. The nightly live check, the D13 index refresh and the `--plss-source gstore` harvest now target the new host.
- `upstream.base_url` must be exactly one of the four allowed bases; it is normalised (lower-case host, no port), and a deeper path is refused.
- Links found in records on any allowed base (download, FGDC/ISO `onlineLinks`) are rebuilt on the configured base; tool `_meta` endpoints, `source.endpoints` and the OGC cookbook name the new host.
- STAC profile **1.2.0**: hrefs are built on the configured base (the new host by default) and a download on any known base is accepted. Only href hosts changed; the goldens were regenerated.
- HTTP 502, 503 and 504 map to `upstream_unavailable` (was `upstream_error`), with a hint naming what still works without GSToRE (counties, tribal areas, quads, the theme tree, vector and file searches, `rgis_ping`). The search, record and folder fallbacks still trigger on it.
- Fixture keys are folded to one canonical base, so the recordings (most made on `gstore.unm.edu`, the PLSS section ones on `gstore.edacnm.org`) serve requests to every base; each manifest entry records its real `host`. `record_fixtures.py` records against the configured base.
- WFS requests are held to a parameter allow-list on every hop, redirects included (D5); the stream route requires a small `limit` and is never redirected (D4).
- Every prompt rejects unknown argument names and control characters.
- The HTTP transport fails closed on a non-loopback bind without a Host allow-list.
- `cache.enabled: false` keeps the D13 index copy on disk; corrupt or foreign disk records are a miss.
- The nightly live check reports an upstream outage (network errors, 429, 502–504, or any 5xx after the search probe failed) as `UPSTREAM OUTAGE` after at most two requests and skips the rest; DRIFT is reserved for changed responses.
- A `place` that matches nothing says why in `details.reason`.
- A corrupt or unreadable disk copy of the D13 index falls back to the bundled snapshot.

### Fixed
- With the relocated host as the default, previews with `properties` or `include_geometry=false` and every PLSS section lookup failed with HTTP 520 because they sent `PROPERTYNAME` (E30); they now fetch full features and select fields locally, and sections are found again instead of falling back to the computed cell.
- `sanitize()` also redacts bare IPv6 addresses (with zones), `localhost`, and private host names (`.local`, `.lan`, `.internal`, `.intranet`, `.localdomain`, `.corp`, `home.arpa`), since error pages from the new host's network may name different internals. Any dotted-quad IPv4 was already redacted. The probe's scrub matches.
- The current build could not reach GSToRE after the move: the allow-list knew only the old hosts.

### Removed
- WFS 1.1.0 STARTINDEX paging, planned for v0.2: GSToRE's MapServer honours STARTINDEX inconsistently (E27).

## [0.1.0] - 2026-12-05

### Added

- M0 scaffold:
  - Architecture (`DESIGN.md`, D1–D18) and verified GSToRE facts (`RESEARCH.md`).
  - The 2026-12-02 multi-agent research dossier and evidence, with leaked upstream internals redacted.
  - Questions for EDAC.
- Package skeleton adapted from `idss-mesa/ameriflux-mcp`:
  - registry, MCP 2026-07-28 adapter, config, errors, sanitizer, GSToRE route templates and allow-list, stdio and stateless HTTP transports;
  - `rgis_ping`;
  - conformance, transport, config and probe-safety tests.
- `scripts/probe_api.py`, a GET/HEAD-only probe of at most 12 requests with an offline `--selftest`.
- CI: ruff, mypy, pytest on Python 3.11–3.13, MCP conformance, and a leak check.
- M1 core hardening:
  - A per-call upstream request budget (`call_budget_exceeded`, default 8), reported in `_meta`.
  - `rgis://reference/endpoint-status`: known-broken GSToRE routes plus live breaker, cache and rate-limit state.
  - `rgis_ping` reports breaker, cache (with oldest entry age) and rate-limit state.
  - The `rgis://guide/agent-workflow` skeleton.
- M2 GSToRE client (`gstore/client.py`, `cache.py`, `ratelimit.py`, `health.py`):
  - The allow-list is checked on every hop, and redirects are followed by hand (at most 2).
  - One shared 1 request/s bucket (burst 3, 2 in flight).
  - One retry, for network errors, 429 and 502–504 only.
  - Per-family TTL cache with single-flight and stale-if-error, plus a disk layer on stdio.
  - Per-family circuit breakers. A 520 trips them only for search, folders and gazetteer.
  - OGC exception reports returned with HTTP 200 are detected.
  - Error detail is sanitized.
- `scripts/record_fixtures.py` and `tests/fixture_router.py`: 34 recorded, scrubbed GSToRE fixtures with a CI check (size, allow-list, no upstream leaks).
- `scripts/snapshot_static.py` and the bundled folder, category and county snapshots.
- M3 discovery:
  - `rgis_resolve_place`:
    - local sources first, with no request: the state, the 33 counties, the 38 tribal areas of the 2020 Census AIANNH layer (with name variants such as San Juan/Ohkay Owingeh, Kewa/Santo Domingo and Diné/Navajo), and USGS 7.5' quad codes and quarter-quads;
    - then the GNIS and quad gazetteers;
    - accents are folded, and ambiguity is flagged;
    - a `kind:` prefix picks the source.
  - `rgis_browse_themes`: the 366-folder theme tree, with a snapshot fallback, or the legacy categories; optional dataset counts.
  - `rgis_search_datasets`: three strategies (`gstore`, `index`, `gstore+filter`). Areas match by overlap, ranked by box fit, rather than GSToRE's inside-only `box=`. Also new:
    - dataset-name lookup;
    - `latest_only`;
    - dates added;
    - opaque cursors that carry the filters;
    - compact and standard views;
    - an index fallback when GSToRE search fails;
    - an imagery-count hint.
  - The D13 local index of the vector and file records (`catalog/`): a background refresh every 24 h, at one request in flight and outside any tool call, kept on disk under stdio. The bundled `index.snapshot.json.gz` (1,968 records) is the fallback.
  - Resources: `rgis://reference/search-parameters`, `/themes`, `/counties` and `/tribal-areas`. `endpoint-status` and `rgis_ping` now report the index's state.
  - Config: `catalog.index_refresh` and `catalog.index_page_size`.
  - Snapshots: `tribal` and `index` targets in `snapshot_static.py`. 12 more recorded fixtures (46 in all).
- M4 access:
  - `rgis_get_dataset`: the record from `services.json` (falling back to GSToRE search, then the index), services (inferred from the data type when `services.json` lists none), downloads, a citation and an always-"unverified" licence block with the FGDC use constraints, credit, originators and disclaimer. `include` adds the FGDC-or-ISO metadata summary (default), vector `fields`, and download `sizes` from at most 4 HEAD requests. Tribal-lands datasets get a data-policy note.
  - `rgis_render_map`: a WMS 1.1.1 GetMap PNG in EPSG:4326, returned as MCP `ImageContent`, for a place, a bbox or the layer extent; `point` adds GetFeatureInfo identify results (GML preferred). Layer names come from GetCapabilities (cached 24 h), so `g_`-prefixed layers work.
  - `rgis_preview_features`: WFS 1.0.0 GetFeature (BBOX, MAXFEATURES, PROPERTYNAME only) converted from GML2 to GeoJSON, with property names checked against DescribeFeatureType, attributes-only previews, a client-side `where` flagged `partial`, a 1° span limit and a byte cap.
  - `access/`: `services.py`, `ogc.py` (capabilities, DescribeFeatureType and exception parsing), `gml.py` and `metadata.py` (FGDC and ISO 19139 summaries), all pure and sanitized.
  - D16: `places/tm.py`, a pure Transverse Mercator (Karney series) for UTM 12-14N (NAD83 and WGS84) and NM State Plane (metres and US feet). `bbox_crs` on `rgis_search_datasets`, `rgis_render_map` and `rgis_preview_features`; NAD27 is refused.
  - Resources: `rgis://guide/data-policy` (licence status, citation, tribal data and CARE, personal data, politeness), `rgis://guide/ogc-cookbook`, `rgis://reference/categories`, and the `rgis://dataset/{uuid}`, `/metadata` and `/fields` templates. The agent-workflow guide and server instructions cover the access tools.
  - Prompt: `rgis_find_data_for_place(place, topic)`.
  - `Fetched.text` decodes with the Content-Type charset, else the XML declaration's encoding (MapServer sends ISO-8859-1).
  - 17 more recorded fixtures (63 in all): services.json and GetCapabilities for more datasets, GetMap, GetFeatureInfo, GetFeature for points, lines, polygons and attributes only, a DescribeFeatureType and a download HEAD.
- M5 STAC:
  - `rgis_mcp.crosswalk`: a pure (stdlib-only, D8) GSToRE record to STAC 1.1 Item mapping, `to_item`, with dates from metadata, title, name or `lastupdate` (`rgis:datetime_source`), `proj:code` for imagery only (E24), rebuilt asset and link URLs, web-map-links WMS links with layer names from GetCapabilities, `sci:citation`, and `profile()`. The citation builder moved to `crosswalk/citation.py`.
  - `rgis_get_dataset(as_stac=true)`; resources `rgis://dataset/{uuid}/stac` (`application/geo+json`) and `rgis://reference/stac-profile`.
  - Golden items for the six DESIGN cases plus an enriched one, validated offline against vendored STAC 1.1.0, projection, web-map-links and scientific schemas (`scripts/vendor_stac_schemas.py`), and an import-boundary test.
  - The nightly live check: `tests/live/` (opt-in with `RGIS_LIVE=1`, at most 12 GET/HEAD requests, per-test plans that tolerate one retry) and `.github/workflows/live.yml` (daily and on demand).
  - One recorded imagery search inside a quad (the 2014 NAIP quarter-quad golden).
  - NOTICE lists the vendored schemas and the bundled snapshots.

### Fixed

- **M5 review** (15 confirmed findings, each with a regression test):
  - **Dates:**
    - Month-year ranges without a dash ("July 2025 June 2026") are read.
    - Years glued to letters (`TY2021`, `soils1914`) are read in a lenient second pass.
    - Open periods ("before 1844", "1900-present") and decades give no date instead of a false year.
    - An FGDC publication-date period no longer overrides the title's content date.
  - **Robustness:**
    - The title-date patterns are bounded and linear.
    - Every bad record raises `CrosswalkError`; a uuid with a trailing newline is refused.
    - The crosswalk and `rgis_get_dataset` derive services by the same rule.
    - `sanitize()` is idempotent, so `sci:citation` equals `citation`.
    - "et al.." is fixed.
    - The `/stac` resource reports a mapping failure as `invalid_argument`.
  - **Tests:**
    - Schema tests enforce RFC 3339 and IRI formats.
    - The live suite tolerates one client retry, and its offline tests are no longer skipped by mistake.
- **M4 review** (33 confirmed findings, each with a regression test in `tests/test_review_m4_*.py`):
  - **Previews:**
    - They never rely on the registry's trim, and `returned` always equals the features sent. An oversized feature keeps its bbox instead of its geometry, and smaller features are no longer dropped to make room for it.
    - `truncated` now means "more features may exist", with a note when the page is full.
    - Attributes-only previews request no geometry (PROPERTYNAME from DescribeFeatureType) and fall back if the schema cannot be read.
    - The default box is no longer shrunk to the rounded layer extent.
    - A WFS without feature types is refused as `invalid_argument`.
  - **Maps:**
    - The box is widened, never the image stretched. A note says when the globe's edge prevents true proportions.
    - Small layer extents are padded for MapServer's 6-digit rounding.
    - Imagery maps no longer suggest feature previews.
    - The WMS MaxWidth/MaxHeight limit is enforced.
    - PNGs count toward the result-size limit (`limits.max_image_bytes`).
  - **Datasets:**
    - The tribal-data note matches whole words only ("National Land Cover" no longer triggers it).
    - The index fallback derives services from the data type.
    - Download formats, names and metadata-standard keys from `services.json` are validated and sanitized.
  - **D11 and robustness:**
    - Content-Type and HEAD headers are validated where they are read.
    - `Fetched.text` accepts only a short list of charsets.
    - GML coordinate parsing is linear, and `pointProperty` recursion is bounded.
    - The inverse Transverse Mercator rejects over-the-pole northings.
    - Removing a leak marker can no longer rebuild one at any nesting depth.
  - **Redirects:** a hop must stay in the request's endpoint family, so an OGC or metadata GET can never be redirected into a download body (D4).
  - **Protocol:** `resources/read` returns -32603 for upstream or internal failures instead of -32602; caller errors, an unknown resource included, stay -32602 (the 2026-07-28 code). `rgis_render_map` and `rgis_preview_features` advertise every route they can call.
  - **Docs and tests:**
    - The guides, the prompt and the schemas state the 1024 px default cap and that `include` replaces the default.
    - Three tests that could not fail now can.
- **`sanitize()`** is linear on hostile input: input is cut at 100,000 characters (dropping the split last token), and bare query DSL is removed without a backtracking `.*`. A 1 MB `{"query"` string took about 21 s before. Leak markers are now removed in every spacing and case, and removing one can no longer rebuild another (`release:9300Date`).
- **M3 review** (38 confirmed findings, each with a regression test in `tests/test_search_edge_cases.py`):
  - **Name lookup:**
    - A `query` takes the index path only for an exact dataset name or a long `_` name prefix. `co2`, `30m` and `hu12` had lost all GSToRE and imagery matches.
  - **Imagery:**
    - `latest_only` or `sort='title'` without `data_type` now says that imagery is left out.
    - A GNIS point place is padded by 2 km (new `pad_km` input). It used to make imagery searches return 0 and lose the fit ranking.
    - GNIS 1 m slivers become true points.
  - **Cursors:**
    - Forged or nested cursor state returns `invalid_argument`; it used to crash with `internal_error`.
    - The longest valid inputs can still page.
    - A trimmed page resumes after its last kept row, and always keeps one row.
  - **Schema:**
    - An incomplete `gstore+filter` result matches its outputSchema: `total` is optional.
    - `appliedFilters` no longer lists a filter that `unsupportedFilters` reports.
    - The index is shown only when it was used.
    - The `_meta` endpoints include the gazetteers.
  - **Request budget:**
    - `gstore+filter` keeps the upstream newest/oldest order and plans pages within the call budget.
    - `rgis_browse_themes(scheme='categories', depth=2)` expands only as many children as the budget allows. It used to fail with `call_budget_exceeded`.
  - **Places:**
    - The full Census name of a trust land resolves to that area.
    - `kind:` prefixes work alongside an equal `kind`; conflicting ones are rejected.
    - The quad word is stripped before `nm_quads`.
    - Names with no letters are rejected without a request.
    - `pad_km` clears `isPoint`.
    - Mixed-case quarter-quads (`35106-A5-Ne`) parse.
    - The trim hint no longer mentions an `offset` argument.
  - **Browse:**
    - Folder and category names containing `/` ("Land Use/Land Cover") can be browsed and searched.
    - Category paths use ` > `.
  - **Index:**
    - A crawl with a zero or missing total, or one that shrinks a taxonomy below half, no longer replaces the index.
    - The page cap follows the total.
    - `index_page_size` is at least 50.
    - Failed refreshes back off from 1 h up to the TTL.
  - **Server instructions and `rgis_ping`** now describe M3.
- Golden search tests (`tests/test_golden_search.py`, `tests/golden/`): six searches against the bundled index. Regenerate with `RGIS_UPDATE_GOLDEN=1` after a snapshot refresh.

- **Sanitizer:** the 520 recorded live from GSToRE showed that it still leaked the Elasticsearch node id, index, query DSL and field names. An Elasticsearch error is now replaced whole with `<search-backend-error>`.
- **Sanitizer:** quantifiers are bounded, so hostile 64 KiB bodies cannot make it quadratic.
- Fixes from an independent multi-agent review of M1/M2 (18 confirmed findings):
  - **Concurrency limit:** a concurrency slot is now held until the body has been read, so "2 in flight" holds.
  - **Body-phase network errors:** they are now retried and counted by the breaker.
  - **Retry scope:** retries are limited to the metadata families (D9).
  - **Error bodies:** an error body over 64 KiB is truncated instead of turning a 404 or 429 into a decode error.
  - **Redirects:** an off-list redirect no longer echoes its `Location`.
  - **Allow-list refusals:** their messages are sanitized.
  - **OGC exception detection:** its root regex is linear on XML comments.
  - **`/geodata/` paths:** they are removed in GDAL `/vsi*/` and `file:` forms too.
  - **Cache:** single-flight locks are reference-counted, so a failed fetch cannot let two fetches of one key run at once.
  - **Rate limiter:** it re-checks a `Retry-After` block after every sleep, and `max_wait_s` now bounds queueing for a slot.
  - **Labels and naming:** download HEADs are labelled HEAD, and `endpoint-status` uses camelCase throughout.
  - **Tests:** the tests that passed regardless of the code now feed the client raw, leaky bodies.
- Hardening from an independent multi-agent review of the scaffold:
  - **Allow-list:** `check_url` refuses userinfo, non-443 ports, percent-encoded or backslash traversal, and forbidden routes even with a trailing slash. Route parts are validated and quoted. `base_url` must be allow-listed when the config loads.
  - **Error mapping:** an allow-list refusal returns `upstream_forbidden` rather than `internal_error`.
  - **Probe:** it re-checks and counts every redirect hop.
  - **Sanitizer:** it now also removes hostname:port pairs, IPv6 addresses, more server paths, the query DSL, Java frames and class names.
  - **Config:** malformed or non-UTF-8 files exit 2, and `upstream.user_agent_suffix` is honoured.
  - **Tests:** any unexpected network request now fails the test.
  - **Evidence:** fully scrubbed of Elasticsearch internals and local paths.
