"""Regressions for the v0.2 review, round 3 (runtime group).

* The HTTP transport fails closed on a non-loopback bind with nothing allowed: DNS-rebinding
  protection on with empty allow-lists, so every Host gets 421 until one is named.
* A failing or corrupt disk copy of the D13 index is logged and falls back to the bundled
  snapshot; it never raises into a tool call or a status read.
* ``rgis://reference/endpoint-status`` reports the disk cache like ``rgis_ping`` does
  (hits, files, bytes, cap, last sweep), never its path.

The live-check outage classification has its offline regressions in
``tests/live/test_guard.py``. Nothing here reaches the network.
"""

from __future__ import annotations

import gzip
import json
import re
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from rgis_mcp import resources
from rgis_mcp.catalog.index import DISK_KEY, SNAPSHOT_FORMAT, DatasetIndex, IndexService
from rgis_mcp.catalog.records import DatasetRecord
from rgis_mcp.config import Config, ServerConfig
from rgis_mcp.gstore.cache import DiskCache
from rgis_mcp.server import RgisServer
from rgis_mcp.transport.streamable_http import transport_security
from tests.helpers.asgi import AppHarness, rpc

WALL = 1_800_000_000.0

# ------------------------------------------------------------------ transport host guard


@pytest.mark.parametrize("bind", ["0.0.0.0", "::", "10.0.0.5", "rgis.internal"])  # noqa: S104
def test_a_non_loopback_bind_with_nothing_allowed_fails_closed(bind: str) -> None:
    settings = transport_security(ServerConfig(bind_address=bind))
    assert settings is not None
    assert settings.enable_dns_rebinding_protection is True
    assert settings.allowed_hosts == [] and settings.allowed_origins == []


@pytest.mark.parametrize("bind", ["127.0.0.1", "localhost", "::1"])
def test_a_loopback_bind_keeps_the_sdk_default(bind: str) -> None:
    assert transport_security(ServerConfig(bind_address=bind)) is None


def test_the_guard_can_still_be_turned_off_or_given_hosts() -> None:
    off = transport_security(
        ServerConfig(bind_address="0.0.0.0", dns_rebinding_protection=False)  # noqa: S104
    )
    assert off is not None and off.enable_dns_rebinding_protection is False
    named = transport_security(
        ServerConfig(bind_address="0.0.0.0", public_base_url="https://rgis.example.test")  # noqa: S104
    )
    assert named is not None and named.allowed_hosts == ["rgis.example.test"]
    assert named.allowed_origins == ["https://rgis.example.test"]


def test_the_config_description_documents_failing_closed() -> None:
    description = ServerConfig.model_fields["dns_rebinding_protection"].description or ""
    assert "fails closed" in description and "421" in description


@pytest.mark.parametrize(("host", "status"), [("evil.example", 421), ("localhost:8080", 421)])
async def test_a_bare_public_bind_refuses_every_host_over_http(
    make_server: Callable[..., RgisServer], config: Config, host: str, status: int
) -> None:
    cfg = config.model_copy(deep=True)
    cfg.server = ServerConfig(transport="http", bind_address="0.0.0.0")  # noqa: S104 - in-process
    server = make_server(transport="http", config=cfg)
    async with AppHarness(server, base_url=f"http://{host}") as client:
        response, _ = await rpc(client, "tools/list")
    assert response.status_code == status


# ------------------------------------------------------------------ index disk copy


def _snapshot(tmp_path: Path) -> Path:
    record = DatasetRecord.from_compact(
        {"uuid": "11111111-1111-4111-8111-111111111111", "name": "snap", "taxonomy": "vector"}
    )
    doc = DatasetIndex(
        [record], "snapshot", "2026-12-01T00:00:00+00:00", {"vector": 1}
    ).to_document()
    path = tmp_path / "index.snapshot.json.gz"
    path.write_bytes(gzip.compress(json.dumps(doc).encode("utf-8")))
    return path


def _service(disk: Any, snapshot: Path) -> IndexService:
    client: Any = SimpleNamespace(cache=SimpleNamespace(disk=disk))
    return IndexService(client, ttl_s=86_400, snapshot_path=snapshot, wall_clock=lambda: WALL)


class _ExplodingDisk:
    def __init__(self, exc: Exception) -> None:
        self.exc = exc

    def read(self, family: str, key: str, **_: Any) -> Any:
        raise self.exc


@pytest.mark.parametrize("exc", [PermissionError("denied"), RuntimeError("boom"), ValueError()])
def test_a_failing_disk_read_falls_back_to_the_snapshot(tmp_path: Path, exc: Exception) -> None:
    service = _service(_ExplodingDisk(exc), _snapshot(tmp_path))
    index = service.current()
    assert index.source == "snapshot" and len(index) == 1
    assert service.status()["source"] == "snapshot"


def _write_disk_index(tmp_path: Path, value: Any) -> DiskCache:
    disk = DiskCache(tmp_path / "disk", wall_clock=lambda: WALL)
    disk.write("index", DISK_KEY, value, 86_400)
    return disk


@pytest.mark.parametrize(
    "value",
    [
        # Rows that are not objects, or a category too short to unpack.
        {"format": SNAPSHOT_FORMAT, "data": [7, "x", None, ["a"]]},
        {
            "format": SNAPSHOT_FORMAT,
            "data": [{"uuid": "u", "name": "n", "taxonomy": "vector", "categories": [["a"]]}],
        },
    ],
)
def test_a_corrupt_disk_index_falls_back_to_the_snapshot(tmp_path: Path, value: Any) -> None:
    service = _service(_write_disk_index(tmp_path, value), _snapshot(tmp_path))
    assert service.current().source == "snapshot"


def test_a_disk_index_with_a_corrupt_retrieved_time_never_raises(tmp_path: Path) -> None:
    good = {"uuid": "22222222-2222-4222-8222-222222222222", "name": "d", "taxonomy": "file"}
    snapshot = _snapshot(tmp_path)
    for n, retrieved in enumerate((12345, ["2026"], {"a": 1}, "9999-99-99")):
        value = {"format": SNAPSHOT_FORMAT, "retrieved": retrieved, "data": [good]}
        service = _service(_write_disk_index(tmp_path / f"d{n}", value), snapshot)
        status = service.status()
        assert status["source"] == "disk" and status["records"] == 1
        assert status["ageHours"] is None and status["stale"] is True


# ------------------------------------------------------------------ endpoint-status disk


async def _endpoint_status(server: RgisServer) -> dict[str, Any]:
    content = await resources.read_resource(
        "rgis://reference/endpoint-status", server.tool_context("resources/read"), server=server
    )
    doc: dict[str, Any] = json.loads(content.text)
    return doc


async def test_endpoint_status_reports_the_disk_cache_without_its_path(
    make_server: Callable[..., RgisServer], tmp_path: Path
) -> None:
    disk_dir = tmp_path / "disk-cache"
    cfg = Config.model_validate(
        {"cache": {"disk_dir": str(disk_dir)}, "catalog": {"index_refresh": False}}
    )
    server = make_server(config=cfg)
    doc = await _endpoint_status(server)
    cache = doc["cache"]
    assert cache["disk"] is True and cache["diskHits"] == 0
    assert cache["diskMaxBytes"] == cfg.cache.disk_max_mb * 1024 * 1024
    assert cache["diskFiles"] is None and cache["diskBytes"] is None
    assert cache["diskPruned"] is None
    assert await server.gstore.cache.maintain() is not None
    swept = (await _endpoint_status(server))["cache"]
    assert re.fullmatch(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z", swept["diskPruned"])
    assert isinstance(swept["diskFiles"], int) and isinstance(swept["diskBytes"], int)
    text = json.dumps(doc) + json.dumps(swept)
    assert str(tmp_path) not in text and str(disk_dir) not in text


async def test_endpoint_status_and_ping_agree_on_the_disk_fields(
    make_server: Callable[..., RgisServer], tmp_path: Path
) -> None:
    cfg = Config.model_validate(
        {"cache": {"disk_dir": str(tmp_path / "c")}, "catalog": {"index_refresh": False}}
    )
    server = make_server(config=cfg)
    await server.gstore.cache.maintain()
    ping = (await server.call("rgis_ping", {})).payload["health"]["cache"]
    status = (await _endpoint_status(server))["cache"]
    for key in ("disk", "diskFiles", "diskBytes", "diskMaxBytes", "diskPruned"):
        assert status[key] == ping[key], key


def test_one_corrupt_index_row_is_dropped_and_the_rest_kept() -> None:
    """A non-object row (AttributeError) or a short category (IndexError) drops only that row."""
    import gzip
    import json

    from rgis_mcp.catalog.index import SNAPSHOT_PATH, DatasetIndex

    doc = json.loads(gzip.decompress(SNAPSHOT_PATH.read_bytes()).decode("utf-8"))
    good = doc["data"][:3]
    short = {**good[0], "uuid": "00000000-0000-4000-8000-00000000000a", "categories": [["x"]]}
    doc = {**doc, "data": [*good, 7, short]}
    index = DatasetIndex.from_document(doc, "disk")
    assert index is not None and index.source == "disk"
    assert len(index.records) == len(good)
