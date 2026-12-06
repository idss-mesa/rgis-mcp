---
title: "Datasets"
description: "rgis_get_dataset: the record, services, downloads and sizes, the FGDC/ISO metadata summary, fields, citation, licence block and STAC Items."
type: Guide
tags:
  - tools
  - metadata
  - citation
  - licence
  - stac
generated:
  by: "claude/opus-5.5"
  at: "2026-12-03T00:00:00Z"
sources:
  - id: design
    resource: "https://github.com/idss-mesa/rgis-mcp/blob/main/DESIGN.md"
    title: "rgis-mcp DESIGN.md (section 4, D4, D10)"
    author: "team:idss-mesa"
  - id: research
    resource: "https://github.com/idss-mesa/rgis-mcp/blob/main/RESEARCH.md"
    title: "rgis-mcp RESEARCH.md (E12, E13, E18, E23, E24, E26)"
    author: "team:idss-mesa"
status: draft
stale_after: "2027-06-03T00:00:00Z"
---

# Datasets

`rgis_get_dataset(uuid=...)` describes one dataset: its title, type (`vector`, `imagery`
or `file`), dates, box, categories, OGC services, download links, a citation and a licence
block. Take the uuid from a search result; never guess one.

## What `include` adds

`include` is a subset of `metadata`, `fields` and `sizes`. It **replaces** the default
`["metadata"]` rather than adding to it, so keep `"metadata"` in the list:

| `include` | Adds | Upstream requests |
|---|---|---|
| `[]` | Nothing: record, services, downloads, citation and a minimal licence | 1 |
| `["metadata"]` (default) | The metadata summary and the licence's use constraints | 2 to 3 |
| `["metadata", "fields"]` | Also the attribute fields of a vector layer (`attributes.json`) | 3 to 4 |
| `["metadata", "sizes"]` | Also download sizes, by HEAD request | up to 4 more |

### Metadata

The summary (`metadata`) gives the abstract, purpose, originators, publisher and dates,
the time period, progress and update frequency, theme and place keywords, the contact
organisation, a box and online links. It reads **FGDC first, then ISO 19115**: FGDC
carries the licence fields and is much smaller and faster than the regenerated ISO
document (RESEARCH E13). A metadata failure becomes a note, not an error.
`metadataStandards` lists what the record offers.

### The record and its fallbacks

The record comes from `datasets/{uuid}/services.json`. When that fails upstream (not a 404)
it comes from `search/datasets.json?uuid=...`, and then from the local index;
`recordSource` (`services`, `search` or `index`) says which. Records can take up to about
29 s upstream (RESEARCH E12), so they are cached for 6 hours.

### Services

`services` lists the WMS, WFS and WCS GetCapabilities URLs. Some records list no services
even though they work; then the services are derived from the type (vector: WMS and WFS;
imagery: WMS and WCS) and marked `derived: true`. "File" datasets have no services.

### Downloads and sizes

`downloads` lists the original and derived files (all zip archives) with their format and
URL. **rgis-mcp never fetches a download body** (DESIGN D4): files reach 23.7 GB.
With `"sizes"`, up to 4 HEAD requests (`limits.max_head_requests`) read
`Content-Length`, originals first, then by format. A HEAD that fails, stalls or has no
length gives `sizeStatus: "unknown"`; files not checked are `"not_checked"`. Tell users the
size before suggesting a download.

## Citation and licence

`citation` is built from the metadata: originators, year and title, "Distributed by the New
Mexico Resource Geographic Information System (RGIS), Earth Data Analysis Center,
University of New Mexico", the dataset URL and the access date.

`licence` always has `"status": "unverified"` (RESEARCH E23, DESIGN D10): RGIS publishes
no terms of use. From the FGDC metadata it carries `useConstraints` (`useconst`),
`accessConstraints`, `credit` (`datacred`), the `originators` and the distribution
liability `disclaimer` (`distliab`). Those fields come from the metadata, so they are
filled only when `include` has `"metadata"`. See the [data policy](../guides/data-policy.md)
and [Citing](../about/citing.md).

A dataset about tribal lands (detected from its title, name or categories) gets a note
pointing to the data policy; see [Tribal data](../guides/tribal-data.md).

## STAC Items: `as_stac`

`as_stac=true` adds `stac`, the record as a STAC 1.1 Item. With the metadata it carries
the time period and citation; a WMS GetCapabilities request (cached 24 h) supplies layer
names for the `wms` link when the call budget allows. The resource
`rgis://dataset/{uuid}/stac` returns only the Item. On the index fallback there is no raw
record, so `stac` is null with a note. The mapping is described in
[STAC crosswalk](../guides/stac-crosswalk.md).

## The same views as resources

| Resource template | Runs | Requests |
|---|---|---|
| `rgis://dataset/{uuid}` | `include=[]` | 1 |
| `rgis://dataset/{uuid}/metadata` | `include=["metadata"]` | 2 to 3 |
| `rgis://dataset/{uuid}/fields` | `include=["fields"]` | 2 |
| `rgis://dataset/{uuid}/stac` | `include=["metadata"]`, `as_stac=true`; only the Item | 2 to 4 |

## Feature counts

`rgis_get_dataset` does not count features. For the number of features of a vector layer
in an area, call `rgis_preview_features(uuid=..., place=... or bbox=..., with_count=true)`:
it adds `count` and `countStatus` from one WFS 1.1.0 `RESULTTYPE=hits` request, which
honours the box. Counting large layers can take 15 s or more, and a count that fails is a
note, never an error. See [Features](features.md#feature-counts).
