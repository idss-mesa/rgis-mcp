"""The nightly live check: one real server, at most 12 GET/HEAD requests to GSToRE.

Every test under ``tests/live`` is marked ``live`` and is skipped unless ``RGIS_LIVE=1``;
the default ``-m 'not live'`` in pyproject.toml deselects them as well, so the hermetic
suite never touches the network.

With ``RGIS_LIVE=1`` the session builds ONE stdio server on the real httpx transport, with
the default politeness (1 request/s, burst 3, 2 in flight), a temporary disk cache, no
background index refresh, and a ``nightly-check`` User-Agent suffix. A guard wraps the
transport and:

* refuses (and records) any request that is not GET/HEAD, fails
  :func:`rgis_mcp.gstore.endpoints.check_url`, lacks the User-Agent suffix, or would be
  request 13 of the session;
* holds each test to the request plan in ``test_live.PLAN``, counted as distinct
  ``(method, url)`` pairs: the client's one retry of a metadata request (D9) repeats a URL
  and is reported as a retry, not as a budget overrun (retries still count towards the
  hard session cap);
* fails the session at teardown if anything above happened.

A refused request raises :class:`LiveGuardError`, an :class:`httpx.TransportError`: the
client sees a network failure and the tool degrades (``upstream_unavailable``) instead of
crashing with ``internal_error``; the violation still fails the session.

**Outages.** When a test's last attempt at some URL answers 429 or 502-504, or fails on
the network (the D9 retry set), GSToRE is down, not drifting: the test skips with
``UPSTREAM OUTAGE: ...``, the outage is recorded on the guard, every later live test
skips before it sends anything, and the guard refuses any request that would still be
attempted. The session then fails exactly once, at the end, with one message naming the
status (``pytest_sessionfinish``), so the nightly is red and says *outage*. The first
test (``rgis_ping``) is the usual detector, so an outage costs 1-2 requests instead of 12.

A 500, 520 or other 5xx is an outage only when the search health probe (the search
request of ``test_ping_reaches_search``) failed too. Otherwise it is behaviour, not
availability: GSToRE answers an unknown uuid with 500 (RESEARCH.md) and a rejected
parameter or a broken dataset with 520 (E15, E17, E25), which is exactly the drift the
nightly exists to catch. Those fall through to the ``DRIFT``/``UPSTREAM`` checks, and a
plan overrun they cause fails the test as usual (DESIGN.md: a per-dataset 520 must not
pause the service either).

The terminal summary lists the requests each test made, marking repeats as retries.
"""

from __future__ import annotations

import os
from collections.abc import AsyncIterator, Iterator
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlsplit

import httpx
import pytest
import pytest_asyncio

from rgis_mcp.config import GSTORE_BASE_URL, Config
from rgis_mcp.gstore.endpoints import EndpointRefused, check_url
from rgis_mcp.server import RgisServer, create_server

#: Opt-in switch; anything but "1" keeps the live tests skipped.
LIVE = os.environ.get("RGIS_LIVE") == "1"
#: Session-wide ceiling on upstream requests (DESIGN.md section 8 M5).
MAX_REQUESTS = 12
#: Appended to rgis-mcp's User-Agent so EDAC can tell the nightly check apart.
UA_SUFFIX = "nightly-check"
SKIP_REASON = "live check: set RGIS_LIVE=1 to contact GSToRE"


#: Prefix of every skip and of the session's single failure message during an outage.
OUTAGE = "UPSTREAM OUTAGE"


class LiveGuardError(httpx.TransportError):
    """A request the live check must never send (it is refused before the network).

    A :class:`httpx.TransportError`, so the client treats it as a failed transfer and the
    tool degrades instead of failing with ``internal_error``.
    """


@dataclass
class Sent:
    test: str
    method: str
    url: str
    status: int | None = None
    #: The network error's class name when the transfer failed (no status).
    error: str | None = None


#: Statuses that always mean GSToRE is unavailable (the client's D9 retry set).
OUTAGE_STATUSES = frozenset({429, 502, 503, 504})
#: The live test whose search request is the health probe.
PROBE_TEST = "test_ping_reaches_search"
SEARCH_PATH = "/search/datasets.json"


def is_upstream_failure(sent: Sent, *, probe_failed: bool = False) -> bool:
    """Whether ``sent`` means the upstream is failing rather than drifting.

    Always for a network error, 429 and 502-504. For a 500, 520 or any other 5xx only when
    the search health probe failed as well (``probe_failed``): on its own such a status is
    a behaviour change (an unknown uuid's 500, a rejected parameter's 520) for the drift
    checks to name.
    """
    if sent.error is not None:
        return True
    if sent.status is None:
        return False
    if sent.status in OUTAGE_STATUSES:
        return True
    return probe_failed and sent.status >= 500


def search_probe_failed(sent: list[Sent]) -> bool:
    """Whether the search health probe's last attempt failed (5xx, 429 or network)."""
    last: Sent | None = None
    for s in sent:
        if s.test == PROBE_TEST and urlsplit(s.url).path.endswith(SEARCH_PATH):
            last = s
    if last is None:
        return False
    return last.error is not None or (
        last.status is not None and (last.status == 429 or last.status >= 500)
    )


def upstream_failure(sent: list[Sent], *, probe_failed: bool = False) -> str | None:
    """The first URL whose *last* attempt failed upstream, described; ``None`` if none did.

    A retry that recovered (503 then 200 for the same URL) is not a failure. A 4xx is not
    one either, nor a lone 500/520 while the health probe answered: those are behaviour
    changes for the drift checks to report.
    """
    last: dict[tuple[str, str], Sent] = {}
    for s in sent:
        last[(s.method, s.url)] = s
    for s in last.values():
        if not is_upstream_failure(s, probe_failed=probe_failed):
            continue
        if s.error is not None:
            return f"network error ({s.error}) on {s.method} {s.url}"
        return f"HTTP {s.status} from {s.method} {s.url}"
    return None


@dataclass
class GuardTransport(httpx.AsyncBaseTransport):
    """Counts and vets every upstream request before the real transport sends it."""

    inner: httpx.AsyncBaseTransport
    limit: int = MAX_REQUESTS
    current_test: str = "(session setup)"
    sent: list[Sent] = field(default_factory=list)
    violations: list[str] = field(default_factory=list)
    #: The upstream failure that made this an outage run, and the test that saw it.
    outage: str | None = None
    outage_test: str | None = None
    #: Live tests skipped because of the outage, before sending anything.
    skipped: list[str] = field(default_factory=list)
    #: Plan overruns in the test that saw the outage (fallbacks and retries of a failing
    #: upstream): reported with the outage instead of as a second failure.
    outage_notes: list[str] = field(default_factory=list)

    def record_outage(self, test: str, failure: str) -> None:
        """Remember the first upstream failure; later ones add nothing."""
        if self.outage is None:
            self.outage, self.outage_test = failure, test

    def probe_failed(self) -> bool:
        """Whether this session's search health probe failed (:func:`search_probe_failed`)."""
        return search_probe_failed(self.sent)

    def failure_in(self, test: str) -> str | None:
        """The upstream failure among ``test``'s requests, or ``None``."""
        return upstream_failure(self.by_test(test), probe_failed=self.probe_failed())

    def skip_reason(self) -> str:
        return f"{OUTAGE}: {self.outage} (seen in {self.outage_test}); no request sent"

    def outage_message(self) -> str:
        """The session's single failure message for an outage run."""
        later = len(self.skipped)
        return (
            f"{OUTAGE}: GSToRE is failing, this is not drift: {self.outage} (seen in "
            f"{self.outage_test}). {later} later live test{'' if later == 1 else 's'} "
            f"skipped without contacting it; {len(self.sent)} of {self.limit} requests "
            "sent. Re-run the nightly when GSToRE answers again."
        )

    def _vet(self, request: httpx.Request) -> list[str]:
        method = request.method.upper()
        url = str(request.url)
        problems: list[str] = []
        if self.outage is not None:
            problems.append(
                f"{method} {url}: sent after the upstream outage was recorded ({self.outage})"
            )
        if method not in ("GET", "HEAD"):
            problems.append(f"{method} {url}: only GET/HEAD may reach GSToRE")
        try:
            check_url(method, url)
        except EndpointRefused as exc:
            problems.append(f"{method} {url}: refused by the allow-list ({exc})")
        agent = request.headers.get("user-agent", "")
        if not agent.endswith(UA_SUFFIX):
            problems.append(f"{method} {url}: User-Agent lacks the {UA_SUFFIX!r} suffix")
        if "@" in agent:
            problems.append(f"{method} {url}: User-Agent must not carry an email address")
        if len(self.sent) >= self.limit:
            problems.append(
                f"{method} {url}: would be request {len(self.sent) + 1}, over the session "
                f"budget of {self.limit}"
            )
        return problems

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        problems = self._vet(request)
        if problems:
            self.violations += [f"[{self.current_test}] {p}" for p in problems]
            raise LiveGuardError("; ".join(problems), request=request)
        entry = Sent(self.current_test, request.method.upper(), str(request.url))
        self.sent.append(entry)
        try:
            response = await self.inner.handle_async_request(request)
        except httpx.TransportError as exc:
            entry.error = type(exc).__name__
            raise
        entry.status = response.status_code
        return response

    async def aclose(self) -> None:
        await self.inner.aclose()

    def by_test(self, test: str) -> list[Sent]:
        return [s for s in self.sent if s.test == test]


def distinct_requests(sent: list[Sent]) -> list[tuple[str, str]]:
    """The distinct ``(method, url)`` pairs in ``sent``, in first-seen order."""
    return list(dict.fromkeys((s.method, s.url) for s in sent))


def retry_flags(sent: list[Sent]) -> list[bool]:
    """For each request, whether it repeats an earlier ``(method, url)`` (a client retry)."""
    seen: set[tuple[str, str]] = set()
    flags: list[bool] = []
    for s in sent:
        key = (s.method, s.url)
        flags.append(key in seen)
        seen.add(key)
    return flags


def budget_problem(test: str, planned: int, used: list[Sent]) -> str | None:
    """Why ``used`` breaks the plan of ``planned`` requests, or ``None`` if it keeps to it.

    Only distinct ``(method, url)`` pairs count: a repeat is the client's retry after a
    429/502-504 or a network error (D9), which the hard session cap still bounds. A URL the
    plan did not expect is more likely a new redirect hop (RESEARCH.md E2, E28: GSToRE is
    also served through the rgis.unm.edu/gstoredev proxy, and the client may follow a
    redirect between allow-listed GSToRE bases) or a new call in the tool.
    """
    distinct = distinct_requests(used)
    if len(distinct) <= planned:
        return None
    retries = len(used) - len(distinct)
    return (
        f"{test} made {len(distinct)} distinct upstream requests ({retries} retries besides), "
        f"planned {planned}. An unplanned URL may be a new redirect hop (E2, E28: GSToRE is "
        f"also proxied at rgis.unm.edu/gstoredev, and redirects may cross allow-listed GSToRE "
        f"bases) or a new request in the tool: "
        + ", ".join(f"{method} {url}" for method, url in distinct)
    )


def _retries(count: int) -> str:
    return f"{count} retry" if count == 1 else f"{count} retries"


def summary_lines(transport: GuardTransport) -> list[str]:
    """The terminal summary for one guard: requests per test, repeats marked as retries."""
    lines: list[str] = []
    tests: dict[str, list[Sent]] = {}
    for sent in transport.sent:
        tests.setdefault(sent.test, []).append(sent)
    for test, sent_list in tests.items():
        flags = retry_flags(sent_list)
        retries = sum(flags)
        extra = f" ({_retries(retries)})" if retries else ""
        lines.append(f"{test}: {len(sent_list)}{extra}")
        for s, retry in zip(sent_list, flags, strict=True):
            mark = " [retry]" if retry else ""
            status = s.error if s.error is not None else s.status
            lines.append(f"    {status} {s.method} {s.url}{mark}")
    total = f"total: {len(transport.sent)} of {MAX_REQUESTS}"
    retries = sum(retry_flags(transport.sent))
    lines.append(f"{total} ({_retries(retries)})" if retries else total)
    lines += [f"VIOLATION {violation}" for violation in transport.violations]
    return lines


_GUARDS: list[GuardTransport] = []


def active_guard() -> GuardTransport | None:
    """The live session's guard (``None`` outside a live session)."""
    return _GUARDS[-1] if _GUARDS else None


def outage_gate(guard: GuardTransport | None, test: str) -> None:
    """Skip ``test`` as an outage if any of its requests failed upstream.

    That is a 429, 502-504 or network error, or any 5xx once the search health probe has
    failed (:func:`is_upstream_failure`). Called after each tool call
    (``test_live.call``), before any drift check, so a failing upstream is never reported
    as DRIFT, while a lone per-dataset 500 or 520 still reaches the drift checks.
    """
    if guard is None:
        return
    failure = guard.failure_in(test)
    if failure is not None:
        guard.record_outage(test, failure)
    if guard.outage is not None:
        pytest.skip(guard.skip_reason())


def begin_live_test(guard: GuardTransport, test: str, plan: dict[str, int]) -> None:
    """Before a live test: during an outage skip it before any request; else attribute."""
    assert test in plan, f"{test} has no entry in PLAN (its request budget)"
    if guard.outage is not None:
        guard.skipped.append(test)
        pytest.skip(guard.skip_reason())
    guard.current_test = test


def end_live_test(guard: GuardTransport, test: str, plan: dict[str, int]) -> None:
    """After a live test: record an outage it saw, then hold it to its plan.

    In the test that saw the outage, a plan overrun (retries, fallbacks such as the ISO
    metadata after a failed FGDC read) is noted with the outage rather than failing a
    second time; the hard session cap still applies. Only a real outage (see
    :func:`is_upstream_failure`) is recorded, so an overrun after a lone per-dataset 500
    or 520 still fails the test.
    """
    guard.current_test = "(between tests)"
    failure = guard.failure_in(test)
    if failure is not None:
        guard.record_outage(test, failure)
    problem = budget_problem(test, plan[test], guard.by_test(test))
    if problem is not None and guard.outage_test == test:
        guard.outage_notes.append(problem)
        return
    assert problem is None, problem


def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    if LIVE:
        return
    skip = pytest.mark.skip(reason=SKIP_REASON)
    for item in items:
        # Not ``"live" in item.keywords``: keywords include the ``live`` package name, which
        # would also skip the guard's own offline tests (test_guard.py).
        if item.get_closest_marker("live") is not None:
            item.add_marker(skip)


@pytest.fixture(scope="session")
def guard() -> Iterator[GuardTransport]:
    if not LIVE:
        pytest.skip(SKIP_REASON)
    transport = GuardTransport(httpx.AsyncHTTPTransport())
    _GUARDS.append(transport)
    yield transport
    assert not transport.violations, "live guard violations:\n" + "\n".join(transport.violations)
    assert len(transport.sent) <= MAX_REQUESTS, (
        f"the live check made {len(transport.sent)} upstream requests; the budget is {MAX_REQUESTS}"
    )


@pytest_asyncio.fixture(scope="session", loop_scope="session")
async def live_server(
    guard: GuardTransport, tmp_path_factory: pytest.TempPathFactory
) -> AsyncIterator[RgisServer]:
    cache_dir: Path = tmp_path_factory.mktemp("live-cache")
    config = Config.model_validate(
        {
            "cache": {"disk_dir": str(cache_dir)},
            "upstream": {"user_agent_suffix": UA_SUFFIX},
            "catalog": {"index_refresh": False},
        }
    )
    # The nightly check runs at the default politeness; never speed it up here. It checks
    # the default base (gstore.edacnm.org since the 2026-12 move, RESEARCH.md E29).
    assert config.upstream.requests_per_second == 1.0 and config.upstream.burst == 3
    assert config.upstream.base_url == GSTORE_BASE_URL
    server = create_server(config, transport="stdio", http_transport=guard)
    try:
        yield server
    finally:
        await server.aclose()


@pytest.fixture(autouse=True)
def _per_test_budget(request: pytest.FixtureRequest) -> Iterator[None]:
    """Attribute requests to the running live test and hold it to ``PLAN[test]``.

    Tests here that are not marked ``live`` (the guard's own offline checks) never touch
    the guard, so they run in the hermetic suite.
    """
    if request.node.get_closest_marker("live") is None:
        yield
        return
    guard: GuardTransport = request.getfixturevalue("guard")
    name = request.node.name
    plan: dict[str, int] = getattr(request.module, "PLAN", {})
    begin_live_test(guard, name, plan)
    yield
    end_live_test(guard, name, plan)


def pytest_sessionfinish(session: pytest.Session, exitstatus: int) -> None:
    """An outage run fails once, here, even though every live test skipped."""
    if any(g.outage is not None for g in _GUARDS) and session.exitstatus == pytest.ExitCode.OK:
        session.exitstatus = pytest.ExitCode.TESTS_FAILED


def pytest_terminal_summary(terminalreporter: pytest.TerminalReporter) -> None:
    for transport in _GUARDS:
        terminalreporter.section("live upstream requests")
        for line in summary_lines(transport):
            terminalreporter.write_line(line)
        if transport.outage is not None:
            terminalreporter.section(OUTAGE, red=True, bold=True)
            terminalreporter.write_line(transport.outage_message(), red=True, bold=True)
            for note in transport.outage_notes:
                terminalreporter.write_line(f"    (with the outage) {note}")
