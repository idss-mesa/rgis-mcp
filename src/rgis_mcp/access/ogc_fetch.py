"""The WFS GetCapabilities request, shared without import cycles (DESIGN.md D7).

:mod:`rgis_mcp.access.services` (the access tools) and :mod:`rgis_mcp.places.plss_wfs`
(the PLSS section lookup, reached from :mod:`rgis_mcp.places.resolve`, which
``access.services`` itself imports) both need a dataset's WFS typenames. Both go through
:func:`fetch_wfs_capabilities`, so they send the same request and share one cache entry
(``metadata`` family, 24 h). This module imports only the endpoint table.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from rgis_mcp.gstore.endpoints import WFS

if TYPE_CHECKING:
    from rgis_mcp.context import ToolContext

#: Capability documents are small; refuse anything absurd.
CAPABILITIES_MAX_BYTES = 2_000_000
WFS_VERSION = "1.0.0"


def wfs_capabilities_params() -> dict[str, str]:
    """The query of every WFS GetCapabilities rgis-mcp sends."""
    return {"SERVICE": "WFS", "VERSION": WFS_VERSION, "REQUEST": "GetCapabilities"}


async def fetch_wfs_capabilities(ctx: ToolContext, uuid: str) -> str:
    """The raw WFS 1.0.0 GetCapabilities text of dataset ``uuid`` (cached 24 h).

    Raises :class:`~rgis_mcp.errors.RgisApiError` or ``ToolError`` from the client;
    callers map them.
    """
    return await ctx.gstore.get_text(
        WFS,
        stats=ctx.stats,
        parts={"uuid": uuid},
        params=wfs_capabilities_params(),
        cache_family="metadata",
        max_bytes=CAPABILITIES_MAX_BYTES,
    )


def fmt_bbox(box: tuple[float, float, float, float]) -> str:
    """A box as OGC ``BBOX`` text: minimal decimal digits, at most 6 places."""
    return ",".join(repr(round(v, 6)) for v in box)


__all__ = [
    "CAPABILITIES_MAX_BYTES",
    "WFS_VERSION",
    "fetch_wfs_capabilities",
    "fmt_bbox",
    "wfs_capabilities_params",
]
