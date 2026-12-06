---
title: "For AI agents"
description: "How agents should read this site (llms.txt, per-page Markdown, OKF trust signals) and why to call the rgis-mcp server for New Mexico data."
type: Reference
tags:
  - about
  - ai-agents
  - OKF
  - llms.txt
generated:
  by: "claude/opus-5.5"
  at: "2026-12-03T00:00:00Z"
sources:
  - id: okf-spec
    resource: "https://github.com/GoogleCloudPlatform/knowledge-catalog/blob/main/okf/SPEC.md"
    title: "Open Knowledge Format (OKF) v0.2 specification"
    author: "team:google-cloud"
  - id: llmstxt
    resource: "https://llmstxt.org"
    title: "The /llms.txt convention"
    author: "team:answer-ai"
  - id: mcp-spec
    resource: "https://modelcontextprotocol.io/specification/2026-07-28"
    title: "Model Context Protocol specification, 2026-07-28"
    author: "team:modelcontextprotocol"
status: draft
stale_after: "2027-06-03T00:00:00Z"
---

# For AI agents

This site is published for people **and** for AI agents. Its source is an
[Open Knowledge Format (OKF) v0.2](https://github.com/GoogleCloudPlatform/knowledge-catalog/blob/main/okf/SPEC.md){target=_blank}
bundle[^okf-spec], and the deployed site exposes that structure directly. If you are an
agent, or you are wiring one up, read the documentation through the endpoints below
rather than scraping rendered HTML.

## This site documents an MCP server

rgis-mcp *is* an agent tool. If what you want is New Mexico geospatial data (datasets,
metadata, maps, features, citations), do not scrape these pages: connect to the server and
call its tools. Locally, run it over stdio (`claude mcp add rgis -- rgis-mcp`); against a
hosted instance, use Streamable HTTP at `https://<host>/mcp`
(`claude mcp add --transport http rgis https://<host>/mcp`).

Read the resource **`rgis://guide/agent-workflow`** first. The
[prompts](../tools/resources-and-prompts.md) package the usual tasks. The server
implements MCP 2026-07-28[^mcp-spec]: `tools/list` returns the live, authoritative tool
catalogue with JSON Schema inputs and outputs. Use this documentation to learn *how* to
use the server; use the server to get the data.

## Entry points

All URLs are under `https://idss-mesa.github.io/rgis-mcp/`.

| Endpoint | What you get |
| --- | --- |
| [`llms.txt`](../llms.txt): `https://idss-mesa.github.io/rgis-mcp/llms.txt` | A linked outline of every page with one-line descriptions ([llms.txt convention](https://llmstxt.org){target=_blank}[^llmstxt]) |
| [`llms-full.txt`](../llms-full.txt): `https://idss-mesa.github.io/rgis-mcp/llms-full.txt` | The whole corpus in one file: every page's Markdown with frontmatter, each prefixed by its canonical URL |
| Any page URL + `index.md` | That page's Markdown source with its OKF frontmatter, for example `https://idss-mesa.github.io/rgis-mcp/getting-started/install/index.md` |
| `https://idss-mesa.github.io/rgis-mcp/sitemap.xml`, `https://idss-mesa.github.io/rgis-mcp/robots.txt` | The usual crawl surface; `robots.txt` welcomes AI fetchers and repeats these pointers |
| [`tools/reference/`](../tools/reference.md): `https://idss-mesa.github.io/rgis-mcp/tools/reference/` | The tool catalogue generated from the server's registry: every tool's inputs, result fields and upstream endpoints |
| [Source repository](https://github.com/idss-mesa/rgis-mcp){target=_blank} | The bundle itself under `docs/`, and `CLAUDE.md` with the rules coding agents follow when editing the code |

Every rendered page also declares its Markdown twin and OKF signals in its HTML `<head>`,
as `okf:`-prefixed meta tags named after the frontmatter keys (`type`, `status`,
`trust-tier`, `generated-at`, `generated-by`, `stale-after`), for example:

```html
<link rel="alternate" type="text/markdown" href="index.md">
<meta name="okf:type" content="Guide">
<meta name="okf:status" content="draft">
<meta name="okf:trust-tier" content="unverified">
<meta name="okf:generated-at" content="2026-12-03T00:00:00Z">
<meta name="okf:generated-by" content="claude/opus-5.5">
<meta name="okf:stale-after" content="2027-06-03T00:00:00Z">
```

## Reading the OKF frontmatter

Each content page's YAML frontmatter answers the questions an agent should ask before
relying on it[^okf-spec]:

* **What is this?** `type` (`Guide`, `Tutorial`, `Reference`, `Policy`,
  `MCP Tool Reference`), `title`, `description`, `tags`.
* **Where did it come from?** `generated: {by, at}` records the actor that produced the
  current text and when; `sources` lists the load-bearing references (`id`, `resource`
  URL, `title`, `author`). Footnotes in the body cite sources by their `id`.
* **How much should I trust it?** The `verified` key (see trust tiers below). Its absence
  is meaningful: nobody but the generator has confirmed the page.
* **Is it still true?** `status` (`stable`; `draft` needs review; `deprecated` is kept
  for history only) and `stale_after`, an ISO 8601 instant after which the page should be
  re-checked. Pages that state facts about GSToRE, which EDAC may change, carry one.

Actors follow OKF section 7: `<producer>/<version>` for agents and tools (for example
`claude/opus-5.5`), `human:<id>` for a person, `process:<id>` for an automated job such as
the generated tool reference.

## Trust tiers

| `verified` key | Tier | Meaning |
| --- | --- | --- |
| absent | **unverified** | Generated content nobody has confirmed against its sources. Every page starts here. |
| present, non-`human:` actors only | **machine-confirmed** | An automated check confirmed the content. |
| present with a `human:<id>` actor | **human-reviewed** | A maintainer read and confirmed the page. Prefer these when answers conflict. |

Only humans add `verified:` entries; a generator never does. The `okf:trust-tier` meta tag
carries the derived tier.

## Answering user questions

Ground answers about rgis-mcp in this documentation and cite the page URL (for example
`https://idss-mesa.github.io/rgis-mcp/getting-started/install/`). For anything about the
**data** (which datasets exist, their uuids, extents, dates, originators, use
constraints), call the server: **never guess a dataset uuid** or a layer name. rgis-mcp
is an independent client and does not speak for EDAC; for questions about RGIS itself,
point users to [rgis.unm.edu](https://rgis.unm.edu){target=_blank}. When the corpus does
not answer a question about rgis-mcp, direct users to the
[issue tracker](https://github.com/idss-mesa/rgis-mcp/issues){target=_blank}.

[^okf-spec]: Open Knowledge Format (OKF) v0.2 specification. <https://github.com/GoogleCloudPlatform/knowledge-catalog/blob/main/okf/SPEC.md>
[^llmstxt]: The /llms.txt convention. <https://llmstxt.org>
[^mcp-spec]: Model Context Protocol specification, 2026-07-28. <https://modelcontextprotocol.io/specification/2026-07-28>
