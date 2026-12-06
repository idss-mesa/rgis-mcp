---
title: "Search parameters"
description: "How rgis_search_datasets applies each filter, by strategy (a mirror of the rgis://reference/search-parameters resource)."
type: Reference
tags:
  - tools
  - search
  - reference
  - generated
generated:
  by: "process:gen_resource_docs"
  at: "2026-12-03T00:00:00Z"
sources:
  - id: resource
    resource: "https://github.com/idss-mesa/rgis-mcp/blob/main/src/rgis_mcp/resources_static/search-parameters.md"
    title: "rgis://reference/search-parameters (bundled resource)"
    author: "team:idss-mesa"
status: draft
stale_after: "2027-06-03T00:00:00Z"
---

# Search parameters

This page mirrors the server resource `rgis://reference/search-parameters`, which an agent
can read at any time without an upstream request. The text below the line is copied from
the bundled file by `scripts/gen_resource_docs.py`; [Discovery](discovery.md) explains the
strategies in prose.

---

<!-- BEGIN GENERATED GUIDE search-parameters.md (scripts/gen_resource_docs.py; do not edit) -->

## rgis_search_datasets parameters

How each filter of `rgis_search_datasets` is applied. The result's `strategy` and
`appliedFilters` say what happened on each call.

### Strategies

| strategy | When | What it does |
|---|---|---|
| `gstore` | No area (or `data_type='imagery'`), no `latest_only`, no title sort | GSToRE `search/datasets.json?version=3`, paged upstream. `total` is GSToRE's count. |
| `index` | An area or `latest_only` without text or folder filters, or a dataset file/layer name in `query` (an exact name, or a name prefix of 6+ characters with `_`, such as `NM911_Address`) | The local index of every vector and file record (about 1,974), refreshed every 24 h. `index.source` says whether it is a live crawl, the disk copy or the bundled snapshot. |
| `gstore+filter` | Text or folder filters plus an area, `latest_only` or `sort='title'` | Up to 4 pages of 100 GSToRE matches (without `box`), filtered and sorted locally. `complete=false` when more matches exist. |

If GSToRE search fails, vector and file questions are answered from the local index with word
matching, and a note says so.

### Filters

| Parameter | GSToRE | Local index |
|---|---|---|
| `query` | Full-text `query=` | A file or layer name such as `NM911_Address_202611` is looked up by name (GSToRE cannot, RESEARCH.md E7). Fallback: every word must start a word of the title, name, author or category. |
| `title`, `keywords` | `title=`, `keywords=` | Fallback only, as for `query`. |
| `author` | `author=` | Words in the author. |
| `folder` | `folders=<id>`, includes subfolders | Not available (records carry no folder). |
| `theme`, `subtheme`, `groupname` | Legacy category labels | Exact label match (case and accents ignored). |
| `data_type` | `taxonomy=vector\|geoimage\|file` | Vector and file only. Without `data_type`, an area, `latest_only` or `sort='title'` leaves imagery out; `unsupportedFilters` or a count hint says so. |
| `format` | `format=` | A download format of the record (`shp`, `zip`, `tif`, `sid`, ...). |
| `service` | `service=` | An advertised OGC service. `services` is empty for some layers whose WMS and WFS work (E12). |
| `place`, `bbox` | `box=`: the dataset lies **inside** the box (E6); used for imagery only | Overlap (`bbox_match='overlaps'`, default) or containment (`'inside'`). A point place (a GNIS feature) becomes a box 2 km around it; `pad_km` sets another size. A PLSS description (`T10N R4E`, `T10N R4E S15`) also works when the township snapshot is bundled (rgis://reference/plss says whether it is): townships cost no request, a section up to 3 WFS reads. |
| `added_after`, `added_before` | `start_time=`, `end_time=` (YYYYMMDD) on the date added (`lastupdate`) | The same dates, inclusive. |
| `latest_only` | Not available | Records whose name and title differ only by a date (`NM911_Address_202611`, `..._202610`) keep the newest. Conservative: different vintages with other name changes stay separate. |
| `sort` | `newest`/`oldest` via `sort=lastupdate&dir=`; `title` is refused upstream (HTTP 400) | `relevance` with an area ranks by box fit (intersection over union); `newest`, `oldest`, `title`. |

### Paging

`limit` is 1 to 50 (default 10). Pass `next_cursor` back as `cursor` alone: it carries the
filters and the resolved area, so later pages need no place lookup. Results the result-size
budget cannot hold are trimmed from the end and the cursor continues after them.

### GSToRE quirks handled

- `version=3` is always sent; version 2 truncates its JSON (E5).
- Pages can repeat a record (E8); duplicates are removed and counted in a note.
- `limit=0` reports `total: 0`, so counts use `limit=1` (2026-12-02).
- Dates are when a record was added or republished, not what period the data covers (E26).

<!-- END GENERATED GUIDE -->
