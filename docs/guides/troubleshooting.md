---
title: "Troubleshooting"
description: "Every error code with its cause and remedy, and fixes for slow answers, open breakers, empty searches, refused boxes, large maps and HTTP host checks."
type: Guide
tags:
  - guides
  - troubleshooting
  - errors
generated:
  by: "claude/opus-5.5"
  at: "2026-12-03T00:00:00Z"
sources:
  - id: errors
    resource: "https://github.com/idss-mesa/rgis-mcp/blob/main/src/rgis_mcp/errors.py"
    title: "rgis-mcp errors.py"
    author: "team:idss-mesa"
  - id: research
    resource: "https://github.com/idss-mesa/rgis-mcp/blob/main/RESEARCH.md"
    title: "rgis-mcp RESEARCH.md (E6, E7, E12, E13, E17, E19)"
    author: "team:idss-mesa"
status: draft
stale_after: "2027-06-03T00:00:00Z"
---

# Troubleshooting

## Error codes

A failed tool call returns `isError: true` with
`structuredContent.error = {code, message, details, hint?}`. The `code` is stable; the
message is for people. Python tracebacks never reach the client.

| Code | Cause | What to do |
|---|---|---|
| `invalid_argument` | An argument is missing, out of range or unknown (the message names it and lists the valid arguments), a cursor is malformed, a `bbox_crs` is unsupported or NAD27, or GSToRE rejected the request (HTTP 400). | Fix the argument the message names. |
| `not_found` | No dataset with that uuid (HTTP 404), or no prompt or resource by that name. | Take uuids from `rgis_search_datasets`; never guess them. |
| `ambiguous_input` | The input matches several things and the tool will not pick one. | Narrow it, for example with a `kind:` prefix (`county:San Juan`). |
| `upstream_forbidden` | GSToRE answered HTTP 401 or 403. RGIS is keyless, so this is not about credentials. | Retry later; report it if it persists. |
| `rate_limited` | GSToRE answered HTTP 429, or the call waited longer than `upstream.max_wait_s` for the shared rate limiter. `details.retryAfterSeconds` may say how long to wait. | Wait, then retry with fewer or smaller calls. |
| `call_budget_exceeded` | The call needed more than `upstream.max_requests_per_call` (8) upstream requests. | Narrow the request: fewer `include` items, a smaller area, fewer counts. |
| `upstream_error` | GSToRE failed: HTTP 500 or 520, an OGC exception report, an unparseable answer, or a shape rgis-mcp does not recognise. A 520 usually means one dataset's service or file is broken. | Try another dataset or service. Report a "shape" error, which may mean the API changed. |
| `upstream_unavailable` | GSToRE could not be reached (network error or timeout), answered HTTP 502, 503 or 504 (it is down), or a family's circuit breaker is open (`details.retryAfterSeconds`). | Read `rgis://reference/endpoint-status`, wait about 120 s, and retry. Counties, tribal areas, quads, the theme tree and vector or file searches still answer from bundled data. |
| `feature_unavailable` | The feature exists but is not available for this dataset or in this configuration. | Read the message; use another tool or dataset. |
| `not_available_in_http_mode` | The tool is offered over stdio only (the planned raster tool). | Run the server over stdio. |
| `result_too_large` | The result would exceed `limits.hard_max_result_bytes`, or a map PNG would exceed `limits.max_image_bytes`. | Lower `limit`, `width` or `height`, or set `include_geometry=false`. |
| `unknown_tool` | The client called a tool name the server does not list. | Refresh `tools/list`; check the spelling. |
| `internal_error` | A bug in rgis-mcp. The response carries a correlation id. | Report it with the correlation id at the issue tracker. |

## Common situations

### A call is slow

GSToRE is slow on some routes: a record can take about 29 s and a metadata document
about 17 s (RESEARCH E12, E13); unfiltered searches take 12 to 19 s and maps 5 to 10 s.
Answers are cached, so the second call is fast. Prefer `view="compact"`, small `limit`
values and `include=[]` when the metadata is not needed. The local index answers area
searches for vector and file data without waiting for GSToRE.

### One dataset keeps failing with HTTP 520

GSToRE returns HTTP 520 when a dataset's MapServer layer or backing file is broken
(RESEARCH E17: every LiDAR WCS tested). It affects that dataset only and is never
retried. Use another dataset, or its download links.

### Every WFS request with chosen fields fails with HTTP 520

On the relocated host `gstore.edacnm.org`, any WFS GetFeature that carries `PROPERTYNAME`
answers HTTP 520 with a UTF-8 decode error, on every layer (RESEARCH E30). rgis-mcp
therefore does not send `PROPERTYNAME` unless `upstream.wfs_propertyname` is on; it fetches
whole features and selects the fields itself. If you turned the setting on, turn it off
again (`RGIS_MCP_UPSTREAM__WFS_PROPERTYNAME=false`). PLSS section lookups follow the same
setting; on a failure they return the computed section box, flagged `approximate`.

### A circuit breaker is open

`upstream_unavailable` with `retryAfterSeconds` means a family (search, records, maps,
and so on) failed 3 times in a row and is paused for 120 s. Read
`rgis://reference/endpoint-status` or call `rgis_ping` to see which, then wait. Cached
answers keep being served meanwhile.

### GSToRE answers 503

`upstream_unavailable` with an HTTP 502, 503 or 504 `status` means GSToRE itself is down
or has moved. In December 2026 EDAC moved GSToRE to `https://gstore.edacnm.org/apps/rgis/`,
and the old `gstore.unm.edu` and `rgis.unm.edu/gstore/` addresses have answered 503 since
2026-12-04. rgis-mcp uses the new host by default; if `upstream.base_url` (or
`RGIS_MCP_UPSTREAM__BASE_URL`) still names an old address, remove it or set it to the new
one. `rgis-mcp --print-config` shows the base in use. Only the four allow-listed GSToRE
bases are accepted.

### "Using the bundled snapshot"

A note saying that the theme tree, counties, tribal areas or the dataset index come from
the **bundled snapshot** means the live source was unavailable or the background refresh
has not run (or is turned off with `catalog.index_refresh=false`). The answer is still
valid as of the snapshot date given in the note; datasets added since may be missing.

### An area search finds nothing

GSToRE's `box=` filter only matches datasets that lie **entirely inside** the box
(RESEARCH E6). rgis-mcp searches vector and file data by overlap, but imagery keeps the
inside test, and `bbox_match="inside"` applies it to everything. Use the default
`bbox_match="overlaps"`, a larger area, or `pad_km` for a point place.

### A dataset name finds nothing

No GSToRE parameter matches file or layer names (RESEARCH E7). rgis-mcp looks names up in
its local index, but only an **exact** name (`NM911_Address_202611`) or a prefix of at
least 6 characters containing `_`. Copy the name exactly, or search with words from the
title.

### A box in State Plane or UTM is refused or ignored

The RGIS WMS refuses EPSG:32113 ("Invalid SRS"), and GSToRE search fails on projected
boxes (RESEARCH E19). Pass the box with `bbox_crs` (for example `bbox_crs=32113`) and
rgis-mcp converts it to WGS84. NAD27 codes are refused: convert the data to NAD83 in GIS
software first (see [Places](../tools/places.md)).

### A map is too large, or features are cut off

Maps are capped at `limits.max_map_pixels` (1024 px by default) and
`limits.max_image_bytes`; lower `width`. Feature previews are capped at 50 features and
64 KB: `truncated: true` means more exist or some were left out. Use `properties`,
`include_geometry=false` or a smaller area, or the downloads for whole layers.

### HTTP 403 or 421 from a hosted server

The HTTP transport checks the `Host` and `Origin` headers against
`server.allowed_hosts`, `server.allowed_origins` and `server.public_base_url`. A request
for another host name gets 421, an unexpected origin 403. Add the name the clients use
(see [HTTP](../getting-started/http.md)).

### `rgis-mcp --check` fails, or the server will not start

Exit code 2 is a configuration error: the message names the field and the rule it broke,
never the value. Check `RGIS_MCP_*` variables and the `--config` file, and compare with
`rgis-mcp --print-config` (see [Configuration](../getting-started/configuration.md)).

### Where are the logs?

Under stdio, logs go to **stderr** (stdout carries the protocol); clients usually show
them in their MCP log view. Set `--log-level debug` for more detail. Logs never contain
upstream HTML.

## Reporting a problem

File issues at <https://github.com/idss-mesa/rgis-mcp/issues> with the tool name, the
arguments, the error `code` and any correlation id. Questions about the data themselves
go to the dataset's originator or to EDAC.
