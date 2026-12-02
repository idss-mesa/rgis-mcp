# Changelog

All notable changes to this project are recorded here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and versions follow
[SemVer](https://semver.org/).

## [Unreleased]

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

### Fixed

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
