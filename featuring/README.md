# Featuring drafts (DESIGN.md section 7)

**These are drafts. Do not submit them yet.** They are prepared in this repository so the
owner can review them, and they are submitted only at go-public (`RELEASING.md`): when the
repository is public and the docs site is live at <https://idss-mesa.github.io/rgis-mcp/>. Nothing here is opened as a
pull request automatically; the owner opens each PR by hand.

Before submitting, re-read every draft against the target repository as it is then: its
templates, frontmatter conventions and generators may have changed. Never add `verified:`
to a page; only a human reviewer does that in the target repository.

## A. idss-mesa.github.io (the neon-mcp precedent)

Target repository: `idss-mesa/idss-mesa.github.io`.

1. `okf/concepts/rgis-mcp.md`: draft in
   [`idss-mesa.github.io/okf-concepts-rgis-mcp.md`](idss-mesa.github.io/okf-concepts-rgis-mcp.md).
   It is written as a "Software Repository" concept. The neon-mcp concept page it should
   be modelled on (`okf/concepts/neon-mcp.md`) was not available offline when this draft
   was written: align the frontmatter keys, headings and tone with that page before
   submitting.
2. A bullet in `okf/index.md`, next to the neon-mcp one:

   ```markdown
   * [rgis-mcp](concepts/rgis-mcp.md) - MCP server for New Mexico RGIS (EDAC GSToRE v3): find, describe, cite, map and preview the state's public geospatial datasets.
   ```

3. An entry in `SUBSITES` in `scripts/gen_agent_surface.py`, following the existing
   entries' shape, for `https://idss-mesa.github.io/rgis-mcp/` (its `llms.txt`,
   `llms-full.txt` and `sitemap.xml`).
4. In `robots.txt`: `Sitemap: https://idss-mesa.github.io/rgis-mcp/sitemap.xml`
5. A dated `okf/log.md` entry, for example:

   ```markdown
   ## YYYY-MM-DD
   * **Creation**: [rgis-mcp](concepts/rgis-mcp.md) — MCP server for New Mexico RGIS; documentation at https://idss-mesa.github.io/rgis-mcp/.
   ```

6. Run `python3 scripts/gen_agent_surface.py` there. Never hand-edit the generated files.

## B. MESA docs (idss-mesa/docs)

1. `docs/servers/rgis-mcp.md`: draft in
   [`mesa-docs/servers-rgis-mcp.md`](mesa-docs/servers-rgis-mcp.md) (type "MCP Server",
   in the style of the other server pages), plus a bullet in `docs/servers/index.md`:

   ```markdown
   * [rgis-mcp](rgis-mcp.md) - New Mexico RGIS geospatial data (EDAC GSToRE v3): places, dataset search, metadata and citations, WMS maps and WFS previews; keyless.
   ```

   Note: that site lists installer-bundled servers. If rgis-mcp is not added to the
   installer (B.2), the page should say so plainly, or the owner may decide not to add it.
2. Owner decision: whether to add an `install.sh` flag (for example `--with-rgis`) and to
   pre-install rgis-mcp in the MESA images (CLI, JupyterLab, RStudio Geospatial). rgis-mcp
   needs no credentials and no GDAL, so pre-installing it is cheap; its daily index
   refresh makes about 21 requests to EDAC per running instance, which argues for keeping
   it opt-in in shared images or setting `RGIS_MCP_CATALOG__INDEX_REFRESH=false` there.
3. Regenerate that site's `llms.txt` and `llms-full.txt` with its own generator.

## C. MCP registry (optional)

After the first PyPI release, publish `server.json` as `io.github.idss-mesa/rgis-mcp`
with `mcp-publisher`, by hand, as described in the release documentation.
