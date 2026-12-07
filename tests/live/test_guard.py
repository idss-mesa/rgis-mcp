"""Offline checks of the live guard (``conftest.py``); these run in the hermetic suite.

The guard wraps the fixture router instead of the real transport, so nothing here reaches
GSToRE. The scenarios replay what a transient 503 does to the nightly run: the client
retries a metadata request once (D9), which repeats a URL. That must not fail a test whose
distinct requests stay within its plan, while the hard session cap of 12 still holds.

The outage scenarios replay the 2026-12-04 nightly, when GSToRE answered 503 on every
route: the ping test records the outage, every later test skips before sending anything,
and the session fails once at the end with one message naming the status, never DRIFT.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from pathlib import Path

import httpx
import pytest

from rgis_mcp.config import GSTORE_BASE_URL, Config
from rgis_mcp.server import RgisServer, create_server
from tests.fixture_router import VECTOR_UUID, FixtureRouter, Reply, key_for
from tests.live import conftest as live
from tests.live import test_live as live_tests
from tests.live.conftest import (
    MAX_REQUESTS,
    OUTAGE,
    UA_SUFFIX,
    GuardTransport,
    LiveGuardError,
    Sent,
    begin_live_test,
    budget_problem,
    distinct_requests,
    end_live_test,
    outage_gate,
    summary_lines,
    upstream_failure,
)
from tests.live.test_live import ABQ, COUNTY_UUID, PLAN, check_search_version

BASE = GSTORE_BASE_URL  # the default base, which the live session server uses
SEARCH = BASE + "search/datasets.json"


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


# ---------------------------------------------------------------------------- outages

PING = "test_ping_reaches_search"
BUSY = Reply(503, b"Service Unavailable: scheduled maintenance", "text/plain")


def test_only_network_errors_429_and_502_to_504_are_outages_on_their_own() -> None:
    url = f"{SEARCH}?version=3"
    assert upstream_failure([Sent("t", "GET", url, 200)]) is None
    # A retry that recovered is not an outage; a 4xx is drift territory, not an outage.
    assert upstream_failure([Sent("t", "GET", url, 503), Sent("t", "GET", url, 200)]) is None
    assert upstream_failure([Sent("t", "GET", url, 404)]) is None
    for status in (429, 502, 503, 504):
        assert upstream_failure([Sent("t", "GET", url, status)]) == f"HTTP {status} from GET {url}"
    broken = Sent("t", "GET", url, error="ConnectTimeout")
    assert upstream_failure([broken]) == f"network error (ConnectTimeout) on GET {url}"
    # GSToRE's behaviour statuses: an unknown uuid's 500, a rejected parameter's 520
    # (RESEARCH.md, E15, E25). Drift, not an outage, while the health probe answers...
    services = BASE + f"datasets/{COUNTY_UUID}/services.json"
    for status in (500, 501, 505, 520):
        assert upstream_failure([Sent("t", "GET", services, status)]) is None
        # ...and an outage once the probe failed too.
        assert (
            upstream_failure([Sent("t", "GET", services, status)], probe_failed=True)
            == f"HTTP {status} from GET {services}"
        )


def test_a_failed_search_probe_turns_a_later_5xx_into_an_outage() -> None:
    services = BASE + f"datasets/{COUNTY_UUID}/services.json"
    county = "test_county_record_and_fgdc"
    healthy = GuardTransport(httpx.MockTransport(lambda r: httpx.Response(200)))
    healthy.sent = [
        Sent(PING, "GET", f"{SEARCH}?limit=1&version=3", 200),
        Sent(county, "GET", services, 520),
    ]
    assert not healthy.probe_failed() and healthy.failure_in(county) is None
    failing = GuardTransport(healthy.inner)
    failing.sent = [Sent(PING, "GET", f"{SEARCH}?limit=1&version=3", 500)]
    # A 500 on the probe itself is the outage (search is a service-wide family).
    assert failing.probe_failed()
    assert failing.failure_in(PING) == f"HTTP 500 from GET {SEARCH}?limit=1&version=3"
    failing.sent.append(Sent(county, "GET", services, 520))
    assert failing.failure_in(county) == f"HTTP 520 from GET {services}"
    # Another test's search, or a non-search request in the probe test, is not the probe.
    other = GuardTransport(healthy.inner)
    other.sent = [
        Sent("test_text_search", "GET", f"{SEARCH}?query=x&version=3", 500),
        Sent(PING, "GET", services, 500),
    ]
    assert not other.probe_failed()


async def test_a_500_on_services_json_is_drift_and_a_budget_failure_not_an_outage(
    guarded: RgisServer,
    guard: GuardTransport,
    router: FixtureRouter,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The finding's replay: a retired county uuid answers 500 on services.json.

    The fallbacks run (a uuid search), the test fails as DRIFT (E12) and the plan overrun
    fails it too; nothing is recorded as an outage and later tests still run.
    """
    test = "test_county_record_and_fgdc"
    router.add(
        key_for("GET", BASE + f"datasets/{VECTOR_UUID}/services.json"),
        Reply(500, b"<html><body>Internal Server Error</body></html>", "text/html"),
    )
    monkeypatch.setattr(live_tests, "COUNTY_UUID", VECTOR_UUID)
    monkeypatch.setattr(live, "_GUARDS", [guard])
    guard.sent = [Sent(PING, "GET", f"{SEARCH}?limit=1&version=3", 200)]  # a healthy probe
    begin_live_test(guard, test, PLAN)
    try:
        with pytest.raises(pytest.fail.Exception, match=r"^DRIFT \(E12\): services\.json"):
            await live_tests.test_county_record_and_fgdc(guarded)
    except pytest.skip.Exception as exc:  # pragma: no cover - the old classification
        pytest.fail(f"a lone 500 was skipped as an outage: {exc}")
    assert guard.outage is None and guard.outage_test is None
    used = guard.by_test(test)
    assert used[0].status == 500 and len(distinct_requests(used)) > PLAN[test]
    with pytest.raises(AssertionError, match=f"planned {PLAN[test]}"):
        end_live_test(guard, test, PLAN)
    assert guard.outage is None and guard.outage_notes == []
    begin_live_test(guard, "test_county_map", PLAN)  # not skipped
    assert guard.skipped == [] and guard.current_test == "test_county_map"


async def test_a_lone_520_on_a_map_is_not_an_outage(
    guarded: RgisServer, guard: GuardTransport, router: FixtureRouter
) -> None:
    """A MapServer 520 "Invalid ..." page on a per-dataset route reaches the drift checks."""
    guard.sent = [Sent(PING, "GET", f"{SEARCH}?limit=1&version=3", 200)]
    guard.current_test = "test_county_map"
    router.inject(Reply(520, b"<html>Invalid SRS</html>", "text/html"), times=3)
    await guarded.call("rgis_render_map", {"uuid": VECTOR_UUID, "bbox": ABQ})
    try:
        outage_gate(guard, "test_county_map")
    except pytest.skip.Exception as exc:  # pragma: no cover - the old classification
        pytest.fail(f"a lone 520 was skipped as an outage: {exc}")
    assert guard.outage is None
    assert any(s.status == 520 for s in guard.by_test("test_county_map"))


async def test_a_503_at_ping_is_an_outage_not_drift(
    guarded: RgisServer, guard: GuardTransport, router: FixtureRouter
) -> None:
    router.inject(BUSY, times=2)  # the request and the client's one retry (D9)
    begin_live_test(guard, PING, PLAN)
    outcome = await guarded.call("rgis_ping", {"check_api": True})
    assert not outcome.is_error and outcome.payload["upstream"]["ok"] is False
    with pytest.raises(pytest.skip.Exception) as skipped:
        outage_gate(guard, PING)
    reason = str(skipped.value)
    assert reason.startswith(f"{OUTAGE}: HTTP 503 from GET {SEARCH}") and "DRIFT" not in reason
    assert guard.outage_test == PING and len(guard.sent) == 2
    end_live_test(guard, PING, PLAN)  # 1 distinct request plus its retry: within plan
    assert guard.outage_notes == [] and guard.violations == []


async def test_after_an_outage_every_later_test_skips_without_a_request(
    guarded: RgisServer, guard: GuardTransport, router: FixtureRouter
) -> None:
    router.inject(BUSY, times=2)
    begin_live_test(guard, PING, PLAN)
    await guarded.call("rgis_ping", {"check_api": True})
    with pytest.raises(pytest.skip.Exception):
        outage_gate(guard, PING)
    end_live_test(guard, PING, PLAN)
    later = [name for name in PLAN if name != PING]
    for name in later:
        with pytest.raises(pytest.skip.Exception, match=f"^{OUTAGE}: HTTP 503"):
            begin_live_test(guard, name, PLAN)
    assert guard.skipped == later
    assert len(guard.sent) == 2 and len(router.calls) == 2  # 2 requests instead of 12
    message = guard.outage_message()
    assert message.startswith(f"{OUTAGE}: GSToRE is failing, this is not drift: HTTP 503")
    assert f"{len(later)} later live tests skipped" in message and "2 of 12" in message


async def test_a_request_after_the_outage_is_refused_and_the_tool_degrades(
    guarded: RgisServer, guard: GuardTransport, router: FixtureRouter
) -> None:
    guard.record_outage(PING, f"HTTP 503 from GET {SEARCH}")
    guard.current_test = "test_county_map"
    outcome = await guarded.call("rgis_render_map", {"uuid": COUNTY_UUID, "bbox": ABQ})
    # LiveGuardError is an httpx.TransportError: a failed transfer, not internal_error.
    assert outcome.is_error and outcome.payload["error"]["code"] != "internal_error"
    assert outcome.payload["error"]["code"].startswith("upstream_")
    assert router.calls == [] and guard.sent == []
    assert guard.violations and "after the upstream outage was recorded" in guard.violations[0]


async def test_a_guard_refusal_is_a_transport_error() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise AssertionError("must not be reached")

    guard = GuardTransport(httpx.MockTransport(handler), limit=0)
    async with httpx.AsyncClient(transport=guard) as client:
        with pytest.raises(httpx.TransportError) as info:
            await client.get(f"{SEARCH}?version=3", headers={"user-agent": f"x {UA_SUFFIX}"})
    assert isinstance(info.value, LiveGuardError)


async def test_a_network_error_at_ping_is_an_outage(tmp_path: Path) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("connection refused", request=request)

    guard = GuardTransport(httpx.MockTransport(handler))
    config = Config.model_validate(
        {
            "cache": {"disk_dir": str(tmp_path / "cache")},
            "upstream": {"user_agent_suffix": UA_SUFFIX, "backoff_base_s": 0},
            "catalog": {"index_refresh": False},
        }
    )
    server = create_server(config, transport="stdio", http_transport=guard)
    try:
        begin_live_test(guard, PING, PLAN)
        outcome = await server.call("rgis_ping", {"check_api": True})
    finally:
        await server.aclose()
    assert outcome.payload["upstream"]["error"]["code"] == "upstream_unavailable"
    with pytest.raises(pytest.skip.Exception, match=r"network error \(ConnectError\)"):
        outage_gate(guard, PING)
    assert [s.error for s in guard.sent] == ["ConnectError", "ConnectError"]
    assert summary_lines(guard)[1].startswith("    ConnectError GET ")


def test_a_plan_overrun_in_the_outage_test_is_a_note_not_a_second_failure() -> None:
    guard = GuardTransport(httpx.MockTransport(lambda r: httpx.Response(200)))
    test = "test_county_record_and_fgdc"
    record = BASE + f"datasets/{COUNTY_UUID}/"
    guard.sent = [
        Sent(test, "GET", record + "services.json", 503),
        Sent(test, "GET", record + "services.json", 503),
        Sent(test, "GET", record + "metadata/FGDC-STD-001-1998.xml", 503),
        Sent(test, "GET", record + "metadata/ISO-19115:2003.xml", 503),
    ]
    end_live_test(guard, test, PLAN)
    assert guard.outage_test == test and len(guard.outage_notes) == 1
    assert "3 distinct upstream requests" in guard.outage_notes[0]
    # Without an outage the same overrun still fails the test.
    clean = GuardTransport(guard.inner)
    clean.sent = [Sent(test, "GET", s.url, 200) for s in guard.sent]
    with pytest.raises(AssertionError, match="planned 2"):
        end_live_test(clean, test, PLAN)


class _Session:
    def __init__(self, exitstatus: int) -> None:
        self.exitstatus = exitstatus


class _Reporter:
    def __init__(self) -> None:
        self.lines: list[str] = []

    def section(self, title: str, **_markup: bool) -> None:
        self.lines.append(f"== {title} ==")

    def write_line(self, line: str, **_markup: bool) -> None:
        self.lines.append(line)


def test_the_session_fails_once_at_the_end_with_one_outage_message(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    guard = GuardTransport(httpx.MockTransport(lambda r: httpx.Response(200)))
    guard.sent = [Sent(PING, "GET", f"{SEARCH}?version=3", 503)] * 2
    guard.record_outage(PING, f"HTTP 503 from GET {SEARCH}?version=3")
    guard.skipped = [name for name in PLAN if name != PING]
    monkeypatch.setattr(live, "_GUARDS", [guard])

    session = _Session(int(pytest.ExitCode.OK))
    live.pytest_sessionfinish(session, 0)  # type: ignore[arg-type]
    assert session.exitstatus == pytest.ExitCode.TESTS_FAILED
    failed = _Session(int(pytest.ExitCode.INTERRUPTED))
    live.pytest_sessionfinish(failed, 2)  # type: ignore[arg-type]
    assert failed.exitstatus == pytest.ExitCode.INTERRUPTED  # never masks another status

    reporter = _Reporter()
    live.pytest_terminal_summary(reporter)  # type: ignore[arg-type]
    outage_lines = [line for line in reporter.lines if line.startswith(f"{OUTAGE}:")]
    assert len(outage_lines) == 1 and "HTTP 503" in outage_lines[0]
    assert "DRIFT" not in "\n".join(reporter.lines)


def test_a_healthy_session_keeps_its_exit_status(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(live, "_GUARDS", [GuardTransport(httpx.MockTransport(lambda r: None))])
    session = _Session(int(pytest.ExitCode.OK))
    live.pytest_sessionfinish(session, 0)  # type: ignore[arg-type]
    assert session.exitstatus == pytest.ExitCode.OK
