"""TTL cache, rate limiter and circuit breakers (pure units, fake time)."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest

from rgis_mcp.config import CacheConfig
from rgis_mcp.errors import ToolError
from rgis_mcp.gstore.cache import DiskCache, TTLCache, cache_key
from rgis_mcp.gstore.health import Breakers, is_failure
from rgis_mcp.gstore.ratelimit import RateLimiter
from tests.conftest import FakeTime


def make_cache(fake: FakeTime, disk: Path | None = None, **cfg: object) -> TTLCache:
    return TTLCache(
        CacheConfig.model_validate(cfg), disk_dir=disk, clock=fake.clock, wall_clock=fake.wall_clock
    )


# --------------------------------------------------------------------------- cache


def test_cache_key_is_canonical() -> None:
    assert cache_key("get", "https://x/a", {"b": 2, "a": 1, "c": None}) == "GET https://x/a?a=1&b=2"


async def test_hit_miss_expiry(fake: FakeTime) -> None:
    cache = make_cache(fake)
    calls = 0

    async def fetch() -> list[int]:
        nonlocal calls
        calls += 1
        return [calls]

    assert await cache.get_or_fetch("search", "k", fetch) == ([1], "miss")
    assert await cache.get_or_fetch("search", "k", fetch) == ([1], "hit")
    fake.advance(601)
    assert await cache.get_or_fetch("search", "k", fetch) == ([2], "miss")
    stats = cache.stats()
    assert stats.hits == 1 and stats.misses == 2 and stats.families == {"search": 1}


async def test_single_flight(fake: FakeTime) -> None:
    cache = make_cache(fake)
    calls = 0

    async def fetch() -> str:
        nonlocal calls
        calls += 1
        await asyncio.sleep(0.01)
        return "v"

    results = await asyncio.gather(*(cache.get_or_fetch("folders", "k", fetch) for _ in range(5)))
    assert calls == 1 and {r[0] for r in results} == {"v"}


async def test_disabled_cache_bypasses(fake: FakeTime) -> None:
    cache = make_cache(fake, enabled=False)

    async def fetch() -> int:
        return 1

    assert await cache.get_or_fetch("folders", "k", fetch) == (1, "bypass")
    assert cache.stats().entries == 0


async def test_stale_window_is_bounded(fake: FakeTime) -> None:
    cache = make_cache(fake, stale_if_error_s=60)

    async def good() -> str:
        return "v"

    async def bad() -> str:
        raise RuntimeError("down")

    await cache.get_or_fetch("search", "k", good)
    fake.advance(600 + 30)
    assert await cache.get_or_fetch("search", "k", bad) == ("v", "stale")
    fake.advance(120)
    with pytest.raises(RuntimeError):
        await cache.get_or_fetch("search", "k", bad)


async def test_disk_round_trip_and_corruption(fake: FakeTime, tmp_path: Path) -> None:
    disk = tmp_path / "c"
    cache = make_cache(fake, disk)

    async def fetch() -> dict[str, int]:
        return {"a": 1}

    await cache.get_or_fetch("records", "k", fetch)
    fresh = make_cache(fake, disk)

    async def boom() -> dict[str, int]:
        raise AssertionError("must come from disk")

    assert await fresh.get_or_fetch("records", "k", boom) == ({"a": 1}, "disk")
    for path in (disk / "records").glob("*.json"):
        path.write_text("{not json", encoding="utf-8")
    third = make_cache(fake, disk)
    assert await third.get_or_fetch("records", "k", fetch) == ({"a": 1}, "miss")


def test_disk_rejects_other_key_and_format(fake: FakeTime, tmp_path: Path) -> None:
    disk = DiskCache(tmp_path, wall_clock=fake.wall_clock)
    disk.write("search", "k1", [1], 60)
    assert disk.read("search", "k1") is not None
    path = next((tmp_path / "search").glob("*.json"))
    record = json.loads(path.read_text())
    path.write_text(json.dumps({**record, "key": "other"}))
    assert disk.read("search", "k1") is None
    path.write_text(json.dumps({**record, "format": 99}))
    assert disk.read("search", "k1") is None
    disk.write("maps", "png", "x", 60)
    assert not (tmp_path / "maps").exists()
    disk.write("search", "bad", object(), 60)  # not JSON: logged, never raised
    assert disk.clear() >= 1


def test_disk_write_failure_is_swallowed(fake: FakeTime, tmp_path: Path) -> None:
    blocker = tmp_path / "file"
    blocker.write_text("x")
    DiskCache(blocker, wall_clock=fake.wall_clock).write("search", "k", [1], 60)


async def test_caps_eviction_and_age(fake: FakeTime) -> None:
    cache = make_cache(fake, max_entries=3)
    for i in range(5):
        cache.put("search", f"k{i}", i, ttl_s=600)
        fake.advance(10)
    stats = cache.stats()
    assert stats.entries == 3 and stats.oldest_age_s["search"] == pytest.approx(30.0)
    assert cache.invalidate("search") == 3 and cache.stats().entries == 0


# --------------------------------------------------------------------------- rate limiter


def limiter(fake: FakeTime, **kw: object) -> RateLimiter:
    args: dict[str, object] = {"requests_per_second": 1.0, "burst": 3, "max_concurrency": 2}
    args.update(kw)
    return RateLimiter(**args, clock=fake.clock, sleep=fake.sleep)  # type: ignore[arg-type]


async def test_burst_then_one_per_second(fake: FakeTime) -> None:
    rl = limiter(fake)
    for _ in range(3):
        async with rl.slot():
            pass
    assert fake.sleeps == []
    async with rl.slot():
        pass
    assert fake.sleeps == [pytest.approx(1.0)]
    assert rl.tokens == pytest.approx(0.0)


async def test_long_wait_fails_fast(fake: FakeTime) -> None:
    rl = limiter(fake, max_wait_s=5.0)
    rl.penalize(60)
    with pytest.raises(ToolError) as info:
        async with rl.slot():
            pass
    assert info.value.code == "rate_limited" and info.value.details["retryAfterSeconds"] == 60


async def test_concurrent_waiters_never_overdraw(fake: FakeTime) -> None:
    rl = limiter(fake, burst=1, max_concurrency=4)

    async def one() -> None:
        async with rl.slot():
            pass

    await asyncio.gather(*(one() for _ in range(4)))
    assert sum(fake.sleeps) == pytest.approx(3.0)


# --------------------------------------------------------------------------- breakers


@pytest.mark.parametrize(
    ("family", "status", "failure"),
    [
        ("search", 0, True),
        ("search", 429, True),
        ("search", 520, True),
        ("gazetteer", 520, True),
        ("records", 520, False),
        ("wcs", 520, False),
        ("wms", 503, True),
        ("records", 404, False),
        ("search", 200, False),
    ],
)
def test_failure_classification(family: str, status: int, failure: bool) -> None:
    assert is_failure(family, status) is failure  # type: ignore[arg-type]


def test_breaker_state_machine(fake: FakeTime) -> None:
    br = Breakers(failure_threshold=2, cooldown_s=10, clock=fake.clock)
    br.before("search")
    br.record("search", 503)
    br.before("search")
    br.record("search", 0, "ConnectTimeout")
    with pytest.raises(ToolError) as info:
        br.before("search")
    assert info.value.details["retryAfterSeconds"] == 10
    [status] = br.status()
    assert status.state == "open" and status.last_error == "ConnectTimeout"
    fake.advance(10)
    br.before("search")  # half-open: one trial
    with pytest.raises(ToolError):
        br.before("search")  # a second concurrent request is refused
    br.record("search", 503)  # the trial failed: open again
    assert br.status()[0].state == "open"
    fake.advance(10)
    br.before("search")
    br.release("search")  # the trial never reached upstream
    br.before("search")
    br.record("search", 200)
    assert br.status()[0].state == "closed" and br.status()[0].total_failures == 3


def test_a_4xx_resets_the_count(fake: FakeTime) -> None:
    br = Breakers(failure_threshold=2, clock=fake.clock)
    br.record("records", 503)
    br.record("records", 404)
    br.record("records", 503)
    br.before("records")


async def test_single_flight_survives_a_failed_fetch(fake: FakeTime) -> None:
    """Waiters queued behind a failed fetch must not run in parallel with newcomers."""
    cache = make_cache(fake)
    running = 0
    peak = 0
    first = True

    async def fetch() -> str:
        nonlocal running, peak, first
        running += 1
        peak = max(peak, running)
        try:
            await asyncio.sleep(0.01)
            if first:
                first = False
                raise RuntimeError("down")
            return "v"
        finally:
            running -= 1

    async def call() -> object:
        try:
            return await cache.get_or_fetch("search", "k", fetch)
        except RuntimeError:
            return None

    a = asyncio.create_task(call())
    await asyncio.sleep(0)
    b = asyncio.create_task(call())
    await asyncio.sleep(0.011)  # a fails; b is woken
    c = asyncio.create_task(call())
    await asyncio.gather(a, b, c)
    assert peak == 1
    assert cache._locks == {}


async def test_penalty_during_a_sleep_is_honoured(fake: FakeTime) -> None:
    rl = limiter(fake, burst=1)
    async with rl.slot():
        pass
    original = fake.sleep

    async def sleep_and_penalize(seconds: float) -> None:
        await original(seconds)
        if len(fake.sleeps) == 1:
            rl.penalize(10)  # a 429 arrived for another request meanwhile

    rl._sleep = sleep_and_penalize  # type: ignore[assignment]
    async with rl.slot():
        pass
    assert fake.sleeps[0] == pytest.approx(1.0) and fake.sleeps[1] == pytest.approx(10.0)


async def test_queueing_for_a_slot_is_bounded() -> None:
    rl = RateLimiter(requests_per_second=100, burst=10, max_concurrency=1, max_wait_s=0.05)
    gate = asyncio.Event()

    async def holder() -> None:
        async with rl.slot():
            await gate.wait()

    task = asyncio.create_task(holder())
    await asyncio.sleep(0)
    with pytest.raises(ToolError) as info:
        async with rl.slot():
            pass
    assert info.value.code == "rate_limited"
    gate.set()
    await task
