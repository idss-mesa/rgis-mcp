"""MCP prompts. ``rgis_find_data_for_place`` arrives in M4 (DESIGN.md section 4)."""

from __future__ import annotations

from collections.abc import Mapping

from mcp import types as t

from rgis_mcp.errors import ToolError


def list_prompts() -> list[t.Prompt]:
    return []


def get_prompt(name: str, arguments: Mapping[str, str] | None) -> t.GetPromptResult:
    del arguments
    raise ToolError("not_found", f"No prompt named {name!r}.")
