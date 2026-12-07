"""``rgis_ping``: liveness, capability report and an optional one-request upstream check."""

from __future__ import annotations

import datetime
import time
from typing import Any, Literal

from mcp.types import LATEST_PROTOCOL_VERSION
from pydantic import Field

from rgis_mcp import __version__
from rgis_mcp.context import ToolContext
from rgis_mcp.errors import RgisApiError, ToolError, map_api_error
from rgis_mcp.gstore.client import endpoint_label
from rgis_mcp.gstore.endpoints import SEARCH_DATASETS, EndpointRefused
from rgis_mcp.models.common import RgisInput, RgisOutput, Source, ToolResultBase
from rgis_mcp.registry import get_registered_tools, register_tool
from rgis_mcp.sanitize import sanitize

#: Tools designed but not built yet (DESIGN.md section 4): WCS subsetting is v0.3 (D12).
PLANNED_TOOLS: tuple[str, ...] = ("rgis_get_raster_subset",)


class PingIn(RgisInput):
    """``rgis_ping`` arguments."""

    check_api: bool = Field(
        False,
        description="Also make one small GSToRE search request (vector datasets, limit 1) to "
        "confirm RGIS answers and report the vector dataset count.",
    )


class UpstreamCheck(RgisOutput):
    ok: bool = Field(description="True when GSToRE answered with the expected shape.")
    endpoint: str
    latency_ms: float
    vector_datasets: int | None = Field(None, description="Total vector datasets reported.")
    error: dict[str, Any] | None = Field(None, description="Error code and message on failure.")


class Endpoints(RgisOutput):
    gstore: str = Field(description="GSToRE v3 base URL in use.")
    catalog_backend: Literal["gstore", "stac"]


class BreakerReport(RgisOutput):
    family: str
    state: Literal["closed", "open", "half-open"]
    consecutive_failures: int
    retry_after_s: float | None = None


class CacheReport(RgisOutput):
    enabled: bool
    entries: int
    hits: int
    misses: int
    stale_served: int
    disk: bool = Field(
        description="True when the disk cache layer is active (stdio by default; http when "
        "cache.disk_dir is set)."
    )
    disk_hits: int = Field(0, description="Lookups answered from the disk layer since start.")
    disk_files: int | None = Field(
        None, description="Files in the disk cache at the last sweep (null before one)."
    )
    disk_bytes: int | None = Field(
        None, description="Bytes in the disk cache at the last sweep (null before one)."
    )
    disk_max_bytes: int | None = Field(
        None, description="The disk cache size cap (cache.disk_max_mb); null without a disk layer."
    )
    disk_pruned: str | None = Field(
        None, description="When the disk cache was last swept (ISO 8601 UTC); null before one."
    )
    oldest_age_s: dict[str, float] = Field(
        default_factory=dict, description="Age of the oldest cached entry per family, seconds."
    )


class RateLimitReport(RgisOutput):
    requests_per_second: float
    burst: int
    max_requests_per_call: int


class Health(RgisOutput):
    breakers: list[BreakerReport] = Field(
        default_factory=list,
        description="Circuit breakers of endpoint families used since start (closed = healthy).",
    )
    cache: CacheReport
    rate_limit: RateLimitReport


class PingResult(ToolResultBase):
    pong: Literal["ok"] = "ok"
    version: str
    protocol_version: str
    transport: Literal["stdio", "http"]
    tools: list[str] = Field(description="Tools this deployment lists.")
    planned_tools: list[str] = Field(
        description=(
            "Tools designed but not built yet (rgis_get_raster_subset is v0.3, stdio-only "
            "and off by default; D12)."
        )
    )
    raster_enabled: bool
    endpoints: Endpoints
    upstream: UpstreamCheck | None = Field(None, description="Present when check_api was set.")
    health: Health = Field(description="Breaker, cache and rate-limit state of this process.")


async def _check_api(ctx: ToolContext) -> UpstreamCheck:
    gstore = ctx.gstore
    url = gstore.url(SEARCH_DATASETS)
    endpoint = endpoint_label("GET", url)
    started = time.monotonic()
    error: dict[str, Any] | None = None
    total: int | None = None
    try:
        body = await gstore.get_json(
            SEARCH_DATASETS,
            stats=ctx.stats,
            params={"taxonomy": "vector", "limit": 1},
            required=("total", "results"),
            use_cache=False,
        )
        total = body["total"] if isinstance(body["total"], int) else None
        if total is None:
            raise RgisApiError(200, "", endpoint, kind="drift", missing=["total"])
    except RgisApiError as exc:
        err = map_api_error(exc)
        error = {"code": err.code, "message": err.message}
    except ToolError as exc:
        error = {"code": exc.code, "message": exc.message}
    except EndpointRefused as exc:
        error = {
            "code": "upstream_forbidden",
            "message": f"Refused by the allow-list: {sanitize(str(exc))}",
        }
    return UpstreamCheck(
        ok=error is None,
        endpoint=endpoint,
        latency_ms=round((time.monotonic() - started) * 1000, 1),
        vector_datasets=total,
        error=error,
    )


def _iso(epoch: float | None) -> str | None:
    """Epoch seconds as ISO 8601 UTC (seconds precision), or ``None``."""
    if epoch is None:
        return None
    try:
        moment = datetime.datetime.fromtimestamp(epoch, tz=datetime.UTC)
    except (OverflowError, OSError, ValueError):
        return None
    return moment.replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _health(ctx: ToolContext) -> Health:
    gstore = ctx.gstore
    cache = gstore.cache_stats()
    return Health(
        breakers=[
            BreakerReport(
                family=b.family,
                state=b.state,
                consecutive_failures=b.consecutive_failures,
                retry_after_s=b.retry_after_s,
            )
            for b in gstore.breaker_status()
        ],
        cache=CacheReport(
            enabled=ctx.config.cache.enabled,
            entries=cache.entries,
            hits=cache.hits,
            misses=cache.misses,
            stale_served=cache.stale_served,
            disk=cache.disk_dir is not None,
            disk_hits=cache.disk_hits,
            disk_files=cache.disk_files,
            disk_bytes=cache.disk_bytes,
            disk_max_bytes=cache.disk_max_bytes,
            disk_pruned=_iso(cache.disk_pruned_at),
            oldest_age_s=cache.oldest_age_s,
        ),
        rate_limit=RateLimitReport(
            requests_per_second=ctx.config.upstream.requests_per_second,
            burst=ctx.config.upstream.burst,
            max_requests_per_call=ctx.config.upstream.max_requests_per_call,
        ),
    )


@register_tool(
    "rgis_ping",
    title="Check rgis-mcp status",
    description=(
        "Liveness and capability report: server version, protocol, transport, listed and planned "
        "tools (WCS raster subsetting is v0.3), the GSToRE base URL, and circuit-breaker, cache "
        "(memory and disk, with its size cap and last sweep) and rate-limit state. Makes no "
        "upstream request unless check_api=true, which sends one small GSToRE search to "
        "confirm RGIS answers. Next: rgis_ping(check_api=true) to confirm connectivity."
    ),
    input_model=PingIn,
    output_model=PingResult,
    surface="core",
    endpoints=["GET gstore.edacnm.org/apps/rgis/search/datasets.json"],
)
async def rgis_ping(args: PingIn, ctx: ToolContext) -> PingResult:
    cfg = ctx.config
    upstream: UpstreamCheck | None = None
    if args.check_api:
        upstream = await _check_api(ctx)
    raster = cfg.effective_raster_enabled(ctx.transport)
    listed = [s.name for s in get_registered_tools(transport=ctx.transport, raster_enabled=raster)]
    notes = [
        f"rgis-mcp {__version__} (v0.2 in progress): discovery, dataset, map and feature tools "
        "and four prompts are built; WCS raster subsetting is planned for v0.3 (DESIGN.md "
        "section 8). RGIS needs no account or API key."
    ]
    steps = [] if upstream else ["rgis_ping(check_api=true) to confirm GSToRE answers"]
    return PingResult(
        version=__version__,
        protocol_version=LATEST_PROTOCOL_VERSION,
        transport=ctx.transport,
        tools=listed,
        planned_tools=[t for t in PLANNED_TOOLS if t not in listed],
        raster_enabled=raster,
        endpoints=Endpoints(gstore=cfg.upstream.base_url, catalog_backend=cfg.catalog.backend),
        upstream=upstream,
        health=_health(ctx),
        notes=notes,
        next_steps=steps,
        source=Source(
            endpoints=list(ctx.stats.endpoints),
            backend="gstore" if ctx.stats.requests else "local",
        ),
    )
