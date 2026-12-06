---
title: "Citing"
description: "How to cite EDAC/RGIS and each dataset's originator with rgis_get_dataset's citation, the unverified licence, and citing rgis-mcp itself."
type: Guide
tags:
  - about
  - citation
  - licence
generated:
  by: "claude/opus-5.5"
  at: "2026-12-03T00:00:00Z"
sources:
  - id: citation-cff
    resource: "https://github.com/idss-mesa/rgis-mcp/blob/main/CITATION.cff"
    title: "rgis-mcp CITATION.cff"
    author: "team:idss-mesa"
  - id: research
    resource: "https://github.com/idss-mesa/rgis-mcp/blob/main/RESEARCH.md"
    title: "rgis-mcp RESEARCH.md (E23)"
    author: "team:idss-mesa"
status: draft
stale_after: "2027-06-03T00:00:00Z"
---

# Citing

## Citing RGIS data

RGIS redistributes data made by many originators, so a citation names **both**:

1. **the dataset's originator** (the agency or people who made it), and
2. **EDAC/RGIS**, which distributes it.

`rgis_get_dataset` builds this for you in `citation`, from the dataset's metadata: the
originators, year and title, "Distributed by the New Mexico Resource Geographic
Information System (RGIS), Earth Data Analysis Center, University of New Mexico", the
dataset URL and the access date. Keep `"metadata"` in `include` (the default), because
the originators come from the metadata. Search results carry only a generic EDAC/RGIS
`attribution`, which is not a dataset citation.

Also keep any credit line the originator asks for: `licence.credit` (FGDC `datacred`). For
tribal datasets, acknowledge the originating nation or agency as described in
[Tribal data](../guides/tribal-data.md).

## The licence is unverified

RGIS publishes no terms of use (RESEARCH E23), so every licence block says
`"status": "unverified"`. A citation is not permission: follow each dataset's
`useConstraints` and `disclaimer`, and when a user needs to redistribute or publish data,
point them to the originator or EDAC. See the [data policy](../guides/data-policy.md).

## Citing rgis-mcp

Cite the data, not the server, for results. If you want to cite the software itself (for
example in a methods section), use the repository's
[`CITATION.cff`](https://github.com/idss-mesa/rgis-mcp/blob/main/CITATION.cff){target=_blank}[^citation-cff],
which GitHub renders as "Cite this repository":

> Swetnam, T. L., and IDSS / MESA contributors, University of New Mexico. rgis-mcp: a
> Model Context Protocol server for New Mexico RGIS. https://github.com/idss-mesa/rgis-mcp

[^citation-cff]: rgis-mcp CITATION.cff. <https://github.com/idss-mesa/rgis-mcp/blob/main/CITATION.cff>
