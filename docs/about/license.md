---
title: "License"
description: "rgis-mcp code is MIT-licensed by the Regents of the University of New Mexico; these docs are CC-BY 4.0; RGIS data carry their originators' terms."
type: Policy
tags:
  - about
  - license
  - MIT
  - CC-BY
generated:
  by: "claude/opus-5.5"
  at: "2026-12-03T00:00:00Z"
sources:
  - id: rgis-mcp-license
    resource: "https://github.com/idss-mesa/rgis-mcp/blob/main/LICENSE"
    title: "rgis-mcp LICENSE file (MIT)"
    author: "team:idss-mesa"
  - id: mit
    resource: "https://opensource.org/license/mit"
    title: "The MIT License"
    author: "team:opensource-org"
  - id: cc-by-4
    resource: "https://creativecommons.org/licenses/by/4.0/"
    title: "Creative Commons Attribution 4.0 International (CC BY 4.0)"
    author: "team:creativecommons"
status: draft
stale_after: "2027-06-03T00:00:00Z"
---

# License

Three things meet on this site: the server software, the documentation you are reading,
and the RGIS data the server gives access to. Each has its own terms.

## Server code: MIT

The rgis-mcp source code (the `rgis_mcp` Python package, the `rgis-mcp` program, tests
and build scripts) is released under the
[MIT License](https://opensource.org/license/mit){target=_blank}[^mit]:

> Copyright (c) 2026 The Regents of the University of New Mexico

The full text is in the repository's
[`LICENSE`](https://github.com/idss-mesa/rgis-mcp/blob/main/LICENSE){target=_blank}
file[^rgis-mcp-license]. Code adapted from other projects (the ameriflux-mcp template and
others) is credited in
[`NOTICE`](https://github.com/idss-mesa/rgis-mcp/blob/main/NOTICE){target=_blank}.

## Documentation text: CC-BY 4.0

The prose, tables and examples on this site (everything under `docs/` in the repository,
including the OKF frontmatter) are licensed under
[Creative Commons Attribution 4.0 International](https://creativecommons.org/licenses/by/4.0/){target=_blank}[^cc-by-4].
You may share and adapt them for any purpose if you give appropriate credit ("rgis-mcp
documentation, IDSS-MESA / The Regents of the University of New Mexico, CC-BY 4.0") and
say whether you made changes. Code snippets in the documentation may also be used under
the MIT terms above. The pages that mirror the server's bundled guides are part of the
documentation.

## RGIS data: the originators' terms (unverified)

Data reached through rgis-mcp are not part of this project and are covered by neither
licence above. They come from many originators, and RGIS publishes no terms of use, so
rgis-mcp reports every licence as `"status": "unverified"` together with each dataset's
own use constraints. Follow those constraints and cite the data as described in
[Citing](citing.md) and the [data policy](../guides/data-policy.md).

## Affiliation and names

rgis-mcp is an independent project of [IDSS-MESA](https://github.com/idss-mesa){target=_blank}
at the University of New Mexico. It is not operated, endorsed or supported by the Earth
Data Analysis Center (EDAC) or RGIS. Their names belong to their owners and are used only
to say what the software connects to. This site uses its own original artwork.

[^mit]: The MIT License. <https://opensource.org/license/mit>
[^rgis-mcp-license]: rgis-mcp `LICENSE` file. <https://github.com/idss-mesa/rgis-mcp/blob/main/LICENSE>
[^cc-by-4]: Creative Commons Attribution 4.0 International. <https://creativecommons.org/licenses/by/4.0/>
