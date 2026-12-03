"""Offline checks of the live guard (``conftest.py``); these run in the hermetic suite.

The guard wraps the fixture router instead of the real transport, so nothing here reaches
GSToRE. The scenarios replay what a transient 503 does to the nightly run: the client
retries a metadata request once (D9), which repeats a URL. That must not fail a test whose
distinct requests stay within its plan, while the hard session cap of 12 still holds.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from pathlib import Path

import httpx
import pytest

from rgis_mcp.config import Config
from rgis_mcp.server import RgisServer, create_server
from tests.fixture_router import FixtureRouter, Reply
from tests.live.conftest import (
    MAX_REQUESTS,
    UA_SUFFIX,
    GuardTransport,
    LiveGuardError,
    Sent,
    budget_problem,
    summary_lines,
)
from tests.live.test_live import PLAN, check_search_version

SEARCH = "https://gstore.unm.edu/apps/rgis/search/datasets.json"


@pytest.fixture
def guard(router: FixtureRouter) -> GuardTransport:
    return GuardTransport(router.transport)


@pytest.fixture
async def guarded(guard: GuardTransport, tmp_path: Path) -> AsyncIterator[RgisServer]:
    config = Config.model_validate(
        {
            "cache": {"disk_dir": str(tmp_path / "cache")},
            "upstream": {
                "user_agent_suffix": UA_SUFFIX,
                "requests_per_second": 5,
                "burst": 10,
                "backoff_base_s": 0,
            },
            "catalog": {"index_refresh": False},
        }
    )
    server = create_server(config, transport="stdio", http_transport=guard)
    try:
        yield server
    finally:
        await server.aclose()


async def test_a_retried_ping_keeps_to_its_plan(
    guarded: RgisServer, guard: GuardTransport, router: FixtureRouter
) -> None:
    guard.current_test = "test_ping_reaches_search"
    router.inject(Reply(503, b"busy", "text/plain"))
    outcome = await guarded.call("rgis_ping", {"check_api": True})
    assert outcome.payload["upstream"]["ok"], outcome.payload
    used = guard.by_test("test_ping_reaches_search")
    assert [s.status for s in used] == [503, 200] and used[0].url == used[1].url
    assert (
        budget_problem("test_ping_reaches_search", PLAN["test_ping_reaches_search"], used) is None
    )
    lines = summary_lines(guard)
    assert lines[0] == "test_ping_reaches_search: 2 (1 retry)"
    assert lines[1].endswith(used[0].url) and lines[2].endswith(f"{used[0].url} [retry]")
    assert lines[-1] == f"total: 2 of {MAX_REQUESTS} (1 retry)"


async def test_a_retried_text_search_still_checks_version_3(
    guarded: RgisServer, guard: GuardTransport, router: FixtureRouter
) -> None:
    guard.current_test = "test_text_search"
    router.inject(Reply(503, b"busy", "text/plain"))
    outcome = await guarded.call("rgis_search_datasets", {"query": "lidar", "limit": 2})
    assert not outcome.is_error, outcome.payload
    used = guard.by_test("test_text_search")
    assert len(used) == 2
    check_search_version(used)  # was `[sent] = ...`, a ValueError on any retry
    assert budget_problem("test_text_search", PLAN["test_text_search"], used) is None


def test_check_search_version_flags_every_search() -> None:
    good = Sent("t", "GET", f"{SEARCH}?limit=2&query=lidar&version=3", 200)
    bad = Sent("t", "GET", f"{SEARCH}?limit=2&query=lidar", 200)
    check_search_version([good, good])
    with pytest.raises(AssertionError, match="D3: search sent without version=3"):
        check_search_version([good, bad])
    with pytest.raises(AssertionError, match=r"no search/datasets\.json request"):
        check_search_version([])


def test_distinct_urls_over_the_plan_fail_and_name_a_possible_redirect() -> None:
    used = [
        Sent("t", "GET", f"{SEARCH}?version=3", 301),
        Sent("t", "GET", "https://rgis.unm.edu/gstore/search/datasets.json?version=3", 200),
    ]
    problem = budget_problem("t", 1, used)
    assert problem is not None
    assert "2 distinct upstream requests" in problem and "planned 1" in problem
    assert "redirect hop (E2" in problem
    # Same URL twice is a retry, and a different method is a different request.
    assert budget_problem("t", 1, [used[0], used[0]]) is None
    assert budget_problem("t", 1, [used[0], Sent("t", "HEAD", used[0].url)]) is not None


async def test_the_session_cap_refuses_request_13_before_it_is_sent() -> None:
    reached: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        reached.append(str(request.url))
        return httpx.Response(200, json={"total": 0, "results": []})

    guard = GuardTransport(httpx.MockTransport(handler))
    url = f"{SEARCH}?limit=1&version=3"
    headers = {"user-agent": f"rgis-mcp/0 {UA_SUFFIX}"}
    async with httpx.AsyncClient(transport=guard) as client:
        for _ in range(MAX_REQUESTS):
            assert (await client.get(url, headers=headers)).status_code == 200
        with pytest.raises(LiveGuardError, match="would be request 13"):
            await client.get(url, headers=headers)
    assert len(reached) == MAX_REQUESTS and len(guard.sent) == MAX_REQUESTS
    assert guard.violations and "over the session budget of 12" in guard.violations[0]
