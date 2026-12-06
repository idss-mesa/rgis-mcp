---
okf_version: "0.2"
title: rgis-mcp
description: "rgis-mcp is a Model Context Protocol (MCP 2026-07-28) server for RGIS, New Mexico's geospatial data clearinghouse (EDAC GSToRE v3): find, describe, cite, map and preview the state's public datasets."
---

# rgis-mcp

**rgis-mcp** is a [Model Context Protocol](https://modelcontextprotocol.io/){target=_blank}
server for **RGIS**, the New Mexico Resource Geographic Information System. RGIS is the
state's geospatial data clearinghouse, run by the
[Earth Data Analysis Center (EDAC)](https://edac.unm.edu){target=_blank} at the University
of New Mexico ([rgis.unm.edu](https://rgis.unm.edu){target=_blank}). Its public, keyless data API is EDAC's
**GSToRE v3**. On 2026-12-02 it held **91,619** records: 89,645 imagery tiles, 956 vector
layers and 1,018 other files.

rgis-mcp lets AI agents and coding assistants **find** RGIS datasets for a New Mexico place
or topic, **describe** them (metadata, services, downloads), **cite** them with their
originators, **map** them as PNG images from WMS and **preview** a few features from WFS as
GeoJSON. It implements the **MCP 2026-07-28** specification (stateless core) on the Python
`mcp` 2.x SDK, speaks stdio for local clients and stateless Streamable HTTP at `/mcp` when
hosted.

rgis-mcp is an independent client developed by [IDSS-MESA](https://github.com/idss-mesa){target=_blank}
at the University of New Mexico. It is **not operated or endorsed by EDAC**; see
[RGIS and EDAC](about/rgis-and-edac.md).

!!! info "Version 0.2 (in progress)"

    Seven tools, four prompts, three guides, the reference resources and STAC 1.1 Items.
    v0.2 adds this documentation site, packaging (Docker, install script, release gates),
    feature counts, the feature-stream fallback and the capped disk cache, all built in the
    private repository; see the [roadmap](tools/roadmap.md). PLSS township and section
    lookup is the one v0.2 item still planned.

!!! warning "Licence unverified"

    RGIS publishes no terms of use, so every licence rgis-mcp reports carries
    `"status": "unverified"`. Cite EDAC/RGIS and each dataset's originator, and follow the
    dataset's own use constraints. See the [data policy](guides/data-policy.md).

## Install in one minute

```bash
uv tool install git+https://github.com/idss-mesa/rgis-mcp   # needs repository access while it is private
claude mcp add rgis -- rgis-mcp
```

Then ask your agent to call `rgis_ping`. [Install](getting-started/install.md) covers the
other routes and [Quickstart](getting-started/quickstart.md) walks through a first session.
No account, key or GDAL install is needed.

## Tools

| Tool | Purpose |
|---|---|
| `rgis_ping` | Liveness, capabilities, optional one-request GSToRE check |
| `rgis_resolve_place` | State, county, tribal area, USGS quad, GNIS name to a bounding box; accents handled |
| `rgis_browse_themes` | Walk the 22-theme, 366-folder RGIS tree, or the legacy categories |
| `rgis_search_datasets` | Words, file names, folders, categories, type, format, service, place or bbox (overlap, ranked by fit), dates added, `latest_only`; cursor paging |
| `rgis_get_dataset` | Record, services, downloads (sizes by HEAD), FGDC/ISO metadata summary, fields, citation, licence block, STAC 1.1 Item with `as_stac` |
| `rgis_render_map` | WMS GetMap PNG (plus identify at a point) for a dataset and a place or bbox |
| `rgis_preview_features` | WFS bbox query to at most 50 GeoJSON features, chosen columns, client-side `where` |

The [tool reference](tools/reference.md) is generated from the server's registry.

!!! note "A good neighbour to EDAC"

    GET and HEAD only, one shared limit of 1 request per second and at most 8 upstream
    requests per tool call; files are never downloaded. See [Politeness](guides/politeness.md).

## Documentation

This site is an [Open Knowledge Format (OKF) v0.2](https://github.com/GoogleCloudPlatform/knowledge-catalog/blob/main/okf/SPEC.md){target=_blank}
bundle: every page carries YAML frontmatter with `type`, provenance and lifecycle fields,
and the whole corpus is available to agents at [`llms.txt`](llms.txt) and
[`llms-full.txt`](llms-full.txt). Agents should read [For AI agents](about/ai-agents.md).

* [Getting started](getting-started/index.md) - Install rgis-mcp, connect an MCP client over stdio or HTTP, and configure it.
* [Tools](tools/index.md) - The generated tool reference and one page per tool family, the resources and prompts, and the roadmap.
* [Guides and policies](guides/index.md) - The agent workflow, data policy, tribal data, STAC crosswalk, politeness rules, OGC cookbook and troubleshooting.
* [About](about/index.md) - How agents should read this site, RGIS and EDAC, citing, licences and the change log.

## Where to get help

* Bugs and feature requests for rgis-mcp: [GitHub issues](https://github.com/idss-mesa/rgis-mcp/issues){target=_blank}.
* Questions about the data themselves: the dataset's originator, or EDAC through
  [rgis.unm.edu](https://rgis.unm.edu){target=_blank}.
