"""M1 resources, rgis_ping health, and the fixture tooling rules."""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path

import httpx
import pytest

from rgis_mcp import resources
from rgis_mcp.config import Config
from rgis_mcp.errors import ToolError
from rgis_mcp.server import RgisServer
from scripts import record_fixtures as rf
from scripts import snapshot_static as ss
from tests.fixture_router import FixtureRouter, Reply, load_manifest
from tests.helpers import call_ok

# --------------------------------------------------------------------------- resources


def test_resource_list() -> None:
    uris = [str(r.uri) for r in resources.list_resources()]
    assert uris == [
        "rgis://guide/agent-workflow",
        "rgis://reference/counties",
        "rgis://reference/endpoint-status",
        "rgis://reference/search-parameters",
        "rgis://reference/themes",
        "rgis://reference/tribal-areas",
    ]
    assert resources.list_resource_templates() == []


async def test_agent_workflow_guide(server: RgisServer) -> None:
    content = await resources.read_resource(
        "rgis://guide/agent-workflow", server.tool_context("resources/read"), server=server
    )
    assert content.mime_type == "text/markdown" and "rgis_ping" in content.text


async def test_endpoint_status(server: RgisServer) -> None:
    content = await resources.read_resource(
        "rgis://reference/endpoint-status", server.tool_context("resources/read"), server=server
    )
    doc = json.loads(content.text)
    routes = {i["route"] for i in doc["knownIssues"]}
    assert "search/tileindexes.json" in routes and "search/datasets.json" in routes
    assert doc["breakers"] == [] and doc["rateLimit"]["maxRequestsPerCall"] == 8
    assert doc["breakerPolicy"] == {"failuresToOpen": 3, "cooldownSeconds": 120.0}
    assert content.ttl_ms == resources.STATUS_TTL_MS
    assert set(doc["cache"]) == {
        "entries",
        "hits",
        "misses",
        "staleServed",
        "diskHits",
        "disk",
        "families",
        "oldestAgeS",
    }


async def test_unknown_resource_suggests(server: RgisServer) -> None:
    with pytest.raises(ToolError) as info:
        await resources.read_resource(
            "rgis://guide/agent-workflo", server.tool_context("x"), server=server
        )
    assert info.value.code == "not_found"
    assert info.value.details["didYouMean"] == ["rgis://guide/agent-workflow"]


# --------------------------------------------------------------------------- ping health


async def test_ping_reports_health_and_budget(make_server: Callable[..., RgisServer]) -> None:
    router = FixtureRouter()
    server = make_server(handler=router.handle)
    outcome = await server.call("rgis_ping", {"check_api": True})
    payload = outcome.payload
    assert payload["upstream"]["ok"] is True and payload["upstream"]["vectorDatasets"] == 956
    health = payload["health"]
    assert health["rateLimit"] == {
        "requestsPerSecond": 1.0,
        "burst": 3,
        "maxRequestsPerCall": 8,
    }
    assert health["breakers"] == [{"family": "search", "state": "closed", "consecutiveFailures": 0}]
    assert health["cache"]["disk"] is True
    assert outcome.stats.as_meta() == {
        "requests": 1,
        "cacheHits": 0,
        "backend": "gstore",
        "maxRequests": 8,
    }
    # check_api never answers from the cache.
    again = await server.call("rgis_ping", {"check_api": True})
    assert again.stats.requests == 1 and len(router.calls) == 2
    assert not router.unexpected


async def test_ping_reports_an_open_breaker(
    make_server: Callable[..., RgisServer], config: Config
) -> None:
    cfg = config.model_copy(deep=True)
    cfg.upstream.backoff_base_s = 0.0

    def down(request: httpx.Request) -> httpx.Response:
        return httpx.Response(503, text="busy")

    server = make_server(handler=down, config=cfg)
    for _ in range(2):
        payload = await call_ok(server, "rgis_ping", {"check_api": True})
        assert payload["upstream"]["ok"] is False
    payload = await call_ok(server, "rgis_ping", {"check_api": True})
    assert payload["upstream"]["error"]["code"] == "upstream_unavailable"
    [breaker] = payload["health"]["breakers"]
    assert breaker["state"] == "open" and breaker["retryAfterS"] is not None


# --------------------------------------------------------------------------- fixtures


def test_committed_fixtures_pass_the_check() -> None:
    assert rf.check() == []


def test_every_scenario_is_recorded() -> None:
    recorded = set(load_manifest())
    missing = [k for k in rf.scenario_keys() if k not in recorded]
    assert missing == []
    assert any(k.startswith("HEAD ") for k in recorded)


def test_scenarios_stay_within_budget_and_allow_list() -> None:
    keys = list(rf.scenario_keys())
    assert len(keys) + 1 <= rf.MAX_REQUESTS
    assert all(rf._allowed(k) for k in keys)
    assert all("version=3" in k for k in keys if "search/datasets.json" in k)


def test_check_catches_leaks_and_strays(tmp_path: Path) -> None:
    (tmp_path / "search").mkdir()
    leaked = tmp_path / "search" / "x_520.txt"
    leaked.write_text(
        "shardFailures {[abcdefghijklmnopqrstuv][gstore][1]: inet[/10.0.0.1:9300]", "utf-8"
    )
    (tmp_path / "stray.json").write_text("{}", "utf-8")
    (tmp_path / "big.json").write_text("x" * (rf.MAX_FIXTURE_BYTES + 1), "utf-8")
    entries = [
        {"key": "GET gstore.unm.edu/apps/rgis/x", "status": 520, "file": "search/x_520.txt"},
        {"key": "POST gstore.unm.edu/apps/rgis/x", "status": 200},
        {"key": "GET example.org/x", "status": 200, "file": "missing.json"},
    ]
    (tmp_path / "manifest.json").write_text(json.dumps(entries), "utf-8")
    problems = "\n".join(rf.check(tmp_path))
    assert "upstream leak" in problems and "shardFailures" in problems
    assert "not an allow-listed GET/HEAD: POST" in problems
    assert "not an allow-listed GET/HEAD: GET example.org" in problems
    assert "missing.json is missing" in problems
    assert "stray.json: not referenced" in problems
    assert f"big.json: {rf.MAX_FIXTURE_BYTES + 1} bytes > {rf.MAX_FIXTURE_BYTES}" in problems


def test_check_enforces_the_total_size(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    (tmp_path / "a.json").write_text("{}" * 50, "utf-8")
    entries = [{"key": "GET gstore.unm.edu/apps/rgis/a.json", "status": 200, "file": "a.json"}]
    (tmp_path / "manifest.json").write_text(json.dumps(entries), "utf-8")
    assert rf.check(tmp_path) == []
    monkeypatch.setattr(rf, "MAX_TOTAL_BYTES", 50)
    assert any("fixtures total" in p for p in rf.check(tmp_path))


def test_transform_sanitizes_errors_and_cuts_descriptions() -> None:
    body, note = rf.transform(
        520, "text/html", b"<h1>520</h1> inet[/10.1.2.3:9300] /geodata/x/y.tif"
    )
    assert note and b"10.1.2.3" not in body and b"/geodata/" not in body
    payload = {"results": [{"description": "d" * 1000}]}
    body, note = rf.transform(200, "application/json", json.dumps(payload).encode())
    assert note and len(json.loads(body)["results"][0]["description"]) == rf.DESC_CHARS + 1
    png = b"\x89PNG\r\n\x1a\n"
    assert rf.transform(200, "image/png", png) == (png, None)
    assert rf.transform(200, "application/json", b"{bad") == (b"{bad", None)


def test_fixture_names() -> None:
    key = "GET gstore.unm.edu/apps/rgis/datasets/u/services/ogc/wfs?REQUEST=GetFeature&x=1"
    name = rf.fixture_name(key, 200, "application/xml")
    assert name.startswith("wfs/wfs_GetFeature_200_") and name.endswith(".xml")
    assert rf.fixture_name("GET gstore.unm.edu/apps/rgis/folders.json", 200, None).startswith(
        "folders/"
    )


def test_router_refuses_off_list_and_bodies() -> None:
    router = FixtureRouter(manifest={})
    with pytest.raises(AssertionError):
        router.handle(httpx.Request("GET", "https://example.org/x"))
    with pytest.raises(AssertionError):
        router.handle(httpx.Request("POST", "https://gstore.unm.edu/apps/rgis/x"))
    with pytest.raises(AssertionError):
        router.handle(httpx.Request("GET", "https://gstore.unm.edu/apps/rgis/unknown.json"))
    assert len(router.unexpected) == 3
    router.add("GET gstore.unm.edu/apps/rgis/a.json", Reply.json({"ok": True}))
    response = router.handle(httpx.Request("GET", "https://gstore.unm.edu/apps/rgis/a.json"))
    assert response.json() == {"ok": True}


def test_bundled_snapshots_are_well_formed() -> None:
    assert ss.check() == []
    counties = json.loads(ss.snapshot_path("counties").read_text("utf-8"))
    names = {row["text"] for row in counties["data"]["results"]}
    assert len(names) == 33 and {"Bernalillo", "Dona Ana", "Mckinley"} <= names


def test_snapshot_shape_checks() -> None:
    assert ss._check_folders({"children": []}) == ["folders: only 1 nodes"]
    assert ss._check_folders([]) != []
    assert ss._check_categories({"results": []}) != []
    assert ss._check_categories({"results": [{"id": 1}]}) != []
    assert ss._check_counties({"results": [{"box": [1, 1, 0, 0]}] * 33}) != []
    assert ss._check_counties({"results": []}) != []


@pytest.mark.parametrize(
    ("uri", "key", "count"),
    [
        ("rgis://reference/themes", "folders", 365),
        ("rgis://reference/counties", "counties", 33),
        ("rgis://reference/tribal-areas", "areas", 38),
    ],
)
async def test_reference_documents(server: RgisServer, uri: str, key: str, count: int) -> None:
    content = await resources.read_resource(
        uri, server.tool_context("resources/read"), server=server
    )
    doc = json.loads(content.text)
    assert content.mime_type == "application/json" and len(doc[key]) == count
    assert doc["retrieved"] and content.ttl_ms == resources.STATIC_TTL_MS


async def test_tribal_reference_lists_variants(server: RgisServer) -> None:
    content = await resources.read_resource(
        "rgis://reference/tribal-areas", server.tool_context("resources/read"), server=server
    )
    doc = json.loads(content.text)
    ohkay = next(a for a in doc["areas"] if a["short"] == "Ohkay Owingeh")
    assert "san juan" in ohkay["variants"] and "sovereignty" in doc["note"]


async def test_search_parameters_and_index_status(server: RgisServer) -> None:
    ctx = server.tool_context("resources/read")
    guide = await resources.read_resource("rgis://reference/search-parameters", ctx, server=server)
    assert "gstore+filter" in guide.text and guide.mime_type == "text/markdown"
    status = json.loads(
        (await resources.read_resource("rgis://reference/endpoint-status", ctx, server=server)).text
    )
    assert status["index"]["source"] == "snapshot" and status["index"]["records"] > 1900


async def test_server_background_index(make_server: Callable[..., RgisServer]) -> None:
    on = make_server()
    on.start_background()
    assert on.index._task is not None and not on.index._task.done()
    await on.aclose()
    assert on.index._task is None
    off = make_server(
        config=Config.model_validate(
            {"catalog": {"index_refresh": False}, "cache": {"enabled": False}}
        )
    )
    off.start_background()
    assert off.index._task is None
