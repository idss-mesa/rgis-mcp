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

The terminal summary lists the requests each test made, marking repeats as retries.
"""

from __future__ import annotations

import os
from collections.abc import AsyncIterator, Iterator
from dataclasses import dataclass, field
from pathlib import Path

import httpx
import pytest
import pytest_asyncio

from rgis_mcp.config import Config
from rgis_mcp.gstore.endpoints import EndpointRefused, check_url
from rgis_mcp.server import RgisServer, create_server

#: Opt-in switch; anything but "1" keeps the live tests skipped.
LIVE = os.environ.get("RGIS_LIVE") == "1"
#: Session-wide ceiling on upstream requests (DESIGN.md section 8 M5).
MAX_REQUESTS = 12
#: Appended to rgis-mcp's User-Agent so EDAC can tell the nightly check apart.
UA_SUFFIX = "nightly-check"
SKIP_REASON = "live check: set RGIS_LIVE=1 to contact GSToRE"


class LiveGuardError(RuntimeError):
    """A request the live check must never send (it is refused before the network)."""


@dataclass
class Sent:
    test: str
    method: str
    url: str
    status: int | None = None


@dataclass
class GuardTransport(httpx.AsyncBaseTransport):
    """Counts and vets every upstream request before the real transport sends it."""

    inner: httpx.AsyncBaseTransport
    limit: int = MAX_REQUESTS
    current_test: str = "(session setup)"
    sent: list[Sent] = field(default_factory=list)
    violations: list[str] = field(default_factory=list)

    def _vet(self, request: httpx.Request) -> list[str]:
        method = request.method.upper()
        url = str(request.url)
        problems: list[str] = []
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
            raise LiveGuardError("; ".join(problems))
        entry = Sent(self.current_test, request.method.upper(), str(request.url))
        self.sent.append(entry)
        response = await self.inner.handle_async_request(request)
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
    plan did not expect is more likely a new redirect hop (RESEARCH.md E2: GSToRE is also
    served through the rgis.unm.edu/gstore proxy) or a new call in the tool.
    """
    distinct = distinct_requests(used)
    if len(distinct) <= planned:
        return None
    retries = len(used) - len(distinct)
    return (
        f"{test} made {len(distinct)} distinct upstream requests ({retries} retries besides), "
        f"planned {planned}. An unplanned URL may be a new redirect hop (E2: GSToRE is also "
        f"proxied at rgis.unm.edu/gstore) or a new request in the tool: "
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
            lines.append(f"    {s.status} {s.method} {s.url}{mark}")
    total = f"total: {len(transport.sent)} of {MAX_REQUESTS}"
    retries = sum(retry_flags(transport.sent))
    lines.append(f"{total} ({_retries(retries)})" if retries else total)
    lines += [f"VIOLATION {violation}" for violation in transport.violations]
    return lines


_GUARDS: list[GuardTransport] = []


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
    # The nightly check runs at the default politeness; never speed it up here.
    assert config.upstream.requests_per_second == 1.0 and config.upstream.burst == 3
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
    assert name in plan, f"{name} has no entry in PLAN (its request budget)"
    guard.current_test = name
    yield
    guard.current_test = "(between tests)"
    problem = budget_problem(name, plan[name], guard.by_test(name))
    assert problem is None, problem


def pytest_terminal_summary(terminalreporter: pytest.TerminalReporter) -> None:
    for transport in _GUARDS:
        terminalreporter.section("live upstream requests")
        for line in summary_lines(transport):
            terminalreporter.write_line(line)
