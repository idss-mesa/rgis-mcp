"""v0.2 disk cache: size cap, sweep, scoped clear, corruption handling, shape re-check.

Hermetic: fake time, ``tmp_path`` and the fixture router; never the real home directory.
"""

from __future__ import annotations

import asyncio
import json
import os
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from rgis_mcp import config as config_module
from rgis_mcp.__main__ import main
from rgis_mcp.catalog.index import DISK_KEY, IndexService
from rgis_mcp.config import CacheConfig, Config, load_config
from rgis_mcp.context import UpstreamStats
from rgis_mcp.gstore import cache as cache_module
from rgis_mcp.gstore import endpoints as ep
from rgis_mcp.gstore.cache import (
    DISK_FORMAT,
    FAMILY_SCHEMA,
    PRUNE_LOW_WATER,
    TMP_MAX_AGE_S,
    DiskCache,
    TTLCache,
    cache_key,
)
from rgis_mcp.gstore.client import GstoreClient
from rgis_mcp.server import RgisServer
from tests.conftest import FakeTime
from tests.fixture_router import BASE, IMAGE_LAYER, IMAGE_UUID, VECTOR_UUID, FixtureRouter

MakeClient = Callable[..., GstoreClient]
SEARCH_URL = BASE + "search/datasets.json"
VECTOR_1 = {"taxonomy": "vector", "limit": 1}


def make_cache(fake: FakeTime, disk: Path | None = None, **cfg: Any) -> TTLCache:
    return TTLCache(
        CacheConfig.model_validate(cfg),
        disk_dir=disk,
        clock=fake.clock,
        wall_clock=fake.wall_clock,
        sleep=fake.sleep,
    )


def disk_of(fake: FakeTime, root: Path, **kw: Any) -> DiskCache:
    return DiskCache(root, wall_clock=fake.wall_clock, **kw)


def path_of(disk: DiskCache, family: str, key: str) -> Path:
    return disk._path(family, key)


def rewrite(path: Path, **changes: Any) -> None:
    """Change fields of a stored record, keeping its envelope order (format first)."""
    record = json.loads(path.read_text(encoding="utf-8"))
    for name, value in changes.items():
        if value is _DROP:
            record.pop(name, None)
        else:
            record[name] = value
    path.write_text(json.dumps(record, separators=(",", ":")), encoding="utf-8")


_DROP = object()


def stats() -> UpstreamStats:
    return UpstreamStats(max_requests=8)


# --------------------------------------------------------------------------- reads


async def test_stale_from_disk_after_restart(fake: FakeTime, tmp_path: Path) -> None:
    root = tmp_path / "c"
    first = make_cache(fake, root)

    async def good() -> dict[str, str]:
        return {"v": "fresh"}

    async def bad() -> dict[str, str]:
        raise RuntimeError("down")

    assert await first.get_or_fetch("records", "k", good) == ({"v": "fresh"}, "miss")
    fake.advance(21_600 + 10)
    second = make_cache(fake, root, stale_if_error_s=3600)
    assert await second.get_or_fetch("records", "k", bad) == ({"v": "fresh"}, "stale")
    fake.advance(3600)
    third = make_cache(fake, root, stale_if_error_s=3600)
    with pytest.raises(RuntimeError):
        await third.get_or_fetch("records", "k", bad)


async def test_deeply_nested_file_is_dropped(fake: FakeTime, tmp_path: Path) -> None:
    root = tmp_path / "c"
    cache = make_cache(fake, root)
    assert cache.disk is not None
    path = path_of(cache.disk, "records", "k")
    path.parent.mkdir(parents=True)
    path.write_text("[" * 100_000, encoding="utf-8")
    assert cache.disk.read("records", "k") is None
    assert not path.exists()
    path.write_text("[" * 100_000, encoding="utf-8")

    async def fetch() -> str:
        return "v"

    assert await cache.get_or_fetch("records", "k", fetch) == ("v", "miss")


async def test_index_survives_a_corrupt_disk_copy(
    make_client: MakeClient, fake: FakeTime, tmp_path: Path
) -> None:
    client = make_client(disk=tmp_path / "c")
    assert client.cache.disk is not None
    path = path_of(client.cache.disk, "index", DISK_KEY)
    path.parent.mkdir(parents=True)
    path.write_text("[" * 100_000, encoding="utf-8")
    index = IndexService(client, ttl_s=86_400, wall_clock=fake.wall_clock).current()
    assert index.source == "snapshot" and len(index) > 0
    assert not path.exists()


def test_record_without_value_or_rejected_is_dropped(fake: FakeTime, tmp_path: Path) -> None:
    disk = disk_of(fake, tmp_path)
    disk.write("records", "k", {"a": 1}, 60)
    path = path_of(disk, "records", "k")
    rewrite(path, value=_DROP)
    assert disk.read("records", "k") is None and not path.exists()

    disk.write("records", "k", {"a": 1}, 60)
    assert disk.read("records", "k", accept=lambda v: isinstance(v, list)) is None
    assert not path.exists()
    disk.write("records", "k", {"a": 1}, 60)
    assert disk.read("records", "k", accept=lambda v: isinstance(v, dict)) is not None

    for broken in ([1, 2], {"format": "1", "key": "k"}, {"format": 1, "key": "k"}):
        path.write_text(json.dumps(broken), encoding="utf-8")
        assert disk.read("records", "k") is None and not path.exists()


def test_other_key_is_a_miss_but_kept(fake: FakeTime, tmp_path: Path) -> None:
    disk = disk_of(fake, tmp_path)
    disk.write("records", "k", 1, 60)
    path = path_of(disk, "records", "k")
    rewrite(path, key="other")
    assert disk.read("records", "k") is None and path.exists()
    assert disk.read("records", "missing") is None


def test_family_schema_mismatch(
    fake: FakeTime, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    disk = disk_of(fake, tmp_path)
    disk.write("downloads_head", "k", {"contentLength": "1"}, 60)
    path = path_of(disk, "downloads_head", "k")
    assert json.loads(path.read_text())["schema"] == 1
    # A record without "schema" (v0.1) reads as schema 1.
    rewrite(path, schema=_DROP)
    assert disk.read("downloads_head", "k") is not None
    # Written by a newer rgis-mcp (format or schema): a miss, left for that process.
    rewrite(path, schema=2)
    assert disk.read("downloads_head", "k") is None and path.exists()
    rewrite(path, schema=1, format=DISK_FORMAT + 1)
    assert disk.read("downloads_head", "k") is None and path.exists()
    # This process expects a newer schema: the old record is dropped.
    rewrite(path, format=DISK_FORMAT)
    monkeypatch.setitem(FAMILY_SCHEMA, "downloads_head", 2)
    assert disk.read("downloads_head", "k") is None and not path.exists()


async def test_disk_hit_revalidates_json_shape(
    make_client: MakeClient, router: FixtureRouter, tmp_path: Path
) -> None:
    root = tmp_path / "shape"
    first = await make_client(disk=root).get_json(
        ep.SEARCH_DATASETS, stats=stats(), params=VECTOR_1, required=("total",)
    )
    assert isinstance(first, dict) and len(router.calls) == 1
    key = cache_key("GET", SEARCH_URL, {"version": "3", **{k: str(v) for k, v in VECTOR_1.items()}})
    path = path_of(DiskCache(root), "search", key)
    assert path.exists()
    rewrite(path, value=[])
    s = stats()
    again = await make_client(disk=root).get_json(
        ep.SEARCH_DATASETS, stats=s, params=VECTOR_1, required=("total",)
    )
    assert again == first and s.requests == 1 and len(router.calls) == 2
    # Missing a required key is drift too.
    rewrite(path, value={"results": []})
    s = stats()
    await make_client(disk=root).get_json(
        ep.SEARCH_DATASETS, stats=s, params=VECTOR_1, required=("total",)
    )
    assert s.requests == 1 and len(router.calls) == 3
    # A good record is still served from disk.
    s = stats()
    await make_client(disk=root).get_json(
        ep.SEARCH_DATASETS, stats=s, params=VECTOR_1, required=("total",)
    )
    assert s.requests == 0 and s.cache_hits == 1


async def test_disk_hit_revalidates_text_and_head(
    make_client: MakeClient, router: FixtureRouter, tmp_path: Path
) -> None:
    root = tmp_path / "shape"
    parts = {"uuid": VECTOR_UUID, "standard": "FGDC-STD-001-1998", "fmt": "xml"}
    await make_client(disk=root).get_text(ep.METADATA, stats=stats(), parts=parts)
    (meta,) = (root / "metadata").glob("*.json")
    rewrite(meta, value=123)
    s = stats()
    text = await make_client(disk=root).get_text(ep.METADATA, stats=s, parts=parts)
    assert "<metadata" in text and s.requests == 1

    head_parts = {"uuid": IMAGE_UUID, "name": IMAGE_LAYER, "kind": "original", "ext": "sid"}
    await make_client(disk=root).head(ep.DOWNLOAD, stats=stats(), parts=head_parts)
    (head,) = (root / "downloads_head").glob("*.json")
    for bad in (
        {"contentLength": "1"},
        {"contentLength": 1, "contentType": None, "lastModified": None},
    ):
        rewrite(head, value=bad)
        s = stats()
        info = await make_client(disk=root).head(ep.DOWNLOAD, stats=s, parts=head_parts)
        assert info["contentLength"] == "23714807719" and s.requests == 1


# --------------------------------------------------------------------------- writes


async def test_large_values_stay_in_memory(fake: FakeTime, tmp_path: Path) -> None:
    root = tmp_path / "c"
    cache = make_cache(fake, root, disk_max_entry_kb=64)
    assert cache.disk is not None and cache.disk.max_entry_bytes == 64 * 1024
    big = "x" * 100_000
    cache.put("features", "page", big, ttl_s=900)
    assert not path_of(cache.disk, "features", "page").exists()

    async def boom() -> str:
        raise AssertionError("must be a memory hit")

    assert await cache.get_or_fetch("features", "page", boom) == (big, "hit")
    cache.disk.write("index", DISK_KEY, {"records": big}, 86_400)
    assert cache.disk.read("index", DISK_KEY) is not None


def test_oversized_write_removes_the_older_copy(fake: FakeTime, tmp_path: Path) -> None:
    disk = disk_of(fake, tmp_path, max_entry_bytes=64 * 1024)
    disk.write("features", "k", "small", 60)
    path = path_of(disk, "features", "k")
    assert path.exists()
    disk.write("features", "k", "x" * 100_000, 60)
    assert not path.exists()
    # A planted oversized file is never parsed (and stays for the sweep).
    path.write_text('{"format":1,' + " " * 70_000 + "}", encoding="utf-8")
    assert disk.read("features", "k") is None and path.exists()


def test_write_failure_cleans_up(fake: FakeTime, tmp_path: Path) -> None:
    disk = disk_of(fake, tmp_path)
    disk.write("search", "bad", object(), 60)  # not JSON: logged, nothing left behind
    assert not (tmp_path / "search").exists()
    deep: Any = []
    for _ in range(100_000):
        deep = [deep]
    disk.write("search", "deep", deep, 60)  # RecursionError while encoding: swallowed
    assert not path_of(disk, "search", "deep").exists()


@pytest.mark.skipif(os.name == "nt", reason="POSIX modes")
def test_new_dirs_are_private(fake: FakeTime, tmp_path: Path) -> None:
    root = tmp_path / "parent" / "c"
    disk = disk_of(fake, root)
    disk.write("search", "k", 1, 60)
    for folder in (root, root / "search"):
        assert folder.stat().st_mode & 0o077 == 0
    assert path_of(disk, "search", "k").stat().st_mode & 0o077 == 0


def test_read_touches_mtime(fake: FakeTime, tmp_path: Path) -> None:
    disk = disk_of(fake, tmp_path)
    disk.write("records", "k", 1, 60)
    path = path_of(disk, "records", "k")
    assert path.stat().st_mtime == pytest.approx(fake.wall)
    fake.advance(500)
    assert disk.read("records", "k") is not None
    assert path.stat().st_mtime == pytest.approx(fake.wall)


# --------------------------------------------------------------------------- sweep and clear


def _plant_foreign(root: Path) -> list[Path]:
    foreign = [
        root / "notes.txt",
        root / "photos" / "a.json",
        root / "search" / "README.json",
        root / "search" / ("0" * 32 + ".json"),  # our name, not our content
    ]
    for path in foreign:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("keep me", encoding="utf-8")
        os.utime(path, (0, 0))
    return foreign


def test_prune_expired_tmp_and_cap(fake: FakeTime, tmp_path: Path) -> None:
    root = tmp_path / "c"
    disk = disk_of(fake, root)
    payload = "x" * 10_000
    ttl = {"search": 600.0, "records": 21_600.0, "index": 86_400.0}
    # Old: search entry beyond ttl + window; and an index copy older than anything.
    disk.write("search", "old", payload, 600)
    disk.write("index", DISK_KEY, {"records": payload}, 86_400)
    disk.write("index", "nonimagery-index:v0", {"records": payload}, 86_400)
    fake.advance(2000)
    for i in range(6):
        disk.write("records", f"r{i}", payload, 21_600)
        fake.advance(10)
    tmp = root / "records" / ".tmp-abc123.json"
    tmp.write_text('{"format":1,"ke', encoding="utf-8")
    os.utime(tmp, (fake.wall - TMP_MAX_AGE_S - 1,) * 2)
    young_tmp = root / "records" / ".tmp-young1.json"
    young_tmp.write_bytes(b"")
    os.utime(young_tmp, (fake.wall,) * 2)
    foreign = _plant_foreign(root)
    # r0 was used recently: it outlives r1 under cap pressure.
    assert disk.read("records", "r0") is not None

    size = path_of(disk, "records", "r1").stat().st_size
    index_size = path_of(disk, "index", DISK_KEY).stat().st_size
    max_bytes = index_size + 4 * size
    report = disk.prune(
        max_bytes=max_bytes,
        stale_window_s=1000,
        ttl_for=lambda f: ttl.get(f, 600.0),
        index_keys=[DISK_KEY],
    )
    assert report.tmp == 1 and not tmp.exists() and young_tmp.exists()
    # Expired: the old search entry and the leftover index version.
    assert report.expired == 2
    assert not path_of(disk, "search", "old").exists()
    assert not path_of(disk, "index", "nonimagery-index:v0").exists()
    assert path_of(disk, "index", DISK_KEY).exists()
    # Cap: evict least recently used down to 90%.
    assert report.bytes <= PRUNE_LOW_WATER * max_bytes and report.evicted >= 3
    survivors = {f"r{i}" for i in range(6) if path_of(disk, "records", f"r{i}").exists()}
    assert "r0" in survivors and "r1" not in survivors
    assert report.files == len(survivors) + 2  # plus the index copy and the young tmp
    assert disk.usage().files == report.files and disk.usage().bytes == report.bytes
    for path in foreign:
        assert path.read_text(encoding="utf-8") == "keep me"


def test_prune_without_index_keys_keeps_every_index_file(fake: FakeTime, tmp_path: Path) -> None:
    disk = disk_of(fake, tmp_path)
    disk.write("index", "a", 1, 1)
    disk.write("index", "b", 1, 1)
    fake.advance(10**8)
    report = disk.prune(max_bytes=1, stale_window_s=0, ttl_for=lambda f: 0.0)
    assert report.expired == 0 and report.evicted == 0 and report.files == 2


def test_prune_on_a_missing_directory(fake: FakeTime, tmp_path: Path) -> None:
    disk = disk_of(fake, tmp_path / "nope")
    report = disk.prune(max_bytes=10, stale_window_s=0, ttl_for=lambda f: 0.0)
    assert (report.files, report.bytes, report.expired) == (0, 0, 0)
    assert disk.clear() == 0 and disk.usage().files == 0


def test_clear_is_scoped(fake: FakeTime, tmp_path: Path) -> None:
    root = tmp_path / "data"
    disk = disk_of(fake, root)
    disk.write("search", "a", 1, 60)
    disk.write("records", "b", 1, 60)
    disk.write("index", DISK_KEY, {"records": []}, 60)
    (root / "records" / ".tmp-zz.json").write_bytes(b"")
    foreign = _plant_foreign(root)
    assert disk.clear("search") == 1
    assert disk.clear(keep=frozenset({"index"})) == 2
    assert path_of(disk, "index", DISK_KEY).exists()
    assert disk.clear() == 1
    for path in foreign:
        assert path.exists()
    assert disk.clear("not-a-family") == 0


async def test_invalidate_uses_the_scoped_clear(fake: FakeTime, tmp_path: Path) -> None:
    root = tmp_path / "c"
    cache = make_cache(fake, root)
    cache.put("search", "k", 1, ttl_s=60)
    foreign = _plant_foreign(root)
    assert cache.invalidate() == 2
    assert all(p.exists() for p in foreign)


# --------------------------------------------------------------------------- maintenance


async def test_maintain_fills_stats(fake: FakeTime, tmp_path: Path) -> None:
    assert await make_cache(fake).maintain() is None
    cache = make_cache(fake, tmp_path / "c", disk_max_mb=8)
    before = cache.stats()
    assert before.disk_files is None and before.disk_pruned_at is None
    assert before.disk_max_bytes == 8 * 1024 * 1024
    cache.put("records", "k", {"a": 1}, ttl_s=60)
    report = await cache.maintain(index_keys=[DISK_KEY])
    assert report is not None and report.files == 1
    after = cache.stats()
    assert after.disk_files == 1 and after.disk_bytes and after.disk_pruned_at == fake.wall
    assert make_cache(fake).stats().disk_max_bytes is None


async def test_maintenance_loop_runs_then_stops(fake: FakeTime, tmp_path: Path) -> None:
    once = make_cache(fake, tmp_path / "a", disk_prune_interval_s=0)
    once.start_maintenance(initial_delay_s=5)
    task = once._maint
    assert task is not None
    await asyncio.wait_for(task, 5)
    assert once.last_prune is not None and fake.sleeps == [5]
    await once.stop_maintenance()

    calls: list[int] = []
    looping = make_cache(fake, tmp_path / "b", disk_prune_interval_s=60)

    async def flaky(**_: Any) -> None:
        calls.append(1)
        if len(calls) == 1:
            raise OSError("disk went away")
        await asyncio.sleep(0)

    looping.maintain = flaky  # type: ignore[method-assign]
    looping.start_maintenance(initial_delay_s=0)
    looping.start_maintenance()  # idempotent
    for _ in range(50):
        await asyncio.sleep(0)
        if len(calls) >= 3:
            break
    assert len(calls) >= 3  # the first failure did not end the loop
    await looping.stop_maintenance()
    assert looping._maint is None
    await looping.stop_maintenance()  # twice is fine

    memory_only = make_cache(fake)
    memory_only.start_maintenance()
    assert memory_only._maint is None


async def test_server_maintenance_lifecycle(srv: RgisServer, router: FixtureRouter) -> None:
    srv.start_background()
    task = srv.gstore.cache._maint
    assert task is not None and not task.done()
    assert srv.index._task is None  # index_refresh is off on srv
    srv.gstore.cache.put("records", "k", {"a": 1}, ttl_s=60)
    await srv.gstore.cache.maintain(index_keys=[DISK_KEY])
    assert srv.gstore.cache.stats().disk_files == 1
    await srv.aclose()
    assert srv.gstore.cache._maint is None and task.cancelled()
    assert router.calls == []


async def test_disabled_cache_keeps_the_index_on_disk(
    make_server: Callable[..., RgisServer], tmp_path: Path
) -> None:
    cfg = Config.model_validate(
        {
            "cache": {"enabled": False, "disk_dir": str(tmp_path / "c")},
            "catalog": {"index_refresh": False},
        }
    )
    server = make_server(config=cfg)
    cache = server.gstore.cache
    assert cache.disk is not None and cache.stats().disk_dir is None

    async def fetch() -> int:
        return 1

    assert await cache.get_or_fetch("records", "k", fetch) == (1, "bypass")
    cache.put("records", "k", 1, ttl_s=60)
    assert not (tmp_path / "c" / "records").exists()
    cache.disk.write("index", DISK_KEY, {"records": []}, 60)
    assert cache.disk.read("index", DISK_KEY) is not None


# --------------------------------------------------------------------------- config and CLI


def test_cache_keys_from_env_and_bounds() -> None:
    cfg = load_config(
        env={
            "RGIS_MCP_CACHE__DISK_MAX_MB": "64",
            "RGIS_MCP_CACHE__DISK_MAX_ENTRY_KB": "128",
            "RGIS_MCP_CACHE__DISK_PRUNE_INTERVAL_S": "0",
        }
    )
    assert cfg.cache.disk_max_mb == 64 and cfg.cache.disk_max_entry_kb == 128
    assert cfg.cache.disk_prune_interval_s == 0
    defaults = CacheConfig()
    assert (defaults.disk_max_mb, defaults.disk_max_entry_kb) == (256, 4096)
    assert defaults.disk_prune_interval_s == 21_600
    with pytest.raises(ValueError):
        CacheConfig(disk_max_mb=1)
    with pytest.raises(ValueError):
        CacheConfig(disk_max_entry_kb=1)


def test_effective_disk_cache_matrix(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.delenv("XDG_CACHE_HOME", raising=False)
    legacy = (home / ".cache" / "rgis-mcp").resolve()
    unset = Config()
    assert unset.effective_disk_cache("stdio") == legacy
    assert unset.effective_disk_cache("http") is None
    monkeypatch.setenv("XDG_CACHE_HOME", "relative/dir")
    assert unset.effective_disk_cache("stdio") == legacy
    xdg = tmp_path / "xdg"
    monkeypatch.setenv("XDG_CACHE_HOME", str(xdg))
    assert unset.effective_disk_cache("stdio") == (xdg / "rgis-mcp").resolve()
    assert config_module.default_disk_cache() == (xdg / "rgis-mcp").resolve()
    # An existing ~/.cache/rgis-mcp wins over XDG (no abandoned cache, no re-crawl).
    legacy.mkdir(parents=True)
    assert unset.effective_disk_cache("stdio") == legacy
    explicit = Config.model_validate({"cache": {"disk_dir": str(tmp_path / "set")}})
    assert explicit.effective_disk_cache("http") == (tmp_path / "set").resolve()
    # Disabled response cache: the directory stays, for the D13 index copy.
    off = Config.model_validate({"cache": {"enabled": False, "disk_dir": str(tmp_path / "set")}})
    assert off.effective_disk_cache("stdio") == (tmp_path / "set").resolve()
    assert Config.model_validate({"cache": {"enabled": False}}).effective_disk_cache("http") is None


def test_cli_clear_cache(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "xdg"))
    root = tmp_path / "c"
    disk = DiskCache(root)
    disk.write("records", "k", 1, 60)
    disk.write("index", DISK_KEY, {"records": []}, 60)
    foreign = root / "records" / "mine.json"
    foreign.write_text("{}", encoding="utf-8")
    cfg = tmp_path / "c.yaml"
    cfg.write_text(f"cache:\n  disk_dir: {root}\n", encoding="utf-8")
    assert main(["--config", str(cfg), "--clear-cache"]) == 0
    out = json.loads(capsys.readouterr().out.strip().splitlines()[-1])
    assert out == {"ok": True, "disk": True, "dir": str(root.resolve()), "removed": 1}
    assert path_of(disk, "index", DISK_KEY).exists() and foreign.exists()
    assert not path_of(disk, "records", "k").exists()

    assert main(["--transport", "http", "--clear-cache"]) == 0
    out = json.loads(capsys.readouterr().out.strip().splitlines()[-1])
    assert out == {"ok": True, "disk": False, "removed": 0}


def test_module_exports() -> None:
    for name in ("DiskUsage", "PruneReport", "FAMILY_SCHEMA", "KEEP_FAMILIES"):
        assert name in cache_module.__all__
