---
title: "HTTP"
description: "Run rgis-mcp as a stateless Streamable HTTP server: binding, host and origin checks, health endpoints, the disk cache and a reverse proxy."
type: Guide
tags:
  - getting-started
  - http
  - deployment
  - streamable-http
generated:
  by: "claude/opus-5.5"
  at: "2026-12-05T00:00:00Z"
sources:
  - id: mcp-transports
    resource: "https://modelcontextprotocol.io/specification/2026-07-28/basic/transports"
    title: "MCP 2026-07-28: Transports"
    author: "team:modelcontextprotocol"
status: draft
stale_after: "2027-06-03T00:00:00Z"
---

# HTTP

rgis-mcp can serve the stateless Streamable HTTP transport of MCP 2026-07-28[^mcp-transports]
for hosted or shared deployments:

```bash
rgis-mcp --transport http                      # 127.0.0.1:8080, endpoint /mcp
rgis-mcp --transport http --bind-address 0.0.0.0 --bind-port 8080
```

| Path | Method | What it does |
|---|---|---|
| `/mcp` | POST | MCP requests. Stateless: no sessions and no server-to-client stream. |
| `/healthz` | GET | Liveness: always 200 with the version and protocol while the process serves. It checks nothing upstream. |
| `/readyz` | GET | Readiness: 503 `warming` while startup work runs, then 200 `ready` (with `degraded: true` when startup could not complete everything). |

## Settings

All of these are `server.*` settings (see [Configuration](configuration.md)); each can be
given as `RGIS_MCP_SERVER__<FIELD>`.

| Setting | Default | Notes |
|---|---|---|
| `server.bind_address` | `127.0.0.1` | `--bind-address`. Bind `0.0.0.0` only behind a proxy or in a container. |
| `server.bind_port` | `8080` | `--bind-port`. |
| `server.public_base_url` | unset | The public URL of the deployment; its host and origin are added to the allow-lists below. |
| `server.allowed_hosts` | empty | `Host` header allow-list (DNS-rebinding protection), for example `localhost:8080,127.0.0.1:8080`. |
| `server.allowed_origins` | empty | `Origin` header allow-list. |
| `server.dns_rebinding_protection` | unset | Unset: on for loopback binds or when an allow-list or `public_base_url` is set; a non-loopback bind with nothing allowed fails closed (every `Host` gets 421). `true` forces it on, `false` turns it off. |
| `server.json_response` | `false` | Answer POST `/mcp` with `application/json` instead of a single SSE frame. |
| `server.max_request_body_size` | 1 MiB | Larger request bodies are refused. |

### Host and origin checks

A request whose `Host` or `Origin` header is not allowed gets HTTP 421 or 403. When you
bind a non-loopback address (`0.0.0.0`, as in a container behind `docker run -p`), set
`server.allowed_hosts` (and `server.allowed_origins` for browser clients) or
`server.public_base_url`, so that the server does not answer requests addressed to other
host names. If you set none of them, a non-loopback bind fails closed: every request gets
421 and the server logs `http.host_guard_fail_closed`, until you name your host (or set
`server.dns_rebinding_protection=false`, which is unsafe outside a private network). The
Docker image sets
`RGIS_MCP_SERVER__ALLOWED_HOSTS=localhost:8080,127.0.0.1:8080` and
`RGIS_MCP_SERVER__DNS_REBINDING_PROTECTION=true` by default, so it fails closed until you
name your host, and an empty `ALLOWED_HOSTS` refuses every host instead of accepting any
(see [Install](install.md#docker)).

### Reverse proxy

Terminate TLS at a reverse proxy (nginx, Caddy, a cloud load balancer) and forward `/mcp`,
`/healthz` and `/readyz` to the server. Pass the original `Host` header through, and set
`server.public_base_url` to the public `https://` URL so that host is allowed. Responses
are single JSON or SSE frames, so no long-lived streaming configuration is needed.

## Caching and background work under HTTP

- **Disk cache:** on by default under stdio (`~/.cache/rgis-mcp`, or
  `$XDG_CACHE_HOME/rgis-mcp`); over HTTP only when `cache.disk_dir` is set (the Docker
  image sets `/var/cache/rgis-mcp`); capped by `cache.disk_max_mb`. Without it the
  response cache is in memory only.
- **Local index refresh:** the background refresh of the non-imagery index (about 21
  requests a day, one at a time; see [Politeness](../guides/politeness.md)) also runs
  under HTTP. `catalog.index_refresh=false` turns it off; the bundled snapshot is then
  used as is.
- **Raster:** the planned `rgis_get_raster_subset` (v0.3) writes files, so it will be
  offered over stdio only.

## One deployment, one rate limit

Every client of a shared deployment draws from the same 1 request per second bucket
towards EDAC (burst 3, 2 in flight), and each tool call is still capped at 8 upstream
requests. A busy shared server therefore answers more slowly rather than loading GSToRE
harder. Logs go to stderr and carry a request id.

[^mcp-transports]: MCP 2026-07-28: Transports. <https://modelcontextprotocol.io/specification/2026-07-28/basic/transports>
