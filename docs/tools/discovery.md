---
title: "Discovery"
description: "rgis_browse_themes and rgis_search_datasets: the theme tree, filters, the gstore, index and gstore+filter strategies, area overlap, cursors and hints."
type: Guide
tags:
  - tools
  - discovery
  - search
  - themes
generated:
  by: "claude/opus-5.5"
  at: "2026-12-03T00:00:00Z"
sources:
  - id: design
    resource: "https://github.com/idss-mesa/rgis-mcp/blob/main/DESIGN.md"
    title: "rgis-mcp DESIGN.md (section 4, D13)"
    author: "team:idss-mesa"
  - id: research
    resource: "https://github.com/idss-mesa/rgis-mcp/blob/main/RESEARCH.md"
    title: "rgis-mcp RESEARCH.md (E5-E8, E10)"
    author: "team:idss-mesa"
status: draft
stale_after: "2027-06-03T00:00:00Z"
---

# Discovery

Two tools find datasets: `rgis_browse_themes` walks the RGIS theme tree, and
`rgis_search_datasets` searches the catalogue. About 98% of the 91,619 records are
imagery tiles; the 956 vector layers and 1,018 files are what most questions are about.

## rgis_browse_themes

The RGIS viewer organises datasets in **22 top-level themes and 366 folders**. Give a
`path` such as `Climate/PRISM` (or a `folder_id`) and a `depth` of 1 or 2 to see a node
and its children (`id`, `name`, `path`, `hasChildren`, `children`). The tree comes from
GSToRE's `folders.json` (cached 24 h); when that fails, from the bundled snapshot, and the
result says so (`treeSource`, `treeRetrieved`).

- `with_counts=true` adds `datasetCount` to the children, at a cost of one `limit=1`
  search each, at most 6 per call (`countsComplete` is false when more children exist).
- `scheme="categories"` walks the **legacy** labels instead: theme, subtheme and
  groupname. They are noisy (2024 NAIP sits under a "2018 NAIP" label, RESEARCH E10), so
  prefer folders.

Pass a node's path as `folder`, or its labels as `theme`, `subtheme` and `groupname`, to
`rgis_search_datasets`. The whole folder tree is also the resource
`rgis://reference/themes`, and the categories with counts are `rgis://reference/categories`.

## rgis_search_datasets

### Filters

| Group | Inputs |
|---|---|
| Text | `query`, `title`, `keywords`, `author` |
| Catalogue | `folder`, `theme`, `subtheme`, `groupname` |
| Type and format | `data_type` (`vector`, `imagery`, `file`), `format`, `service` |
| Place | `place` or `bbox` (with `bbox_crs`), `pad_km`, `bbox_match` (`overlaps` or `inside`) |
| Dates added | `added_after`, `added_before` (when a record was added or republished, not what period the data covers) |
| Order and paging | `sort` (`relevance`, `newest`, `oldest`, `title`), `latest_only`, `limit` 1 to 50, `cursor` |
| Output | `view` (`compact`, the default, or `standard`) |

[Search parameters](search-parameters.md) says how each filter is applied.

### Strategies

Each call picks one strategy and reports it in `strategy`:

- **`gstore`**: a plain pass-through to GSToRE's `search/datasets.json`, paged upstream,
  with `version=3` always sent (version 2 truncates its JSON, RESEARCH E5). Used with no
  area (or for imagery), no `latest_only` and no title sort. One request per page.
- **`index`**: a local index of every vector and file record (about 1,974), refreshed
  daily in the background and bundled as a snapshot (DESIGN D13). Used for an area,
  `latest_only` or a dataset name without other text or folder filters. It makes no
  request besides, sometimes, one imagery count. `index.source` says whether the answer
  came from a live crawl, the disk copy or the bundled snapshot.
- **`gstore+filter`**: text or folder filters combined with an area, `latest_only` or a
  title sort. Up to 4 pages of 100 GSToRE matches are fetched and filtered locally;
  `complete=false` (and no `total`) when more matches exist or the call budget ran out.

When GSToRE search fails, vector and file questions are answered from the index with word
matching, and a note says so.

### Areas: overlap versus GSToRE's "inside"

GSToRE's own `box=` filter matches only datasets that lie **entirely inside** the box
(RESEARCH E6), so a statewide roads layer never matches a county. rgis-mcp tests
**overlap** against the local index instead (`bbox_match="overlaps"`, the default) and,
with `sort="relevance"`, ranks results by how well each extent fits the area
(intersection over union), so county layers come before statewide ones.
`bbox_match="inside"` keeps only datasets inside the area. Imagery keeps GSToRE's inside
test, which suits small tiles; with an area and no `data_type` the result counts the
imagery tiles inside the area in a hint.

A `bbox` outside New Mexico gives a hint, not an error: some datasets, such as PRISM,
cover the conterminous US.

### Dataset names, duplicates and versions

- No GSToRE parameter matches a dataset's file or layer name (RESEARCH E7). A `query`
  that is an exact name (`NM911_Address_202611`), or a name prefix of at least 6
  characters containing `_`, is looked up in the index; other words stay full-text
  search, and names containing them are listed as a hint.
- GSToRE pages can repeat a record (RESEARCH E8); duplicates are removed and counted in a
  note.
- Many layers come in monthly or yearly versions. `latest_only=true` keeps the newest
  of records whose name and title differ only by a date. Without `data_type`,
  `latest_only` and `sort="title"` cover vector and file data only and report
  `data_type` in `unsupportedFilters`.

### Results, cursors and hints

- `view="compact"` results are about 60 to 90 tokens each: uuid, title, type, date and a
  few flags. `view="standard"` adds boxes, services, formats and categories.
- Page with `nextCursor`: pass it back as `cursor` alone. It carries the normalised
  filters and the resolved area, so later pages make no place lookup, and it is
  re-validated like fresh input (a forged cursor gets `invalid_argument`).
- `total` is GSToRE's count for `gstore`, the index count for `index`, and absent when
  `complete=false`.
- A filter the active strategy cannot apply is listed in `unsupportedFilters`, never
  silently dropped. `appliedFilters` shows what was used and `hints` suggest next moves.
- Every result carries a generic EDAC/RGIS `attribution`; the per-dataset citation comes
  from `rgis_get_dataset` ([Datasets](datasets.md)).
