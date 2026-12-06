---
title: "Install"
description: "Install rgis-mcp with uv from git, the install script or Docker (PyPI after the first release), verify it offline, upgrade and uninstall."
type: Tutorial
tags:
  - getting-started
  - install
  - uv
generated:
  by: "claude/opus-5.5"
  at: "2026-12-05T00:00:00Z"
sources:
  - id: uv
    resource: "https://docs.astral.sh/uv/"
    title: "uv documentation"
    author: "team:astral"
  - id: repo
    resource: "https://github.com/idss-mesa/rgis-mcp"
    title: "rgis-mcp source repository"
    author: "team:idss-mesa"
status: draft
stale_after: "2027-06-03T00:00:00Z"
---

# Install

rgis-mcp is a Python package with one command-line program, `rgis-mcp`. Local clients
start it over stdio; it can also run as an HTTP server (see [HTTP](http.md)).

## Requirements

- **Python 3.11 or newer.**
- **[uv](https://docs.astral.sh/uv/){target=_blank}**[^uv], which installs Python for
  you if needed.
- **No GDAL, PROJ or GEOS.** rgis-mcp converts GML to GeoJSON and projected boxes to
  WGS84 in pure Python, so there is no native geospatial stack to install.
- No account, key or secret: RGIS's GSToRE API is public and keyless.

## From git (works today)

```bash
uv tool install git+https://github.com/idss-mesa/rgis-mcp
rgis-mcp --version
```

While the repository is private this needs read access to
[idss-mesa/rgis-mcp](https://github.com/idss-mesa/rgis-mcp){target=_blank}[^repo] (an SSH
key or a GitHub credential helper). `uv tool install` puts `rgis-mcp` on your `PATH`
(usually `~/.local/bin`).

For development, work from a clone instead:

```bash
git clone https://github.com/idss-mesa/rgis-mcp.git
cd rgis-mcp
uv sync --all-extras
uv run rgis-mcp --check
```

and register `uv --directory /path/to/rgis-mcp run rgis-mcp` as the command in your client.

## From PyPI (after the first PyPI release)

```bash
uvx rgis-mcp --version
claude mcp add rgis -- uvx rgis-mcp
```

Nothing is published to PyPI while the repository is private; this works after the first
public release. `uvx` runs rgis-mcp in a temporary environment and puts nothing on your
`PATH`, so register `uvx rgis-mcp` as the command, as above. For a persistent install use
`uv tool install rgis-mcp` and then `claude mcp add rgis -- rgis-mcp`.

## Install script

From a clone, `scripts/install.sh` installs rgis-mcp into the clone's `.venv` (with
`uv sync --no-dev` when it is missing), checks that `rgis-mcp --version` runs, and
registers it with the agent clients it finds: Claude Code, Claude Desktop, Codex CLI,
Gemini CLI, Goose and OpenCode.

```bash
scripts/install.sh --dry-run                    # preview every change, write nothing
scripts/install.sh                              # register with every detected agent
scripts/install.sh --agents claude,goose        # only these agents
scripts/install.sh --env RGIS_MCP_CACHE__DISK_MAX_MB=128   # extra setting (repeatable)
scripts/install.sh --uninstall                  # remove the registration everywhere
```

`--env` accepts only `RGIS_MCP_<SECTION>__<FIELD>` settings; no key or secret is needed or
stored. `scripts/install.sh --help` lists every option (`--scope`, `--name`, `--command`,
`--prefer-files`, `--no-sync`, `--no-verify`). To register by hand instead, see
[Clients](clients.md).

## Docker

The image runs the stateless HTTP transport on port 8080 as an unprivileged user. It is
built locally; it is not pushed to any registry.

```bash
docker compose up -d                       # MCP at http://127.0.0.1:8080/mcp
curl -s http://127.0.0.1:8080/healthz      # liveness; /readyz for readiness
```

- **Host guard.** `/mcp` accepts only the `Host` headers `localhost:8080` and
  `127.0.0.1:8080` until you set `RGIS_MCP_SERVER__ALLOWED_HOSTS` or
  `RGIS_MCP_SERVER__PUBLIC_BASE_URL` (see [HTTP](http.md)). If you publish another port,
  for example `docker run -p 9090:8080`, add `localhost:9090,127.0.0.1:9090` to
  `ALLOWED_HOSTS`. The image also sets `RGIS_MCP_SERVER__DNS_REBINDING_PROTECTION=true`, so
  an empty `ALLOWED_HOSTS` refuses every host (HTTP 421) rather than accepting any.
  `/healthz` and `/readyz` are not host-guarded.
- **Cache volume.** The disk cache, including the copy of the local dataset index, lives
  on a volume at `/var/cache/rgis-mcp`, capped by `cache.disk_max_mb`
  (`RGIS_MCP_CACHE__DISK_MAX_MB`, 256 MB by default). Use one container per volume.
- **One replica.** Every instance has its own 1 request/s budget to GSToRE, so do not
  scale out. `docker-compose.yml` binds `127.0.0.1` only and runs the container read-only;
  for anything beyond localhost, put a TLS proxy in front and set `PUBLIC_BASE_URL`.

## Verify

```bash
rgis-mcp --version
rgis-mcp --check          # offline: loads the config, calls rgis_ping in-process, prints JSON
rgis-mcp --print-config   # the effective configuration (secrets redacted)
```

`--check` makes no network request. It prints a JSON report with `"ok": true`, the
version, the protocol (`2026-07-28`), the transport, the tool names and the GSToRE base
URL, and exits 0 (or 1 when something is wrong, 2 for a configuration error). To confirm
that RGIS itself answers, ask your agent to call `rgis_ping(check_api=true)`, which makes
one small search request.

## Upgrade and uninstall

```bash
uv tool upgrade rgis-mcp        # or: uv tool install --reinstall git+https://github.com/idss-mesa/rgis-mcp
rgis-mcp --clear-cache          # removes cached responses; keeps the local index copy
uv tool uninstall rgis-mcp
```

`--clear-cache` deletes the cache's own response files but keeps the copy of the D13
dataset index, and it makes no network request. To remove everything, delete the cache
directory itself after uninstalling: `~/.cache/rgis-mcp` by default under stdio, or
`$XDG_CACHE_HOME/rgis-mcp` on a new install where `XDG_CACHE_HOME` is set (and
`~/.cache/rgis-mcp` did not exist), or the `cache.disk_dir` you configured (see
[Configuration](configuration.md)). Remove the registration from each client too, for
example `claude mcp remove rgis` (or `scripts/install.sh --uninstall`).

[^uv]: uv documentation. <https://docs.astral.sh/uv/>
[^repo]: rgis-mcp source repository. <https://github.com/idss-mesa/rgis-mcp>
