---
title: "OGC cookbook"
description: "Using RGIS WMS, WFS, WCS and downloads directly in QGIS or GDAL (a mirror of the rgis://guide/ogc-cookbook resource)."
type: Guide
tags:
  - guides
  - ogc
  - wms
  - wfs
  - wcs
  - gdal
  - qgis
  - generated
generated:
  by: "process:gen_resource_docs"
  at: "2026-12-03T00:00:00Z"
sources:
  - id: resource
    resource: "https://github.com/idss-mesa/rgis-mcp/blob/main/src/rgis_mcp/resources_static/ogc-cookbook.md"
    title: "rgis://guide/ogc-cookbook (bundled resource)"
    author: "team:idss-mesa"
status: draft
stale_after: "2027-06-03T00:00:00Z"
---

# OGC cookbook

The rgis-mcp tools are built for small previews. For whole layers, QGIS and GDAL users
can talk to each dataset's OGC services and downloads directly; this guide lists the URL
patterns and what works. `rgis_get_dataset` returns each dataset's GetCapabilities URLs
and download links, so an agent can hand them over. Please follow the politeness notes at
the end: the services run on shared university infrastructure.

The server serves this guide as the resource `rgis://guide/ogc-cookbook`. The text below
the line is copied from the bundled file by `scripts/gen_resource_docs.py`.

---

<!-- BEGIN GENERATED GUIDE ogc-cookbook.md (scripts/gen_resource_docs.py; do not edit) -->

## OGC cookbook: using RGIS services directly

The rgis-mcp tools cover small previews. For full layers, use the OGC services in GIS
software (QGIS, ArcGIS Pro, GDAL/OGR) or in scripts. This guide lists what works and what
doesn't (RESEARCH.md E14-E18). `rgis_get_dataset` returns each GetCapabilities URL as `services[].capabilitiesUrl`.
Replace `{uuid}` with the dataset id. GSToRE moved to `gstore.edacnm.org` in December 2026
(also proxied at `https://rgis.unm.edu/gstoredev/`); the old `gstore.unm.edu` and
`rgis.unm.edu/gstore/` addresses answer 503 since 2026-12-04.

```
https://gstore.edacnm.org/apps/rgis/datasets/{uuid}/services/ogc/wms
https://gstore.edacnm.org/apps/rgis/datasets/{uuid}/services/ogc/wfs
https://gstore.edacnm.org/apps/rgis/datasets/{uuid}/services/ogc/wcs
```

Each dataset has its own endpoint with one layer. Vector datasets have WMS and WFS. Imagery has
WMS and WCS. "File" datasets (tables, documents) have no services. `services.json` sometimes
lists no services even though they work; rgis-mcp then marks them `derived: true`.

### Layer names: always from GetCapabilities

A layer or typename whose name starts with a digit is served with a `g_` prefix:
`2003usgsdoqqindex` becomes `g_2003usgsdoqqindex`. Read the name from GetCapabilities.

```
.../wms?SERVICE=WMS&VERSION=1.1.1&REQUEST=GetCapabilities
.../wfs?SERVICE=WFS&VERSION=1.0.0&REQUEST=GetCapabilities
```

### WMS (MapServer 6.0.3, 1.1.1 and 1.3.0)

- Use `SRS=EPSG:4326` (1.1.1). NM State Plane (EPSG:32113) is refused with "Invalid SRS".
- The WMS serves images up to 2048 x 2048 px. `rgis_render_map` is capped lower, at
  `limits.max_map_pixels` (1024 px by default, configurable up to 2048). Rendering takes
  about 5-8 s.
- GetFeatureInfo answers `text/plain` and `application/vnd.ogc.gml`.

```
.../wms?SERVICE=WMS&VERSION=1.1.1&REQUEST=GetMap&LAYERS={layer}&STYLES=
  &SRS=EPSG:4326&BBOX=-106.7,35.05,-106.6,35.12&WIDTH=512&HEIGHT=436&FORMAT=image/png
```

The `bbox` must be west,south,east,north in degrees. For WMS 1.3.0 with EPSG:4326 the axis
order flips to south,west,north,east, so 1.1.1 is simpler.

### WFS (1.0.0 and 1.1.0; GML only)

- **1.0.0** takes `BBOX` in lon/lat and returns GML2 in EPSG:4326. `SRSNAME` is silently
  ignored.
- **1.1.0** returns **lat/lon** axis order. Prefer 1.0.0 unless the client handles axis order.
- Output is GML only, in ISO-8859-1. No GeoJSON or shapefile output from WFS: use
  `ogr2ogr` to convert, or use the zipped downloads.
- `MAXFEATURES` works. **`PROPERTYNAME` currently fails with HTTP 520 on the relocated host
  `gstore.edacnm.org`** (a UTF-8 decode error, since 2026-12-06): leave it out and drop
  unwanted fields on the client. Where it works, property names are case-sensitive and must
  match DescribeFeatureType exactly; a wrong name also gives an HTTP 520.
- **`FILTER` and `FEATUREID` are broken.** Filter by attribute on the client.
- Every attribute is typed as a string, and features have no stable id.
- Counting large layers (`resultType=hits`) can take 15 s or more.
- **Paging with `STARTINDEX` (1.1.0) is unreliable here**: it neither offsets 0-based nor
  1-based consistently, and 1.0.0 orders features differently. Split the box into smaller
  boxes instead (`rgis_preview_features` lists them as `nextBoxes`), or use the downloads.

```
.../wfs?SERVICE=WFS&VERSION=1.0.0&REQUEST=GetFeature&TYPENAME={typename}
  &BBOX=-106.7,35.05,-106.6,35.12&MAXFEATURES=100
```

With GDAL:

```
ogr2ogr -f GeoJSON out.geojson \
  "WFS:https://gstore.edacnm.org/apps/rgis/datasets/{uuid}/services/ogc/wfs?VERSION=1.0.0" \
  {typename} -spat -106.7 35.05 -106.6 35.12
```

### WCS (imagery)

- 1.0.0 returns a plain GeoTIFF; 1.1.2 returns multipart responses.
- Read `FORMAT` from DescribeCoverage (for example `GEOTIFF_16`).
- Works on the NAIP and DOQQ imagery tested. All LiDAR rasters tested return HTTP 520
  because the backing files are missing.
- rgis-mcp's WCS tool is planned for v0.3 and is off by default.

### Downloads

```
https://gstore.edacnm.org/apps/rgis/datasets/{uuid}/{name}.original.{ext}
https://gstore.edacnm.org/apps/rgis/datasets/{uuid}/{name}.derived.{ext}
```

All downloads are zip files, from kilobytes to 23.7 GB. Check the size first (a HEAD
request, or `rgis_get_dataset(include=['metadata','sizes'])`; `include` replaces the
default, so keep `'metadata'`). A HEAD on a derived file can stall for
more than 30 s.

### Politeness

EDAC runs these services on shared university infrastructure. Send one request at a time,
cache GetCapabilities, use small boxes and `MAXFEATURES`, and do not crawl.

<!-- END GENERATED GUIDE -->
