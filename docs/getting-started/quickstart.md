---
title: "Quickstart"
description: "A first session: check the server, resolve a place, search, inspect a dataset, map it and preview features, and what each step costs upstream."
type: Tutorial
tags:
  - getting-started
  - quickstart
  - tools
generated:
  by: "claude/opus-5.5"
  at: "2026-12-05T00:00:00Z"
sources:
  - id: claude-code-mcp
    resource: "https://docs.claude.com/en/docs/claude-code/mcp"
    title: "Claude Code: MCP"
    author: "team:anthropic"
status: draft
stale_after: "2027-06-03T00:00:00Z"
---

# Quickstart

This walk-through uses Claude Code; any MCP client works the same way (see
[Clients](clients.md)). You can type the tool calls below as plain requests ("find roads
data for Santa Fe County"); the agent picks the tools.

## 1. Register the server

```bash
claude mcp add rgis -- rgis-mcp
claude mcp list
```

## 2. Check the server

`rgis_ping()` answers from the server alone (no upstream request): version, protocol,
transport, the listed tools, the GSToRE base URL, and the circuit-breaker, cache and
rate-limit state. `rgis_ping(check_api=true)` adds **one** small search to confirm that
RGIS answers.

## 3. Resolve a place

```text
rgis_resolve_place(name="Santa Fe County")
```

Counties, tribal areas, the state and USGS quad codes resolve from bundled snapshots with
**no** upstream request. Other names (towns, peaks, quad names) go to GSToRE's GNIS and
quad gazetteers (one request each, cached for 7 days). PLSS townships (`T10N R4E`) come
from a bundled snapshot with no request; a section (`T10N R4E S15`) costs up to 3. See
[Places](../tools/places.md).

## 4. Search

```text
rgis_search_datasets(query="roads", place="Santa Fe County")
```

With an area, vector and file datasets are matched by **overlap** against a local index
and ranked by how well their extent fits the place, so county layers come before statewide
ones. That index ships with the server, so this search usually costs one request (an
imagery count) or none. Page with `nextCursor`. See [Discovery](../tools/discovery.md).

## 5. Inspect a dataset

```text
rgis_get_dataset(uuid="<a uuid from the search>")
```

The default (`include=["metadata"]`) makes 2 to 3 requests: the record and its FGDC (or
ISO) metadata. Add `"fields"` for attribute names (1 more) or `"sizes"` for download sizes
(up to 4 HEAD requests); `include` **replaces** the default, so keep `"metadata"` in it.
`as_stac=true` adds a STAC 1.1 Item. See [Datasets](../tools/datasets.md).

## 6. Look at the data

```text
rgis_render_map(uuid="<uuid>", place="Santa Fe County")
rgis_preview_features(uuid="<uuid>", place="Santa Fe", limit=5)
```

`rgis_render_map` returns a PNG from the dataset's WMS (a GetCapabilities request, cached
for 24 h, then GetMap; maps take 5 to 10 s upstream). `rgis_preview_features` returns up to
50 GeoJSON features from its WFS for an area at most 1 degree across (GetCapabilities,
DescribeFeatureType when you pick `properties`, then one GetFeature). See
[Maps](../tools/maps.md) and [Features](../tools/features.md).

## The same flow as a prompt

The `rgis_find_data_for_place` prompt packages steps 3 to 6 for a place and an optional
topic. In Claude Code it appears as a slash command:

```text
/mcp__rgis__rgis_find_data_for_place "Santa Fe County" roads
```

It reminds the agent of the politeness limits, the unverified licence and the tribal-data
guidance. Three more prompts cover sampling a vector layer (`rgis_sample_vector_data`),
finding imagery for an area (`rgis_imagery_for_area`) and citing datasets
(`rgis_cite_datasets`). See [Resources and prompts](../tools/resources-and-prompts.md).

## What costs upstream requests

| Step | Upstream requests |
|---|---|
| `rgis_ping()` | 0 (1 with `check_api=true`) |
| `rgis_resolve_place` for a county, tribal area or quad code | 0 |
| `rgis_resolve_place` for a town or feature | 1 to 2 (cached 7 days) |
| `rgis_search_datasets` with a place, vector and file | 0 to 1 |
| `rgis_search_datasets` with words only | 1 per page |
| `rgis_get_dataset` (default) | 2 to 3 |
| `rgis_render_map` | 1 to 3: GetCapabilities (cached 24 h), GetMap, and GetFeatureInfo with `point` |
| `rgis_preview_features` | 1 to 4: GetCapabilities and DescribeFeatureType (cached 24 h), GetFeature, plus one WFS 1.1.0 hits request with `with_count=true`, or one `dataset.geojson` read when the WFS fails; choosing a layer of an unindexed dataset can add a record lookup |

A place name that is not a county, tribal area or quad code adds a gazetteer lookup to
the search, map and preview calls.

Every tool call is capped at 8 upstream requests and all calls share 1 request per second
(see [Politeness](../guides/politeness.md)). Cached answers cost nothing.
