"""MCP resources. The guides and references (DESIGN.md section 4) arrive in M3-M5.

The scaffold exposes no resources; the adapter's handlers already route here so later
milestones only add entries.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Literal

from mcp import types as t

from rgis_mcp.errors import ToolError

if TYPE_CHECKING:
    from rgis_mcp.context import ToolContext


@dataclass(frozen=True)
class ResourceContent:
    text: str
    mime_type: str
    ttl_ms: int
    cache_scope: Literal["public", "private"] = "public"


def list_resources() -> list[t.Resource]:
    return []


def list_resource_templates() -> list[t.ResourceTemplate]:
    return []


async def read_resource(uri: str, ctx: ToolContext, *, server: Any) -> ResourceContent:
    del ctx, server
    raise ToolError("not_found", f"No resource {uri!r}.", details={"uri": uri})
