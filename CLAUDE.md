# CLAUDE.md — rgis-mcp

rgis-mcp is a Model Context Protocol server for **RGIS**, the New Mexico Resource Geographic Information System clearinghouse run by EDAC at UNM.

**Upstream API:** EDAC **GSToRE v3** at `https://gstore.edacnm.org/apps/rgis/` (the default `upstream.base_url` since 2026-12-06), also proxied at `https://rgis.unm.edu/gstoredev/`. It is keyless and read-only. GSToRE moved there unannounced in early December 2026 (first certificate for the new host 2026-12-02; RGIS6 viewer re-pointed 2026-12-03); the old `https://gstore.unm.edu/apps/rgis/` and `https://rgis.unm.edu/gstore/` answer 503 since 2026-12-04 and stay allow-listed only as fallbacks (RESEARCH.md E28, E29; DESIGN.md D1).

**Protocol:** MCP **2026-07-28**, stateless core.

**Repository:** <https://github.com/idss-mesa/rgis-mcp>. It is **public since 2026-12-14** (owner decision: go public before Q1 is answered; licence stays "unverified"), with the docs site at <https://idss-mesa.github.io/rgis-mcp/> (MkDocs + Material, the envirodata-mcp framework; deploys from `main` while `RGIS_DOCS_DEPLOY=true`). PyPI and the MCP registry follow `RELEASING.md`.

**Stack:**
- Python 3.11+
- `mcp>=2.3,<3` with the low-level `Server`
- pydantic v2, httpx, structlog, defusedxml
- **No GDAL, pyproj or shapely.**

**Where things are recorded:**
- `DESIGN.md`: every decision (D1–D20), the tool surface, milestones and featuring checklists.
- `RESEARCH.md`: the verified GSToRE facts (E1–E30).
- `research/`: the raw 2026-12-02 dossier and evidence, both redacted, plus `questions.md` for EDAC.

**Read DESIGN.md and RESEARCH.md before changing behaviour.**

**Template:** `idss-mesa/ameriflux-mcp` v0.1.0 (local clone at `../idss-mesa/ameriflux-mcp`). The registry, adapter, config, errors, logging, transports and their tests were ported from it (see NOTICE). Check there first when porting more (the cache, rate limiter, fixture router, record_fixtures, the docs site, release).

**Sibling:** `../rgis-stac`, the future STAC catalog. It shares the crosswalk contract (DESIGN.md §6).

## Status

Done:
- **M0:** research, design and questions; the skeleton with `rgis_ping`; the GET-only probe; CI.
- **M1:** the per-call request budget (`call_budget_exceeded`); `rgis://reference/endpoint-status`; breaker, cache and rate-limit state in `rgis_ping`; the `rgis://guide/agent-workflow` skeleton.
- **M2:** `gstore/client.py` (allow-list on every hop, retries, OGC exception detection, sanitized errors), `cache.py`, `ratelimit.py` and `health.py` (breakers); recorded, scrubbed fixtures served by `tests/fixture_router.py`; the folder, category and county snapshots.
- **M3:** `rgis_resolve_place`, `rgis_browse_themes` and `rgis_search_datasets` (strategies `gstore`, `index`, `gstore+filter`); the D13 index with background refresh (`catalog/`); the tribal and index snapshots; the search-parameters, themes, counties and tribal-areas resources.

- **M4:** `rgis_get_dataset`, `rgis_render_map` (PNG `ImageContent` plus identify) and `rgis_preview_features` (GML2 to GeoJSON); `access/` (services, OGC parsing, GML, FGDC/ISO metadata); D16 Transverse Mercator (`places/tm.py`, `bbox_crs` on every box input); the data-policy and ogc-cookbook guides, `rgis://reference/categories`, the `rgis://dataset/{uuid}[/metadata|/fields]` templates and the `rgis_find_data_for_place` prompt; `sanitize()` made linear on hostile input.

- **M5:** the pure STAC 1.1 crosswalk (`crosswalk/stac.py`, `crosswalk/citation.py`; D8 import-boundary test), `rgis_get_dataset(as_stac=true)`, `rgis://dataset/{uuid}/stac` and `rgis://reference/stac-profile`, golden and schema tests against vendored STAC schemas, and the nightly live check (`tests/live/`, `.github/workflows/live.yml`, at most 12 requests).

- **v0.2 (committed and pushed; public since 2026-12-14):** packaging and release gates (D19), the docs site, PLSS (D20, done: the township snapshot was built from BLM CadNSDI at build time on 2026-12-06, 3,295 townships from 3,299 features, and is bundled; sections are looked up live on GSToRE without PROPERTYNAME, with the approximate fallback), `with_count`, `nextBoxes` and the `dataset.geojson` fallback, the WFS parameter allow-list, the capped disk cache, three more prompts. STARTINDEX paging dropped (E27). The move to the relocated host (D1 amended 2026-12-06, E29): four allow-listed bases, the new host by default, cross-base redirects only within a route family, record links rebuilt on the configured base, fixtures keyed on one canonical base, STAC profile 1.2.0, 502–504 mapped to `upstream_unavailable`, and wider `sanitize()` redaction (IPv6, private host names). The PROPERTYNAME workaround (D5 amended, E30): the new host answers every WFS GetFeature carrying PROPERTYNAME with a UTF-8 520, so `upstream.wfs_propertyname` defaults to false, fields are selected locally, a 520 is retried once without it when the switch is on, and the client refuses PROPERTYNAME while it is off; the two PLSS section fixtures without PROPERTYNAME were recorded on the new host on 2026-12-06 (both 200), and the two 520 recordings with it are kept as E30 evidence.

**Next:** ask EDAC, with the owner's confirmation, to confirm the new host, that programmatic traffic is welcome there, and to fix the PROPERTYNAME bug (E30). Tag **v0.1.0** after 3 green nightly runs. The remaining `RELEASING.md` switches (the `pypi` environment, tag ruleset, trusted publisher, `PUBLISH_ENABLED`, the MCP registry, the featuring PRs) are the owner's.

## Commands

```bash
uv sync --all-extras
uv run pytest                                     # hermetic: httpx.MockTransport, no network; coverage >= 85
uv run ruff check src tests scripts && uv run ruff format --check src tests scripts
uv run mypy --strict src
uv run rgis-mcp --check                           # offline JSON self-report
uv run rgis-mcp --print-config
python3 scripts/probe_api.py --selftest           # offline guard checks
python3 scripts/probe_api.py                      # LIVE: <=12 tiny GETs to GSToRE; run sparingly
uv run python scripts/record_fixtures.py check     # offline: fixture rules (size, allow-list, no leaks)
uv run python scripts/record_fixtures.py record --add  # LIVE: record only new scenarios (1 req/s)
uv run python scripts/snapshot_static.py check     # offline: bundled snapshots well formed
uv run python scripts/snapshot_static.py refresh [folders categories counties tribal index]
                                                  # LIVE: 1 GET each; index is ~21 GETs over ~8 min
uv run python scripts/snapshot_static.py refresh plss  # LIVE, explicit only: BLM CadNSDI, ~9 GETs to gis.blm.gov
```

```bash
uv run python scripts/vendor_stac_schemas.py check   # offline: vendored STAC schemas resolve
RGIS_LIVE=1 uv run pytest -q tests/live -m live -p no:randomly --no-cov
                                                  # LIVE: the nightly drift check (<=12 GETs)
```

```bash
uv run python scripts/gen_tools_reference.py && uv run python scripts/gen_config_reference.py \
  && uv run python scripts/gen_resource_docs.py && uv run python scripts/gen_llms_txt.py
                                                  # regenerate docs after any tool/config/resource/prompt/guide change
uv run --with-requirements requirements-docs.txt mkdocs build --clean --strict   # build the site locally (MkDocs + Material)
uv run python scripts/check_release.py            # versions, changelog date, mcp-name marker agree
uv build && uv run python scripts/check_dist.py dist
uv run python scripts/bump_version.py X.Y.Z --date YYYY-MM-DD [--dry-run]
python3 scripts/check_history.py                  # offline leak scan of all git history (before going public)
uv run rgis-mcp --clear-cache                     # delete rgis-mcp's own disk cache files
uv run python scripts/snapshot_static.py refresh plss   # LIVE, owner-approved, named explicitly: BLM CadNSDI (gis.blm.gov), ~9 GETs
uv run python scripts/snapshot_static.py refresh plss --plss-source gstore   # LIVE: the RGIS harvest (18 GETs; blocked by E30)
```

STAC goldens (`tests/golden/stac_*.json`) regenerate with `RGIS_UPDATE_GOLDEN=1 uv run pytest tests/crosswalk/test_golden_stac.py`; bump `crosswalk.stac.PROFILE_VERSION` when the mapping changes.

Golden search outputs (`tests/golden/`) come from the bundled index snapshot; after `snapshot_static.py refresh index`, review and regenerate with `RGIS_UPDATE_GOLDEN=1 uv run pytest tests/test_golden_search.py`.

Tests use `router` (a `FixtureRouter` serving `tests/fixtures/`), `fake` (`FakeTime`) and `make_client` from `tests/conftest.py`. A request with no fixture fails the test. `srv` runs with the defaults (no PROPERTYNAME); `srv_propertyname` is the same server with `upstream.wfs_propertyname` on, for the recordings that carry PROPERTYNAME (made on the old host, which accepted it; E30). To cover a new upstream response, add a scenario to `SCENARIOS` in `scripts/record_fixtures.py` and run `record --add`; do not hand-write fixtures of real responses.

## Fixed decisions (do not re-litigate)

- Tool prefix `rgis_`. Inputs are snake_case and also accept camelCase. Outputs are camelCase. Every tool has an `outputSchema`. Descriptions are at most 600 characters and end with "Next: …".
- **WFS parameters are an allow-list (D5, enforced per hop):** SERVICE, VERSION, REQUEST, TYPENAME, BBOX, MAXFEATURES, PROPERTYNAME, RESULTTYPE=hits. No STARTINDEX paging (D6, E27). `dataset.geojson` only with `limit` ≤ 51 (D4).
- **No PROPERTYNAME upstream by default (D5, E30).** The relocated host answers every WFS GetFeature carrying PROPERTYNAME with HTTP 520 (a UTF-8 decode error), so it is sent only with `upstream.wfs_propertyname` on (default false). Fields are selected locally from full features; with the switch on, a 520 is retried once without it. The client refuses PROPERTYNAME on every WFS hop while the switch is off, so new code (previews, PLSS sections, anything else) must not depend on it.
- **Upstream traffic is GET/HEAD only.** It is limited to the allow-list in `gstore/endpoints.py`, checked on every hop: `gstore.edacnm.org/apps/rgis/` (default) and `rgis.unm.edu/gstoredev/`, plus the old `gstore.unm.edu/apps/rgis/` and `rgis.unm.edu/gstore/` as fallbacks. A redirect may cross between these bases only within the same route family. `upstream.base_url` must be one of the four. Tools never accept URLs (D1, D2).
- The one non-GSToRE host is `gis.blm.gov` (BLM CadNSDI), and only at build time: it is on the separate build allow-list of `scripts/snapshot_static.py` for the PLSS township snapshot (D20, E30; built 2026-12-06, 9 GETs). The server never contacts it. Never add it to `gstore/endpoints.py`.
- **Always send `version=3` on search** (D3). **Never fetch download bodies** (D4). **Never use WFS FILTER or FEATUREID** (D5). Layer names come from GetCapabilities (D7).
- **Never echo upstream HTML.** Every upstream-derived string passes through `sanitize()`. The leak markers in `sanitize.LEAK_MARKERS` and internal IPs must never appear in output, logs, fixtures or committed files (D11). Tests assert that `sanitize()` removes them. CI greps committed files for UNM internal addresses, Elasticsearch exception names, concrete `/geodata/<dir>/` paths and local scratch paths.
- **Politeness:**
  - one shared 1 request/s bucket for every base, burst 3, 2 in flight;
  - at most 8 upstream requests per tool call;
  - no corpus crawling, except the D13 non-imagery index of about 20 requests a day.
- WCS raster is off by default, stdio-only and v0.3 (D12). The crosswalk is pure: stdlib and pydantic only (D8).
- Licence status is "unverified" until EDAC answers Q1 (D10).
- Config uses `RGIS_MCP_<SECTION>__<FIELD>`. Precedence is flag > env > YAML > defaults. `.env` is not auto-loaded.
- MIT, Copyright (c) 2026 The Regents of the University of New Mexico.
- Nothing is pushed, published, sent to EDAC or made public without the owner's confirmation.

## Code map

| Module | Role |
|---|---|
| `server.py` | The only SDK-coupled module. It builds `tools/list` with JSON Schema 2020-12, `_meta` and cache hints; routes `tools/call`, resources and prompts; and owns the one `httpx.AsyncClient`. |
| `registry.py` | Validates and registers tools, invokes them, applies `fit_to_budget` and encodes or decodes MRTR state. |
| `tools/*.py` | Tools are `async (args, ctx) -> OutputModel`: `core.py` (`rgis_ping`), `places.py` (`rgis_resolve_place`), `discovery.py` (`rgis_browse_themes`, `rgis_search_datasets`), `dataset.py` (`rgis_get_dataset`), `maps.py` (`rgis_render_map`; images go to `ctx.attachments`), `features.py` (`rgis_preview_features`). |
| `access/` | `services.py` (record loading with fallbacks, services, downloads, GetCapabilities and DescribeFeatureType via the metadata cache, layer choice, areas and `bbox_crs`), `ogc.py`, `gml.py` and `metadata.py` (pure parsers; every string through `sanitize()`). |
| `catalog/` | `records.py` (compact `DatasetRecord`, box fit, `latest_only`), `index.py` (D13 index: crawl, `IndexService`, reached as `ctx.index`), `search.py` (strategies, cursors, local filters, fallback). |
| `places/`, `themes.py`, `textutil.py`, `snapshots.py` | Place resolution (snapshots, quad grid, gazetteers) and `tm.py` (pure Transverse Mercator, D16); the folder and category trees; accent folding; the bundled snapshots. |
| `crosswalk/` | Pure (stdlib only, D8): `stac.py` (`to_item`, `parse_title_dates`, `Enrichment`, `profile`) and `citation.py`. Shared with rgis-stac. |
| `places/plss.py`, `places/plss_wfs.py` | PLSS parsing, township snapshot lookup, section numbering and aliquots (pure); the live section probe (D20). |
| `access/ogc_fetch.py`, `access/geojson.py` | The shared WFS GetCapabilities fetch (one cache key for all callers); the bounded `dataset.geojson` stream parser. |
| `docs/`, `mkdocs.yml`, `featuring/`, `RELEASING.md` | The OKF docs site (MkDocs + Material) (generated parts between markers: never hand-edit them; run the generators); unsubmitted featuring drafts; the go-public checklist. |
| `context.py` | `ToolContext`, with `ctx.server`. |
| `config.py` | Settings. |
| `errors.py` | `ToolError`, `RgisApiError` and `map_api_error`. |
| `sanitize.py` | Strips leaks from upstream text. |
| `gstore/endpoints.py` | Route templates, the allow-list (`ALLOWED_PATHS`, `GSTORE_BASES`), `check_url`, `check_redirect`, `split_base` and `rebase_url`. |
| `gstore/client.py` | `GstoreClient`, the only way upstream: `get_json`, `get_text`, `get_bytes` and `head` (cached per family), the call budget, retries, redirects and breakers. Reached as `ctx.gstore`. |
| `gstore/cache.py`, `ratelimit.py`, `health.py` | TTL cache (single-flight, stale-if-error, disk on stdio); the shared token bucket; the per-family circuit breakers. |
| `resources.py`, `resources_static/`, `prompts.py` | The guides (agent-workflow, data-policy, ogc-cookbook), the references, the `rgis://dataset/{uuid}` templates, the bundled snapshots and the `rgis_find_data_for_place` prompt. |
| `transport/` | stdio and stateless Streamable HTTP, plus `/healthz` and `/readyz`. |

**Tests:**
- `conftest.py` builds servers with a `MockTransport` that fails on any unexpected request.
- `tests/helpers/asgi.py` drives the real HTTP app.
- `test_spec_conformance_2026_07_28.py` is the protocol gate.
