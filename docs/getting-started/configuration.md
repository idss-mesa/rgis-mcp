---
title: "Configuration"
description: "Every setting with its environment variable, type and default (generated), and how flags, environment, YAML and defaults combine."
type: Reference
tags:
  - getting-started
  - configuration
  - environment-variables
generated:
  by: "claude/opus-5.5"
  at: "2026-12-03T00:00:00Z"
sources:
  - id: config
    resource: "https://github.com/idss-mesa/rgis-mcp/blob/main/src/rgis_mcp/config.py"
    title: "rgis-mcp config.py"
    author: "team:idss-mesa"
  - id: example
    resource: "https://github.com/idss-mesa/rgis-mcp/blob/main/config.yaml.example"
    title: "rgis-mcp config.yaml.example"
    author: "team:idss-mesa"
status: draft
stale_after: "2027-06-03T00:00:00Z"
---

# Configuration

rgis-mcp works with no configuration at all. Every setting has a safe default, and none
is a secret: RGIS is keyless.

## Where settings come from

Precedence, highest first:

1. **Command-line flags:** `--transport`, `--bind-address`, `--bind-port`, `--log-level`.
2. **Environment variables:** `RGIS_MCP_<SECTION>__<FIELD>`, with `__` between the
   section and the field (and between nested levels), for example
   `RGIS_MCP_UPSTREAM__REQUESTS_PER_SECOND=0.5` or `RGIS_MCP_CACHE__TTL_S__SEARCH=300`.
   List fields take a comma-separated value
   (`RGIS_MCP_SERVER__ALLOWED_HOSTS=localhost:8080,127.0.0.1:8080`). An empty value
   counts as unset, and `null` or `none` set a field to null.
3. **A YAML file** given with `--config config.yaml`. The repository's
   [`config.yaml.example`](https://github.com/idss-mesa/rgis-mcp/blob/main/config.yaml.example){target=_blank}
   lists the common keys.
4. **Defaults** (the table below).

A `.env` file is **not** loaded. Unknown keys are ignored with a warning.

```bash
rgis-mcp --print-config                 # the effective configuration, as YAML (secrets redacted)
rgis-mcp --config config.yaml --check   # validate a file offline
```

A configuration error stops the server with exit code 2 and a message that names the
field and the rule it broke, never the value you gave.

The sections are `upstream` (GSToRE and politeness), `cache`, `limits`, `raster` (v0.3),
`catalog` and `server`. The one reserved secret, `catalog.stac_token`, is for a future
rgis-stac API; set it only in the environment.

## All settings

<!-- BEGIN GENERATED CONFIG (scripts/gen_config_reference.py; do not edit) -->

71 settings, generated from `src/rgis_mcp/config.py`.

| Setting (YAML path) | Environment variable | Type | Default | Description |
| --- | --- | --- | --- | --- |
| `upstream.base_url` | `RGIS_MCP_UPSTREAM__BASE_URL` | str | `https://gstore.edacnm.org/apps/rgis/` | GSToRE v3 base URL for the RGIS app. One of https://gstore.edacnm.org/apps/rgis/ (default), https://rgis.unm.edu/gstoredev/ (its proxy, same backend), or the pre-move https://gstore.unm.edu/apps/rgis/ and https://rgis.unm.edu/gstore/ (503 since 2026-12-04; kept as fallbacks). |
| `upstream.user_agent_suffix` | `RGIS_MCP_UPSTREAM__USER_AGENT_SUFFIX` | str \| null | unset | Text appended to the User-Agent header. |
| `upstream.connect_timeout_s` | `RGIS_MCP_UPSTREAM__CONNECT_TIMEOUT_S` | float | `10.0` | TCP/TLS connect timeout. |
| `upstream.search_timeout_s` | `RGIS_MCP_UPSTREAM__SEARCH_TIMEOUT_S` | float | `30.0` | Read timeout for search (unfiltered searches take 12-19 s). |
| `upstream.gazetteer_timeout_s` | `RGIS_MCP_UPSTREAM__GAZETTEER_TIMEOUT_S` | float | `20.0` | Read timeout for gazetteers. |
| `upstream.folders_timeout_s` | `RGIS_MCP_UPSTREAM__FOLDERS_TIMEOUT_S` | float | `20.0` | Read timeout for folders.json and search/categories.json. |
| `upstream.record_timeout_s` | `RGIS_MCP_UPSTREAM__RECORD_TIMEOUT_S` | float | `45.0` | Read timeout for services.json/attributes (28.8 s in one probe run, E12). |
| `upstream.metadata_timeout_s` | `RGIS_MCP_UPSTREAM__METADATA_TIMEOUT_S` | float | `45.0` | Read timeout for FGDC/ISO metadata XML (16.6 s in one probe run, E13). |
| `upstream.ogc_timeout_s` | `RGIS_MCP_UPSTREAM__OGC_TIMEOUT_S` | float | `25.0` | Read timeout for WMS/WFS/WCS. |
| `upstream.head_timeout_s` | `RGIS_MCP_UPSTREAM__HEAD_TIMEOUT_S` | float | `10.0` | Timeout for download-size HEADs (a timeout reports 'unknown'). |
| `upstream.requests_per_second` | `RGIS_MCP_UPSTREAM__REQUESTS_PER_SECOND` | float | `1.0` | Shared rate limit towards EDAC (one bucket shared by every GSToRE base). |
| `upstream.burst` | `RGIS_MCP_UPSTREAM__BURST` | int | `3` | Token-bucket burst. |
| `upstream.max_concurrency` | `RGIS_MCP_UPSTREAM__MAX_CONCURRENCY` | int | `2` | Simultaneous upstream requests. |
| `upstream.max_requests_per_call` | `RGIS_MCP_UPSTREAM__MAX_REQUESTS_PER_CALL` | int | `8` | Most upstream requests one tool call may make. |
| `upstream.max_response_bytes` | `RGIS_MCP_UPSTREAM__MAX_RESPONSE_BYTES` | int | `8388608` | Largest upstream body read into memory. |
| `upstream.max_attempts` | `RGIS_MCP_UPSTREAM__MAX_ATTEMPTS` | int | `2` | Tries per metadata request (search, folders, gazetteer, records, metadata) for network errors, 429 and 502-504; maps, features and HEADs are tried once. |
| `upstream.backoff_base_s` | `RGIS_MCP_UPSTREAM__BACKOFF_BASE_S` | float | `1.0` | First retry delay (doubles). |
| `upstream.max_wait_s` | `RGIS_MCP_UPSTREAM__MAX_WAIT_S` | float | `30.0` | Longest a call waits for the rate limiter before failing rate_limited. |
| `upstream.max_redirects` | `RGIS_MCP_UPSTREAM__MAX_REDIRECTS` | int | `2` | Redirect hops followed; each is allow-list checked. |
| `upstream.breaker_failures` | `RGIS_MCP_UPSTREAM__BREAKER_FAILURES` | int | `3` | Consecutive failures that open a family's circuit breaker. |
| `upstream.breaker_cooldown_s` | `RGIS_MCP_UPSTREAM__BREAKER_COOLDOWN_S` | float | `120.0` | How long an open breaker refuses requests. |
| `upstream.wfs_propertyname` | `RGIS_MCP_UPSTREAM__WFS_PROPERTYNAME` | bool | `false` | Send WFS PROPERTYNAME (field selection) upstream. Off by default: the relocated host gstore.edacnm.org answers every GetFeature carrying PROPERTYNAME with HTTP 520 (a UTF-8 decode error, RESEARCH.md E30), so full features are fetched and the fields picked locally. Turn it back on when EDAC fixes the bug. |
| `cache.enabled` | `RGIS_MCP_CACHE__ENABLED` | bool | `true` | Cache GSToRE responses. Off: no response is cached, but the D13 index copy still lives in the disk directory (so a restart does not re-crawl). |
| `cache.max_entries` | `RGIS_MCP_CACHE__MAX_ENTRIES` | int | `1024` | Overall in-memory entry cap. |
| `cache.stale_if_error_s` | `RGIS_MCP_CACHE__STALE_IF_ERROR_S` | int | `604800` | How long an expired entry may be served when a refresh fails. |
| `cache.disk_dir` | `RGIS_MCP_CACHE__DISK_DIR` | Path \| null | unset | On-disk cache. Unset: ~/.cache/rgis-mcp on stdio ($XDG_CACHE_HOME/rgis-mcp when that is set and ~/.cache/rgis-mcp does not exist yet), none over http. Set it to enable the disk cache over http. |
| `cache.disk_max_mb` | `RGIS_MCP_CACHE__DISK_MAX_MB` | int | `256` | Soft cap on the disk cache size in MB; a sweep evicts the least recently used entries down to 90% of it (the D13 index copy is kept). |
| `cache.disk_max_entry_kb` | `RGIS_MCP_CACHE__DISK_MAX_ENTRY_KB` | int | `4096` | Values larger than this (KB) stay in memory only (the D13 index is exempt). |
| `cache.disk_prune_interval_s` | `RGIS_MCP_CACHE__DISK_PRUNE_INTERVAL_S` | int | `21600` | Disk sweep interval in seconds (default 6 h; the first sweep runs shortly after start). 0 sweeps once, at start. |
| `cache.ttl_s.folders` | `RGIS_MCP_CACHE__TTL_S__FOLDERS` | int | `86400` | Theme folder tree and categories (24 h). |
| `cache.ttl_s.gazetteer` | `RGIS_MCP_CACHE__TTL_S__GAZETTEER` | int | `604800` | County/quad/GNIS lookups (7 d). |
| `cache.ttl_s.search` | `RGIS_MCP_CACHE__TTL_S__SEARCH` | int | `600` | Search result pages (10 min). |
| `cache.ttl_s.records` | `RGIS_MCP_CACHE__TTL_S__RECORDS` | int | `21600` | services.json and attributes (6 h). |
| `cache.ttl_s.metadata` | `RGIS_MCP_CACHE__TTL_S__METADATA` | int | `86400` | Metadata summaries, capabilities (24 h). |
| `cache.ttl_s.features` | `RGIS_MCP_CACHE__TTL_S__FEATURES` | int | `900` | WFS feature pages (15 min). |
| `cache.ttl_s.maps` | `RGIS_MCP_CACHE__TTL_S__MAPS` | int | `600` | Rendered PNGs (10 min, memory LRU). |
| `cache.ttl_s.downloads_head` | `RGIS_MCP_CACHE__TTL_S__DOWNLOADS_HEAD` | int | `21600` | Download-size HEAD results (6 h). |
| `cache.ttl_s.index` | `RGIS_MCP_CACHE__TTL_S__INDEX` | int | `86400` | Local non-imagery index refresh (24 h, D13). |
| `limits.default_limit` | `RGIS_MCP_LIMITS__DEFAULT_LIMIT` | int | `10` | Default search page size. |
| `limits.max_limit` | `RGIS_MCP_LIMITS__MAX_LIMIT` | int | `50` | Largest page size any tool accepts. |
| `limits.max_result_bytes` | `RGIS_MCP_LIMITS__MAX_RESULT_BYTES` | int | `50000` | Tool results are trimmed (with page.truncated) to fit this many bytes. |
| `limits.hard_max_result_bytes` | `RGIS_MCP_LIMITS__HARD_MAX_RESULT_BYTES` | int | `200000` | A result still larger than this after trimming fails with result_too_large. |
| `limits.max_features` | `RGIS_MCP_LIMITS__MAX_FEATURES` | int | `50` | Most WFS features one call returns. |
| `limits.max_feature_bytes` | `RGIS_MCP_LIMITS__MAX_FEATURE_BYTES` | int | `65536` | Byte cap on a GeoJSON preview. |
| `limits.max_map_pixels` | `RGIS_MCP_LIMITS__MAX_MAP_PIXELS` | int | `1024` | Largest map width/height. |
| `limits.max_image_bytes` | `RGIS_MCP_LIMITS__MAX_IMAGE_BYTES` | int | `3000000` | Largest map PNG a result carries, in raw bytes. Images are sent as base64 (a third larger) beside the JSON, which max_result_bytes and hard_max_result_bytes govern; the default keeps one image under the ~5 MB a common host accepts. A larger map fails with result_too_large (use a smaller width). |
| `limits.max_bbox_degrees` | `RGIS_MCP_LIMITS__MAX_BBOX_DEGREES` | float | `1.0` | Largest bbox span (degrees) for feature previews. |
| `limits.features_stream_fallback` | `RGIS_MCP_LIMITS__FEATURES_STREAM_FALLBACK` | bool | `true` | When a vector dataset's WFS fails (5xx, 520 or an OGC exception), rgis_preview_features reads the first features of its dataset.geojson stream instead (one more request, never filtered to the area). Known vector datasets only. |
| `limits.features_stream_max_bytes` | `RGIS_MCP_LIMITS__FEATURES_STREAM_MAX_BYTES` | int | `4000000` | Largest dataset.geojson page read for that fallback (at most 51 features). |
| `limits.max_head_requests` | `RGIS_MCP_LIMITS__MAX_HEAD_REQUESTS` | int | `4` | Download-size HEADs per call. |
| `limits.tools_list_max_bytes` | `RGIS_MCP_LIMITS__TOOLS_LIST_MAX_BYTES` | int | `60000` | Conformance bound on the serialized tools/list result. |
| `raster.enabled` | `RGIS_MCP_RASTER__ENABLED` | bool | `false` | Offer rgis_get_raster_subset (stdio only). |
| `raster.directory` | `RGIS_MCP_RASTER__DIRECTORY` | Path | `~/rgis-downloads` | Directory raster subsets are written to. |
| `raster.max_pixels` | `RGIS_MCP_RASTER__MAX_PIXELS` | int | `1024` | Largest subset width/height. |
| `catalog.backend` | `RGIS_MCP_CATALOG__BACKEND` | `gstore` \| `stac` | `gstore` | gstore (EDAC GSToRE v3, default) or stac (a future rgis-stac API). |
| `catalog.stac_url` | `RGIS_MCP_CATALOG__STAC_URL` | str \| null | unset | rgis-stac STAC API root (backend=stac). |
| `catalog.stac_token` | `RGIS_MCP_CATALOG__STAC_TOKEN` | SecretStr \| null | unset | Optional bearer token for stac_url (env only; never logged). |
| `catalog.index_refresh` | `RGIS_MCP_CATALOG__INDEX_REFRESH` | bool | `true` | Refresh the local index of vector and file records in the background (about 20 requests every cache.ttl_s.index seconds, DESIGN.md D13). Off: the bundled snapshot or the disk copy is used as is. |
| `catalog.index_page_size` | `RGIS_MCP_CATALOG__INDEX_PAGE_SIZE` | int | `100` | Records per request when refreshing the local index. |
| `server.transport` | `RGIS_MCP_SERVER__TRANSPORT` | `stdio` \| `http` | `stdio` | stdio (local clients) or http (stateless Streamable HTTP at /mcp). |
| `server.bind_address` | `RGIS_MCP_SERVER__BIND_ADDRESS` | str | `127.0.0.1` | HTTP bind address. |
| `server.bind_port` | `RGIS_MCP_SERVER__BIND_PORT` | int | `8080` | HTTP bind port. |
| `server.public_base_url` | `RGIS_MCP_SERVER__PUBLIC_BASE_URL` | str \| null | unset | Public URL of a hosted deployment; its host/origin join the allow-lists. |
| `server.allowed_hosts` | `RGIS_MCP_SERVER__ALLOWED_HOSTS` | list[str] | `[]` | Host header allow-list (DNS-rebinding protection). |
| `server.allowed_origins` | `RGIS_MCP_SERVER__ALLOWED_ORIGINS` | list[str] | `[]` | Origin header allow-list (DNS-rebinding protection). |
| `server.dns_rebinding_protection` | `RGIS_MCP_SERVER__DNS_REBINDING_PROTECTION` | bool \| null | unset | Force DNS-rebinding protection on/off. Unset: on for loopback binds or when allow-lists are set; a non-loopback bind with no allowed_hosts, allowed_origins or public_base_url fails closed (every Host gets 421). false turns it off. |
| `server.json_response` | `RGIS_MCP_SERVER__JSON_RESPONSE` | bool | `false` | Answer POST /mcp with application/json instead of a single SSE frame. |
| `server.max_request_body_size` | `RGIS_MCP_SERVER__MAX_REQUEST_BODY_SIZE` | int | `1048576` | Largest accepted request body in bytes. |
| `server.tools_list_ttl_ms` | `RGIS_MCP_SERVER__TOOLS_LIST_TTL_MS` | int | `300000` | ttlMs advertised on tools/list. |
| `server.log_level` | `RGIS_MCP_SERVER__LOG_LEVEL` | `debug` \| `info` \| `warning` \| `error` \| `critical` | `info` | Log verbosity. |
| `server.instructions_extra` | `RGIS_MCP_SERVER__INSTRUCTIONS_EXTRA` | str \| null | unset | Text appended to the server instructions. |

<!-- END GENERATED CONFIG -->
