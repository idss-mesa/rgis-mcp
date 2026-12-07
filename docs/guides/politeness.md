---
title: "Politeness"
description: "The network policy towards EDAC: GET and HEAD only, the allow-list, the shared rate limit, the per-call budget, retries, timeouts, caching, breakers and the daily index."
type: Policy
tags:
  - guides
  - policy
  - politeness
  - rate-limit
  - caching
generated:
  by: "claude/opus-5.5"
  at: "2026-12-05T00:00:00Z"
sources:
  - id: design
    resource: "https://github.com/idss-mesa/rgis-mcp/blob/main/DESIGN.md"
    title: "rgis-mcp DESIGN.md (D1, D2, D4, D9, D11, D13, section 5)"
    author: "team:idss-mesa"
  - id: config
    resource: "https://github.com/idss-mesa/rgis-mcp/blob/main/src/rgis_mcp/config.py"
    title: "rgis-mcp config.py"
    author: "team:idss-mesa"
status: draft
stale_after: "2027-06-03T00:00:00Z"
---

# Politeness

GSToRE runs on shared university infrastructure, so rgis-mcp limits the load it puts on
EDAC. These rules are built into the client that every tool uses; no tool can bypass them.

## What is sent, and where

- **GET and HEAD only.** rgis-mcp never sends a request that could change anything
  (DESIGN D1).
- **GSToRE bases only:** `gstore.edacnm.org/apps/rgis/` (the default since GSToRE moved
  in December 2026) and its reverse proxy `rgis.unm.edu/gstoredev/`, plus the old
  `gstore.unm.edu/apps/rgis/` and `rgis.unm.edu/gstore/`, kept as fallbacks
  (`upstream.base_url`). The new host and `rgis.unm.edu/gstoredev/` reach the same
  backend; the old bases have answered 503 since 2026-12-04 and are kept only in case EDAC
  restores them. Every request, and every redirect
  hop (at most 2), is checked against an allow-list of known routes; a redirect may move
  between these bases only within the same route family.
- **No other host at run time.** The PLSS township snapshot was built once by a
  maintainer script from BLM's CadNSDI service (`gis.blm.gov`, 9 requests on
  2026-12-06); that host is on the script's own build-time allow-list and the server never
  contacts it (DESIGN D20).
- **Tools never accept URLs** (DESIGN D2). They take a uuid, a place name or an enum, and
  the server builds the URL from its own route templates.
- **Download bodies are never fetched** (DESIGN D4). Downloads reach 23.7 GB; rgis-mcp
  reports links and, on request, sizes from at most 4 HEAD requests per call.
- The `User-Agent` is `rgis-mcp/<version> (+https://github.com/idss-mesa/rgis-mcp)`, so
  EDAC can see and contact the project.

## Budgets

| Setting | Default | Meaning |
|---|---|---|
| `upstream.requests_per_second` | `1.0` | One token bucket shared by every tool and every base: 1 request per second. |
| `upstream.burst` | `3` | Short bursts of up to 3 requests. |
| `upstream.max_concurrency` | `2` | At most 2 requests in flight. |
| `upstream.max_requests_per_call` | `8` | At most 8 upstream requests per tool call; past that the call fails with `call_budget_exceeded`. Every attempt and redirect hop counts. |
| `upstream.max_attempts` | `2` | One retry, for metadata requests only (see below). |
| `upstream.breaker_failures` | `3` | Consecutive failures that open a family's circuit breaker. |
| `upstream.breaker_cooldown_s` | `120.0` | How long an open breaker pauses the family (2 minutes). |
| `cache.stale_if_error_s` | `604800` | An expired cached answer may be served for up to 7 days when a refresh fails. |
| `limits.max_head_requests` | `4` | Download-size HEAD requests per call. |

A shared HTTP deployment still has a single bucket, so many clients make it slower, not
louder. Lowering these values is always fine; raise them only with EDAC's agreement.

## Retries

- Only the **metadata families** (search, folders, gazetteer, records, metadata) are
  retried, **once**, with jitter, after a network error, HTTP 429 or 502 to 504.
  `Retry-After` is honoured.
- Maps (WMS), feature pages (WFS), WCS and download HEADs are **never retried**, and
  neither is an HTTP 500 or 520.

## Families: timeouts, caching and fallbacks

| Family | Timeout | Cache | Fallback |
|---|---|---|---|
| search | 30 s | 10 min | the local index for vector and file data |
| folders, categories | 20 s | 24 h | the bundled snapshot (flagged) |
| gazetteer (GNIS, quads) | 20 s | 7 days | county and tribal snapshots, the quad grid |
| records (`services.json`, attributes) | 45 s | 6 h | a search by uuid, then the local index |
| metadata (FGDC, ISO; also GetCapabilities and DescribeFeatureType) | 45 s | 24 h | left out, with a note |
| WMS maps | 25 s | 10 min (in memory) | none |
| WFS features | 25 s | 15 min | for a known vector dataset whose WFS fails: one bounded `dataset.geojson` read (`limit` at most 51, never the whole file, NOT filtered to the area; `areaApplied=false`) |
| download sizes (HEAD) | 10 s | 6 h | size "unknown" |

Responses are cached in memory and, under stdio, on disk (`~/.cache/rgis-mcp` by
default, capped by `cache.disk_max_mb`); concurrent identical requests share one upstream
request. The timeouts and lifetimes are all settings (see
[Configuration](../getting-started/configuration.md)).

## Circuit breakers

Each endpoint family has a breaker. It opens after **3** consecutive failures and refuses
requests for **120 s**; then one trial request goes through. Failures are network errors,
429 and 5xx. An HTTP 520 counts only for search, folders and the gazetteer: from a
per-dataset family (records, metadata, maps, features, sizes) it usually means one broken
dataset, which must not pause the service for every other dataset. While a breaker is
open, an expired cached copy is served when there is one. `rgis_ping` and
`rgis://reference/endpoint-status` show every breaker.

## The daily index: the one crawl

rgis-mcp never crawls the corpus, with one exception (DESIGN D13): a small local index of
the roughly 2,000 vector and file records, which makes area search, name lookup and
`latest_only` correct. Refreshing it takes **about 21 GET requests**, one at a time, once
a day, in the background; it draws from the same shared bucket, so tool calls keep their
share. The server ships with a snapshot, so a fresh install answers without crawling.
`catalog.index_refresh=false` turns the refresh off. The 89,600 imagery tiles are never
indexed.

## Upstream text

Everything that comes back from GSToRE is treated as untrusted. Upstream HTML is never
passed on: messages, logs and results carry only sanitized text, and the tests check that
internal details of the upstream service never reach output (DESIGN D11).

## For scripts you write for users

Do the same: one request at a time, cache GetCapabilities, use small boxes and
`MAXFEATURES`, download one file at a time, and do not crawl the catalogue.
