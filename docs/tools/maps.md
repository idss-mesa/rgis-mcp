---
title: "Maps"
description: "rgis_render_map: WMS PNG maps in EPSG:4326 with layer names from GetCapabilities, size caps and identify at a point."
type: Guide
tags:
  - tools
  - maps
  - wms
generated:
  by: "claude/opus-5.5"
  at: "2026-12-03T00:00:00Z"
sources:
  - id: design
    resource: "https://github.com/idss-mesa/rgis-mcp/blob/main/DESIGN.md"
    title: "rgis-mcp DESIGN.md (section 4, D7, D9)"
    author: "team:idss-mesa"
  - id: research
    resource: "https://github.com/idss-mesa/rgis-mcp/blob/main/RESEARCH.md"
    title: "rgis-mcp RESEARCH.md (E14, E17, E19)"
    author: "team:idss-mesa"
status: draft
stale_after: "2027-06-03T00:00:00Z"
---

# Maps

`rgis_render_map(uuid=..., place=... or bbox=...)` draws one dataset from its WMS and
returns the PNG as MCP image content, beside a JSON result with the `layer`, the `bbox`
actually drawn, `width`, `height`, `srs`, `mimeType`, `imageBytes` and an `attribution`.

## How the map is requested

- **WMS 1.1.1 GetMap in EPSG:4326** (`SRS=EPSG:4326`, box west,south,east,north). The
  RGIS WMS (MapServer 6.0.3) refuses NM State Plane (EPSG:32113) with "Invalid SRS"
  (RESEARCH E19), so projected boxes are converted first: pass them with `bbox_crs`
  (see [Places](places.md)).
- **The layer name comes from GetCapabilities** (cached 24 h), never from the dataset's
  raw name (DESIGN D7): names that start with a digit are served with a `g_` prefix
  (RESEARCH E14). Pass `layer` only when a dataset's WMS lists several layers.
- With no area, the map shows the layer's whole extent; with only `point`, a box reaching
  1 km on each side of the point.
- The image is never stretched: when the area's ground proportions do not fit the image
  size, the shorter side of the box is widened and the box actually drawn is reported.

## Size limits

- `width` and `height` run from 64 px to `limits.max_map_pixels`: **1024 px by default**,
  configurable up to 2048 (the WMS's own limit). The default width is 512; keep maps
  small, since rendering takes 5 to 10 s upstream.
- `limits.max_image_bytes` (3 MB by default) caps the PNG, because it travels as base64
  inside the result and must fit the hard result-size cap. A larger map fails with
  `result_too_large` and a hint to lower `width`.
- `transparent=true` asks for a transparent background, for overlaying.

## Identify: `point`

`point=[lon, lat]` also runs a WMS GetFeatureInfo at that point and returns up to 5
features under it in `identify` (vector layers; GML or plain-text answers are parsed).
It costs one more request.

## Failures

A GetMap is **never retried** (DESIGN D9). An HTTP 520 from a dataset's WMS usually means
that dataset's service is broken upstream (RESEARCH E17): it gives `upstream_error` for
that one dataset and does not pause maps for other datasets. Try another dataset or use
the download links from `rgis_get_dataset`. See [Troubleshooting](../guides/troubleshooting.md).

## Next steps

`rgis_preview_features` returns the attributes and geometry of the features
([Features](features.md)); `rgis_get_dataset` gives metadata, downloads and the citation
([Datasets](datasets.md)). For full layers in QGIS or GDAL, see the
[OGC cookbook](../guides/ogc-cookbook.md).
