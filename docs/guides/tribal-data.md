---
title: "Tribal data"
description: "Indigenous data sovereignty and the CARE principles, the 38 tribal areas behind rgis_resolve_place, name variants and what agents should do."
type: Policy
tags:
  - guides
  - policy
  - tribal-data
  - CARE
  - indigenous-data-sovereignty
generated:
  by: "claude/opus-5.5"
  at: "2026-12-03T00:00:00Z"
sources:
  - id: care
    resource: "https://www.gida-global.org/care"
    title: "CARE Principles for Indigenous Data Governance"
    author: "team:gida"
  - id: aiannh
    resource: "https://www.census.gov/geographies/reference-files/time-series/geo/tallies.html"
    title: "US Census Bureau: American Indian, Alaska Native and Native Hawaiian areas"
    author: "team:us-census-bureau"
  - id: research
    resource: "https://github.com/idss-mesa/rgis-mcp/blob/main/RESEARCH.md"
    title: "rgis-mcp RESEARCH.md (E25)"
    author: "team:idss-mesa"
status: draft
stale_after: "2027-06-03T00:00:00Z"
---

# Tribal data

New Mexico is home to 23 tribal nations: 19 Pueblos, the Jicarilla Apache Nation, the
Mescalero Apache Tribe, the Navajo Nation and the Fort Sill Apache Tribe. RGIS holds
layers about their lands, from the 2020 Census and from statewide tribal-lands layers
whose originators include the New Mexico Indian Affairs Department (IAD) and pueblo
governments. Data about tribal lands and peoples are subject to **Indigenous data
sovereignty**: the right of nations to govern data about their peoples, lands and
resources.

## The CARE principles

rgis-mcp asks agents to treat these data with the
[CARE Principles for Indigenous Data Governance](https://www.gida-global.org/care){target=_blank}[^care]:

- **Collective benefit.** Use the data in ways that can benefit the communities they
  describe.
- **Authority to control.** Tribal nations have authority over data about their peoples,
  lands and resources. Before publishing analysis of a nation's lands, suggest that the
  user contact that nation.
- **Responsibility.** Say where the data came from and what it cannot show.
- **Ethics.** Avoid uses that could harm the community, such as pinpointing cultural or
  sacred sites.

## The tribal areas in rgis-mcp

`rgis_resolve_place` and the resource `rgis://reference/tribal-areas` use a bundled
snapshot of the **38 areas** of the 2020 Census AIANNH layer on RGIS (RESEARCH E25)[^aiannh]:

- 24 reservations and pueblos;
- 12 off-reservation trust lands;
- 2 joint-use areas.

They are **bounding boxes of statistical boundaries**. They do not settle jurisdiction,
title or the extent of a nation's lands, and a nation's own records come first. A
reservation that also has off-reservation trust land gets an extra "all lands in New
Mexico" candidate covering both. Every tribal result carries a note saying so.

## Names

Prefer the name a nation uses for itself. The resolver accepts both that name and the
older or Census name, for example:

| Name the nation uses | Older or Census name |
|---|---|
| Ohkay Owingeh | San Juan, San Juan Pueblo |
| Kewa Pueblo | Santo Domingo |
| Diné, Diné Bikéyah | Navajo Nation |
| Walatowa | Jemez |
| Tamaya | Santa Ana |
| Haak'u | Acoma |
| A:shiwi | Zuni |
| Kha'p'o Owingeh | Santa Clara |

Results are labelled with the Census name, so mention the nation's own name when you
present them.

The full list of variants is in `rgis://reference/tribal-areas`. Prefix the kind when a
name is shared with a county: `tribal:San Juan` (Ohkay Owingeh) versus `county:San Juan`.

## The note in rgis_get_dataset

A dataset whose title, name or categories point to tribal lands gets a note from
`rgis_get_dataset` pointing to `rgis://guide/data-policy`, the guide that carries this
policy inside the server ([Data policy](data-policy.md)).

## Acknowledging originators

Some tribal layers name the New Mexico Indian Affairs Department or pueblo governments as
originators and ask for acknowledgement. Keep every originator and credit line
(`datacred`) that `rgis_get_dataset` returns in the citation. EDAC's own guidance on
presenting tribal boundary data has been requested and is pending; this page will follow
it when it arrives.

## What agents should do

- Mention data sovereignty and the CARE principles when a request centres on tribal lands
  or peoples.
- **Cite the originator** of every tribal dataset, not only RGIS.
- Use the boxes to find data, not to state where a nation's lands begin or end.
- **Do not infer or redistribute sensitive information**, such as the locations of
  cultural or sacred sites, and do not combine layers to reveal it.
- Suggest that users contact the nation concerned before publishing analysis of its
  lands.

[^care]: CARE Principles for Indigenous Data Governance. <https://www.gida-global.org/care>
[^aiannh]: US Census Bureau: American Indian, Alaska Native and Native Hawaiian areas. <https://www.census.gov/geographies/reference-files/time-series/geo/tallies.html>
