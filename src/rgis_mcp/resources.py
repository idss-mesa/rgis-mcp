"""MCP resources (DESIGN.md section 4).

M1 ships two:

* ``rgis://guide/agent-workflow`` (static Markdown, ``resources_static/``): how an agent
  moves from a question to a dataset. A skeleton until the data tools land.
* ``rgis://reference/endpoint-status`` (derived JSON): the GSToRE routes and behaviours
  known to be broken (RESEARCH.md section 2) plus this process's live circuit-breaker,
  cache and rate-limit state.

The other guides, references and the ``rgis://dataset/{uuid}`` templates arrive in M3-M5.
"""

from __future__ import annotations

import difflib
import json
from dataclasses import dataclass
from functools import cache
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal

from mcp import types as t

from rgis_mcp.errors import ToolError
from rgis_mcp.gstore.endpoints import FORBIDDEN_SUFFIXES

if TYPE_CHECKING:
    from rgis_mcp.context import ToolContext

STATIC_DIR = Path(__file__).parent / "resources_static"
STATIC_TTL_MS = 86_400_000
STATUS_TTL_MS = 60_000


@dataclass(frozen=True)
class ResourceContent:
    text: str
    mime_type: str
    ttl_ms: int
    cache_scope: Literal["public", "private"] = "public"


@dataclass(frozen=True)
class _Static:
    uri: str
    file: str
    mime_type: str
    title: str
    description: str


@dataclass(frozen=True)
class _Derived:
    uri: str
    mime_type: str
    title: str
    description: str


STATIC: tuple[_Static, ...] = (
    _Static(
        "rgis://guide/agent-workflow",
        "agent-workflow.md",
        "text/markdown",
        "Agent workflow",
        "How to go from a question to an RGIS dataset: check the server, resolve the place, "
        "search, inspect, preview; GSToRE quirks, politeness limits and error codes.",
    ),
)

DERIVED: tuple[_Derived, ...] = (
    _Derived(
        "rgis://reference/endpoint-status",
        "application/json",
        "Endpoint status",
        "GSToRE routes and behaviours known to be broken, plus live circuit-breaker, cache and "
        "rate-limit state of this server. Read it after an upstream_unavailable error.",
    ),
)

#: GSToRE behaviour rgis-mcp avoids or works around (RESEARCH.md E6, E7, E11, E15-E19).
KNOWN_ISSUES: tuple[dict[str, str], ...] = (
    *(
        {
            "route": suffix,
            "status": "never called",
            "detail": "Broken upstream (HTTP 520, always empty, or a stub); refused by the "
            "allow-list.",
            "ref": "E19",
        }
        for suffix in FORBIDDEN_SUFFIXES
    ),
    {
        "route": "search/datasets.json",
        "status": "worked around",
        "detail": "box= matches only datasets lying entirely inside the box; area search uses "
        "the local non-imagery index for vector and file data.",
        "ref": "E6",
    },
    {
        "route": "search/datasets.json",
        "status": "worked around",
        "detail": "No parameter matches a dataset's file or layer name; the local index does.",
        "ref": "E7",
    },
    {
        "route": "search/datasets.json",
        "status": "avoided",
        "detail": "epsg= with a projected CRS returns HTTP 520; only EPSG:4326 boxes are sent. "
        "version=3 is always sent because version 2 returns truncated JSON.",
        "ref": "E5, E19",
    },
    {
        "route": "search/nm_{counties,quads,gnis}.json",
        "status": "worked around",
        "detail": "Accented names find nothing; queries are sent without accents. Other "
        "gazetteer names return HTTP 520.",
        "ref": "E11",
    },
    {
        "route": "datasets/{uuid}/services/ogc/wfs",
        "status": "avoided",
        "detail": "FILTER and FEATUREID are broken; WFS 1.0.0 ignores SRSNAME. Previews use "
        "BBOX, MAXFEATURES and PROPERTYNAME only, and filter attributes client-side.",
        "ref": "E16",
    },
    {
        "route": "datasets/{uuid}/services/ogc/wcs",
        "status": "per dataset",
        "detail": "HTTP 520 on every LiDAR raster tested (backing files missing); works on NAIP "
        "and DOQQ.",
        "ref": "E17",
    },
    {
        "route": "datasets/{uuid}/services/ogc/*",
        "status": "handled",
        "detail": "Some OGC errors arrive as HTTP 200 exception reports; the client detects them.",
        "ref": "E15",
    },
)


@cache
def _static_text(name: str) -> str:
    return (STATIC_DIR / name).read_text(encoding="utf-8")


def list_resources() -> list[t.Resource]:
    out = [
        t.Resource(
            uri=s.uri,
            name=s.uri.rsplit("/", 1)[-1],
            title=s.title,
            description=s.description,
            mime_type=s.mime_type,
        )
        for s in STATIC
    ]
    out += [
        t.Resource(
            uri=d.uri,
            name=d.uri.rsplit("/", 1)[-1],
            title=d.title,
            description=d.description,
            mime_type=d.mime_type,
        )
        for d in DERIVED
    ]
    return sorted(out, key=lambda r: str(r.uri))


def list_resource_templates() -> list[t.ResourceTemplate]:
    return []


def endpoint_status(ctx: ToolContext) -> dict[str, Any]:
    """The ``rgis://reference/endpoint-status`` document."""
    gstore = ctx.gstore
    cache = gstore.cache_stats()
    up = ctx.config.upstream
    return {
        "base": up.base_url,
        "knownIssues": list(KNOWN_ISSUES),
        "breakers": [
            {
                "family": b.family,
                "state": b.state,
                "consecutiveFailures": b.consecutive_failures,
                "totalFailures": b.total_failures,
                "retryAfterSeconds": b.retry_after_s,
                "lastError": b.last_error,
            }
            for b in gstore.breaker_status()
        ],
        "breakerPolicy": {
            "failuresToOpen": up.breaker_failures,
            "cooldownSeconds": up.breaker_cooldown_s,
        },
        "cache": {
            "entries": cache.entries,
            "hits": cache.hits,
            "misses": cache.misses,
            "staleServed": cache.stale_served,
            "diskHits": cache.disk_hits,
            "disk": cache.disk_dir is not None,
            "families": cache.families,
            "oldestAgeS": cache.oldest_age_s,
        },
        "rateLimit": {
            "requestsPerSecond": up.requests_per_second,
            "burst": up.burst,
            "maxConcurrency": up.max_concurrency,
            "maxRequestsPerCall": up.max_requests_per_call,
        },
    }


async def read_resource(uri: str, ctx: ToolContext, *, server: Any) -> ResourceContent:
    del server
    for s in STATIC:
        if s.uri == uri:
            return ResourceContent(_static_text(s.file), s.mime_type, STATIC_TTL_MS)
    if uri == "rgis://reference/endpoint-status":
        text = json.dumps(endpoint_status(ctx), indent=1, ensure_ascii=False)
        # Live state of this process: clients may cache it only briefly.
        return ResourceContent(text, "application/json", STATUS_TTL_MS)
    known = [s.uri for s in STATIC] + [d.uri for d in DERIVED]
    details: dict[str, Any] = {"uri": uri}
    close = difflib.get_close_matches(uri, known, n=2, cutoff=0.6)
    if close:
        details["didYouMean"] = close
    raise ToolError("not_found", f"No resource {uri!r}.", details=details)
