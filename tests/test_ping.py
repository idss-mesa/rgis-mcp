"""``rgis_ping`` offline and with a mocked GSToRE answer."""

from __future__ import annotations

import json
from collections.abc import Callable

import httpx

from rgis_mcp.config import Config
from rgis_mcp.server import RgisServer
from tests.helpers import call_ok


async def test_ping_offline(server: RgisServer) -> None:
    payload = await call_ok(server, "rgis_ping")
    assert payload["pong"] == "ok" and "rgis_search_datasets" in payload["tools"]
    assert "rgis_get_dataset" in payload["plannedTools"]
    assert "rgis_search_datasets" not in payload["plannedTools"]
    assert payload["source"]["backend"] == "local" and "upstream" not in payload


async def test_ping_check_api_ok(make_server: Callable[..., RgisServer]) -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json={"total": 956, "results": [], "subtotal": 0})

    payload = await call_ok(make_server(handler=handler), "rgis_ping", {"check_api": True})
    assert payload["upstream"]["ok"] is True and payload["upstream"]["vectorDatasets"] == 956
    assert len(seen) == 1 and seen[0].method == "GET"
    params = dict(seen[0].url.params)
    assert params["version"] == "3" and params["taxonomy"] == "vector" and params["limit"] == "1"
    assert seen[0].headers["user-agent"].startswith("rgis-mcp/")


async def test_ping_check_api_520_is_sanitized(make_server: Callable[..., RgisServer]) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(520, text="<pre>SearchPhaseExecutionException 10.1.2.3:9300</pre>")

    payload = await call_ok(make_server(handler=handler), "rgis_ping", {"checkApi": True})
    upstream = payload["upstream"]
    assert upstream["ok"] is False and upstream["error"]["code"] == "upstream_error"
    text = json.dumps(payload)
    assert "SearchPhaseExecution" not in text and "10.1.2.3" not in text


async def test_ping_check_api_transport_error(make_server: Callable[..., RgisServer]) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectTimeout("boom", request=request)

    payload = await call_ok(make_server(handler=handler), "rgis_ping", {"check_api": True})
    assert payload["upstream"]["error"]["code"] == "upstream_unavailable"


async def test_ping_check_api_drift(make_server: Callable[..., RgisServer]) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"results": []})

    payload = await call_ok(make_server(handler=handler), "rgis_ping", {"check_api": True})
    assert payload["upstream"]["error"]["code"] == "upstream_error"


async def test_ping_check_api_decode(make_server: Callable[..., RgisServer]) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, text="<html>not json</html>")

    payload = await call_ok(make_server(handler=handler), "rgis_ping", {"check_api": True})
    assert payload["upstream"]["error"]["code"] == "upstream_error"


async def test_unknown_argument_is_actionable(server: RgisServer) -> None:
    outcome = await server.call("rgis_ping", {"nope": 1})
    assert outcome.is_error and outcome.payload["error"]["code"] == "invalid_argument"
    assert "check_api" in outcome.payload["error"]["message"]


async def test_user_agent_suffix_is_sent(
    make_server: Callable[..., RgisServer], config: Config
) -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json={"total": 1, "results": []})

    cfg = config.model_copy(deep=True)
    cfg.upstream.user_agent_suffix = "contact:\nops@example.org"
    await call_ok(make_server(config=cfg, handler=handler), "rgis_ping", {"check_api": True})
    assert seen[0].headers["user-agent"].endswith(" contact: ops@example.org")


async def test_endpoint_refused_is_mapped_not_internal_error(server: RgisServer) -> None:
    from pydantic import Field

    from rgis_mcp.context import ToolContext
    from rgis_mcp.gstore.endpoints import EndpointRefused
    from rgis_mcp.models.common import RgisInput, ToolResultBase
    from rgis_mcp.registry import register_tool, unregister_tool

    class In(RgisInput):
        x: str | None = Field(None)

    class Out(ToolResultBase):
        y: str

    async def handler(args: In, ctx: ToolContext) -> Out:
        raise EndpointRefused("host 'evil.example' is not allow-listed")

    register_tool(
        "rgis_test_refused",
        title="R",
        description="R. Next: none.",
        input_model=In,
        output_model=Out,
        surface="core",
        endpoints=[],
    )(handler)
    try:
        outcome = await server.call("rgis_test_refused", {})
    finally:
        unregister_tool("rgis_test_refused")
    assert outcome.payload["error"]["code"] == "upstream_forbidden"
