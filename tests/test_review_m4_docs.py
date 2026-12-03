"""M4 review: the guides, the prompt and rgis_ping say what the tools actually do.

Each test pins one documentation finding: the map pixel cap, include replacing the default,
download sizes in the prompt, the point-only map area and the plannedTools description.
"""

from __future__ import annotations

import re

from rgis_mcp import prompts, resources
from rgis_mcp.config import Config
from rgis_mcp.server import RgisServer
from rgis_mcp.tools.core import PingResult


async def _guide(server: RgisServer, name: str) -> str:
    ctx = server.tool_context("resources/read")
    content = await resources.read_resource(f"rgis://guide/{name}", ctx, server=server)
    return " ".join(content.text.split())


async def test_guides_state_the_default_map_pixel_cap(server: RgisServer) -> None:
    """#19/#23: maps are capped at limits.max_map_pixels, 1024 px by default."""
    default_cap = Config().limits.max_map_pixels
    workflow = await _guide(server, "agent-workflow")
    cookbook = await _guide(server, "ogc-cookbook")
    for text in (workflow, cookbook):
        assert "max_map_pixels" in text and f"{default_cap} px by default" in text
    assert "at most 2048 px" not in workflow
    assert "Images are at most 2048" not in cookbook


async def test_guides_say_include_replaces_the_default(server: RgisServer) -> None:
    """#24: include replaces ['metadata']; the guides keep 'metadata' in every example."""
    workflow = await _guide(server, "agent-workflow")
    assert "replaces that default" in workflow
    assert "include=['metadata','fields']" in workflow
    assert "include=['metadata','sizes']" in workflow
    for name in ("agent-workflow", "data-policy", "ogc-cookbook"):
        text = await _guide(server, name)
        bare = re.findall(r"include=\['(?:fields|sizes)'\]", text)
        assert not bare, (name, bare)


async def test_prompt_asks_for_sizes_explicitly() -> None:
    """#20/#26: a plain rgis_get_dataset(uuid=...) returns no sizes; the prompt says so."""
    result = prompts.get_prompt("rgis_find_data_for_place", {"place": "Zuni", "topic": "roads"})
    text = " ".join(result.messages[0].content.text.split())  # type: ignore[union-attr]
    assert 'include=["metadata", "sizes"]' in text
    assert "include replaces the default" in text
    assert "services, download sizes, citation" not in text


async def test_guide_describes_the_point_only_map_area(server: RgisServer) -> None:
    """#27: with point and no area, the map covers 1 km on each side of the point."""
    workflow = await _guide(server, "agent-workflow")
    assert "1 km on each side of the point" in workflow


def test_planned_tools_description_names_no_stale_milestone() -> None:
    """#32: plannedTools now lists only the v0.3 raster tool."""
    description = PingResult.model_fields["planned_tools"].description or ""
    assert "v0.1" not in description
    assert "v0.3" in description and "rgis_get_raster_subset" in description
