---
title: "Features"
description: "rgis_preview_features: up to 50 WFS features as GeoJSON for a small area, chosen columns, client-side where, optional counts, nextBoxes and the feature-stream fallback."
type: Guide
tags:
  - tools
  - features
  - wfs
  - geojson
generated:
  by: "claude/opus-5.5"
  at: "2026-12-05T00:00:00Z"
sources:
  - id: design
    resource: "https://github.com/idss-mesa/rgis-mcp/blob/main/DESIGN.md"
    title: "rgis-mcp DESIGN.md (section 4, D4-D7)"
    author: "team:idss-mesa"
  - id: research
    resource: "https://github.com/idss-mesa/rgis-mcp/blob/main/RESEARCH.md"
    title: "rgis-mcp RESEARCH.md (E14-E16, E18)"
    author: "team:idss-mesa"
status: draft
stale_after: "2027-06-03T00:00:00Z"
---

# Features

`rgis_preview_features(uuid=..., place=... or bbox=...)` returns a few features of a
vector layer as a GeoJSON FeatureCollection, with `returned`, `truncated`, `partial`,
`warnings`, the layer's `typename` and the `bbox` queried. It is a **preview**, not a
download: for whole layers use the download links from `rgis_get_dataset` or the WFS
directly ([OGC cookbook](../guides/ogc-cookbook.md)).

## How features are requested

- **WFS 1.0.0 GetFeature**, with the box in longitude/latitude. GSToRE's WFS returns GML2,
  which rgis-mcp converts to GeoJSON in pure Python. WFS 1.1.0 is not used for features,
  because it returns latitude/longitude axis order (RESEARCH E16); it is used only for the
  optional count (`with_count`, below).
- **A feature request sends only `SERVICE`, `VERSION`, `REQUEST`, `TYPENAME`, `BBOX` and
  `MAXFEATURES`**, and every GetFeature carries `MAXFEATURES`. A count
  is a separate WFS 1.1.0 request with `RESULTTYPE=hits` and no `MAXFEATURES`. `FILTER`,
  `FEATUREID` and `RESOURCEID` are broken upstream and `STARTINDEX` is unreliable, so all
  four are refused before any request, on every redirect hop too (DESIGN D5, D6).
- **No `PROPERTYNAME` by default.** The relocated host `gstore.edacnm.org` answers every
  GetFeature that carries it with an HTTP 520 (a UTF-8 decode error, RESEARCH E30). So
  full features are fetched (the same `MAXFEATURES` and byte caps) and the fields asked
  for in `properties` (or, with `include_geometry=false`, every attribute field) are
  selected locally, with the note "Upstream PROPERTYNAME disabled; attributes selected
  locally". The result is the same as before; only the download is larger. Setting
  `upstream.wfs_propertyname: true` sends `PROPERTYNAME` again for when EDAC fixes the bug;
  then a 520 on a request with `PROPERTYNAME` is retried once without it, before any
  stream fallback. While the setting is off, the client refuses any WFS request (or
  redirect hop) that carries `PROPERTYNAME`, so nothing can send it by mistake.
- The typename comes from GetCapabilities (cached 24 h), never from the dataset's raw name
  (DESIGN D7, RESEARCH E14). Pass `layer` only when a WFS lists several.
- Field names given in `properties` or `where` are checked against DescribeFeatureType
  first (cached 24 h): an unknown name is an `invalid_argument` with close matches
  suggested (and, with `PROPERTYNAME` on, a wrong name would make MapServer fail with an
  HTTP 520). Names are matched case-insensitively and returned in the layer's spelling.
  `where` values are compared case-insensitively. In stream mode (below) field names in
  `properties` and `where` are matched case-insensitively too.

## Inputs

| Input | Meaning |
|---|---|
| `bbox` or `place` | The area, at most **1 degree** across (`limits.max_bbox_degrees`). `bbox_crs` accepts UTM and NM State Plane boxes (see [Places](places.md)). With neither, a 0.05-degree box at the centre of the layer's extent. |
| `limit` | 1 to `limits.max_features` (50 by default). |
| `properties` | Only these attribute fields. Names come from `rgis_get_dataset(include=["metadata","fields"])` or from the `fields` list this tool returns. |
| `include_geometry` | `false` returns attributes only (a much smaller result; the geometry is still downloaded while `PROPERTYNAME` is off, see above). |
| `coord_precision` | Decimal places of coordinates, 1 to 8 (default 6). |
| `where` | Up to 5 `{"FIELD": "value"}` equality tests (values compared case-insensitively), applied **on the client** to the page fetched. The result is then marked `partial: true`: matches outside that page are not seen. |
| `with_count` | `true` also counts the features in the area (one more WFS request). See [Feature counts](#feature-counts). |
| `cursor` | The `nextCursor` of a stream-fallback result, to read the next features of that dataset's stream. See [Fallback for a broken WFS](#fallback-for-a-broken-wfs). |

## Limits

- The GeoJSON is capped at `limits.max_feature_bytes` (**64 KB** by default). Features
  that do not fit are left out, `truncated` is true and a warning says so; large polygons
  may come back with only a `bbox` in place of their geometry.
- WFS attributes are all typed as strings, and features have no stable id (RESEARCH E16).
- A GetFeature is never retried, except the one retry without `PROPERTYNAME` described
  above (only with `upstream.wfs_propertyname` on). Otherwise an HTTP 520 means that
  dataset's WFS is broken upstream; it affects that dataset only.

## Feature counts

`with_count=true` adds `count`, the number of features in the area, from one WFS 1.1.0
`RESULTTYPE=hits` request, which honours the box (RESEARCH E16). It counts features in the
area before `where`, not matches for `where`. The request runs after the GetFeature, costs
one more of the call's 8 upstream requests, and can take 15 s or more on layers with about
a million features (the NM911 address points). `countStatus` says what happened:

| `countStatus` | Meaning |
|---|---|
| `ok` | `count` is set. |
| `skipped` | No request was left in the call's budget, or the result came from the stream (counting needs the WFS). A note says which. |
| `failed` | The count request failed or its answer was unusable; a note gives the reason. |
| `notRequested` | `with_count` was not set (the default). |

A count that fails is a note, never an error: the features are returned either way.

## Fallback for a broken WFS

When a **known vector** dataset's WFS fails in a way that belongs to that dataset (an HTTP
5xx such as GSToRE's 520, or an OGC exception), rgis-mcp reads the first features of its
`datasets/{uuid}/dataset.geojson` stream instead (RESEARCH E18), with one more request.
The stream is always read with a small `limit` (at most 51: a page of 50 plus one
look-ahead row) and never in full (DESIGN D4), its size is capped by
`limits.features_stream_max_bytes`, and a redirect of a stream request is never followed.
The fallback is not tried for an unknown uuid, `not_found`, a network error, a 429 or a
spent call budget, and `limits.features_stream_fallback: false` turns it off.

A stream result says so:

- `via` is `"stream"` (otherwise `"wfs"`).
- `areaApplied` is **`false`**: the stream has no area filter, so the features are **not**
  limited to `bbox` or `place`. A note gives which features of the stream these are and,
  with geometry, how many of them fall inside the area. Do not present them as being
  inside the user's place.
- `nextCursor` reads the next features of the same stream: pass it back as `cursor` with
  the same `uuid`. Cursors exist in stream mode only, and stop at offset 1000.
- `with_count` is `skipped` (counting needs the WFS), and `typename` may be absent.

If the stream fails too, the original WFS error stands, annotated with the fallback's
outcome and the dataset's download formats, with a hint to `rgis_get_dataset`.

## Paging

WFS 1.1.0 `STARTINDEX` paging is **not** used. On GSToRE's MapServer 6.0.3 it did not
offset consistently when tested on 2026-12-03, and 1.0.0 and 1.1.0 can order the same
features differently, so pages could skip or repeat features. Instead, a full WFS page
lists `nextBoxes`: the four quadrants of the box queried (north-west, north-east,
south-west, south-east; WGS84, rounded outward), to query one by one. A box too small to
split gives none. For whole layers use the downloads.

## Next steps

`rgis_get_dataset` gives the download links and the citation ([Datasets](datasets.md));
`rgis_render_map` draws the layer ([Maps](maps.md)).
