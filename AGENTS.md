# Agent guide — rgis-mcp

This repository holds **rgis-mcp**, a [Model Context Protocol](https://modelcontextprotocol.io/) server for New Mexico's RGIS geospatial clearinghouse.

- **Protocol:** MCP 2026-07-28, stateless core.
- **Upstream:** EDAC GSToRE v3, `https://gstore.edacnm.org/apps/rgis/` (moved from `gstore.unm.edu` in December 2026; the old bases stay allow-listed as fallbacks).
- **Runtime:** Python 3.11+ on the `mcp` 2.x SDK.
- **Package:** `rgis_mcp` under `src/`, with the console script `rgis-mcp`.
- **Tests:** under `tests/`.

> **Status (v0.2 in progress, private).** The seven tools of DESIGN.md §4, the guides and reference resources, four prompts, the STAC crosswalk, PLSS places (D20) and the documentation site (`docs/`) are built; the milestones are in §8. Version 0.1.0 is tagged after three green nightly live checks.

## Reading the repository

| File | What it holds |
|---|---|
| `DESIGN.md` | Architecture and decisions (D#). |
| `RESEARCH.md` | Verified upstream facts (E#). |
| `research/2026-12-02-dossier.md`, `research/evidence.json`, `research/2026-12-02-probe.json` | The raw evidence trail. Internal hosts, paths and Elasticsearch internals are redacted. |
| `research/questions.md` | Open questions for EDAC. |

For RGIS *data*, do not read these files: run the server and call its tools.

## Commands

```bash
uv sync --all-extras
uv run pytest
uv run ruff check src tests scripts && uv run ruff format --check src tests scripts
uv run mypy --strict src
uv run rgis-mcp --transport stdio      # or --transport http (127.0.0.1:8080/mcp)
python3 scripts/probe_api.py --selftest
```

## Editing rules

**Network traffic**
- Do not add network calls outside `gstore/endpoints.py` routes and the allow-list. The one exception is build time: `scripts/snapshot_static.py refresh plss` reads BLM CadNSDI (`gis.blm.gov`) through its own allow-list; the server never does (D20).
- Do not send WFS `PROPERTYNAME` unless `upstream.wfs_propertyname` is on (default off): the relocated host answers it with HTTP 520 (RESEARCH.md E30), and the client refuses it. Select fields locally.
- Do not add POST, PUT, PATCH or DELETE upstream.
- Do not fetch download bodies.

**Upstream text**
- Run every string derived from an upstream body through `rgis_mcp.sanitize.sanitize` before it reaches a message, log or fixture.
- Never commit internal IPs, `/geodata/` paths or Elasticsearch exception text.

**New tools**
- Register with `@register_tool` in `tools/<family>.py`.
- Name it `^rgis_[a-z][a-z0-9_]*$`.
- Keep the description to 600 characters or fewer, ending with "Next: …".
- Give it pydantic input and output models (`RgisInput` and `ToolResultBase`).
- Add tests that use `httpx.MockTransport`, or the M2 recorded fixtures.

**Releases and docs**
- Update `CHANGELOG.md` (Keep a Changelog) with every user-visible change.
- Treat `research/` as a dated record: add new dossiers, don't rewrite old ones.
