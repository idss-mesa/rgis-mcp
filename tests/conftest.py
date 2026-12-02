"""Shared fixtures: config and a server factory.

Unit tests never touch the network: every server built here gets an
``httpx.MockTransport``. Without a handler, any request is recorded and the test fails at
teardown (the server's catch-all would otherwise turn the AssertionError into an
ordinary ``internal_error`` payload).
Recorded GSToRE fixtures and the fixture router arrive in M2.
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Callable, Iterator
from pathlib import Path
from typing import Any

import httpx
import pytest

from rgis_mcp.config import Config
from rgis_mcp.logging import forget_secrets
from rgis_mcp.server import RgisServer, create_server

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
