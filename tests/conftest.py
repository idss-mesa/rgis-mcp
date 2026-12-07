"""Shared fixtures: config and a server factory.

Unit tests never touch the network: every server built here gets an
``httpx.MockTransport``. Without a handler, any request is recorded and the test fails at
teardown (the server's catch-all would otherwise turn the AssertionError into an
ordinary ``internal_error`` payload).
Recorded GSToRE fixtures are served by :class:`tests.fixture_router.FixtureRouter`
(``router`` fixture); :class:`FakeTime` makes the rate limiter, backoff and TTLs instant.
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Callable, Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx
import pytest

from rgis_mcp.config import CacheConfig, Config, UpstreamConfig
from rgis_mcp.gstore.client import GstoreClient
from rgis_mcp.logging import forget_secrets
from rgis_mcp.server import RgisServer, create_server
from tests.fixture_router import FixtureRouter

Handler = Callable[[httpx.Request], httpx.Response]


_UNEXPECTED: list[str] = []


def _no_network(request: httpx.Request) -> httpx.Response:
    _UNEXPECTED.append(f"{request.method} {request.url}")
    raise AssertionError(f"unexpected upstream request: {request.method} {request.url}")


@pytest.fixture(autouse=True)
def _isolate() -> Iterator[None]:
    _UNEXPECTED.clear()
    yield
    forget_secrets()
    assert not _UNEXPECTED, f"unexpected upstream requests: {_UNEXPECTED}"


@dataclass
class FakeTime:
    """A monotonic and a wall clock that only move when slept on or advanced."""

    now: float = 1000.0
    wall: float = 1_800_000_000.0
    sleeps: list[float] = field(default_factory=list)

    def clock(self) -> float:
        return self.now

    def wall_clock(self) -> float:
        return self.wall

    async def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.advance(seconds)

    def advance(self, seconds: float) -> None:
        self.now += seconds
        self.wall += seconds


@pytest.fixture
def fake() -> FakeTime:
    return FakeTime()


@pytest.fixture
def router() -> Iterator[FixtureRouter]:
    r = FixtureRouter()
    yield r
    assert not r.unexpected, f"fixture router refused: {r.unexpected}"


@pytest.fixture
async def make_client(
    router: FixtureRouter, fake: FakeTime, tmp_path: Path
) -> AsyncIterator[Callable[..., GstoreClient]]:
    """Build GstoreClients on the fixture router and fake time (closed at teardown)."""
    clients: list[GstoreClient] = []

    def _make(
        *, disk: Path | None = None, cache: dict[str, Any] | None = None, **upstream: Any
    ) -> GstoreClient:
        client = GstoreClient(
            UpstreamConfig(**upstream),
            CacheConfig.model_validate(cache or {}),
            disk_dir=disk if disk is not None else tmp_path / "cache",
            http_transport=router.transport,
            clock=fake.clock,
            wall_clock=fake.wall_clock,
            sleep=fake.sleep,
        )
        clients.append(client)
        return client

    yield _make
    for client in clients:
        await client.aclose()


@pytest.fixture
def config(tmp_path: Path) -> Config:
    return Config.model_validate({"cache": {"disk_dir": str(tmp_path / "cache")}})


@pytest.fixture
async def make_server(config: Config) -> AsyncIterator[Callable[..., RgisServer]]:
    servers: list[RgisServer] = []

    def _make(
        *,
        transport: str = "stdio",
        config: Config | None = None,
        handler: Handler | None = None,
        **_: Any,
    ) -> RgisServer:
        server = create_server(
            (config or base).model_copy(deep=True),
            transport=transport,  # type: ignore[arg-type]
            http_transport=httpx.MockTransport(handler or _no_network),
        )
        servers.append(server)
        return server

    base = config
    yield _make
    for server in servers:
        await server.aclose()


@pytest.fixture
async def server(make_server: Callable[..., RgisServer]) -> RgisServer:
    return make_server()


@pytest.fixture
async def http_server(make_server: Callable[..., RgisServer]) -> RgisServer:
    return make_server(transport="http")


@pytest.fixture
def srv(
    make_server: Callable[..., RgisServer], router: FixtureRouter, tmp_path: Path
) -> RgisServer:
    """A stdio server on the fixture router with a fast (but still enforced) rate limit."""
    cfg = Config.model_validate(
        {
            "cache": {"disk_dir": str(tmp_path / "srv-cache")},
            "upstream": {"requests_per_second": 5, "burst": 10},
            "catalog": {"index_refresh": False},
        }
    )
    return make_server(config=cfg, handler=router.handle)


@pytest.fixture
def srv_propertyname(
    make_server: Callable[..., RgisServer], router: FixtureRouter, tmp_path: Path
) -> RgisServer:
    """:func:`srv` with ``upstream.wfs_propertyname`` on: the pre-move host's behaviour.

    The recorded PROPERTYNAME fixtures come from the old host; the default (off) never
    sends PROPERTYNAME (RESEARCH.md E30) and is covered by test_propertyname_workaround.py.
    """
    cfg = Config.model_validate(
        {
            "cache": {"disk_dir": str(tmp_path / "srv-pn-cache")},
            "upstream": {"requests_per_second": 5, "burst": 10, "wfs_propertyname": True},
            "catalog": {"index_refresh": False},
        }
    )
    return make_server(config=cfg, handler=router.handle)
