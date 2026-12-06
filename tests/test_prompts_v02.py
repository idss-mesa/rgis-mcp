"""The v0.2 prompts (DESIGN.md section 4): shape, validation, and drift against the tools.

The drift checks render every prompt with representative arguments and check each example
call (``rgis_x(a=..., b=...)``) against the registered tool's input model, every bare
``name=`` against some tool's inputs, every camelCase output name against some tool's
output schema, and every ``rgis://`` URI against the listed resources. A prompt text that
names an input, output or resource that does not exist fails here.
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterator
from typing import Any, Literal, get_args, get_origin

import pytest

from rgis_mcp import prompts, resources
from rgis_mcp.errors import ToolError
from rgis_mcp.registry import ToolSpec, get_registered_tools, get_tool
from rgis_mcp.server import RgisServer
from tests.helpers.asgi import AppHarness, rpc

FIND, SAMPLE, IMAGERY, CITE = (
    "rgis_find_data_for_place",
    "rgis_sample_vector_data",
    "rgis_imagery_for_area",
    "rgis_cite_datasets",
)
U1 = "500d30ed-0000-4000-8000-000000000001"
U2 = "1aa6acca-0000-4000-8000-000000000002"

EXPECTED_ARGS = {
    FIND: [("place", True), ("topic", False)],
    SAMPLE: [("dataset", True), ("place", False), ("fields", False)],
    IMAGERY: [("place", True), ("year", False), ("product", False)],
    CITE: [("uuids", True), ("style", False)],
}

#: Representative arguments covering every conditional branch of every prompt.
CASES: list[tuple[str, dict[str, str]]] = [
    (FIND, {"place": "Zuni"}),
    (FIND, {"place": "Bernalillo County", "topic": "flood zones"}),
    (SAMPLE, {"dataset": U1.upper()}),
    (SAMPLE, {"dataset": "NM911_Address_202611", "place": "Santa Fe"}),
    (SAMPLE, {"dataset": "road centerlines", "place": "35106-A6", "fields": "NAME, TYPE"}),
    (SAMPLE, {"dataset": U1, "fields": "GEOID20"}),
    (IMAGERY, {"place": "Bernalillo County"}),
    (IMAGERY, {"place": "Taos", "year": "2014"}),
    (IMAGERY, {"place": "quad:Albuquerque West", "year": "2011-2020", "product": "NAIP"}),
    (IMAGERY, {"place": "Zuni", "product": "US Topo"}),
    (CITE, {"uuids": U1}),
    (CITE, {"uuids": f"{U1}, {U2}", "style": "bibtex"}),
]

#: v0.1's rgis_find_data_for_place output for {"place": "Zuni", "topic": "roads"}; the
#: rewrite must keep it byte-for-byte.
FIND_V01 = """Find New Mexico RGIS roads data for Zuni.

Work through these steps with the rgis-mcp tools, keeping requests few (the server allows
1 upstream request per second and 8 per tool call):

1. rgis_resolve_place(name="Zuni"). If several candidates come back, pick the one that
   fits the request or ask me. Note its kind and bounding box.
2. rgis_search_datasets(place="Zuni", query="roads", latest_only=true). Results are ranked by
   how well each dataset's extent fits the place. If nothing useful comes back, try
   rgis_browse_themes to find a folder and search with folder=..., or broaden the words.
   For aerial imagery add data_type="imagery".
3. For the two or three most relevant results, call rgis_get_dataset(uuid=...) to read the
   abstract, time period, services, download links, citation and use constraints. Download
   sizes are not read by default: for a dataset the user may download, call it again with
   include=["metadata", "sizes"] (up to 4 HEAD requests). include replaces the default
   ["metadata"], so keep "metadata" in it; add "fields" the same way for attribute fields.
4. To show the data, use rgis_render_map(uuid=..., place="Zuni") for a picture, or
   rgis_preview_features(uuid=..., place=...) for a few attribute rows (vector only; the
   area must be at most 1 degree across, so use a smaller place or a bbox for large areas).
5. Summarise: what each dataset is, its date, its originator, how to get it (service URLs
   or downloads with their sizes) and how to cite it.

Licence status for RGIS data is unverified: report each dataset's own use constraints and
originators (rgis://guide/data-policy). If the place is a tribal nation's land, follow the
data-sovereignty guidance in that guide."""

CALL_RE = re.compile(r"\b(rgis_[a-z_]+)\(([^()]*)\)")
KEYWORD_RE = re.compile(r"(?:^|,\s*)([a-z_]+)=")
BARE_KEYWORD_RE = re.compile(r"(?<![\w.])([a-z][a-z_]*)=")
CAMEL_RE = re.compile(r"\b[a-z]+[A-Z][A-Za-z]*\b")
URI_RE = re.compile(r"rgis://[a-z0-9/_{}-]+")


def _text(name: str, args: dict[str, str] | None) -> str:
    result = prompts.get_prompt(name, args)
    content = result.messages[0].content
    assert content.type == "text"
    return content.text


def _rendered() -> Iterator[tuple[str, str]]:
    for name, args in CASES:
        yield name, _text(name, args)


def _tools() -> list[ToolSpec]:
    from rgis_mcp import tools as _registered  # noqa: F401  (registration side effect)

    return get_registered_tools()


def _literals(annotation: Any) -> set[str]:
    """Every Literal value inside an annotation (``Literal[...] | None``, ``list[Literal]``)."""
    if get_origin(annotation) is Literal:
        return {str(a) for a in get_args(annotation)}
    out: set[str] = set()
    for arg in get_args(annotation):
        out |= _literals(arg)
    return out


def _schema_names(schema: Any) -> set[str]:
    """Every property name anywhere in a JSON Schema (``$defs`` included)."""
    names: set[str] = set()
    if isinstance(schema, dict):
        props = schema.get("properties")
        if isinstance(props, dict):
            names |= set(props)
        for value in schema.values():
            names |= _schema_names(value)
    elif isinstance(schema, list):
        for item in schema:
            names |= _schema_names(item)
    return names


def _tool_error(name: str, args: dict[str, str] | None) -> ToolError:
    with pytest.raises(ToolError) as info:
        prompts.get_prompt(name, args)
    return info.value


# ---------------------------------------------------------------- the list


def test_four_prompts_in_order_with_their_arguments() -> None:
    listed = prompts.list_prompts()
    assert [p.name for p in listed] == [FIND, SAMPLE, IMAGERY, CITE]
    for prompt in listed:
        assert prompt.title and prompt.description
        args = [(a.name, bool(a.required)) for a in prompt.arguments or []]
        assert args == EXPECTED_ARGS[prompt.name]
        assert all(a.description for a in prompt.arguments or [])
    assert [p.title for p in listed] == [
        "Find RGIS data for a place",
        "Sample an RGIS vector layer",
        "Find RGIS imagery for an area",
        "Cite RGIS datasets",
    ]


def test_find_data_for_place_is_unchanged_from_v01() -> None:
    result = prompts.get_prompt(FIND, {"place": "Zuni", "topic": "roads"})
    assert result.description == "Find RGIS data for Zuni about roads"
    assert _text(FIND, {"place": "Zuni", "topic": "roads"}) == FIND_V01
    assert prompts.get_prompt(FIND, {"place": "Zuni"}).description == "Find RGIS data for Zuni"


# ---------------------------------------------------------------- drift against the tools


def test_every_example_call_names_real_tools_and_inputs() -> None:
    _tools()
    checked = 0
    for name, text in _rendered():
        calls = CALL_RE.findall(text)
        assert calls, name
        for tool, args in calls:
            spec = get_tool(tool)  # KeyError: the prompt names a tool that does not exist
            fields = spec.input_model.model_fields
            for keyword in KEYWORD_RE.findall(args):
                assert keyword in fields, f"{name}: {tool} has no input {keyword!r}"
            for value in re.findall(r'data_type="([^"]*)"', args):
                assert value in _literals(fields["data_type"].annotation), (name, value)
            for items in re.findall(r"include=(\[[^\]]*\])", args):
                allowed = _literals(fields["include"].annotation)
                assert set(json.loads(items)) <= allowed, (name, items)
            checked += 1
    assert checked >= 30


def test_every_named_input_and_output_exists_somewhere() -> None:
    specs = _tools()
    inputs = {f for s in specs for f in s.input_model.model_fields}
    outputs: set[str] = set()
    for spec in specs:
        outputs |= _schema_names(spec.output_model.model_json_schema(by_alias=True))
    for name, text in _rendered():
        for keyword in BARE_KEYWORD_RE.findall(text):
            assert keyword in inputs, f"{name}: no tool takes {keyword}="
        for word in CAMEL_RE.findall(text):
            assert word in outputs, f"{name}: no tool returns {word}"


def test_include_and_data_type_names_in_prose_are_valid() -> None:
    _tools()
    include = _literals(get_tool("rgis_get_dataset").input_model.model_fields["include"].annotation)
    data_types = _literals(
        get_tool("rgis_search_datasets").input_model.model_fields["data_type"].annotation
    )
    for _name, text in _rendered():
        for items in re.findall(r"include=(\[[^\]]*\])", text):
            assert set(json.loads(items)) <= include
        for value in re.findall(r'data_type="([^"]*)"', text):
            assert value in data_types


def test_every_resource_uri_is_listed() -> None:
    listed = {str(r.uri) for r in resources.list_resources()}
    seen: set[str] = set()
    for _name, text in _rendered():
        seen |= set(URI_RE.findall(text))
    assert seen and seen <= listed, seen - listed


def test_sample_prompt_mentions_the_v02_preview_features() -> None:
    text = " ".join(_text(SAMPLE, {"dataset": U1}).split())
    for phrase in ("with_count=true", "countStatus", "nextBoxes", "nextCursor as cursor"):
        assert phrase in text
    assert 'via is "stream"' in text and "NOT limited to the area" in text


# ---------------------------------------------------------------- rendering


def test_sample_uuid_mode_and_name_mode() -> None:
    uuid_mode = prompts.get_prompt(SAMPLE, {"dataset": f"  {U1.upper()} "})
    text = uuid_mode.messages[0].content.text  # type: ignore[union-attr]
    assert uuid_mode.description == f"Sample the RGIS vector dataset {U1}"
    assert f"The dataset's uuid is {U1}." in text
    assert f'rgis_get_dataset(uuid="{U1}", include=["metadata", "fields"])' in text
    assert "rgis_search_datasets" not in text
    assert "0.05-degree box" in text and "Pass properties=[...]" in text

    name_mode = prompts.get_prompt(
        SAMPLE, {"dataset": "NM911_Address_202611", "place": "Santa Fe", "fields": "A, b.c,A"}
    )
    text = name_mode.messages[0].content.text  # type: ignore[union-attr]
    assert (
        name_mode.description == "Sample the RGIS vector dataset NM911_Address_202611 in Santa Fe"
    )
    assert 'rgis_search_datasets(query="NM911_Address_202611", data_type="vector", limit=5)' in text
    assert (
        'rgis_preview_features(uuid=..., place="Santa Fe", limit=10, include_geometry=false, '
        'properties=["A", "b.c"])'
    ) in text
    assert "more than 1 degree across" in text and "Pass properties=[...]" not in text


def test_imagery_years_and_product() -> None:
    single = prompts.get_prompt(IMAGERY, {"place": "Taos", "year": "2014", "product": "NAIP"})
    text = single.messages[0].content.text  # type: ignore[union-attr]
    assert single.description == "Find RGIS imagery for Taos, 2014"
    assert "acquired in 2014 (NAIP)" in text
    assert 'data_type="imagery", query="2014 NAIP", limit=10)' in text
    assert "county or nation name and 2014" in text

    ranged = prompts.get_prompt(IMAGERY, {"place": "Taos", "year": " 2011 -  2020 "})
    text = ranged.messages[0].content.text  # type: ignore[union-attr]
    assert ranged.description == "Find RGIS imagery for Taos, 2011-2020"
    assert "acquired between 2011 and 2020" in text and "keep 2011 to 2020" in text
    assert "query=" not in text.split("rgis_search_datasets(", 1)[1].split(")", 1)[0]

    bare = prompts.get_prompt(IMAGERY, {"place": "Taos"})
    text = bare.messages[0].content.text  # type: ignore[union-attr]
    assert bare.description == "Find RGIS imagery for Taos"
    assert 'rgis_search_datasets(place="Taos", data_type="imagery", limit=10)' in text
    assert "cannot express a range" not in text


def test_cite_uuids_and_style() -> None:
    raw = f"{U1.upper()};{U2}\n{U1} , {U2}"
    result = prompts.get_prompt(CITE, {"uuids": raw})
    text = result.messages[0].content.text  # type: ignore[union-attr]
    assert result.description == "Cite 2 RGIS datasets"
    assert f"- {U1}\n- {U2}\n" in text and U1.upper() not in text
    assert "@misc" not in text

    one = prompts.get_prompt(CITE, {"uuids": U1, "style": "BibTeX"})
    text = one.messages[0].content.text  # type: ignore[union-attr]
    assert one.description == "Cite 1 RGIS dataset"
    assert "@misc" in text and "Earth Data Analysis Center, University of New Mexico" in text

    ten = ", ".join(f"{U1[:-2]}{i:02d}" for i in range(10))
    assert prompts.get_prompt(CITE, {"uuids": ten}).description == "Cite 10 RGIS datasets"


def test_user_text_is_quoted_as_json_literals() -> None:
    place = 'Say "hi"'
    assert 'rgis_resolve_place(name="Say \\"hi\\"")' in _text(FIND, {"place": place})
    assert 'rgis_resolve_place(name="Say \\"hi\\"")' in _text(IMAGERY, {"place": place})
    sample = _text(SAMPLE, {"dataset": 'roads") or (', "place": place})
    assert 'query="roads\\") or ("' in sample and 'place="Say \\"hi\\""' in sample


# ---------------------------------------------------------------- validation


@pytest.mark.parametrize(
    ("name", "args", "argument"),
    [
        (FIND, {}, "place"),
        (FIND, None, "place"),
        (FIND, {"place": "   "}, "place"),
        (SAMPLE, {"place": "Zuni"}, "dataset"),
        (IMAGERY, {"year": "2014"}, "place"),
        (CITE, {"style": "text"}, "uuids"),
    ],
)
def test_missing_required_argument(name: str, args: dict[str, str] | None, argument: str) -> None:
    err = _tool_error(name, args)
    assert err.code == "invalid_argument"
    assert err.message == f"{argument} is required."
    assert err.details == {"argument": argument}


@pytest.mark.parametrize(
    ("name", "args", "argument"),
    [
        (FIND, {"place": "x" * 121}, "place"),
        (FIND, {"place": "Zuni", "topic": "y" * 121}, "topic"),
        (SAMPLE, {"dataset": "d" * 121}, "dataset"),
        (SAMPLE, {"dataset": "roads", "fields": "f," * 201}, "fields"),
        (IMAGERY, {"place": "Taos", "year": "2014" + " " * 5 + "-" * 17}, "year"),
        (IMAGERY, {"place": "Taos", "product": "p" * 41}, "product"),
        (CITE, {"uuids": ", ".join([U1] * 14)}, "uuids"),
        (FIND, {"place": "Zuni\x00"}, "place"),
        (SAMPLE, {"dataset": "roads\x1b[31m"}, "dataset"),
        (IMAGERY, {"place": "Taos‮"}, "place"),
        (SAMPLE, {"dataset": "roads", "fields": ",".join(f"F{i}" for i in range(11))}, "fields"),
        (SAMPLE, {"dataset": "roads", "fields": "a;b"}, "fields"),
        (SAMPLE, {"dataset": "roads", "fields": " , , "}, "fields"),
        (SAMPLE, {"dataset": "roads", "fields": "x" * 81}, "fields"),
        (IMAGERY, {"place": "Taos", "year": "2020-2014"}, "year"),
        (IMAGERY, {"place": "Taos", "year": "1850"}, "year"),
        (IMAGERY, {"place": "Taos", "year": "2101"}, "year"),
        (IMAGERY, {"place": "Taos", "year": "20x4"}, "year"),
        (IMAGERY, {"place": "Taos", "year": "٢٠١٤"}, "year"),
        (IMAGERY, {"place": "Taos", "product": "<b>"}, "product"),
        (CITE, {"uuids": ", ".join(f"{U1[:-2]}{i:02d}" for i in range(11))}, "uuids"),
        (CITE, {"uuids": f"{U1}, not-a-uuid"}, "uuids"),
        (CITE, {"uuids": U1 + "0"}, "uuids"),
        (CITE, {"uuids": U1, "style": "apa"}, "style"),
    ],
)
def test_invalid_values(name: str, args: dict[str, str], argument: str) -> None:
    err = _tool_error(name, args)
    assert err.code == "invalid_argument"
    assert err.details is not None and err.details["argument"] == argument


def test_bad_tokens_are_echoed_truncated() -> None:
    err = _tool_error(CITE, {"uuids": f"{U1} {'z' * 300}"})
    assert err.details is not None and err.details["input"] == "z" * 40


@pytest.mark.parametrize("name", [FIND, SAMPLE, IMAGERY, CITE])
def test_unknown_argument_names_are_rejected(name: str) -> None:
    valid = [a for a, _ in EXPECTED_ARGS[name]]
    args = {a: U1 for a in valid if dict(EXPECTED_ARGS[name])[a]}
    args["Topic" if name == FIND else "topic2"] = "roads"
    err = _tool_error(name, args)
    assert err.code == "invalid_argument"
    assert err.details == {"valid": valid}


def test_unknown_argument_name_is_truncated_in_the_message() -> None:
    err = _tool_error(FIND, {"place": "Zuni", "q" * 500: "x"})
    assert "q" * 40 in err.message and "q" * 41 not in err.message


def test_unknown_prompt() -> None:
    err = _tool_error("nope", {"place": "Zuni"})
    assert err.code == "not_found"
    assert err.details == {"available": [FIND, SAMPLE, IMAGERY, CITE]}


def test_optional_empty_values_count_as_absent() -> None:
    text = _text(SAMPLE, {"dataset": "roads", "place": "  ", "fields": ""})
    assert "0.05-degree box" in text and "place=" not in text.split("3.", 1)[1].split("\n")[1]


# ---------------------------------------------------------------- over the wire


async def test_prompts_get_over_http_makes_no_upstream_request(http_server: RgisServer) -> None:
    async with AppHarness(http_server) as client:
        for i, (name, args) in enumerate(CASES, start=1):
            _, message = await rpc(
                client, "prompts/get", {"name": name, "arguments": args}, request_id=i
            )
            assert message["result"]["messages"][0]["content"]["text"] == _text(name, args)
            assert message["result"]["description"]
        _, bad = await rpc(
            client, "prompts/get", {"name": CITE, "arguments": {"uuids": "nope"}}, request_id=99
        )
    assert bad["error"]["code"] == -32602
    assert bad["error"]["data"]["code"] == "invalid_argument"
    # conftest's _isolate fails the test if any upstream request was attempted.
