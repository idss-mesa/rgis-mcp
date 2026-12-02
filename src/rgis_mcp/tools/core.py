"""``rgis_ping``: liveness, capability report and an optional one-request upstream check."""

from __future__ import annotations

import time
from typing import Any, Literal

import httpx
from mcp.types import LATEST_PROTOCOL_VERSION
from pydantic import Field

from rgis_mcp import __version__
from rgis_mcp.context import ToolContext
from rgis_mcp.errors import RgisApiError, ToolError, map_api_error
from rgis_mcp.gstore.endpoints import SEARCH_DATASETS, EndpointRefused, check_url
from rgis_mcp.models.common import RgisInput, RgisOutput, Source, ToolResultBase
from rgis_mcp.registry import get_registered_tools, register_tool

#: Tools DESIGN.md section 4 plans for v0.1; reported so agents know what is coming.
PLANNED_TOOLS: tuple[str, ...] = (
    "rgis_browse_themes",
    "rgis_get_dataset",
    "rgis_preview_features",
    "rgis_render_map",
    "rgis_resolve_place",
    "rgis_search_datasets",
)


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


class PingResult(ToolResultBase):
    pong: Literal["ok"] = "ok"
    version: str
    protocol_version: str
    transport: Literal["stdio", "http"]
    tools: list[str] = Field(description="Tools this deployment lists.")
    planned_tools: list[str] = Field(description="Tools planned for v0.1 but not built yet.")
    raster_enabled: bool
    endpoints: Endpoints
    upstream: UpstreamCheck | None = Field(None, description="Present when check_api was set.")


async def _check_api(ctx: ToolContext, http: httpx.AsyncClient) -> UpstreamCheck:
    base = ctx.config.upstream.base_url
    url = base + SEARCH_DATASETS.path()
    params = httpx.QueryParams(
        [*SEARCH_DATASETS.fixed_params, ("taxonomy", "vector"), ("limit", "1")]
    )
    endpoint = f"GET {url.split('://', 1)[1]}"
    started = time.monotonic()
    error: dict[str, Any] | None = None
    total: int | None = None
    try:
        check_url("GET", url)
        ctx.stats.requests += 1
        ctx.stats.backend = "gstore"
        ctx.stats.record_endpoint(endpoint)
        try:
            response = await http.get(
                url, params=params, timeout=ctx.config.upstream.search_timeout_s
            )
        except httpx.HTTPError as exc:
            raise RgisApiError(0, type(exc).__name__, url, kind="transport") from None
        if response.status_code != 200:
            raise RgisApiError(response.status_code, response.text[:500], url)
        try:
            body = response.json()
        except ValueError:
            raise RgisApiError(
                200, "", url, kind="decode", content_type=response.headers.get("content-type")
            ) from None
        if not isinstance(body, dict) or not isinstance(body.get("total"), int):
            raise RgisApiError(200, "", url, kind="drift", missing=["total"])
        total = body["total"]
    except RgisApiError as exc:
        err = map_api_error(exc)
        error = {"code": err.code, "message": err.message}
    except EndpointRefused as exc:
        error = {"code": "upstream_forbidden", "message": f"Refused by the allow-list: {exc}"}
    return UpstreamCheck(
        ok=error is None,
        endpoint=endpoint,
        latency_ms=round((time.monotonic() - started) * 1000, 1),
        vector_datasets=total,
        error=error,
    )


@register_tool(
    "rgis_ping",
    title="Check rgis-mcp status",
    description=(
        "Liveness and capability report: server version, protocol, transport, the tools this "
        "deployment lists and the ones still planned, and the GSToRE base URL in use. With "
        "check_api=true it makes one small GSToRE search request to confirm RGIS answers. "
        "Next: rgis_ping(check_api=true) to confirm connectivity."
    ),
    input_model=PingIn,
    output_model=PingResult,
    surface="core",
    endpoints=["GET gstore.unm.edu/apps/rgis/search/datasets.json"],
)
async def rgis_ping(args: PingIn, ctx: ToolContext) -> PingResult:
    cfg = ctx.config
    upstream: UpstreamCheck | None = None
    if args.check_api:
        server = ctx.server
        if server is None:  # pragma: no cover - every server sets itself on the context
            raise ToolError("internal_error", "No upstream client is configured.")
        upstream = await _check_api(ctx, server.http)
    raster = cfg.effective_raster_enabled(ctx.transport)
    listed = [s.name for s in get_registered_tools(transport=ctx.transport, raster_enabled=raster)]
    notes = [
        "Scaffold build (M0): only rgis_ping is implemented; see DESIGN.md section 8 for the "
        "milestones. RGIS needs no account or API key."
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
        notes=notes,
        next_steps=steps,
        source=Source(
            endpoints=list(ctx.stats.endpoints),
            backend="gstore" if ctx.stats.requests else "local",
        ),
    )
