---
title: "STAC crosswalk"
description: "How a GSToRE record becomes a STAC 1.1 Item: ids, boxes, datetimes, projection, assets, links, extensions and the rgis-stac contract."
type: Reference
tags:
  - guides
  - stac
  - crosswalk
  - metadata
generated:
  by: "claude/opus-5.5"
  at: "2026-12-03T00:00:00Z"
sources:
  - id: stac-spec
    resource: "https://github.com/radiantearth/stac-spec/tree/v1.1.0"
    title: "SpatioTemporal Asset Catalog specification 1.1.0"
    author: "team:radiantearth"
  - id: design
    resource: "https://github.com/idss-mesa/rgis-mcp/blob/main/DESIGN.md"
    title: "rgis-mcp DESIGN.md (section 6, D8)"
    author: "team:idss-mesa"
  - id: research
    resource: "https://github.com/idss-mesa/rgis-mcp/blob/main/RESEARCH.md"
    title: "rgis-mcp RESEARCH.md (E10, E12, E18, E22, E24, E26)"
    author: "team:idss-mesa"
status: draft
stale_after: "2027-06-03T00:00:00Z"
---

# STAC crosswalk

GSToRE has no STAC, OGC API or CSW catalogue (RESEARCH E22). rgis-mcp maps each GSToRE
record to a **STAC 1.1 Item**[^stac-spec] with a pure crosswalk, profile version **1.2.0**
(`crosswalk.stac.PROFILE_VERSION`). The full rule set is the resource
`rgis://reference/stac-profile`; this page summarises it.

Profile 1.2.0 (December 2026) follows GSToRE's move: every download, metadata and
service href is built on the server's configured base (`upstream.base_url`, by default
`https://gstore.edacnm.org/apps/rgis/`), a download link found on any of the four known
GSToRE bases is accepted and rebuilt there, and the profile lists them as
`acceptedBases`. Nothing else in the mapping changed from 1.1.0.

## Getting Items

- `rgis_get_dataset(uuid=..., as_stac=true)` adds the Item as `stac` beside the usual
  result ([Datasets](../tools/datasets.md)).
- The resource `rgis://dataset/{uuid}/stac` returns only the Item, as
  `application/geo+json` (2 to 4 upstream requests).

## Identity, box and geometry

- `id` is the dataset uuid (lower-case, validated).
- `bbox` is the record's WGS84 box (west, south, east, north); `geometry` is that box as a
  polygon with a counter-clockwise ring.
- `title` comes from the record's description (cut to 300 characters), else its name;
  `description` from the metadata abstract when it was read.

## Datetime

GSToRE's dates are when a record was added or republished, not what period the data
covers (RESEARCH E26). The Item's time comes from the first of these that gives a date:

1. the **metadata** time period (FGDC, else ISO);
2. a date, month, year or range parsed from the **title**, then from the **name**
   (`2024 NAIP`, `July 2025 June 2026`, `NM911_Address_202611`);
3. **`lastupdate`**, the date added, as a last resort.

A single date becomes `datetime`; a period becomes `start_datetime` and `end_datetime`
with `datetime: null`. `rgis:datetime_source` records which rule applied (`metadata`,
`title`, `name` or `lastupdate`). A metadata period that is only a "publication date"
moves after the title and name. Open periods ("1900-present"), decades and text naming
several years give no date.

## Projection

**`proj:code` is never taken from `spatial.epsg` for vector data**: for vectors that field
is the CRS GSToRE serves, not the data's own CRS (RESEARCH E24). Vector Items carry
`rgis:serving_epsg` instead; rgis-stac will set `proj:code` from the metadata CRS. Imagery
Items get `proj:code` from a plausible `spatial.epsg`.

## Assets

| Key | What |
|---|---|
| `original` (or `original-<ext>` when there are several) | The original download |
| `derived-<ext>` | Each derived download |
| `metadata-fgdc`, `metadata-iso`, `metadata-gstore` | The metadata documents the record lists |
| `attributes` | `attributes.json` (vector only) |

Every download is a zip (RESEARCH E18), so download assets are typed `application/zip`
with `rgis:inner_format` naming the format inside. Download, metadata and service URLs are
rebuilt from the GSToRE base, never copied; a download whose uuid or format does not match
is dropped.

## Links

| Rel | When |
|---|---|
| `wms` | The WMS, with `wms:layers` from GetCapabilities (web-map-links extension); only when the layer names are known |
| `rgis:wms` | WMS GetCapabilities, when layer names are not known |
| `rgis:wfs`, `rgis:wcs` | WFS and WCS GetCapabilities |
| `describedby` | The FGDC (else ISO) metadata page |
| `via` | The record's `services.json` |

Services follow the same rule as `rgis_get_dataset`: when a record lists none, those its
type implies are added and flagged `rgis:derived` (RESEARCH E12).

## Extensions and validation

Items declare only the extensions they use: projection v2.0.0 (imagery with an EPSG
code), web-map-links v1.2.0 (WMS layer names known) and scientific v1.0.0 (a citation
known, as `sci:citation`). The test suite validates Items against vendored copies of the
STAC 1.1.0 and extension schemas. The `rgis:*` properties (`rgis:license_status` is
always `unverified`, `rgis:taxonomy`, `rgis:categories`, `rgis:added` and others) are not
declared as an extension yet: their schema belongs to rgis-stac. `license` is `other`.

## The shared contract with rgis-stac

The crosswalk (`rgis_mcp.crosswalk`) is **pure**: it imports only the Python standard
library, which a test enforces (DESIGN D8), so the sibling project rgis-stac can use it
without the server. rgis-stac will harvest the corpus (after EDAC agrees), enrich Items
with metadata CRSs and build Collections from the theme folders. In v0.4 the crosswalk
moves to an `rgis-crosswalk` package, and `catalog.backend=stac` lets rgis-mcp search an
rgis-stac STAC API while item-level access (maps, features, metadata, sizes) stays with
GSToRE. Any change to the mapping bumps `PROFILE_VERSION`.

[^stac-spec]: SpatioTemporal Asset Catalog specification 1.1.0. <https://github.com/radiantearth/stac-spec/tree/v1.1.0>
