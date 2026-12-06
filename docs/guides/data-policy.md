---
title: "Data policy"
description: "Why RGIS licences are unverified, how to cite EDAC/RGIS and each originator, and the FGDC use constraints (with a mirror of rgis://guide/data-policy)."
type: Policy
tags:
  - guides
  - policy
  - licence
  - citation
  - generated
generated:
  by: "process:gen_resource_docs"
  at: "2026-12-03T00:00:00Z"
sources:
  - id: resource
    resource: "https://github.com/idss-mesa/rgis-mcp/blob/main/src/rgis_mcp/resources_static/data-policy.md"
    title: "rgis://guide/data-policy (bundled resource)"
    author: "team:idss-mesa"
  - id: research
    resource: "https://github.com/idss-mesa/rgis-mcp/blob/main/RESEARCH.md"
    title: "rgis-mcp RESEARCH.md (E23 licence, E25 tribal data)"
    author: "team:idss-mesa"
  - id: fgdc
    resource: "https://www.fgdc.gov/metadata/csdgm-standard"
    title: "FGDC Content Standard for Digital Geospatial Metadata"
    author: "team:fgdc"
status: draft
stale_after: "2027-06-03T00:00:00Z"
---

# Data policy

**Why the licence is "unverified".** RGIS publishes no terms of use: rgis.unm.edu has
none, and the GSToRE Terms of Service page said only "Coming soon" when checked in
December 2026 (RESEARCH E23). RGIS also redistributes data from many originators
(federal, state, tribal and local agencies), each with its own constraints. So rgis-mcp
never guesses a licence: every licence block it returns says `"status": "unverified"`,
and it will keep saying so until EDAC confirms the terms. That question is open with EDAC.

**What to cite.** Cite **EDAC/RGIS** as the distributor and **each dataset's originator**
as the author. `rgis_get_dataset` builds a `citation` that does both; see
[Citing](../about/citing.md).

**Where the constraints come from.** The per-dataset FGDC metadata carries the use
constraints (`useconst`), access constraints (`accconst`), a credit line (`datacred`) and
the distribution liability disclaimer (`distliab`). `rgis_get_dataset` returns them in its
`licence` block when `include` has `"metadata"` (the default). They are the authority for
how a dataset may be used; tribal data carries extra considerations, covered in
[Tribal data](tribal-data.md).

The server serves the guide below as the resource `rgis://guide/data-policy`. The text
below the line is copied from the bundled file by `scripts/gen_resource_docs.py`.

---

<!-- BEGIN GENERATED GUIDE data-policy.md (scripts/gen_resource_docs.py; do not edit) -->

## RGIS data policy: licence, citation and tribal data

> rgis-mcp is an independent client. It is not run or endorsed by EDAC, and nothing here is
> legal advice. Each dataset's own metadata is the authority on how it may be used.

### Licence status: unverified

RGIS publishes no terms of use. As of 2026-12, the GSToRE Terms of Service page says only
"Coming soon". The CC BY 3.0 link on edac.unm.edu covers that site's icons, not the data.
Constraints differ by originator: some records say "Use Constraints: None", others ask for
acknowledgement or carry a "reference purposes only" disclaimer.

So rgis-mcp labels every licence `"status": "unverified"` and does not guess one. When a user
needs to redistribute or publish data:

1. Call `rgis_get_dataset(uuid=...)` and read `licence`. It carries the FGDC
   `useConstraints`, `accessConstraints`, `credit`, the originators and the distribution
   liability `disclaimer`.
2. Follow the originator's constraints, not RGIS's. RGIS redistributes other agencies' data.
3. When in doubt, tell the user to contact EDAC (<https://edac.unm.edu>) or the originator.

### Citing

`rgis_get_dataset` returns a `citation` built from the metadata: the originators, year and
title, "Distributed by the New Mexico Resource Geographic Information System (RGIS), Earth
Data Analysis Center, University of New Mexico", the dataset URL and the access date. Search results carry only a
generic EDAC/RGIS attribution. Cite the dataset, not this server. Keep any credit line
(`datacred`) the originator asks for.

### Tribal lands and Indigenous data

RGIS holds layers about the 23 tribal nations in New Mexico: reservations, pueblos,
off-reservation trust lands and joint-use areas from the 2020 Census, plus statewide tribal
lands layers whose originators include the NM Indian Affairs Department and the 19 Pueblos
District. Boundaries in these layers are statistical or administrative. They do not settle
jurisdiction, title or the extent of a nation's lands, and a nation's own records come first.

Treat these data with the CARE Principles for Indigenous Data Governance
(<https://www.gida-global.org/care>):

- **Collective benefit.** Use them in ways that can benefit the communities they describe.
- **Authority to control.** Tribal nations have authority over data about their peoples,
  lands and resources. Before publishing analysis of a nation's lands, suggest that the user
  contact that nation.
- **Responsibility.** Say where the data came from and what it cannot show.
- **Ethics.** Avoid uses that could harm the community, such as pinpointing cultural or
  sacred sites.

Agents should mention this when a request centres on tribal lands, and should prefer the name
a nation uses for itself (for example Ohkay Owingeh, not San Juan Pueblo).
`rgis://reference/tribal-areas` lists the name variants rgis-mcp accepts.

### Personal and sensitive data

Some layers describe people or property: NM911 address points, parcels and structures. Use
them for mapping and analysis. Do not use them to profile or locate individuals, and do not
copy them into public outputs beyond what the task needs.

### Downloads and politeness

rgis-mcp never downloads data. `rgis_get_dataset` returns download links, and with
`include=['metadata','sizes']` up to 4 HEAD requests read their sizes. (`include` replaces the
default `['metadata']`; leaving `'metadata'` out drops the use constraints this guide asks you
to read.) Files are zipped and reach 23.7 GB for one NAIP tile. Tell the user the size before suggesting a download.

EDAC runs GSToRE on shared university infrastructure. This server sends at most 1 request per
second and 8 per tool call. Scripts written for users should do the same: download one file
at a time and do not crawl the catalogue.

<!-- END GENERATED GUIDE -->
