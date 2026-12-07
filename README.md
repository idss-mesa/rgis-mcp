# rgis-mcp

<!-- mcp-name: io.github.idss-mesa/rgis-mcp -->

A [Model Context Protocol](https://modelcontextprotocol.io) server (MCP **2026-07-28**,
stateless core) for **RGIS**, the New Mexico Resource Geographic Information System.
RGIS is the state's geospatial data clearinghouse, run by the
[Earth Data Analysis Center (EDAC)](https://edac.unm.edu) at the University of New Mexico:
<https://rgis.unm.edu>.

<!-- prerelease-banner: replace this status block when the repository goes public (RELEASING.md) -->
> **Status: v0.2 in progress (pre-alpha, private).** Version 0.1.0, not yet tagged. Built:
> the seven tools, the guides, four prompts, STAC 1.1 Items (`as_stac`), feature counts and
> the feature-stream fallback, PLSS township and section lookup, the capped disk cache, the
> Docker image and the release gates. The v0.1.0 tag follows three green nightly live
> checks; the repository goes public in v0.2
> ([DESIGN.md §8](https://github.com/idss-mesa/rgis-mcp/blob/main/DESIGN.md#8-milestones)).

## What RGIS exposes

RGIS has a **public, keyless** data API: EDAC's **GSToRE v3** REST service at
`https://gstore.edacnm.org/apps/rgis/`. The RGIS6 map viewer uses it through the
reverse proxy `https://rgis.unm.edu/gstoredev/`. GSToRE moved there, unannounced, in
early December 2026; its old addresses (`https://gstore.unm.edu/apps/rgis/` and
`https://rgis.unm.edu/gstore/`) answer 503 since 2026-12-04 and remain configurable
fallbacks (`upstream.base_url`). On 2026-12-02 it held **91,619** records, and the
relocated host held the same count on 2026-12-06:

- 89,645 imagery tiles (`geoimage`)
- 956 vector layers
- 1,018 other files

Each dataset has its own OGC services:

- **WMS** (MapServer 6.0.3)
- **WFS** 1.0.0/1.1.0 (GML output)
- **WCS** for rasters

On the relocated host, any WFS request that names fields (`PROPERTYNAME`) fails with an
HTTP 520, so rgis-mcp fetches whole features and selects the fields itself
(`upstream.wfs_propertyname`, off by default; RESEARCH.md E30).

FGDC and ISO 19115 metadata are also available. There is no STAC, OGC API, CSW or
CKAN catalog of the corpus. The sibling project `rgis-stac` will build one.

RESEARCH.md has the verified facts and quirks. The full multi-agent evidence trail is
in `research/`.

## Tool surface

| Tool | Purpose |
|---|---|
| `rgis_ping` | Liveness, capabilities, optional one-request GSToRE check *(available)* |
| `rgis_resolve_place` | State, county, tribal area, USGS quad, GNIS name, PLSS township/section (`T10N R4E S15`) → bbox; accents handled *(available)* |
| `rgis_browse_themes` | Walk the 22-theme / 366-folder RGIS tree, or the legacy categories *(available)* |
| `rgis_search_datasets` | Text, file names, folders, categories, type, format, service, place/bbox (overlap, ranked by fit), dates added, `latest_only`; cursor paging *(available)* |
| `rgis_get_dataset` | Record, services, downloads (sizes by HEAD), FGDC/ISO metadata summary, fields, citation, licence block, STAC 1.1 Item with `as_stac` *(available)* |
| `rgis_render_map` | WMS GetMap PNG (+ identify at a point) for a dataset and place or bbox *(available)* |
| `rgis_preview_features` | WFS bbox query → up to 50 GeoJSON features, chosen columns, client-side `where`, optional count (`with_count`), `nextBoxes` for a full page, and a bounded feature-stream fallback when the WFS fails *(available)* |

In addition:

- **Resources:** `rgis://guide/{agent-workflow,data-policy,ogc-cookbook}`, `rgis://reference/*` (including `stac-profile`) and the `rgis://dataset/{uuid}[/metadata|/fields|/stac]` templates.
- **STAC:** a pure crosswalk (`rgis_mcp.crosswalk`) maps GSToRE records to STAC 1.1 Items; it is the contract shared with the future `rgis-stac` catalog.
- **PLSS:** townships come from a bundled snapshot of the 3,295 New Mexico townships, built once from BLM's national CadNSDI service (public domain; retrieved 2026-12-06), so they cost no request; sections are looked up live on RGIS's PLSS layer, with a computed, flagged-approximate fallback.
- **Coordinates:** boxes may be given in UTM or NM State Plane (`bbox_crs`); a pure-Python Transverse Mercator converts them. NAD27 is refused.
- **Prompts (four):** `rgis_find_data_for_place`, `rgis_sample_vector_data`, `rgis_imagery_for_area` and `rgis_cite_datasets`.
- **WCS raster subsetting** (`rgis_get_raster_subset`) is planned for v0.3. It will be stdio-only and off by default.

## Quick start (development)

```bash
uv sync --all-extras
uv run rgis-mcp --check            # offline self-check (JSON report)
uv run rgis-mcp                    # stdio server
uv run rgis-mcp --transport http   # stateless Streamable HTTP on 127.0.0.1:8080/mcp
uv run pytest
python3 scripts/probe_api.py       # ≤12 small GET requests to GSToRE; --selftest is offline
```

Claude Code (stdio):

```bash
claude mcp add rgis -- uv --directory /path/to/rgis-mcp run rgis-mcp
```

Configuration uses `RGIS_MCP_<SECTION>__<FIELD>` environment variables or a YAML file
(`--config`). See `config.yaml.example`. No account, key or secret is needed.

## Being a good neighbour to EDAC

GSToRE runs on shared university infrastructure, so rgis-mcp limits its load:

- It sends GET and HEAD requests only, and only to the GSToRE allow-list: `gstore.edacnm.org/apps/rgis/` (the default) and `rgis.unm.edu/gstoredev/`, plus the old `gstore.unm.edu/apps/rgis/` and `rgis.unm.edu/gstore/` as fallbacks. (The PLSS township snapshot was built once from `gis.blm.gov` by a maintainer script; the server never contacts BLM.)
- All tools share one rate limit of 1 request/s, whichever base is configured (burst 3, 2 in flight), and each tool call makes at most 8 upstream requests.
- Only metadata requests are retried, and only once, after network errors, 429 or 502–504. Maps, feature pages, size checks and GSToRE's own 520 failure pages are never retried.
- Responses are cached per endpoint family (10 minutes for search up to 7 days for gazetteers), on disk too under stdio (capped by `cache.disk_max_mb`, 256 MB by default; `rgis-mcp --clear-cache` empties it). A stale copy is served when a refresh fails.
- A circuit breaker pauses an endpoint family for 2 minutes after 3 consecutive failures.
- It never downloads whole files, and it never crawls the corpus. Its one exception is a small daily index of the roughly 2,000 non-imagery records (DESIGN.md D13): about 21 requests, one at a time, in the background. It ships with a snapshot, so a fresh install needs no crawl to answer, and `catalog.index_refresh: false` turns the refresh off.

## Data use and citation

RGIS data come from many originators: federal, state, tribal and local agencies. Cite
**EDAC/RGIS** and each dataset's originator.

RGIS terms of use have not been verified. rgis.unm.edu has no terms of use, and the GSToRE Terms of Service page (`gstore.unm.edu/docs/tos.html`) says "Coming soon". Per-dataset FGDC
metadata carries use constraints and disclaimers, and `rgis_get_dataset` returns them with a
citation and `"status": "unverified"`.

Tribal datasets carry data-sovereignty considerations (CARE principles); see
`rgis://guide/data-policy`.

## Related

- [`idss-mesa/rgis-stac`](https://github.com/idss-mesa/rgis-stac) (planned): STAC catalog of the RGIS corpus.
- Sibling servers: [`ameriflux-mcp`](https://github.com/idss-mesa/ameriflux-mcp) (template), `neon-mcp`, `edi-mcp`, `gbif-mcp`.
- IDSS-MESA: <https://idss-mesa.github.io>.

## Licence

MIT, Copyright (c) 2026 The Regents of the University of New Mexico. See LICENSE and NOTICE.
