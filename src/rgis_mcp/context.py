"""Per-call context handed to every tool handler.

Handlers take ``(args, ctx)``. :class:`ToolContext` carries the process-wide config,
the caller's MRTR capability and an :class:`UpstreamStats` accumulator that feeds the
``io.rgis-mcp/upstream`` result ``_meta``. The GSToRE client and catalog backend join
the context in M2 (DESIGN.md section 8).

Adapted from ``idss-mesa/ameriflux-mcp`` ``context.py`` (MIT; see NOTICE).
"""

from __future__ import annotations

from collections.abc import Mapping
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Literal

import structlog

if TYPE_CHECKING:
    from rgis_mcp.config import Config
    from rgis_mcp.server import RgisServer

TransportName = Literal["stdio", "http"]
BackendName = Literal["gstore", "ogc", "stac", "local", "mixed"]

current_transport: ContextVar[TransportName | None] = ContextVar("rgis_mcp_transport", default=None)
current_request_headers: ContextVar[Mapping[str, str] | None] = ContextVar(
    "rgis_mcp_request_headers", default=None
)
current_request_id: ContextVar[str | None] = ContextVar("rgis_mcp_request_id", default=None)


@dataclass
class UpstreamStats:
    """What one tool call cost upstream (reported in result ``_meta``)."""

    requests: int = 0
    cache_hits: int = 0
    backend: BackendName | None = None
    endpoints: list[str] = field(default_factory=list)

    def record_endpoint(self, endpoint: str) -> None:
        if endpoint not in self.endpoints:
            self.endpoints.append(endpoint)

    def as_meta(self) -> dict[str, Any]:
        return {"requests": self.requests, "cacheHits": self.cache_hits, "backend": self.backend}


@dataclass(frozen=True)
class Elicited:
    """An MRTR follow-up: the user's answers plus the decoded continuation."""

    responses: Mapping[str, Any]
    state: Mapping[str, Any]


@dataclass(frozen=True)
class ToolContext:
    config: Config
    transport: TransportName
    tool_name: str
    client_capabilities: Mapping[str, Any]
    elicitation_supported: bool
    elicited: Elicited | None
    request_id: str | None
    stats: UpstreamStats
    log: Any
    #: The process-wide server (owns the HTTP client); ``None`` only in bare unit tests.
    server: RgisServer | None = None


def build_tool_context(
    *,
    config: Config,
    transport: TransportName,
    tool_name: str,
    client_capabilities: Mapping[str, Any] | None = None,
    elicited: Elicited | None = None,
    request_id: str | None = None,
    stats: UpstreamStats | None = None,
    server: RgisServer | None = None,
) -> ToolContext:
    """Assemble a :class:`ToolContext` for one call."""
    caps = dict(client_capabilities or {})
    return ToolContext(
        config=config,
        transport=transport,
        tool_name=tool_name,
        client_capabilities=caps,
        elicitation_supported="elicitation" in caps,
        elicited=elicited,
        request_id=request_id,
        stats=stats if stats is not None else UpstreamStats(),
        log=structlog.get_logger("rgis_mcp.tool").bind(tool=tool_name, request_id=request_id),
        server=server,
    )
