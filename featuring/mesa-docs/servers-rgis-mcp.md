---
type: MCP Server
title: rgis-mcp
description: "New Mexico RGIS geospatial data (EDAC GSToRE v3): places, dataset search, metadata and citations, WMS maps and WFS previews; keyless."
tags:
  - rgis-mcp
  - python
  - gis
  - new-mexico
  - edac
generated:
  by: "claude/opus-5.5"
  at: "2026-12-03T00:00:00Z"
sources:
  - id: repo
    resource: "https://github.com/idss-mesa/rgis-mcp"
    title: "rgis-mcp source repository"
    author: "team:idss-mesa"
  - id: docs
    resource: "https://idss-mesa.github.io/rgis-mcp/"
    title: "rgis-mcp documentation"
    author: "team:idss-mesa"
status: draft
stale_after: "2027-06-03T00:00:00Z"
---

# rgis-mcp

**Repo:** [idss-mesa/rgis-mcp](https://github.com/idss-mesa/rgis-mcp) · **Language:** Python 3.11+ · **Registered as:** `rgis`

Connects your agent client to **RGIS**, the New Mexico Resource Geographic Information
System run by the Earth Data Analysis Center (EDAC) at UNM, through EDAC's public GSToRE v3
API. rgis-mcp is an independent client; it is not operated or endorsed by EDAC. Full
documentation: <https://idss-mesa.github.io/rgis-mcp/>.

## How to run it

```bash
# after the first PyPI release; uvx installs nothing on PATH, so register "uvx rgis-mcp"
claude mcp add rgis -- uvx rgis-mcp
# or a persistent install:
uv tool install rgis-mcp && claude mcp add rgis -- rgis-mcp
```

<!-- Owner decision (featuring/README.md, B.2): say here whether install.sh registers it
     (and with which flag) and whether the MESA images pre-install it. -->

It is registered under the name `rgis`. No credentials, API key or GDAL are needed.

## What you can do

| Tool | What it does |
|---|---|
| `rgis_ping` | Check the server and, optionally, that RGIS answers |
| `rgis_resolve_place` | New Mexico counties, tribal areas, USGS quads, place names and PLSS townships and sections to bounding boxes |
| `rgis_browse_themes` | Walk the 22 themes and 366 folders of RGIS |
| `rgis_search_datasets` | Search about 91,600 datasets by words, folder, type, area and date |
| `rgis_get_dataset` | Metadata, services, download links and sizes, citation, licence, STAC Item |
| `rgis_render_map` | A PNG map of a dataset from its WMS |
| `rgis_preview_features` | A few features of a vector layer as GeoJSON from its WFS |

Four prompts script common paths: `rgis_find_data_for_place`, `rgis_sample_vector_data`,
`rgis_imagery_for_area` and `rgis_cite_datasets`.

## Good to know

- **Polite by design:** GET and HEAD only, 1 request per second shared, at most 8 upstream
  requests per tool call, files never downloaded. A small daily index refresh (about 21
  requests) can be turned off with `RGIS_MCP_CATALOG__INDEX_REFRESH=false`.
- **Licences are unverified:** RGIS publishes no terms of use; cite EDAC/RGIS and each
  dataset's originator and follow its use constraints.
- **Tribal data:** handled under the CARE principles; see the server's data-policy guide.
