"""MCP prompts (DESIGN.md section 4): ``rgis_find_data_for_place``."""

from __future__ import annotations

from collections.abc import Mapping

from mcp import types as t

from rgis_mcp.errors import ToolError

FIND_DATA = "rgis_find_data_for_place"
MAX_ARG_CHARS = 120

_PROMPTS: tuple[t.Prompt, ...] = (
    t.Prompt(
        name=FIND_DATA,
        title="Find RGIS data for a place",
        description="Walk through finding, inspecting and previewing New Mexico RGIS datasets "
        "for a place (county, tribal area, quad, town or feature) and an optional topic.",
        arguments=[
            t.PromptArgument(
                name="place",
                description="A New Mexico place: 'Bernalillo County', 'Zuni', 'Santa Fe', "
                "'quad:Albuquerque West' or 'New Mexico'.",
                required=True,
            ),
            t.PromptArgument(
                name="topic",
                description="What the data is about: 'roads', 'soils', 'flood zones', "
                "'2024 aerial imagery'. Optional.",
                required=False,
            ),
        ],
    ),
)


def list_prompts() -> list[t.Prompt]:
    return list(_PROMPTS)


def _arg(arguments: Mapping[str, str] | None, name: str) -> str:
    value = " ".join(str((arguments or {}).get(name) or "").split())
    if len(value) > MAX_ARG_CHARS:
        raise ToolError(
            "invalid_argument",
            f"{name} is longer than {MAX_ARG_CHARS} characters.",
            details={"argument": name},
        )
    return value


def _find_data_text(place: str, topic: str) -> str:
    want = f"{topic} data" if topic else "data"
    query = f', query="{topic}"' if topic else ""
    return f"""Find New Mexico RGIS {want} for {place}.

Work through these steps with the rgis-mcp tools, keeping requests few (the server allows
1 upstream request per second and 8 per tool call):

1. rgis_resolve_place(name="{place}"). If several candidates come back, pick the one that
   fits the request or ask me. Note its kind and bounding box.
2. rgis_search_datasets(place="{place}"{query}, latest_only=true). Results are ranked by
   how well each dataset's extent fits the place. If nothing useful comes back, try
   rgis_browse_themes to find a folder and search with folder=..., or broaden the words.
   For aerial imagery add data_type="imagery".
3. For the two or three most relevant results, call rgis_get_dataset(uuid=...) to read the
   abstract, time period, services, download links, citation and use constraints. Download
   sizes are not read by default: for a dataset the user may download, call it again with
   include=["metadata", "sizes"] (up to 4 HEAD requests). include replaces the default
   ["metadata"], so keep "metadata" in it; add "fields" the same way for attribute fields.
4. To show the data, use rgis_render_map(uuid=..., place="{place}") for a picture, or
   rgis_preview_features(uuid=..., place=...) for a few attribute rows (vector only; the
   area must be at most 1 degree across, so use a smaller place or a bbox for large areas).
5. Summarise: what each dataset is, its date, its originator, how to get it (service URLs
   or downloads with their sizes) and how to cite it.

Licence status for RGIS data is unverified: report each dataset's own use constraints and
originators (rgis://guide/data-policy). If the place is a tribal nation's land, follow the
data-sovereignty guidance in that guide."""


def get_prompt(name: str, arguments: Mapping[str, str] | None) -> t.GetPromptResult:
    if name != FIND_DATA:
        raise ToolError("not_found", f"No prompt named {name!r}.")
    place = _arg(arguments, "place")
    if not place:
        raise ToolError("invalid_argument", "place is required.", details={"argument": "place"})
    topic = _arg(arguments, "topic")
    return t.GetPromptResult(
        description=f"Find RGIS data for {place}" + (f" about {topic}" if topic else ""),
        messages=[
            t.PromptMessage(
                role="user", content=t.TextContent(type="text", text=_find_data_text(place, topic))
            )
        ],
    )
