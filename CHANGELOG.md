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

### Fixed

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
