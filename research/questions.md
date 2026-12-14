# Questions for EDAC (RGIS / GSToRE)

**Draft:** 2026-12-02. Not sent as a list: on 2026-12-06 the owner confirmed that EDAC knows about rgis-mcp, so no email is planned; questions are raised with EDAC directly as needed.

**Q1 decision (owner, 2026-12-14):** the repository went public before Q1 is answered. The licence stays "unverified" and the sdist ships no tests or fixtures until it is settled (DESIGN.md §8).

**Contacts found during research:**
- `clearinghouse@edac.unm.edu` (RGIS)
- `gstore@edac.unm.edu` (GSToRE)

**How to read this list:**
- "Blocks" says which milestone (DESIGN.md §8) waits on the answer.
- Until an answer arrives, rgis-mcp uses the cautious default shown.

| # | Question | Blocks | Default until answered |
|---|---|---|---|
| Q1 | **Data licence and redistribution.** What are the RGIS terms of use? rgis.unm.edu has none, and the GSToRE Terms of Service page (`gstore.unm.edu/docs/tos.html`) says "Coming soon" (E23). May an MCP server show metadata, map renders and small feature previews to users? May rgis-stac republish metadata and assets as STAC? Is there preferred citation text for EDAC/RGIS? | M4 citation block; v0.2 public release | Label the licence "unverified". Cite EDAC/RGIS and each originator, and surface FGDC `useconst` and `distliab`. |
| Q2 | **Rate limits and etiquette.** Is 1 request/s with a burst of 3 and at most 2 concurrent requests acceptable for a public MCP server? Should we send a particular User-Agent or contact header? Are there maintenance windows? | M2 | Use 1 rps, burst 3, 2 concurrent, User-Agent `rgis-mcp/<v> (+repo URL)`. |
| Q3 | **Harvesting.** May rgis-mcp keep a daily index of the roughly 1,974 non-imagery records (about 20 requests a day; DESIGN.md D13)? May rgis-stac harvest the full corpus (about 920 pages at `limit=100`, incremental by `start_time`), or is a bulk metadata export available? | M3 (D13); rgis-stac | Ship the D13 index with a bundled snapshot. Run no full harvest. |
| Q4 | **Scope.** Is `apps/rgisarchive` (107k legacy records) meant to stay public? Should it be searchable through RGIS tools? What about `apps/epscor` and `apps/elseweb`? | v0.3 | `rgis` only. |
| Q5 | **API stability.** Are the undocumented parameters `folders=`, `title=`, `keywords=` and `author=` and the route `folders.json` stable? They are not in the public `edac/GSToRE` source or the search docs. Will the documented `sort/dir` and `start_time/end_time` keep their current behaviour, and does `start_time` filter on the date added? Is there a newer repo or a roadmap (GSToRE v4, a STAC or OGC API, a MapServer or Elasticsearch upgrade)? Does the "RGIS Survey October 2025" signal a re-platform? | none (drift tests catch changes) | Keep all routes in `gstore/endpoints.py` and run nightly drift checks. |
| Q6 | **Search semantics.** `box=` returns only datasets entirely *inside* the box (E6), while the public source uses "intersects". Is that intended? Could an `intersects` option be exposed? Could `name` (file or layer name) become searchable (E7)? | none (D13 works around both) | Use the D13 local index. |
| Q7 | **Broken items.** Several things fail (E17, E18, E19): `search/tileindexes.json` (520), `search/collections.json` (always 0), WCS 520s on the LiDAR rasters (missing backing files), and `dataset.geojson` streaming failures on legacy datasets. How should users get the statewide LiDAR: by request, or through USGS 3DEP? | v0.3 WCS | Never call these routes, and point users to the lidar footprints and EDAC. |
| Q8 | **ArcGIS Online.** EDAC's AGOL org hosts 73 public Feature Services, including NM911 road centerlines, lidar project areas and a PLSS Finder (E21). Are they official RGIS distributions, and would EDAC welcome an adapter? They support attribute queries, which GSToRE's WFS cannot. | later adapter | Out of scope (D15). |
| Q9 | **Courtesy security note.** GSToRE 520 error pages echo an internal network address and port, Elasticsearch exception names and query DSL, and server file paths (E20). rgis-mcp strips all of these. We are telling you before rgis-mcp's repository becomes public. | none (owner, 2026-12-06: EDAC knows about the project; no go-public wait) | Sanitize everything (D11). |
| Q10 | **Tribal data.** Some layers list NM Indian Affairs Department and pueblo originators and ask for acknowledgement. Is there guidance on presenting tribal boundary data, such as CARE principles or required acknowledgement text? | M4 data-policy guide | Use originator acknowledgement plus a CARE note. |
