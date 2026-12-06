"""Conformance with the MCP 2026-07-28 stateless core (DESIGN.md D18).

Tool-surface checks run without a transport; wire checks drive the real
Streamable HTTP app (lifespan included) through an ASGI transport.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable, Iterator

import jsonschema
import pytest
from mcp.types import LATEST_PROTOCOL_VERSION
from pydantic import Field

from rgis_mcp.config import Config
from rgis_mcp.context import ToolContext
from rgis_mcp.errors import InputRequired
from rgis_mcp.models.common import RgisInput, ToolResultBase
from rgis_mcp.registry import SURFACES, get_registered_tools, register_tool, unregister_tool
from rgis_mcp.server import (
    JSON_SCHEMA_DIALECT,
    META_ENDPOINTS,
    META_SURFACE,
    META_UPSTREAM,
    TOOLS_LIST_TTL_MS,
    RgisServer,
)
from tests.helpers.asgi import AppHarness, mcp_headers, rpc

SERVER_INFO = "io.modelcontextprotocol/serverInfo"
#: Tools that write local files (stdio only, readOnlyHint false): rgis_get_raster_subset (v0.3).
WRITE_TOOLS = {"rgis_get_raster_subset"}
PROMPT_NAMES = [
    "rgis_find_data_for_place",
    "rgis_sample_vector_data",
    "rgis_imagery_for_area",
    "rgis_cite_datasets",
]


# ---------------------------------------------------------------------------
# Tool surface
# ---------------------------------------------------------------------------


def test_schemas_declare_and_satisfy_2020_12(server: RgisServer) -> None:
    for tool in server.tool_definitions():
        for schema in (tool.input_schema, tool.output_schema):
            assert schema is not None and schema["$schema"] == JSON_SCHEMA_DIALECT
            jsonschema.Draft202012Validator.check_schema(schema)


def test_annotations_meta_and_descriptions(server: RgisServer) -> None:
    for tool in server.tool_definitions():
        assert re.match(r"^rgis_[a-z][a-z0-9_]*$", tool.name)
        ann = tool.annotations
        assert ann is not None and ann.title
        assert None not in (
            ann.read_only_hint,
            ann.destructive_hint,
            ann.idempotent_hint,
            ann.open_world_hint,
        )
        assert ann.destructive_hint is False
        assert ann.read_only_hint is (tool.name not in WRITE_TOOLS)
        meta = tool.meta or {}
        assert meta[META_SURFACE] in SURFACES
        assert isinstance(meta[META_ENDPOINTS], list)
        assert tool.description and len(tool.description) <= 600
        assert re.search(r"Next: [^\n]+$", tool.description)


def test_tools_list_is_sorted_stable_and_bounded(server: RgisServer) -> None:
    first = [t.model_dump(by_alias=True, exclude_none=True) for t in server.tool_definitions()]
    second = [t.model_dump(by_alias=True, exclude_none=True) for t in server.tool_definitions()]
    assert first == second
    assert [t["name"] for t in first] == sorted(t["name"] for t in first)
    size = len(json.dumps({"tools": first}, separators=(",", ":")))
    assert size <= server.config.limits.tools_list_max_bytes, size


def test_input_models_accept_aliases_and_reject_unknowns(server: RgisServer) -> None:
    for spec in server.tools:
        assert spec.input_model.model_config.get("extra") == "forbid"
        assert spec.input_model.model_config.get("populate_by_name") is True


# ---------------------------------------------------------------------------
# Wire
# ---------------------------------------------------------------------------


class ElicitIn(RgisInput):
    note: str | None = Field(None, description="Ignored.")


class ElicitOut(ToolResultBase):
    choice: str


@pytest.fixture
def conformance_tool() -> Iterator[None]:
    async def handler(args: ElicitIn, ctx: ToolContext) -> ElicitOut:
        if ctx.elicited is None:
            if not ctx.elicitation_supported:
                return ElicitOut(choice="fallback")
            raise InputRequired(
                key="choice",
                message="Pick a colour",
                requested_schema={
                    "type": "object",
                    "properties": {"choice": {"type": "string", "enum": ["red", "blue"]}},
                    "required": ["choice"],
                },
                state={"field": "choice", "candidates": ["red", "blue"]},
            )
        answer = ctx.elicited.responses["choice"]
        content = answer.get("content", answer)
        if content["choice"] not in ctx.elicited.state["candidates"]:
            raise ValueError("stale candidate")
        return ElicitOut(choice=content["choice"])

    register_tool(
        "rgis_conformance_elicit",
        title="Conformance",
        description="Test only. Next: none.",
        input_model=ElicitIn,
        output_model=ElicitOut,
        surface="core",
        endpoints=[],
        supports_mrtr=True,
    )(handler)
    yield
    unregister_tool("rgis_conformance_elicit")


async def test_stateless_tools_list_with_cache_hint(http_server: RgisServer) -> None:
    async with AppHarness(http_server) as client:
        response, message = await rpc(client, "tools/list")
    assert response.status_code == 200
    assert "mcp-session-id" not in {k.lower() for k in response.headers}
    result = message["result"]
    assert result["ttlMs"] == TOOLS_LIST_TTL_MS and result["cacheScope"] == "public"


async def test_server_discover(http_server: RgisServer) -> None:
    async with AppHarness(http_server) as client:
        _, message = await rpc(client, "server/discover")
    result = message["result"]
    assert LATEST_PROTOCOL_VERSION in result["supportedVersions"]
    assert {"tools", "resources", "prompts"} <= set(result["capabilities"])
    text = result["instructions"]
    assert "rgis_search_datasets" in text and len(text) < 1200
    # every tool the instructions name is registered, and the named prompts exist
    registered = {s.name for s in get_registered_tools(transport="http", raster_enabled=False)}
    tools_part, prompt_part = text.split("Prompts:", 1)
    named = set(re.findall(r"rgis_\w+", tools_part))
    assert len(named) == 6 and named <= registered
    assert re.findall(r"rgis_\w+", prompt_part) == PROMPT_NAMES
    assert "GSToRE" in result["instructions"]
    assert result["cacheScope"] == "public" and result["ttlMs"] > 0


async def test_legacy_era_establishes_no_session(http_server: RgisServer) -> None:
    async with AppHarness(http_server) as client:
        response = await client.post(
            "/mcp",
            json={"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}},
            headers={
                "Content-Type": "application/json",
                "Accept": "application/json, text/event-stream",
            },
        )
    assert response.status_code == 200
    assert "mcp-session-id" not in {k.lower() for k in response.headers}


async def test_independent_requests_and_result_meta(http_server: RgisServer) -> None:
    async with AppHarness(http_server) as client:
        results = []
        for i in range(3):
            _, message = await rpc(
                client, "tools/call", {"name": "rgis_ping", "arguments": {}}, request_id=100 + i
            )
            results.append(message["result"])
    for result in results:
        assert result["resultType"] == "complete"
        assert result["structuredContent"]["pong"] == "ok"
        assert SERVER_INFO in result["_meta"] and META_UPSTREAM in result["_meta"]
        assert json.loads(result["content"][0]["text"]) == result["structuredContent"]


async def test_header_routing_is_enforced(http_server: RgisServer) -> None:
    async with AppHarness(http_server) as client:
        wrong_name, msg = await rpc(
            client,
            "tools/call",
            {"name": "rgis_ping", "arguments": {}},
            headers={"Mcp-Name": "rgis_get_dataset"},
        )
        wrong_method = await client.post(
            "/mcp",
            json={
                "jsonrpc": "2.0",
                "id": 1,
                "method": "tools/list",
                "params": {
                    "_meta": {
                        "io.modelcontextprotocol/protocolVersion": LATEST_PROTOCOL_VERSION,
                        "io.modelcontextprotocol/clientCapabilities": {},
                    }
                },
            },
            headers=mcp_headers("prompts/list"),
        )
    assert wrong_name.status_code == 400 and "does not match" in msg["error"]["message"]
    assert wrong_method.status_code == 400


async def test_protocol_version_errors(http_server: RgisServer) -> None:
    """Header/envelope mismatch is -32020; an unsupported version is -32022.

    (SDK 2.2.0 treats an *older* header, e.g. 2025-11-25, as the legacy era and
    serves it, so the mismatch case uses a modern header with another envelope.)
    """
    async with AppHarness(http_server) as client:
        mismatch_resp, mismatch = await rpc(
            client, "tools/list", meta={"io.modelcontextprotocol/protocolVersion": "2030-01-01"}
        )
        unsupported_resp, unsupported = await rpc(
            client,
            "tools/list",
            headers={"MCP-Protocol-Version": "2030-01-01"},
            meta={"io.modelcontextprotocol/protocolVersion": "2030-01-01"},
        )
    assert mismatch_resp.status_code == 400 and mismatch["error"]["code"] == -32020
    assert unsupported_resp.status_code == 400 and unsupported["error"]["code"] == -32022
    assert unsupported["error"]["data"]["supported"] == [LATEST_PROTOCOL_VERSION]


async def test_host_allow_list(make_server: Callable[..., RgisServer], config: Config) -> None:
    cfg = config.model_copy(deep=True)
    cfg.server.public_base_url = "https://rgis.example.test"
    server = make_server(transport="http", config=cfg)
    async with AppHarness(server, base_url="http://rgis.example.test") as client:
        ok, _ = await rpc(client, "tools/list")
        forged, _ = await rpc(client, "tools/list", headers={"Host": "attacker.example"})
    assert ok.status_code == 200 and forged.status_code == 421


async def test_resources_and_prompts_over_http(http_server: RgisServer) -> None:
    async with AppHarness(http_server) as client:
        _, resources = await rpc(client, "resources/list")
        _, prompts = await rpc(client, "prompts/list")
        _, templates = await rpc(client, "resources/templates/list")
        _, prompt = await rpc(
            client,
            "prompts/get",
            {"name": "rgis_find_data_for_place", "arguments": {"place": "Zuni", "topic": "roads"}},
        )
        _, missing = await rpc(client, "resources/read", {"uri": "rgis://guide/nope"})
        _, guide = await rpc(client, "resources/read", {"uri": "rgis://guide/agent-workflow"})
        _, status = await rpc(client, "resources/read", {"uri": "rgis://reference/endpoint-status"})
    assert [r["uri"] for r in resources["result"]["resources"]] == [
        "rgis://guide/agent-workflow",
        "rgis://guide/data-policy",
        "rgis://guide/ogc-cookbook",
        "rgis://reference/categories",
        "rgis://reference/counties",
        "rgis://reference/endpoint-status",
        "rgis://reference/plss",
        "rgis://reference/search-parameters",
        "rgis://reference/stac-profile",
        "rgis://reference/themes",
        "rgis://reference/tribal-areas",
    ]
    assert guide["result"]["contents"][0]["mimeType"] == "text/markdown"
    assert status["result"]["contents"][0]["mimeType"] == "application/json"
    assert status["result"]["ttlMs"] == 60_000
    assert [p["name"] for p in prompts["result"]["prompts"]] == PROMPT_NAMES
    assert [a["name"] for a in prompts["result"]["prompts"][0]["arguments"]] == ["place", "topic"]
    assert templates["result"]["resourceTemplates"][0]["uriTemplate"] == ("rgis://dataset/{uuid}")
    text = prompt["result"]["messages"][0]["content"]["text"]
    assert "Zuni" in text and "roads" in text and "rgis_get_dataset" in text
    assert missing["error"]["code"] == -32602 and missing["error"]["data"]["code"] == "not_found"


async def test_mrtr_round_trip_over_http(http_server: RgisServer, conformance_tool: None) -> None:
    caps = {"io.modelcontextprotocol/clientCapabilities": {"elicitation": {"form": {}}}}
    async with AppHarness(http_server) as client:
        _, first = await rpc(
            client, "tools/call", {"name": "rgis_conformance_elicit", "arguments": {}}, meta=caps
        )
        result = first["result"]
        assert result["resultType"] == "input_required"
        request = result["inputRequests"]["choice"]
        assert request["method"] == "elicitation/create" and request["params"]["mode"] == "form"
        _, second = await rpc(
            client,
            "tools/call",
            {
                "name": "rgis_conformance_elicit",
                "arguments": {},
                "inputResponses": {"choice": {"action": "accept", "content": {"choice": "blue"}}},
                "requestState": result["requestState"],
            },
            meta=caps,
        )
        _, tampered = await rpc(
            client,
            "tools/call",
            {
                "name": "rgis_conformance_elicit",
                "arguments": {},
                "inputResponses": {"choice": {"action": "accept", "content": {"choice": "blue"}}},
                "requestState": "dGFtcGVyZWQ",
            },
            meta=caps,
        )
        _, no_caps = await rpc(
            client, "tools/call", {"name": "rgis_conformance_elicit", "arguments": {}}
        )
    assert second["result"]["structuredContent"]["choice"] == "blue"
    assert tampered["result"]["isError"] is True
    assert tampered["result"]["structuredContent"]["error"]["code"] == "invalid_argument"
    assert no_caps["result"]["structuredContent"]["choice"] == "fallback"


def test_session_manager_is_stateless(http_server: RgisServer) -> None:
    from rgis_mcp.transport.streamable_http import build_http_app

    app = build_http_app(http_server)
    manager = app.state.mcp_server.session_manager
    assert manager is not None and manager.stateless is True
