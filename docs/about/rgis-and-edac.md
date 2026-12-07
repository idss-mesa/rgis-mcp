---
title: "RGIS and EDAC"
description: "What RGIS, EDAC and GSToRE v3 are, what the corpus holds, what GSToRE does not offer, and how rgis-mcp relates to them."
type: Reference
tags:
  - about
  - rgis
  - edac
  - gstore
generated:
  by: "claude/opus-5.5"
  at: "2026-12-03T00:00:00Z"
sources:
  - id: rgis
    resource: "https://rgis.unm.edu"
    title: "New Mexico Resource Geographic Information System (RGIS)"
    author: "team:edac-unm"
  - id: edac
    resource: "https://edac.unm.edu"
    title: "Earth Data Analysis Center, University of New Mexico"
    author: "team:edac-unm"
  - id: research
    resource: "https://github.com/idss-mesa/rgis-mcp/blob/main/RESEARCH.md"
    title: "rgis-mcp RESEARCH.md (E1, E2, E22)"
    author: "team:idss-mesa"
status: draft
stale_after: "2027-06-03T00:00:00Z"
---

# RGIS and EDAC

## What they are

- **RGIS**, the New Mexico Resource Geographic Information System
  ([rgis.unm.edu](https://rgis.unm.edu){target=_blank}[^rgis]), is the state's
  geospatial data clearinghouse. It gathers data from federal, state, tribal and local
  agencies and serves it through a map viewer and a data API.
- **EDAC**, the [Earth Data Analysis Center](https://edac.unm.edu){target=_blank}[^edac]
  at the University of New Mexico, runs RGIS.
- **GSToRE v3** is EDAC's data API behind RGIS: a public, keyless, read-only REST
  service at `https://gstore.edacnm.org/apps/rgis/`, also reverse-proxied at
  `https://rgis.unm.edu/gstoredev/` (the same backend, not a separate mirror). EDAC moved
  it there, without an announcement, in early December 2026: the RGIS6 viewer switched to
  the new proxy on 2026-12-03, and the old addresses `https://gstore.unm.edu/apps/rgis/`
  and `https://rgis.unm.edu/gstore/` answer 503 since 2026-12-04. rgis-mcp uses the new
  host by default and keeps the old ones as configurable fallbacks. Each dataset
  also has its own OGC services: WMS and WFS (MapServer 6.0.3) and WCS for rasters, plus
  FGDC and ISO 19115 metadata.

## The corpus

On 2026-12-02 GSToRE's RGIS app held **91,619** records:

| Type | Records | Examples |
|---|---|---|
| Imagery (`geoimage`) | 89,645 | NAIP and DOQQ tiles, quarter-quads |
| Vector layers | 956 | counties, roads, NM911 address points, tribal lands, PLSS townships |
| Other files | 1,018 | tables, documents, archives |

The viewer organises them in 22 themes and 366 folders. Counts change as EDAC adds and
republishes data.

## What GSToRE does not offer

There is **no STAC, OGC API (Features or Records), CSW or CKAN catalogue** of the RGIS
corpus (RESEARCH E22). The ISO metadata harvest source once listed on data.gov is gone.
rgis-mcp fills part of that gap for agents, and its [STAC crosswalk](../guides/stac-crosswalk.md)
is the contract for the sibling project **rgis-stac**, which plans a full STAC catalogue
of the corpus once EDAC agrees.

## How rgis-mcp relates to them

rgis-mcp is an **independent client** developed by IDSS-MESA at the University of New
Mexico. It is **not operated, endorsed or supported by EDAC**, and nothing on this site
speaks for EDAC or RGIS. It reads only what GSToRE publishes for everyone, with the
[politeness rules](../guides/politeness.md) built in, and the project keeps EDAC informed
of how it uses the API. One bundled file is not RGIS data: the PLSS township boxes come
from the U.S. Bureau of Land Management's National PLSS CadNSDI service (public domain),
retrieved once on 2026-12-06, because the relocated GSToRE host's WFS fails on the
field-selected requests the RGIS copy would need (RESEARCH E30).

## Where questions go

- Questions about **a dataset's content, accuracy or use**: its originator, named in
  `rgis_get_dataset`'s metadata and citation.
- Questions about **RGIS or GSToRE**: EDAC, through [rgis.unm.edu](https://rgis.unm.edu){target=_blank}.
- Questions or problems with **rgis-mcp**: the
  [issue tracker](https://github.com/idss-mesa/rgis-mcp/issues){target=_blank}.

[^rgis]: New Mexico Resource Geographic Information System. <https://rgis.unm.edu>
[^edac]: Earth Data Analysis Center, University of New Mexico. <https://edac.unm.edu>
