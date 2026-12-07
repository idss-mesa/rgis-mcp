---
type: Software Repository
title: rgis-mcp
description: "Model Context Protocol server for New Mexico RGIS (EDAC GSToRE v3): find, describe, cite, map and preview the state's public geospatial datasets."
tags:
  - mcp
  - rgis
  - new-mexico
  - gis
  - edac
  - stac
  - ogc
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
    title: "rgis-mcp documentation (OKF v0.2 bundle)"
    author: "team:idss-mesa"
  - id: rgis
    resource: "https://rgis.unm.edu"
    title: "New Mexico Resource Geographic Information System (RGIS)"
    author: "team:edac-unm"
status: draft
stale_after: "2027-06-03T00:00:00Z"
---

# rgis-mcp

**Repository:** [idss-mesa/rgis-mcp](https://github.com/idss-mesa/rgis-mcp) ·
**Documentation:** <https://idss-mesa.github.io/rgis-mcp/> (agents:
[llms.txt](https://idss-mesa.github.io/rgis-mcp/llms.txt)) · **Language:** Python 3.11+ ·
**Licence:** MIT (code), CC-BY 4.0 (docs)

rgis-mcp is a [Model Context Protocol](https://modelcontextprotocol.io) server (MCP
2026-07-28, stateless core) for **RGIS**, the New Mexico Resource Geographic Information
System, the state's geospatial data clearinghouse run by the Earth Data Analysis Center
(EDAC) at the University of New Mexico. It reads EDAC's public, keyless GSToRE v3 API
(about 91,600 records: imagery tiles, vector layers and files) and lets AI agents:

- resolve New Mexico places (counties, tribal areas, USGS quads, GNIS names, PLSS
  townships and sections) to boxes;
- browse the RGIS theme tree and search datasets by words, folder, type, area and date;
- read metadata, download links, citations and STAC 1.1 Items;
- render WMS maps and preview a few WFS features as GeoJSON.

It is an independent client by IDSS-MESA at UNM, **not operated or endorsed by EDAC**. It
sends GET and HEAD requests only, shares one limit of 1 request per second, makes at most
8 upstream requests per tool call and never downloads files. RGIS licences are reported as
unverified, with each dataset's own use constraints, and tribal data are handled under the
CARE principles.

## Relationships

- Template: [ameriflux-mcp](https://github.com/idss-mesa/ameriflux-mcp); sibling of
  neon-mcp, edi-mcp and gbif-mcp.
- Shares its STAC crosswalk with the planned rgis-stac catalogue of the RGIS corpus.
- Its documentation is an OKF v0.2 bundle with `llms.txt`, `llms-full.txt` and per-page
  Markdown mirrors.
