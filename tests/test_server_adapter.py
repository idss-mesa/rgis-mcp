from __future__ import annotations

import time
from collections.abc import Callable, Iterator

import jsonschema
import pytest
from pydantic import Field

from rgis_mcp.context import ToolContext
from rgis_mcp.errors import InputRequired
from rgis_mcp.models.common import RgisInput, ToolResultBase
from rgis_mcp.registry import decode_request_state, register_tool, unregister_tool
from rgis_mcp.server import (
    JSON_SCHEMA_DIALECT,
    META_ENDPOINTS,
    META_SURFACE,
    RgisServer,
)


class PickIn(RgisInput):
    value: str | None = Field(None, description="Optional.")


class PickOut(ToolResultBase):
    chosen: str


@pytest.fixture
def pick_tool() -> Iterator[None]:
    async def handler(args: PickIn, ctx: ToolContext) -> PickOut:
        if ctx.elicited is None:
            raise InputRequired(
                key="choice",
                message="Pick one",
                requested_schema={
                    "type": "object",
                    "properties": {"choice": {"type": "string", "enum": ["a", "b"]}},
                },
                state={"field": "value", "candidates": ["a", "b"]},
            )
        response = ctx.elicited.responses["choice"]
        content = response.get("content", response)
        assert ctx.elicited.state["candidates"] == ["a", "b"]
        return PickOut(chosen=content["choice"])

    register_tool(
        "rgis_test_pick",
        title="Pick",
        description="Pick. Next: done.",
        input_model=PickIn,
        output_model=PickOut,
        surface="core",
        endpoints=[],
        supports_mrtr=True,
    )(handler)
    yield
    unregister_tool("rgis_test_pick")


def test_tool_definitions_are_sorted_and_complete(server: RgisServer) -> None:
    defs = server.tool_definitions()
    assert [d.name for d in defs] == sorted(d.name for d in defs)
    for d in defs:
        assert d.input_schema["$schema"] == JSON_SCHEMA_DIALECT
        assert d.output_schema is not None and d.output_schema["$schema"] == JSON_SCHEMA_DIALECT
        jsonschema.Draft202012Validator.check_schema(d.input_schema)
        jsonschema.Draft202012Validator.check_schema(d.output_schema)
        assert d.title and d.annotations is not None and d.annotations.title == d.title
        assert d.meta is not None and {META_SURFACE, META_ENDPOINTS} <= set(d.meta)
        wire = d.model_dump(by_alias=True, exclude_none=True)
        assert {"inputSchema", "outputSchema", "_meta", "annotations"} <= set(wire)


async def test_unknown_tool(server: RgisServer) -> None:
    outcome = await server.call("rgis_nope", {})
    assert outcome.is_error
    assert outcome.payload["error"]["code"] == "unknown_tool"
    assert "rgis_ping" in outcome.payload["error"]["details"]["available"]


async def test_input_required_round_trip(server: RgisServer, pick_tool: None) -> None:
    first = await server.call("rgis_test_pick", {})
    assert first.input_required is not None and first.request_state
    state = decode_request_state(first.request_state, expected_tool="rgis_test_pick")
    assert (
        state["v"] == 1 and state["tool"] == "rgis_test_pick" and state["issuedAt"] <= time.time()
    )
    second = await server.call(
        "rgis_test_pick",
        {},
        input_responses={"choice": {"action": "accept", "content": {"choice": "b"}}},
        request_state=first.request_state,
    )
    assert not second.is_error and second.payload["chosen"] == "b"


async def test_tampered_request_state_rejected(server: RgisServer, pick_tool: None) -> None:
    outcome = await server.call(
        "rgis_test_pick", {}, input_responses={"choice": {}}, request_state="garbage"
    )
    assert outcome.payload["error"]["code"] == "invalid_argument"


async def test_crash_becomes_internal_error_without_traceback(server: RgisServer) -> None:
    async def handler(args: PickIn, ctx: ToolContext) -> PickOut:
        raise RuntimeError("secret internals")

    register_tool(
        "rgis_test_crash",
        title="Crash",
        description="Crash. Next: none.",
        input_model=PickIn,
        output_model=PickOut,
        surface="core",
        endpoints=[],
    )(handler)
    try:
        outcome = await server.call("rgis_test_crash", {}, request_id="req-42")
    finally:
        unregister_tool("rgis_test_crash")
    error = outcome.payload["error"]
    assert error["code"] == "internal_error"
    assert error["details"]["correlationId"] == "req-42"
    assert "secret internals" not in str(outcome.payload)


def test_stdio_only_tools_hidden_over_http(make_server: Callable[..., RgisServer]) -> None:
    async def handler(args: PickIn, ctx: ToolContext) -> PickOut:
        return PickOut(chosen="x")

    register_tool(
        "rgis_test_local",
        title="L",
        description="L. Next: none.",
        input_model=PickIn,
        output_model=PickOut,
        surface="raster",
        endpoints=[],
        transports=("stdio",),
    )(handler)
    try:
        stdio = make_server()
        http = make_server(transport="http")
        assert "rgis_test_local" in [t.name for t in stdio.tools]
        assert "rgis_test_local" not in [t.name for t in http.tools]
        local = next(d for d in stdio.tool_definitions() if d.name == "rgis_test_local")
        assert local.meta is not None and local.meta["io.rgis-mcp/stdioOnly"] is True
    finally:
        unregister_tool("rgis_test_local")
